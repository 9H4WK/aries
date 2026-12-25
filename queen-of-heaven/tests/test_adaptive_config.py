"""Profile isolation and paper accounting across edits and restarts."""
from pathlib import Path
import sqlite3

import numpy as np
import pytest
import yaml

from adaptive import config, paper
from adaptive.blend_v3 import PAPER_NAMES, TRIO
from adaptive.features import snapshots
from adaptive.ledger import Ledger
from adaptive.model import cost
from adaptive.replay import evaluate
from tests.test_adaptive import W, T, arrival, tape
from tests.test_blend_v2 import quoted


@pytest.fixture
def edit(tmp_path, monkeypatch):
    root = config.ROOT
    config.profile.cache_clear()
    monkeypatch.setattr(config, "ROOT", tmp_path)

    def write(name, **changes):
        path = tmp_path / config.FILES[name]
        path.parent.mkdir(parents=True, exist_ok=True)
        data = yaml.safe_load((root / config.FILES[name]).read_text())
        for field, value in changes.items():
            obj = data
            *steps, key = field.split("__")
            for step in steps:
                obj = obj[step]
            obj[key] = value
        path.write_text(yaml.safe_dump(data))
        config.profile.cache_clear()
        return path

    for name in PAPER_NAMES:
        write(name)
    yield write
    config.profile.cache_clear()


@pytest.mark.parametrize("name", PAPER_NAMES)
def test_edit_stays_local(edit, name):
    before = list(paper.decide(tape(), W, T, PAPER_NAMES))
    edit(name, signal__min_seconds_since_open=251)
    assert list(paper.decide(tape(), W, T, PAPER_NAMES)) == [x for x in before if x[0] != name]


def test_upgrade_routes_and_reporting_are_independent(edit):
    edit("Blend", mode="live")
    edit("BlendV2", high_confidence_entry__max_ask=.91)
    assert [r[0] for r in paper.decide(quoted(), W, T, TRIO[1:])] == ["BlendV3"]
    edit("BlendV2", mode="live")
    result = list(paper.decide(tape(), W, T, ("BlendV3",)))[0]
    edit("BlendV3", calibrate_probability=False)
    raw = list(paper.decide(tape(), W, T, ("BlendV3",)))[0]
    assert raw[2] < result[2] and raw[3:] == result[3:]


@pytest.mark.parametrize("key,value", [
    ("mode","live"), ("account__balance_usdc",float("nan")), ("bot__name","Blend"),
    ("entry__misspelled",.8), ("paper__shares_per_trade",True), ("paper__execution_delay_ms",1500),
    ("entry__max_ask",.96), ("entry__impulse_seconds",3), ("execution__max_price",1),
    ("signal__min_seconds_since_open",291), ("live__shares_per_trade",0),
    ("live__allow_real_orders",True), ("execution__taker_fee_rate",float("inf")),
])
def test_bad_profiles_fail_before_database_or_network(edit, key, value, tmp_path, capsys):
    edit("Relay", **{key:value})
    db = tmp_path / "run.db"
    with pytest.raises(SystemExit) as exc:
        paper.main(["--bot", "Relay", "--db", str(db)])
    assert exc.value.code == 2 and not db.exists()
    assert "config_5m_relay.yaml" in capsys.readouterr().err


def test_duplicate_key_and_selected_only(edit, tmp_path):
    path = edit("Surge")
    path.write_text(path.read_text() + "mode: paper\n")
    with pytest.raises(ValueError, match="duplicate"):
        config.profile("Surge")
    paper.main(["--bot", "Relay", "--check-config"])
    assert not list(tmp_path.glob("*.db"))


def test_order_terms_and_cash_survive_restart(edit, tmp_path):
    path = tmp_path / "account.db"
    edit("Relay", account__balance_usdc=100, paper__shares_per_trade=8,
         paper__execution_delay_ms=1000, paper__fill_timeout_ms=2000, execution__taker_fee_rate=.09)
    ledger = Ledger(path)
    assert ledger.attempt("Relay", W, "UP", T, .98, .65, .8)
    ledger.db.close()
    edit("Relay")
    ledger = Ledger(path)
    assert ledger.totals("Relay")["available"] == pytest.approx(100 - 8*cost(.8,.09))
    ledger.expire(T+1.6)
    row = ledger.for_window(W)[0]
    assert row["delay"] == 1 and row["status"] == "pending"
    assert ledger.check(row, arrival(delay=1.7)) == "filled"
    ledger.settle(W, "UP")
    assert ledger.totals("Relay")["available"] == pytest.approx(100 + 8*(1-cost(.65,.09)))
    assert ledger.totals("Blend")["available"] == config.profile("Blend").balance_usdc
    ledger.db.close()


def test_upgrade_an_original_database(edit, tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE attempts (bot TEXT, window INTEGER, side TEXT, status TEXT,
               price REAL, cap REAL, spend REAL, probability REAL, winner TEXT, pnl REAL)""")
    db.execute("INSERT INTO attempts VALUES ('Blend', ?, 'UP', 'filled', .7,.8,3.55,.9,NULL,NULL)", (W,))
    db.commit()
    db.close()
    edit("Blend", account__balance_usdc=500, paper__shares_per_trade=20)
    ledger = Ledger(path)
    ledger.settle(W, "UP")
    assert ledger.totals("Blend")["available"] == pytest.approx(51.45)
    ledger.db.close()


def test_replay_reads_size_fee_limit_and_delay(edit, tmp_path):
    edit("Surge", paper__shares_per_trade=9, execution__taker_fee_rate=.03,
         execution__max_price=.91, paper__execution_delay_ms=750)
    ages = np.array([150., 250., 290.])
    f = snapshots(tape(), np.array([W]), ages)
    grid = tmp_path / "synthetic.npz"
    payload = dict(f, windows=[W], outcome=[1], ages=ages)
    for k in ("fill0","fill1","fill2"):
        payload[k] = np.full((2,1,3),.65)
    np.savez(grid, **payload)
    with pytest.raises(ValueError, match="Rerun adaptive.prepare"):
        list(evaluate(grid, ("Surge",)))
    np.savez(grid, **payload, fill_ms_750=np.full((2,1,3),.69))
    rows = {r["bot"]: r for r in evaluate(grid, ("Surge","Relay")) if r["case"]=="base"}
    assert rows["Surge"]["limit"] == .91
    assert rows["Surge"]["net"] == pytest.approx(9*(1-cost(.69,.03)))
    assert rows["Relay"]["net"] == pytest.approx(5*(1-cost(.65,.07)))
