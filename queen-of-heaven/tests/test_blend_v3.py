"""Check the third Blend policy independently of the archive."""
import sys

import numpy as np
import pytest

from adaptive import paper
from adaptive.blend_sample import qualifying
from adaptive.blend_settlement import implied
from adaptive.blend_v3 import TRIO, V3, candidates, revision
from adaptive.features import snapshots
from adaptive.ledger import Ledger
from adaptive.model import Decision, scale
from tests.test_adaptive import W, T, tape


def snapshot(p=.94, ask=.87, z=2., impulse=.40):
    ages = np.array([250.])
    f = snapshots(tape(), np.array([W]), ages)
    denom = scale(f, ages)
    for k in ("bn", "cb"):
        f[k] = z * denom
        for lag in ("half", "two"):
            f[k+"_"+lag] = impulse * denom * (60/50)
    for k, price in zip(("ub","ua","db","da"), (ask-.01,ask,1-ask,1-ask+.01)):
        f[k][:] = price
    prior = Decision(np.array([[p]]), np.array([[False]]), .025)
    return f, ages, prior


def test_new_fast_entry_has_independent_price_evidence():
    f, ages, prior = snapshot()
    assert revision(f, ages, prior).eligible.item()
    assert qualifying(f, ages).item()
    f["cb"][:] = 0.
    assert not revision(f, ages, prior).eligible.item()


@pytest.mark.parametrize("key", ["bn_half", "bn_two", "cb_two", "cb_half"])
def test_fast_requires_two_horizons(key):
    f, ages, prior = snapshot()
    f[key][:] = 0.
    assert not revision(f, ages, prior).eligible.item()


def test_defer_only_when_all_three_marginal_conditions_hold():
    f, ages, _ = snapshot(ask=.78, z=.8)
    d = Decision(np.array([[.85]]), np.array([[True]]), .025)
    assert not revision(f, ages, d).eligible.item()
    assert d.eligible.item()
    f["ua"][:] = .74
    assert revision(f, ages, d).eligible.item()
    f, ages, _ = snapshot(ask=.78, z=1.1)
    assert revision(f, ages, d).eligible.item()


@pytest.mark.parametrize("direction", [1,-1])
def test_trio_and_single_have_the_same_new_decision(direction):
    data = tape(direction)
    calls = list(paper.decide(data, W, T, TRIO))
    assert tuple(x[0] for x in calls) == TRIO
    single = list(paper.decide(data, W, T, (V3,)))
    assert single == calls[-1:]
    past = {k:a[a[:,0]<=T].copy() for k,a in data.items()}
    assert single == list(paper.decide(past, W, T, (V3,)))
    ages = np.arange(245, 255, .25)
    f = snapshots(data, np.array([W]), ages)
    for decision in candidates(f, ages, TRIO).values():
        assert not (decision.eligible & ~qualifying(f, ages)).any()


def test_all_models_use_separate_accounts(tmp_path, monkeypatch):
    monkeypatch.setattr(paper, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["adaptive.paper", "--bot", "BlendV2", "BlendV3"])
    actual = []

    async def record(args):
        actual.append((args.db.name, args.bot))

    monkeypatch.setattr(paper, "run", record)
    paper.main()
    assert actual == [("paper.db", TRIO[1:])]
    ledger = Ledger(":memory:")
    assert ledger.attempt(V3, W, "UP", T, .98, .87, .92)
    assert not ledger.attempt(V3, W, "UP", T, .98, .87, .92)
    status = paper.status(ledger, TRIO)
    assert status[V3]["available"] < status["BlendV2"]["available"] == status["Blend"]["available"]
    assert status["BlendV3_vs_Blend_closed"]["added"] == 0
    ledger.db.close()


def test_market_label_validation_includes_canceled_orders():
    assert implied(dict(signal_correct="0", side="DOWN", filled="0")) == "UP"
    assert implied(dict(signal_correct="1", side="DOWN", filled="0")) == "DOWN"
