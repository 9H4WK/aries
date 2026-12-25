"""Fresh paper comparison start, settlement boundaries and both ledger formats."""
import sqlite3
from types import SimpleNamespace

import pytest

from adaptive.standings import outcomes, score
from aries.config import Config
from aries.strategy import AriesBot


def test_window_fills_are_grouped_and_pre_reset_activity_is_excluded(tmp_path):
    db = tmp_path / "legacy.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
        CREATE TABLE paper_fills (market_id,window_start);
        CREATE TABLE window_pnl (market_id,window_start,realized_pnl);
        INSERT INTO paper_fills VALUES ('prior',0),('a',300),('a',300),('b',600),('c',900);
        INSERT INTO window_pnl VALUES ('prior',0,9),('a',300,-2),('b',600,3),('idle',900,0);
        """)
    conn.close()
    assert outcomes(db,300) == [-2, 3, None]


def test_comparison_excludes_unfilled_calls_and_other_bots(tmp_path):
    db = tmp_path / "adaptive.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
        CREATE TABLE attempts (bot,window,status,pnl);
        INSERT INTO attempts VALUES ('Blend',0,'closed',9), ('Blend',300,'closed',-2),
          ('Blend',600,'closed',3), ('Relay',300,'closed',1), ('Blend',900,'filled',NULL),
          ('Blend',1200,'expired',NULL), ('Blend',1500,'pending',NULL);
        """)
    conn.close()
    results = outcomes(db,300,"Blend")
    assert results == [-2,3,None]
    s = score("Blend",20,results)
    assert s["settled_balance_usdc"] == 21 and s["return_pct"] == 5
    assert s["wins"] == s["losses"] == s["open_markets"] == 1
    assert s["max_drawdown_usdc"] == 2 and s["win_pct"] == 50
    assert score("Blend",20,[])["win_pct"] is None


@pytest.mark.parametrize("interval", [300,900])
def test_shared_open_only_defers_paper_entries(interval):
    cfg = Config(bot=dict(interval_seconds=interval),timing=dict(paper_first_window=3600))
    bot = SimpleNamespace(mode="paper",config=cfg)
    assert AriesBot._first_trade_window_start(bot,1) == 3600
    assert AriesBot._first_trade_window_start(bot,3601) == 3600 + interval
    bot.mode = "live"
    assert AriesBot._first_trade_window_start(bot,1) == interval


def test_roster_counts_only_active_accounts_in_their_own_ledgers(tmp_path):
    from shutil import copyfile
    from adaptive import COMPETITION, ROOT
    from adaptive.standings import standings
    import yaml

    info = COMPETITION
    assert set(info["legacy"]) == {"V1", "V4", "V5", "15M"}
    assert set(info["adaptive"]) == {"Relay", "BlendV2", "BlendV3"}
    assert set(info["blend_lab"]) == {"BlendPullback", "BlendTrend"}
    for group in ("legacy", "adaptive", "blend_lab"):
        for filename in info[group].values():
            copyfile(ROOT / filename, tmp_path / filename)
            if group == "legacy":
                path = yaml.safe_load((tmp_path / filename).read_text())["database"]["path"]
                db = sqlite3.connect(tmp_path / path)
                db.executescript("""
                    CREATE TABLE paper_fills (market_id,window_start);
                    CREATE TABLE window_pnl (market_id,window_start,realized_pnl);
                """)
                db.close()
    for path, entries in [
        ("paper.db", [("BlendV3", 3), ("Surge", 10), ("Blend", 20)]),
        ("blend_lab/paper.db", [("BlendTrend", -1), ("BlendV3", -5), ("BlendDepth", -10)]),
    ]:
        dest = tmp_path / "reports_adaptive" / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(dest)
        db.execute("CREATE TABLE attempts (bot,window,status,pnl)")
        db.executemany("INSERT INTO attempts VALUES (?,?,'closed',?)",
                       [(name, info["first_window"], net) for name, net in entries])
        db.commit()
        db.close()

    rows = standings(info, tmp_path)
    assert len(rows) == 9
    assert rows[0]["model"] == "BlendV3" and rows[0]["settled_balance_usdc"] == 23
    assert rows[-1]["model"] == "BlendTrend" and rows[-1]["settled_balance_usdc"] == 19
    assert sum(r["settled"] for r in rows) == 2
