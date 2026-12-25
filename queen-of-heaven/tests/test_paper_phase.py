"""The revised models are opt-in at the decision boundary, enabled by the paper CLI."""
import json

import numpy as np
import pytest
import yaml

from adaptive import lab, paper, phase
from adaptive.blend_v3 import PAPER_NAMES
from adaptive.config import profile
from adaptive.decision_log import margins
from adaptive.features import snapshots
from adaptive.model import cost, inputs
from tests.test_adaptive import W, T, tape


def indicators():
    tech = dict(macd=1, histogram=.1, rsi=60, stoch=.5, prev_stoch=.3,
                range_low=49990, range_high=50080, swing_up=1, pressure=.7)
    return {k:np.array([[v]], dtype=float) for k,v in tech.items()}


def test_clock_buckets_and_scalar_vector_parity():
    ages = np.array([239.99, 240., 264.99, 265.])
    f = snapshots(tape(), np.array([W]), ages)
    x = inputs(f, ages)
    design = phase.design(f, x)
    result = phase.forecast(f, ages, x)
    for i, stage in enumerate([0, 1, 1, 2]):
        z = design[0,i] @ phase.coefficients()[stage]
        assert result[0,i] == pytest.approx(1/(1+np.exp(-z)))
        one = {k:v[:,i:i+1] for k,v in f.items()}
        age = ages[i:i+1]
        assert phase.forecast(one, age, inputs(one, age)).item() == pytest.approx(result[0,i])


@pytest.mark.parametrize("direction,side", [(1,"UP"), (-1,"DOWN")])
def test_dual_confirmation_and_fees_are_causal(direction, side):
    data = tape(direction)

    def proposals():
        return list(paper.decide(data, W, T, PAPER_NAMES, revised=PAPER_NAMES))

    orders = proposals()
    assert [r[0] for r in orders] == list(PAPER_NAMES)
    for name, chosen, p, seen, cap in orders:
        cfg = profile(name)
        assert chosen == side and seen <= cap <= cfg.execution.max_price
        assert p - cost(cap, cfg.execution.taker_fee_rate) >= cfg.execution.limit_edge_floor - 1e-8
    for v in data.values():
        v[v[:,0]>T,1:] = 9999
    assert proposals() == orders
    data["cb"][:,1:] = [49995,49996]
    assert not proposals()


@pytest.mark.parametrize("lag", [1,4])
@pytest.mark.parametrize("direction", [1,-1])
def test_skips_rises_at_threshold_and_missing_quotes(lag, direction):
    data = tape(direction)
    pm = data["pm"]
    idx = pm[:,0] == T-lag
    pm[idx,2:] += .10*direction*np.array([-1,-1,1,1])
    audit = {}
    assert not list(paper.decide(data, W, T, PAPER_NAMES, audit, revised=PAPER_NAMES))
    assert all(not e["price_ok"] for e in audit.values())
    pm[idx,2:] = np.nan
    assert not list(paper.decide(data, W, T, PAPER_NAMES, revised=PAPER_NAMES))


def test_lab_control_keeps_old_score_and_rules_even_if_last_bot():
    data = tape()
    original = list(paper.decide(data, W, T, ("BlendV3",)))
    audit, captured = {}, {}
    mixed = list(paper.decide(data, W, T, ("BlendV3", *lab.LAB), audit, captured,
                              indicators(), revised=lab.LAB))
    assert mixed[:1] == original == list(paper.decide(data, W, T, ("BlendV3",), revised=lab.LAB))
    assert len(mixed) == 4 and "version" not in audit["BlendV3"]
    record = dict(features={k:v.item() for k,v in captured.items()}, models=audit)
    margins(record)
    assert audit[lab.TREND]["headroom"]["base"][0] == pytest.approx(audit[lab.TREND]["p_up"]-.8)
    for n in lab.LAB:
        assert audit[n]["version"] == phase.VERSION and audit[n]["confirmed"]
    json.dumps(audit, allow_nan=False)
    tech = indicators()
    tech["pressure"][:] = np.nan
    assert not list(paper.decide(data, W, T, (lab.DEPTH,), technical=tech, revised=lab.LAB))
    f = snapshots(data, np.array([W]), np.array([250.]))
    f.update(indicators())
    f["cb"][:] = .1
    assert not phase.candidates(f, np.array([250.]), [lab.DEPTH])[lab.DEPTH].eligible.item()


def test_cli_selects_only_primary_paper_accounts(monkeypatch):
    async def offline(args):
        calls.append((args.bot, args.revised, args.db.relative_to(paper.ROOT).as_posix()))

    calls = []
    monkeypatch.setattr(paper, "run", offline)
    primary = ("Relay", "BlendV2", "BlendV3")
    lab_group = ("BlendTrend", "BlendPullback")
    for args in (["--blend-lab"], [], ["--bot", "BlendV3"]):
        paper.main(args)
    assert calls == [
        (lab_group, lab_group, "reports_adaptive/blend_lab/paper.db"),
        (primary, primary, "reports_adaptive/paper.db"),
        (("BlendV3",), ("BlendV3",), "reports_adaptive/paper.db"),
    ]


@pytest.mark.parametrize("flags", [["--compare-blend"], ["--compare-all-blends"],
                                    ["--bot", "Surge"], ["--bot", "Blend"], ["--bot", "BlendDepth"]])
def test_retired_commands_cannot_create_accounts(flags):
    with pytest.raises(SystemExit) as exc:
        paper.main(flags)
    assert exc.value.code == 2


def test_rejects_bad_price_threshold_before_running(tmp_path, monkeypatch):
    data = yaml.safe_load(phase.SETTINGS.read_text())
    data["Relay"]["max_rise"] = float("nan")
    path = tmp_path/"bad.yaml"
    path.write_text(yaml.safe_dump(data))
    monkeypatch.setattr(phase, "SETTINGS", path)
    phase.settings.cache_clear()
    with pytest.raises(ValueError, match="max_rise"):
        phase.settings()


def test_replay_does_not_count_database_commit_as_order_latency():
    from adaptive.phase_replay import arrival, decision_delay
    event = {"evaluated":100., "processing_ms":45.,
             "models":{"BlendTrend":{"decision":100.030}}}
    assert decision_delay(event, "BlendTrend") == pytest.approx(.030)
    assert decision_delay(event, "Relay") == pytest.approx(.045)
    initial = dict(window=0, source="ws", evaluated=100.54, read_ms=1,
                   exchange=[100.535,100.535], asks=[[.64,4],[.37,5]])
    later = dict(initial, evaluated=100.80, exchange=[100.79,100.79], asks=[[.63,10],[.38,4]])
    books = [initial, later]
    assert arrival(books,100.53,101.53,False,.65,.66,5) == ("insufficient_depth",None)
    assert arrival(books,100.55,101.55,False,.65,.66,5) == ("filled",.65)
    assert arrival(books,100.53,101.53,True,.36,.36,5) == ("above_limit",None)
    assert arrival(books,100.55,100.70,False,.65,.66,5) == ("missing_book",None)


def test_paper_log_contains_model_version_and_can_be_replayed(tmp_path):
    from adaptive.phase_replay import replay
    events, capture = {}, {}
    _ = list(paper.decide(tape(), W, T, (*PAPER_NAMES, *lab.LAB), events, capture,
                          indicators(), revised=(*PAPER_NAMES,*lab.LAB)))
    log = tmp_path/"paper.jsonl"
    row = dict(evaluated=T, read_ms=0, processing_ms=5, models=events, window=W,
               features={k:v.item() for k,v in capture.items()}, asks=[[.65,5],[.36,5]],
               exchange=[T,T], source="ws")
    later = dict(row, evaluated=T+.6, features={}, exchange=[T+.59,T+.59])
    log.write_text(json.dumps(row)+"\n"+json.dumps(later)+"\n")
    calls, windows = replay(log, W, W+300, {W:True})
    new = [r for r in calls if r["version"] == "revised" and r["scenario"] == "base"]
    assert windows == {W}
    assert len(new) == 8 and all(r["status"] == "filled" and r["net"] > 0 for r in new)
    assert all(r["status"] == "missing_book" for r in calls if r["scenario"] == "delay1s")


def test_daily_indicators_match_closed_bars_and_reject_gaps():
    from adaptive.phase_history import technical_grid
    seconds = np.arange(W-700, W+300, dtype=float)
    feed = np.column_stack((seconds, seconds-.1, 50000+np.sin(seconds/11)))
    ages = np.array([150.,154.99,155.,289.9,290.])
    grid = technical_grid(feed, np.array([W]), ages)
    for i, age in enumerate(ages):
        ref = lab.technical(seconds, feed[:,2], W+5*int(age//5))
        for name,value in ref.items():
            assert grid[name][0,i] == pytest.approx(value)
    gap = feed[(seconds<W-15) | (seconds>W+15)]
    assert np.isnan(technical_grid(gap, np.array([W]), ages)["rsi"]).all()
