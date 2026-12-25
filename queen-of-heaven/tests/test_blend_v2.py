"""Offline behavior checks for the BlendV2 upgrade and paired paper accounts."""
import asyncio
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from adaptive import paper
from adaptive.blend_fit import fit_factor
from adaptive.blend_report import paired, reliability
from adaptive.blend_v2 import PAIR, V2, calibrated, candidates, extension, orders
from adaptive.features import snapshots
from adaptive.feeds import Book, History
from adaptive.ledger import Ledger
from adaptive.model import Decision, cost
from tests.test_adaptive import T, W, arrival, tape


def quoted(direction=1, ask=.92):
    data = tape(direction)
    yes, no = [ask-.01, ask], [1-ask, 1-ask+.01]
    data["pm"][:, 2:] = yes + no if direction == 1 else no + yes
    return data


@pytest.mark.parametrize("direction,side", [(1, "UP"), (-1, "DOWN")])
@pytest.mark.parametrize("ask,expected", [(.65, PAIR), (.90, PAIR), (.91, (V2,)),
                                          (.93, (V2,)), (.94, ())])
def test_market_price_bounds(direction, side, ask, expected):
    data = quoted(direction, ask)
    selected = list(paper.decide(data, W, T, PAIR))
    assert tuple(r[0] for r in selected) == expected
    assert all(r[1] == side and r[3] == ask and r[4] <= .95 for r in selected)
    past = {k: a[a[:,0] <= T].copy() for k, a in data.items()}
    assert selected == list(paper.decide(past, W, T, PAIR))
    if expected == PAIR:
        assert selected[1][2] == pytest.approx(calibrated(selected[0][2]))
        assert selected[0][3:] == selected[1][3:]


def test_extension_evaluates_edge_before_probability_calibration():
    # A pass on model confidence alone does not imply the offer is cheap enough.
    f = snapshots(quoted(1, .92), np.array([W]), np.array([250.]))
    assert calibrated(.95) - cost(.92) > .03
    assert not extension(f, np.array([250.]), np.array([[.95]])).item()
    assert extension(f, np.array([250.]), np.array([[.96]])).item()
    f["ua"][:], f["ub"][:] = .90, .89
    f["da"][:], f["db"][:] = .11, .10
    assert not extension(f, np.array([250.]), np.array([[.9499]])).item()


@pytest.mark.parametrize("issue", ["stale", "lag", "wrong_market", "disagree", "no_history", "weak"])
def test_extension_keeps_quality_and_momentum_gates(issue):
    f = snapshots(quoted(), np.array([W]), np.array([250.]))
    ages = np.array([250.])
    if issue == "stale":
        f["cb_age"][:] = 5
    elif issue == "lag":
        f["lag"][:] = 2.
    elif issue == "wrong_market":
        f["ua"][:] = np.nan
    elif issue == "disagree":
        f["bn_two"][:] = -1
    elif issue == "no_history":
        f["bn_ready"][:] = False
    elif issue == "weak":
        f["bn_two"][:] = f["cb_two"][:] = .001
    assert not extension(f, ages, np.array([[.99]])).item()
    assert not candidates(f, ages, PAIR)[V2].eligible.item()


def test_calibration_cannot_raise_price_limit_and_first_attempt_wins():
    f = {"ua": np.array([[.65, .71]]), "da": np.array([[.36, .3]])}
    d = Decision(np.array([[.86, .99]]), np.array([[True, True]]), .025)
    old = orders("Blend", f, d)
    new = orders(V2, f, d)
    assert new[1].item() == 0 and new[3].item() > old[3].item()
    assert old[-1].item() == new[-1].item() < .90


def test_calibration_is_monotone_and_fits_raw_probabilities():
    p = np.linspace(.6, .99, 80)
    assert np.all(np.diff(calibrated(p)) > 0)
    assert np.allclose(calibrated(p, 1.), p)
    assert np.allclose(calibrated(1-p), 1-calibrated(p))
    assert fit_factor([.8]*30, [1]*24 + [0]*6) == pytest.approx(1.)
    assert fit_factor([.8]*30, [1]*28 + [0]*2) > 1.
    with pytest.raises(ValueError):
        fit_factor([.8, 1.], [1,1])
    assert reliability([.9,.8], [1,0])["brier"] == pytest.approx(.325)


def test_paired_coverage_does_not_hide_missed_trades():
    def order(w, matched):
        return dict(window=w, filled=matched, age=201., won=int(matched), net=float(matched), side="UP")
    left = [order(1, True), order(2, True)]
    right = [order(1, False), order(2, True), order(3, True)]
    out = paired(left, right)
    assert out["old_fills"] == out["candidate_fills"] == 2
    assert out["retained"] == out["lost_fills"] == out["new_fills"] == 1


def test_ledger_separates_added_trades_and_restarts(tmp_path):
    db = tmp_path / "pair.db"
    ledger = Ledger(db)
    for name in PAIR:
        ledger.attempt(name, W, "UP", T, .91, .65, .8)
    for row in ledger.for_window(W):
        ledger.check(row, arrival())
    ledger.settle(W, "UP")
    w = W+300
    ledger.attempt(V2, w, "UP", T+300, .98, .92, .95)
    assert not ledger.attempt(V2, w, "UP", T+301, .98, .92, .95)
    ledger.check(ledger.for_window(w)[0], arrival(window=w, delay=300.7, price=.93))
    assert ledger.blend_comparison()["added"] == 0
    ledger.db.close()
    ledger = Ledger(db)
    ledger.settle(w, "DOWN")
    report = paper.status(ledger, PAIR)
    delta = report["BlendV2_vs_Blend_closed"]
    assert delta["retained"] == delta["added"] == 1
    assert delta["missed"] == delta["added_wins"] == 0
    assert delta["net_change"] == pytest.approx(-5 * cost(.93))
    assert report[V2]["brier"] == pytest.approx((.09**2 + .98**2)/2)
    assert report["Blend"]["closed"] == 1 and report[V2]["closed"] == 2
    ledger.db.close()


def test_default_group_and_individual_cli(monkeypatch, tmp_path):
    monkeypatch.setattr(paper, "ROOT", tmp_path)
    calls = []

    async def capture(args):
        calls.append((args.bot, args.db.name))

    monkeypatch.setattr(paper, "run", capture)
    for flags in ([], ["--bot", V2]):
        monkeypatch.setattr(sys, "argv", ["adaptive.paper"] + flags)
        paper.main()
    assert calls == [(("Relay", V2, "BlendV3"), "paper.db"), ((V2,), "paper.db")]


def test_pair_monitor_same_clock_and_book(monkeypatch, tmp_path):
    clock = SimpleNamespace(now=float(T))
    history = History()
    for key, a in quoted(ask=.65).items():
        if key != "pm":
            history.feeds[key].extend(map(tuple, a[(a[:, 0] > T-940) & (a[:, 0] <= T)]))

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
    ledger = Ledger(tmp_path / "paired.db")
    with pytest.raises(Finished):
        asyncio.run(paper.monitor(None, history, ledger, PAIR))
    old, new = sorted(ledger.for_window(W), key=lambda r: r["bot"])
    assert old["status"] == new["status"] == "filled"
    assert old["decision"] == new["decision"] and old["checked"] == new["checked"]
    assert old["price"] == new["price"] and old["probability"] < new["probability"]
    ledger.db.close()
