"""Offline behavior checks for the three read-only research bots."""
from datetime import datetime, timezone

import numpy as np
import pytest

from adaptive.audit import confirm, stress
from adaptive.baselines import fresh_setup
from adaptive.features import asof, snapshots
from adaptive.feeds import Book, History, parse_books, tokens, winner
from adaptive.ledger import Ledger
from adaptive.config import profile
from adaptive.model import Decision, NAMES, SHARES, cost, execution, first_orders, scale
from adaptive.paper import decide
from adaptive.replay import summarize

W = 1_798_000_200
T = W + 250


def tape(direction=1):
    t = np.arange(W - 1820., W + 280, .125)
    px = 50000 + (t >= T - .25) * 40 * direction
    p = .645 if direction == 1 else .355
    return {
        "bn": np.column_stack((t, t - .13, px)),
        "cb": np.column_stack((t, px - 5, px - 4)),
        "pm": np.array([[W + s, W, p - .005, p + .005, 1 - p - .005, 1 - p + .005]
                        for s in range(144, 280)]),
    }


def test_asof_missing_and_same_time():
    a = np.array([[1., 2.], [2., 4.], [2., 6.]])
    out = asof(a, np.array([0., 1.5, 2.]))
    assert np.isnan(out[0]).all() and out[1, 1] == 2 and out[2, 1] == 6
    assert np.isnan(asof(a[:0], np.array([3.]))).all()


@pytest.mark.parametrize("direction,side", [(1, "UP"), (-1, "DOWN")])
def test_three_bots_causal_and_symmetric(direction, side):
    data = tape(direction)
    output = list(decide(data, W, T))
    assert tuple(r[0] for r in output) == NAMES
    assert all(r[1] == side and r[2] > .82 and r[3] == .65 and .65 < r[4] <= .95
               for r in output)
    past = {k: v[(v[:, 0] >= T - 940) & (v[:, 0] <= T)] for k, v in data.items()}
    assert output == list(decide(past, W, T))
    assert not list(decide(data, W, T - .5))
    for v in data.values():
        v[v[:, 0] > T, 1:] = 9999.
    assert output == list(decide(data, W, T))


@pytest.mark.parametrize("reason", ["gap", "lag", "stale", "crossed", "disagree", "wrong", "expensive"])
def test_quality_gates(reason):
    data = tape()
    if reason == "gap":
        cb = data["cb"]
        data["cb"] = cb[(cb[:, 0] < W - 30) | (cb[:, 0] > W - 10)]
    elif reason == "lag":
        data["bn"][:, 1] -= 1
    elif reason == "stale":
        data["pm"] = data["pm"][data["pm"][:, 0] < T - 3]
    elif reason == "crossed":
        data["pm"][:, 2] = .66
    elif reason == "disagree":
        data["cb"] = tape(-1)["cb"]
    elif reason == "wrong":
        data["pm"][:, 1] -= 300
    elif reason == "expensive":
        data["pm"][:, 2:] = [.9, .91, .09, .1]
    assert not list(decide(data, W, T))


def test_floating_component_shrinks_and_scale_reacts_to_noise():
    f = snapshots(tape(), np.array([W]), np.array([250., 251.]))
    assert f["bn"][0, 0] == pytest.approx((1 + 50) * 40 / 60)
    # Compare expiry horizons at a fixed level of measured volatility.
    for k in ("fast", "medium", "tick"):
        f[k][0, 1] = f[k][0, 0]
    s = scale(f, np.array([250., 251.]))
    assert s[0, 1] < s[0, 0]
    f["fast"] *= 10
    assert (scale(f, np.array([250., 251.])) > s).all()


def test_no_retry_or_price_improvement():
    f = {"ua": np.array([[.70, .8, .75]]), "da": np.array([[.31, .21, .26]])}
    d = Decision(np.array([[.65, .9, .98]]), np.array([[False, True, True]]), .025)
    rows, cols, _, _, seen, cap = first_orders(f, d)
    assert rows.tolist() == [0] and cols.tolist() == [1]
    assert execution(seen, cap, .70)[0] == .80
    assert np.isnan(execution(seen, cap, .97)[0])
    assert np.isnan(execution(seen, cap, np.nan)[0])
    assert np.isnan(execution(seen, cap, cap, .01)[0])
    assert cost(.5) == pytest.approx(.5175)


def test_old_profile_does_not_reenter_pre_window_setup():
    eligible = np.array([[True, True, True, False, True]])
    times = np.array([229., 230., 231., 232., 243.])
    ok = fresh_setup(eligible, np.zeros_like(eligible), times, 230, 10)
    assert np.flatnonzero(ok).tolist() == [4]


def test_market_contract_and_settlement():
    metadata = dict(acceptingOrders=True, resolutionSource="btc-usd-twap-60s",
                    orderMinSize=5, feeSchedule=dict(rate=.05, exponent=1),
                    outcomes='["Down","Up"]', clobTokenIds='["25","50"]',
                    outcomePrices='["0","1"]')
    assert tokens(metadata) == ("50", "25")
    assert winner(metadata) is None
    assert winner(dict(metadata, closed=True, outcomePrices=[.1,.9])) is None
    assert winner(dict(metadata, closed=True)) == "UP"
    for change in (dict(orderMinSize=6), dict(closed=True), dict(resolutionSource="other"),
                   dict(feeSchedule=dict(rate=.08, exponent=1))):
        with pytest.raises(ValueError):
            tokens(dict(metadata, **change))


def test_book_timestamp_depth_and_token_order():
    def row(token, ask):
        return dict(asset_id=token, timestamp=T*1000, min_order_size=5,
                    bids=[dict(price=ask-.01, size=1)],
                    asks=[dict(price=.95, size=100), dict(price=ask, size=3)])
    rows = [row("b", .36), row("a", .65)]
    book = parse_books(rows, ("a", "b"), W, T + .05)
    assert book.asks == ((.65, 3.), (.36, 3.))
    with pytest.raises(ValueError):
        parse_books(rows, ("a", "b"), W, T + .3)
    rows[0]["timestamp"] -= 150
    with pytest.raises(ValueError):
        parse_books(rows, ("a", "b"), W, T + .05)


def test_history_rejects_delayed_ticks():
    h = History()
    h.update("bn", {"T": (T - 1) * 1000, "p": 40}, T)
    assert h.dropped["bn"] == 1 and not h.warmed(T)
    for t in (T - 901, T):
        h.update("bn", {"T": t * 1000, "p": 40}, t)
        h.update("cb", dict(type="ticker", best_bid="39", best_ask="41",
                            time=datetime.fromtimestamp(t, timezone.utc).isoformat()), t)
    assert h.warmed(T) and not h.warmed(T+4)
    assert h.arrays()["pm"].shape == (0, 6)


def arrival(delay=.7, price=.64, depth=10, stamp=None, window=W):
    at = T + delay
    ts = at - .1 if stamp is None else stamp
    return Book(window, at, (ts, ts), (.63, .35), ((price, depth), (.36, 8.)))


@pytest.mark.parametrize("book,reason", [
    (None, "missing_book"), (arrival(window=W-300), "missing_book"),
    (arrival(delay=.3), "late_or_stale"), (arrival(delay=1.6), "late_or_stale"),
    (arrival(stamp=T+.1), "late_or_stale"), (arrival(price=.83), "above_limit"),
    (arrival(depth=4.99), "insufficient_depth"), (arrival(depth=np.nan), "insufficient_depth"),
])
def test_missing_or_untradeable_book(tmp_path, book, reason):
    ledger = Ledger(tmp_path / "paper.db")
    assert ledger.attempt("Surge", W, "UP", T, .91, .65, .8)
    row = ledger.for_window(W)[0]
    assert ledger.check(row, book) == reason
    assert not ledger.attempt("Surge", W, "UP", T+5, .91, .65, .8)
    ledger.settle(W, "UP")
    acct = ledger.totals("Surge")
    assert acct["fills"] == 0 and acct["available"] == profile("Surge").balance_usdc
    assert acct["accuracy_pct"] == 100 and acct["win_pct"] is None
    assert not ledger.unresolved(W+310)
    ledger.db.close()


def test_persistence_separate_accounts_and_no_double_payout(tmp_path):
    db = tmp_path / "paper.db"
    ledger = Ledger(db)
    for bot in NAMES:
        assert ledger.attempt(bot, W, "DOWN" if bot == "Relay" else "UP", T, .94, .65, .8)
    assert ledger.totals("Blend")["available"] == pytest.approx(profile("Blend").balance_usdc - SHARES * cost(.8))
    ledger.db.close()
    ledger = Ledger(db)
    for r in ledger.for_window(W):
        if r["bot"] != "Surge":
            assert ledger.check(r, arrival()) == "filled"
    ledger.expire(T + 2)
    assert ledger.totals("Surge")["reserved"] == 0
    assert ledger.unresolved(W+299) == [] and ledger.unresolved(W+300) == [W]
    ledger.settle(W, None)
    assert ledger.totals("Blend")["closed"] == 0
    ledger.settle(W, "UP")
    ledger.settle(W, "DOWN")
    assert ledger.totals("Blend")["net"] == pytest.approx(5 - 5*cost(.65))
    assert ledger.totals("Relay")["max_drawdown"] == pytest.approx(5*cost(.65))
    assert not ledger.unresolved(W+301)
    assert not ledger.attempt("Blend", W, "UP", T, .91, .65, .8)
    ledger.db.close()


def test_no_paper_overdraft():
    ledger = Ledger(":memory:")
    capacity = int(profile("Relay").balance_usdc // (SHARES * cost(.95)))
    for i in range(capacity):
        assert ledger.attempt("Relay", W+300*i, "UP", T+300*i, .98, .9, .95)
    assert not ledger.attempt("Relay", W+300*capacity, "UP", T+300*capacity, .98, .9, .95)
    assert ledger.totals("Relay")["available"] >= 0
    ledger.db.close()


def test_public_tape_is_one_sided_worst_price_and_limited():
    r = dict(window=W, age=250, side="UP", price=.64, limit=.75, won=0, filled=1)
    trades = [(T, "UP", "BUY", .50, 20), (T+1, "DOWN", "BUY", .70, 5),
              (T+1, "UP", "SELL", .75, 5), (T+1, "UP", "BUY", .60, 3)]
    assert confirm(r, trades, 0)[0] == "insufficient_volume"
    trades.append((T+2, "UP", "BUY", .70, 2))
    assert confirm(r, trades, 0) == ("supported", .70)
    trades.append((T+2, "UP", "BUY", .76, .01))
    assert confirm(r, trades, 0)[0] == "above_limit"
    assert stress(r, None, False)["net"] == 0
    assert stress(r, None, True)["net"] == pytest.approx(-5 * cost(.75))
    assert stress(dict(r, won=1), None, True)["filled"] == 0


def test_drawdown_includes_initial_loss_and_skips_cancellations():
    rows = [dict(date="d", filled=int(x != 0), net=x, won=int(x>0), spent=2)
            for x in (-2, 0, 1, -2, 1)]
    totals, _ = summarize(rows, ["d"])
    assert totals["trades"] == 4 and totals["max_drawdown"] == 3
    assert totals["net"] == -2 and totals["return_pct"] == -25


def test_paper_loop_attempts_once_checks_again_and_ends(monkeypatch, tmp_path):
    """Run the actual monitor through a window with a deterministic clock and public feeds."""
    import asyncio
    from types import SimpleNamespace
    from adaptive import paper

    clock = SimpleNamespace(now=float(T))
    history = History()
    data = tape()
    for key in ("bn", "cb"):
        history.feeds[key].extend(map(tuple, data[key][(data[key][:, 0] > T-940) &
                                                      (data[key][:, 0] <= T)]))

    class Finished(Exception):
        pass

    async def sleep(seconds):
        clock.now += seconds
        if clock.now >= T+2:
            raise Finished()

    async def market(session, w):
        return dict(acceptingOrders=True, resolutionSource="btc-usd-twap-60s",
                    orderMinSize=5, feeSchedule=dict(rate=.05, exponent=1),
                    outcomes=["Up", "Down"], clobTokenIds=["1","2"])

    async def snapshot(session, ids, w):
        if T + .5 <= clock.now < T + .6:
            raise ValueError("temporary missing book")
        return Book(w, clock.now, (clock.now, clock.now), (.64,.35),
                    ((.65, 20.), (.36, 20.)))

    monkeypatch.setattr(paper, "time", SimpleNamespace(time=lambda: clock.now))
    from adaptive import decision_log
    monkeypatch.setattr(decision_log, "ROOT", tmp_path)
    async def offline(self):
        pass
    monkeypatch.setattr(paper.PolymarketStream, "start", offline)
    monkeypatch.setattr(paper, "asyncio", SimpleNamespace(sleep=sleep, wait_for=asyncio.wait_for, create_task=asyncio.create_task,
                        gather=asyncio.gather, wait=asyncio.wait, FIRST_COMPLETED=asyncio.FIRST_COMPLETED))
    monkeypatch.setattr(paper, "market", market)
    monkeypatch.setattr(paper, "snapshot", snapshot)
    ledger = Ledger(tmp_path / "monitor.db")
    with pytest.raises(Finished):
        asyncio.run(paper.monitor(None, history, ledger, NAMES))
    import json
    log = next((tmp_path / "reports_adaptive/decisions").glob("*.jsonl"))
    events = [json.loads(line)["models"] for line in log.read_text().splitlines()]
    for name in NAMES:
        assert any(e.get(name) == "retry_missing_book" for e in events)
        assert any(e.get(name) == "filled" for e in events)
        assert any(isinstance(e.get(name), dict) and e[name]["result"] == "pending" for e in events)
    rows = ledger.for_window(W)
    assert {r["bot"] for r in rows} == set(NAMES)
    assert all(r["status"] == "filled" and r["checked"] >= T + .5 for r in rows)
    ledger.settle(W, "UP")
    assert all(ledger.totals(name)["win_pct"] == 100 for name in NAMES)
    ledger.db.close()


def test_accuracy_counts_unfilled_signals_and_regimes():
    from adaptive.report import regime, signal_stats
    sample = [dict(signal_correct="1", probability=".8", filled=1),
              dict(signal_correct="0", probability=".8", filled=0)]
    metrics = signal_stats(sample)
    assert metrics["accuracy_pct"] == 50 and metrics["brier"] == pytest.approx(.34)
    assert [regime({"relative_vol": v}) for v in (.6, .75, 1.49, 1.5)] == [
        "quiet", "normal", "normal", "fast"]


def test_incremental_history_preserves_prior_snapshot():
    h = History()
    rows = h.feeds["bn"]
    rows.extend([(1, 1, 42), (2, 2, 43)])
    before = h.arrays()["bn"]
    rows.popleft()
    rows.append((3, 3, 44))
    assert h.arrays()["bn"].tolist() == [list(row) for row in rows]
    assert before.tolist() == [[1, 1, 42], [2, 2, 43]]
    rows.clear()
    rows.append((4, 4, 45))
    assert h.arrays()["bn"].tolist() == [[4, 4, 45]]
