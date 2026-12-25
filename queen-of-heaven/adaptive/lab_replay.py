"""Replay saved adaptive snapshots against separately recorded paper depth."""
import csv
from datetime import datetime, timezone
import json

import numpy as np

from . import ROOT
from .depth_log import replay

from . import lab
from .blend_v3 import candidates as original
from .config import profile
from .model import cost
from .replay import write_csv


DATA = ROOT / 'reports_adaptive'
OUT = ROOT / 'research' / 'data_adaptive' / 'lab27'
BEGIN = 1798137000  # 24 Dec 2026 18:30 UTC
END = 1798172400    # 25 Dec 04:20 UTC, last fully observed window boundary


def collect(path=OUT):
    path.mkdir(exist_ok=True, parents=True)
    records = []
    for file in sorted((DATA/'depth').glob('2026122[45]*gz')):
        for row in replay(file):
            if not BEGIN <= row['window'] < END:
                continue
            data = [row['ts'],row['window'],*(row['bn'] or [0]*3)]
            for label in ('up','down'):
                side = row[label]
                bid, ask = side['bids'], side['asks']
                data.extend([side['exchange'] or 0,side['received'] or 0,
                             bid[0][0] if bid else 0, *(ask[0] if ask else (1.,0.)),
                             sum(q for p,q in bid[:3]),sum(q for p,q in ask[:3])])
            records.append(data)
        print(file.name, len(records),flush=True)
    tape = np.asarray(records)
    del records
    np.save(path/'depth.npy', tape[np.argsort(tape[:,0],kind='stable')])


def decisions(path=OUT):
    fields = {}
    for file in sorted((DATA/'decisions').glob('2026122[45].jsonl')):
        with file.open() as stream:
            for line in stream:
                row=json.loads(line)
                if not BEGIN <= row['window'] < END or not row.get('features'):
                    continue
                values = dict(row['features'], ws=row['source']=='ws', window=row['window'], evaluated=row['evaluated'],
                              elapsed=row['processing_ms']/1000, logged=row['models']['BlendV3']['p_up'],
                              up_qty=row['asks'][0][1], down_qty=row['asks'][1][1])
                for name,val in values.items():
                    fields.setdefault(name,[]).append(val)
    np.savez(path/'features.npz', **{k:np.asarray(v,dtype=float) for k,v in fields.items()})


def features(a, tape):
    times, w = a['evaluated'], a['window']
    ages = times-w
    f = {k:a[k][None,:].astype(bool if k.endswith('ready') else "f4") for k in a}
    ends, inverse = np.unique((times//lab.STEP)*lab.STEP, return_inverse=True)
    records = [lab.technical(tape[:,0],tape[:,4],end,tape[:,2]) for end in ends]
    for k in records[0]:
        f[k] = np.asarray([r[k] for r in records])[inverse][None,:]
    indices = np.searchsorted(tape[:,0],times,side='right')-1
    d = tape[np.maximum(indices,0)]
    align = ((indices>=0) & (a['ws']==1) & (d[:,1]==w) & (times-d[:,0]<=.25) & (times-d[:,5]<=.25) & (times-d[:,12]<=.25)
             & (abs(d[:,5]-d[:,12])<=.1) & (np.abs(d[:,8]-a['ua'])<1e-6)
             & (np.abs(d[:,15]-a['da'])<1e-6)
             & (np.abs(d[:,7]-a['ub'])<1e-6) & (np.abs(d[:,14]-a['db'])<1e-6))
    f['pressure']=np.where(align,lab.pressure(d[:,10],d[:,11],d[:,17],d[:,18]),np.nan)[None,:]
    return f, ages


def arrival(tape, window, start, deadline, down, ask, cap, shares, slip=0.):
    lo,hi = np.searchsorted(tape[:,0], [start,deadline])
    for row in tape[lo:hi]:
        t,w = row[:2]
        if w != window or t >= window+300:
            continue
        if not (min(row[5],row[12])>=start and abs(row[5]-row[12])<=.1
                and all(-.1<=t-row[i]<=.25 for i in [5,12])
                and all(0<=row[i-1]<row[i]<=1 and row[i+1]>0 for i in (8,15))):
            continue
        j = 15 if down else 8
        price = max(ask,row[j]) + slip
        reason = "above_limit" if price > cap+1e-8 else "thin" if row[j+1]<shares else "fill"
        return reason, price, row[j+1], t
    return 'missing', 0., 0., 0.


def run_case(name, decision, f, ages, a, tape, results, scenario, delay):
    cfg = profile(name)
    mask = decision.eligible[0] & (a['elapsed']<=.1)
    eligible = np.flatnonzero(mask)
    _,first = np.unique(a['window'][eligible], return_index=True)
    idx = eligible[first]
    up = decision.probability_up[0,idx]
    prob = np.maximum(up,1-up)
    asks = np.where(up>=.5,a['ua'][idx],a['da'][idx]).round(6)
    cents = np.searchsorted(cost(np.arange(1,100)/100,decision.fee_rate),
                            prob-decision.floor+1e-9,side='right')
    caps = np.minimum(decision.ceiling,np.maximum(asks+decision.tolerance,cents/100))
    bal = cfg.balance_usdc
    qty = cfg.paper.shares_per_trade
    calls=[]
    for i, p, down, ask, cap in zip(idx,prob,up<.5,asks,caps):
        window = int(a['window'][i])
        ts = a['evaluated'][i]+a['elapsed'][i]
        side = 'DOWN' if down else 'UP'
        if ts>window+cfg.signal.max_seconds_since_open or bal<qty*cost(cap,decision.fee_rate):
            continue
        status,price,size,when = arrival(tape,window,ts+delay,ts+cfg.paper.timeout,down,ask,cap,qty, .01 if scenario=="extra_cent" else 0.)
        won = results[window]==side
        net = qty*(won-cost(price,decision.fee_rate)) if status=='fill' else 0.
        bal+=net
        calls.append(dict(bot=name,case=scenario,window=window,utc=datetime.fromtimestamp(window,timezone.utc).isoformat(),
                          decision=ts,side=side,score=float(p),ask=ask,limit=cap,status=status,checked=when,
                          arrival_price=price,depth=size,winner=results[window],net=net,balance=bal,
                          **{k:float(f[k][0,i]) for k in ('rsi','stoch','macd','histogram','pressure')}))
    return calls


def main(path=OUT):
    a=np.load(path/'features.npz')
    a={k:a[k] for k in a.files}
    tape=np.load(path/'depth.npy',mmap_mode="r")
    f,ages=features(a,tape)
    with (ROOT/'reports/window_pnl.csv').open() as fh:
        y={int(r['window_start']):r['winning_side'] for r in csv.DictReader(fh)
           if r['notes']=='settled_from_polymarket_chainlink_twap' and r['winning_side'] in ('UP','DOWN')}
    assert set(a['window'])<=y.keys()
    base=original(f,ages,['Blend','BlendV2','BlendV3'])
    assert np.allclose(base['BlendV3'].probability_up,a['logged'],atol=1e-6)
    print('snapshots',len(ages),'windows',len(set(a['window'])),'aligned pressure',np.isfinite(f['pressure']).sum())
    summary=[];records=[]
    variants=lab.candidates(f,ages,lab.LAB)
    for scenario,models,delay in [('base',{**base,**variants},.5),('delay1s',variants,1.), ('extra_cent',variants,.5),
                                  ('without_confirmation',lab.candidates(f,ages,lab.LAB,False),.5)]:
        for name,decision in models.items():
            calls=run_case(name,decision,f,ages,a,tape,y,scenario,delay)
            records.extend(calls)
            for part,lo,hi in [('all',BEGIN,END),('early',BEGIN,1798156800),('late',1798156800,END)]:
                subset=[r for r in calls if lo<=r['window']<hi]
                fills=[r for r in subset if r['status']=='fill']
                balances=np.cumsum([20.]+[r['net'] for r in fills])
                row=dict(bot=name,scenario=scenario,period=part,signals=len(subset),fills=len(fills),
                         wins=sum(r['net']>0 for r in fills),losses=sum(r['net']<0 for r in fills),
                         net=round(balances[-1]-20,5),max_dd=round(max(np.maximum.accumulate(balances)-balances),5))
                summary.append(row)
                if part=='all' or scenario=='base':print(*row.values())
    write_csv(path/'lab_results.csv',summary)
    if records:write_csv(path/'lab_orders.csv',records)


if __name__ == '__main__':
    if not (OUT/'depth.npy').exists():
        collect()
    decisions()
    main()
