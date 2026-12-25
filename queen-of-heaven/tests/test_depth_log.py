from types import SimpleNamespace
from adaptive import depth_log
from adaptive.feeds import History
from aries.polymarket_ws import PolymarketQuoteStore


def test_replay_depth_and_removals(tmp_path, monkeypatch):
    monkeypatch.setattr(depth_log, "ROOT", tmp_path)
    store = PolymarketQuoteStore()
    ws = SimpleNamespace(quote_store=store, token_ids=["u","d"], latest={}, depth_at={}, paper_window=0)
    d, h = depth_log.Depth(), History()
    store.books["u"]["SELL"] = {.3: 15, .4: 2}
    a = d.sample(ws, 1, h)
    store.books["u"]["SELL"] = {.4: 4}
    b = d.sample(ws, 2, h)
    assert [.3, 0] in b["up"]["asks"]
    depth_log.append([a,b])
    depth_log.append([d.sample(ws, 6, h)])
    out = list(depth_log.replay(next(tmp_path.rglob("*.gz"))))
    assert [r["up"]["asks"] for r in out] == [[(.3,15),(.4,2)],[(.4,4)],[(.4,4)]]
