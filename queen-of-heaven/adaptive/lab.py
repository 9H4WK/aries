"""Paper-only Blend challengers. Inputs are available by decision time."""

import numpy as np
from scipy.signal import lfilter
from scipy.special import expit

from .config import profile
from .model import Decision, WEIGHTS, inputs, kinetic, ready, cost

TREND, PULLBACK, DEPTH = LAB = ("BlendTrend", "BlendPullback", "BlendDepth")
BARS = 120
STEP = 5


def ema(values, alpha):
    return lfilter([alpha], [1., alpha-1], values, zi=[(1-alpha)*values[0]])[0]


def indicators(closes):
    """Five-second closes, ending at the last completed boundary."""
    closes = np.asarray(closes, dtype=float)
    delta = np.diff(closes)

    def wilder(x):
        return ema(np.r_[x[:14].mean(), x[14:]], 1/14)

    gain = wilder(np.maximum(delta, 0))
    loss = wilder(np.maximum(-delta, 0))
    rsi = 100*np.divide(gain, gain+loss, out=np.full_like(gain, .5), where=gain+loss>0)

    def stoch(r):
        r = r[-14:]
        span = np.ptp(r)
        return (r[-1]-r.min())/span if span else .5

    macd = ema(closes, 2/13) - ema(closes, 2/27)
    histogram = macd - ema(macd, 2/10)
    swing = closes[-36:]
    return dict(rsi=rsi[-1], stoch=stoch(rsi), prev_stoch=stoch(rsi[:-1]),
                macd=macd[-1], histogram=histogram[-1],
                range_low=swing.min(), range_high=swing.max(),
                swing_up=float(swing.argmax() > swing.argmin()))


def technical(timestamps, prices, end, receipts=None):
    times = end - STEP*np.arange(BARS-1, -1, -1)
    idx = np.searchsorted(timestamps, times, side="right")-1
    seen = timestamps if receipts is None else receipts
    if idx[0] < 0 or np.any(times-seen[idx] > 12) or np.any(seen[idx]>times):
        return {k:np.nan for k in indicators(np.ones(BARS))}
    return indicators(prices[idx])


def pressure(ub, ua, db, da):
    """Average mirrored sides rather than counting them as independent votes."""
    return ((ub-ua)/np.maximum(ub+ua, 1) + (da-db)/np.maximum(da+db, 1))/2


def live_inputs(tape, now, ws, ids, book, source, cache):
    end = int(now//STEP)*STEP
    if end not in cache:
        cache.clear()
        cache[end] = technical(tape['bn'][:,0], tape['bn'][:,2], end)
    values = dict(cache[end], pressure=np.nan)
    if source == "ws" and all(ws.latest.get(t)==book.timestamps[i] for i,t in enumerate(ids)):
        amounts = []
        for t in ids:
            levels = ws.quote_store.book_levels(t,3)
            amounts.extend(sum(size for _,size in levels[k]) for k in ('bids','asks'))
        values['pressure'] = pressure(*amounts)
    return {k:np.array([[v]]) for k,v in values.items()}


def candidates(f, ages, names, controls=True):
    """Scores mix the existing TWAP forecast and the fitted order-book model."""
    x = inputs(f, ages)
    structural = kinetic(f, ages)
    fitted = expit(sum(x[k] * v for k,v in WEIGHTS.items()))
    decisions = {}
    for name in names:
        cfg = profile(name)
        weight = cfg.signal.structural_weight
        up = weight*structural + (1-weight)*fitted
        decisions[name] = from_scores(f, ages, name, up, controls)
    return decisions


def from_scores(f, ages, name, up, controls=True):
    cfg = profile(name)
    rule, execution = cfg.entry, cfg.execution
    side = np.where(up>=.5, 1, -1)
    p = np.maximum(up, 1-up)
    ask = np.where(side>0, f["ua"], f["da"]).astype(float).round(6)
    edge = p-cost(ask,execution.taker_fee_rate)
    entry = (ready(f,ages,cfg.signal) & (ask>=cfg.signal.min_ask)
             & (ask<=rule.max_ask) & (p>=rule.min_confidence) & (edge>=rule.min_edge))
    if name == TREND:
        # Follow an established move. Require agreement with both TWAP estimates.
        confirm = ((side*f['bn']>0) & (side*f['cb']>0) & (side*f['macd']>0)
                   & (side*(f['rsi']-50)>=cfg.lab.rsi_distance)
                   & (side*f['histogram']>0))
    elif name == PULLBACK:
        span = f['range_high']-f['range_low']
        retrace = np.where(side>0, f['range_high']-f['price'],
                           f['price']-f['range_low']) / np.maximum(span, 1e-8)
        # Direction of the prior swing, price pulling back, oscillator turning.
        confirm = (((f['swing_up']==1)==(side>0)) & (span>0)
                   & (retrace>=cfg.lab.fib_low) & (retrace<=cfg.lab.fib_high)
                   & (side*(f['stoch']-f['prev_stoch'])>0))
    elif name == DEPTH:
        confirm = (side*f['pressure']>=cfg.lab.min_pressure)
    else:
        raise ValueError(name)
    if controls:
        entry &= confirm
    return Decision(up, entry, execution.limit_edge_floor, execution.limit_tolerance,
                               execution.max_price, execution.taker_fee_rate)
