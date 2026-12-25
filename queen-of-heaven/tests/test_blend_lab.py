import numpy as np
import pytest

from adaptive import lab, paper
from adaptive.launch import resolve
from adaptive.config import profile
from adaptive.lab_replay import arrival
from tests.test_adaptive import tape, W, T


def test_indicators_are_causal_and_handle_gaps():
    times = np.arange(700.)
    prices = 100. + .05*times + np.sin(times/11)
    expected = lab.technical(times, prices, 600)
    prices[601:] = 1e6
    assert lab.technical(times, prices, 600) == expected
    assert 0 < expected['rsi'] < 100 and 0 <= expected['stoch'] <= 1
    assert lab.indicators(np.ones(120))['rsi'] == 50
    assert lab.indicators(np.ones(120))['stoch'] == .5
    assert np.isnan(lab.technical(times[:500],prices[:500],600)['rsi'])
    assert lab.indicators(np.arange(120.))['rsi'] == pytest.approx(100)


def test_paper_only_models_do_not_change_control():
    assert lab.pressure(60,40,40,60) == pytest.approx(.2)
    for name in lab.LAB:
        with pytest.raises(ValueError):
            resolve(name)
        assert profile(name).paper.shares_per_trade == 5
    inputs = dict(macd=1, histogram=.1, rsi=60, stoch=.5, prev_stoch=.3,
                  range_low=49990, range_high=50080, swing_up=1, pressure=.7)
    def decide(**kw):
        x={k:np.array([[v]]) for k,v in (inputs|kw).items()}
        return dict((r[0],r[1:]) for r in paper.decide(tape(), W, T, ('BlendV3', *lab.LAB), technical=x))
    base = decide()
    assert base['BlendV3']==next(paper.decide(tape(), W, T, ('BlendV3',)))[1:]
    assert set(lab.LAB)<=base.keys()
    assert lab.TREND not in decide(macd=-1)
    assert lab.DEPTH not in decide(pressure=np.nan)
    assert lab.PULLBACK not in decide(stoch=.1)
    assert lab.PULLBACK not in decide(range_high=50041)


def test_replay_uses_first_post_delay_fresh_pair():
    a=np.zeros((3,19))
    a[:,0]=[100.2,100.51,100.62]
    a[:,5]=a[:,12]=[100.1,100.4,100.55]
    a[:,7]=a[:,14]=.4
    a[:,8]=a[:,15]=.6
    a[:,9]=a[:,16]=20
    assert arrival(a,0,100.5,101,False,.61,.62,5)==('fill',.61,20,100.62)
    a[2,9]=1
    assert arrival(a,0,100.5,101,False,.61,.62,5)[0]=='thin'
    assert arrival(a,0,100.5,100.6,False,.61,.62,5)[0]=='missing'


def test_depth_requires_matching_ws_and_clean_history():
    from types import SimpleNamespace
    from adaptive.feeds import Book
    from aries.polymarket_ws import PolymarketQuoteStore
    store = PolymarketQuoteStore()
    for name in ('u','d'):
        store.books[name] = {'BUY':{.5:60}, 'SELL':{.6:40}}
    ws = SimpleNamespace(quote_store=store, latest={'u':T,'d':T})
    book = Book(W, T, (T,T), (.5,.5), ((.6,40),(.6,40)))
    cache = {}
    def read(source):
        return lab.live_inputs(tape(),T,ws,('u','d'),book,source,cache)['pressure'].item()
    assert np.isnan(read('http'))
    assert read('ws')==0
    ws.latest['d'] -= .01
    assert np.isnan(read('ws'))


def test_paper_lab_profile_isolation(monkeypatch, tmp_path):
    from adaptive import launch
    from adaptive.ledger import Ledger
    monkeypatch.setattr(paper, "ROOT", tmp_path)
    paper.main(["--blend-lab", "--check-config"])
    assert not (tmp_path / 'reports_adaptive/paper.db').exists()
    ledger = Ledger(tmp_path/'lab.db')
    for bot in lab.LAB:
        with pytest.raises(ValueError, match='paper-only'):
            launch.validate({'adaptive_profile': {'name':bot}})
        assert ledger.attempt(bot,W,'UP',T,.80,.6,.62)
        assert not ledger.attempt(bot,W,'UP',T,.80,.6,.62)
    ledger.db.close()
