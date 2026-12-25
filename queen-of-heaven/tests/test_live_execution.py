import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace

from aries.config import Config
from aries.database import Database
from aries.live_execution import LIVE_CONFIRMATION, LiveExecutor
from aries.logger import JsonlLogger
from aries.models import Fill, MarketInfo, PositionShape


class FakePage:
    def __init__(self, items=()):
        self.items = tuple(items)


class FakePaginator:
    def __init__(self, items=()):
        self.items = items

    async def first_page(self):
        return FakePage(self.items)


class FakeClient:
    def __init__(self):
        self.placed = []
        self.canceled = []
        self.redeemed = []
        self.positions = []
        self.trades = []
        self.conditional_balance = 100_000_000
        self.balance_calls = []
        self.order_details = {}
        self.order_response = {
            "ok": True,
            "order_id": "clob-order-1",
            "status": "matched",
            "making_amount": "1",
            "taking_amount": "2",
        }
        self.redeem_response = {"ok": True, "redemption_id": "redeem-1"}

    def list_open_orders(self, **kwargs):
        return FakePaginator()

    def list_account_trades(self, **kwargs):
        return FakePaginator(self.trades)

    def list_positions(self, **kwargs):
        return FakePaginator(self.positions)

    def list_closed_positions(self, **kwargs):
        return FakePaginator()

    async def get_balance_allowance(self, **kwargs):
        self.balance_calls.append(kwargs)
        if kwargs.get("asset_type") == "CONDITIONAL":
            return SimpleNamespace(balance=self.conditional_balance, allowances={"exchange": 2**256 - 1})
        return SimpleNamespace(balance=100_000_000, allowances={})

    async def place_limit_order(self, **kwargs):
        self.placed.append(kwargs)
        return self.order_response

    async def cancel_order(self, **kwargs):
        self.canceled.append(kwargs["order_id"])
        return {"canceled": [kwargs["order_id"]], "not_canceled": {}}

    async def redeem(self, *args, **kwargs):
        self.redeemed.append({"args": args, "kwargs": kwargs})
        return self.redeem_response

    async def get_order(self, **kwargs):
        return self.order_details.get(kwargs["order_id"], {"size_matched": "0"})

    async def close(self):
        return None


def make_executor(tmp_path, mode="live", **live_overrides):
    live = {
        "monitor_enabled": True,
        "enabled": mode == "live",
        "allow_real_orders": mode == "live",
        "allow_sell_orders": False,
        "confirm_real_orders": LIVE_CONFIRMATION if mode == "live" else "",
        "account_refresh_seconds": 1,
        "order_cooldown_seconds": 0,
        "rejection_backoff_seconds": 0,
        "min_order_shares": 1.0,
        "minimum_collateral_balance_usdc": 0.0,
        "max_session_drawdown_fraction": 1.0,
        "max_orders_per_window": 3,
        "max_window_notional_usdc": 7.0,
        **live_overrides,
    }
    config = Config(
        {
            "mode": mode,
            "account": {"balance_usdc": 100.0},
            "live": live,
            "sizing": {"min_order_shares": 1.0},
            "polymarket": {"max_quote_age_seconds": 3},
            "risk": {
                "max_window_notional_usdc": 3.0,
                "max_window_loss_usdc": 1.0,
                "max_orders_per_window": 10,
                "max_same_side_adds": 0,
            },
            "intra_window_sells": {
                "enabled": True,
                "modes": ["paper", "live"],
                "min_order_shares": 1.0,
                "min_worst_case_improvement_usdc": 0.02,
                "directional_weak_side_exit_enabled": True,
                "directional_min_model_exit_edge": 0.01,
                "directional_max_worst_case_deterioration_usdc": 1.0,
                "max_sells_per_window": 3,
            },
        }
    )
    db = Database(str(tmp_path / "aries.db"))
    logger = JsonlLogger(str(tmp_path / "decisions.jsonl"), str(tmp_path / "fills.jsonl"), console=False)
    client = FakeClient()
    executor = LiveExecutor(config, db, logger, client=client)
    executor.snapshot.connected = True
    executor.snapshot.refreshed_at = time.time()
    return executor, db, client


def submit(executor, now=100.0):
    return asyncio.run(
        executor.place_order(
            timestamp=now,
            window_start=0,
            window_end=300,
            market_id="market-1",
            token_id="up-token",
            side="UP",
            action="BUY",
            price=0.5,
            notional_usdc=1.0,
            shares=2.0,
            decision_id="decision-1",
            quote_ts=now,
            reason="first_directional_entry",
            shape_before=PositionShape(),
            fills_before=[],
        )
    )


def test_live_order_requires_explicit_arming(tmp_path):
    executor, db, client = make_executor(tmp_path, mode="live_monitor")

    result = submit(executor)

    assert result.status == "REJECTED"
    assert result.reason == "live_orders_not_armed"
    assert client.placed == []
    assert db.list_live_order_audits()[0]["reason"] == "live_orders_not_armed"


def test_armed_live_order_uses_selected_ask_and_size(tmp_path):
    executor, db, client = make_executor(tmp_path)

    result = submit(executor)

    assert result.status == "MATCHED"
    assert result.external_order_id == "clob-order-1"
    assert client.placed == [
        {
            "token_id": "up-token",
            "price": 0.5,
            "size": 2.0,
            "side": "BUY",
            "post_only": False,
        }
    ]
    assert db.list_live_order_audits()[0]["status"] == "MATCHED"


def test_live_refresh_reconstructs_current_market_shape(tmp_path):
    executor, _, client = make_executor(tmp_path, mode="live_monitor")
    market = MarketInfo(
        slug="btc-updown-5m-0",
        market_id="market-1",
        up_token_id="up-token",
        down_token_id="down-token",
        window_start_ts=0,
        window_end_ts=300,
    )
    client.positions = [
        SimpleNamespace(token_id="up-token", size=2.0, initial_value=1.0, avg_price=0.5),
        SimpleNamespace(token_id="down-token", size=3.0, initial_value=1.5, avg_price=0.5),
    ]
    client.trades = [
        SimpleNamespace(
            side="BUY",
            token_id="up-token",
            size=2.0,
            price=0.5,
            matched_at=datetime.fromtimestamp(10, tz=UTC),
        )
    ]

    asyncio.run(executor.refresh_account(market))

    shape = executor.get_position("market-1")
    assert shape.up_shares == 2.0
    assert shape.down_shares == 3.0
    assert shape.total_cost == 2.5
    assert shape.worst_case_pnl == -0.5
    assert executor.snapshot.collateral_balance_usdc == 100.0
    assert executor.get_fills("market-1") == [
        Fill(
            ts=10.0,
            market_id="market-1",
            window_start_ts=0,
            side="UP",
            price=0.5,
            notional_usdc=1.0,
            shares=2.0,
            reason="live_account_trade",
        )
    ]


def test_unmatched_marketable_limit_is_canceled(tmp_path):
    executor, db, client = make_executor(tmp_path)
    client.order_response = {"ok": True, "order_id": "resting-1", "status": "live"}

    result = submit(executor)

    assert result.status == "CANCELED"
    assert result.reason == "unmatched_marketable_limit_canceled"
    assert client.canceled == ["resting-1"]
    assert db.list_live_order_audits()[0]["status"] == "CANCELED"


def test_delayed_order_is_canceled_and_reconciled_like_a_resting_one(tmp_path):
    executor, db, client = make_executor(tmp_path)
    client.order_response = {"ok": True, "order_id": "delayed-1", "status": "delayed"}
    client.order_details["delayed-1"] = {"size_matched": "1.5"}

    result = submit(executor)

    assert client.canceled == ["delayed-1"]
    assert result.status == "MATCHED" and result.reason == "partially_matched_then_canceled"
    assert db.list_live_order_audits()[0]["shares"] == 1.5


def test_returned_balance_rejection_backs_off_and_halts(tmp_path):
    executor, db, client = make_executor(tmp_path, rejection_backoff_seconds=30)
    client.order_response = {"ok": False, "code": "not_enough_balance", "message": "not enough balance / allowance"}

    result = submit(executor)

    assert result.status == "REJECTED" and result.reason == "not_enough_balance"
    assert executor.snapshot.orders_halted and executor.snapshot.halt_reason == "live_balance_or_allowance_error"
    assert executor._last_rejection_at > 0


def test_live_order_rejects_stale_account_state(tmp_path):
    executor, _, client = make_executor(tmp_path)
    executor.snapshot.refreshed_at = 0.0

    result = submit(executor)

    assert result.status == "REJECTED"
    assert result.reason == "live_account_state_stale"
    assert client.placed == []


def test_live_order_rejects_when_current_market_has_open_order(tmp_path):
    executor, _, client = make_executor(tmp_path)
    executor.snapshot.market_id = "market-1"
    executor.snapshot.open_orders_count = 1

    result = submit(executor)

    assert result.status == "REJECTED"
    assert result.reason == "live_open_order_pending"
    assert client.placed == []


def test_matched_audit_immediately_reconstructs_live_position_and_blocks_repeat(tmp_path):
    executor, db, client = make_executor(tmp_path)

    first = submit(executor)
    second = submit(executor)

    assert first.status == "MATCHED"
    assert second.status == "REJECTED"
    assert second.reason in {"same_side_add_blocked", "max_window_loss"}
    assert len(client.placed) == 1
    assert executor.get_position("market-1").total_cost == 1.0
    assert len(executor.get_fills("market-1")) == 1
    assert len(db.list_matched_live_orders("market-1")) == 1


def test_empty_account_refresh_cannot_erase_matched_audit_position(tmp_path):
    executor, _, client = make_executor(tmp_path)
    market = MarketInfo(
        slug="btc-updown-5m-0",
        market_id="market-1",
        up_token_id="up-token",
        down_token_id="down-token",
        window_start_ts=0,
        window_end_ts=300,
    )

    assert submit(executor).status == "MATCHED"
    asyncio.run(executor.refresh_account(market, force=True))

    assert client.positions == []
    assert client.trades == []
    assert executor.get_position("market-1").total_cost == 1.0


def test_live_minimum_shares_is_enforced_before_clob_submission(tmp_path):
    executor, _, client = make_executor(tmp_path, min_order_shares=5.0)

    result = submit(executor)

    assert result.status == "REJECTED"
    assert result.reason == "shares_below_live_minimum"
    assert client.placed == []


def test_live_queen_profile_rejects_bypass_order_below_price_floor(tmp_path):
    executor, _, client = make_executor(tmp_path)
    executor.config["queen_of_heaven"] = {
        "enabled": True,
        "modes": ["paper", "live"],
        "min_pm_ask": 0.85,
        "max_pm_ask": 0.90,
        "min_model_probability": 0.92,
        "min_edge": 0.025,
        "min_net_edge": 0.015,
        "min_win_profit_fraction": 0.10,
        "max_win_profit_fraction": 0.18,
        "min_stake_usdc": 1.0,
        "max_stake_usdc": 5.0,
        "max_window_notional_usdc": 5.0,
        "max_window_loss_usdc": 5.0,
    }
    executor.config["risk"]["max_window_notional_usdc"] = 5.0
    executor.config["risk"]["max_window_loss_usdc"] = 5.0

    result = asyncio.run(
        executor.place_order(
            timestamp=100.0,
            window_start=0,
            window_end=300,
            market_id="market-1",
            token_id="up-token",
            side="UP",
            action="BUY",
            price=0.80,
            notional_usdc=1.0,
            shares=1.25,
            decision_id="queen-bypass",
            quote_ts=100.0,
            reason="queen_of_heaven_entry",
            shape_before=PositionShape(),
            fills_before=[],
            metadata={
                "model_probability": 0.95,
                "edge": 0.15,
                "net_edge": 0.14,
            },
        )
    )

    assert result.status == "REJECTED"
    assert result.reason == "queen_ask_below_min"
    assert client.placed == []


def test_live_account_equity_floor_rejects_new_order(tmp_path):
    executor, _, client = make_executor(
        tmp_path,
        max_window_notional_usdc=100.0,
    )
    executor.config["risk"]["max_window_notional_usdc"] = 100.0
    executor.config["risk"]["max_window_loss_usdc"] = 100.0
    executor.config["risk"]["min_account_equity_fraction"] = 0.50
    executor.snapshot.session_start_balance_usdc = 100.0
    executor.snapshot.collateral_balance_usdc = 50.5

    result = submit(executor)

    assert result.status == "REJECTED"
    assert result.reason == "account_equity_floor"
    assert client.placed == []


def test_live_sell_orders_require_separate_arming(tmp_path):
    executor, _, client = make_executor(tmp_path)

    result = asyncio.run(
        executor.place_order(
            timestamp=100.0,
            window_start=0,
            window_end=300,
            market_id="market-1",
            token_id="up-token",
            side="UP",
            action="SELL",
            price=0.5,
            notional_usdc=1.0,
            shares=2.0,
            decision_id="decision-sell",
            quote_ts=100.0,
            reason="test_sell",
            shape_before=PositionShape(up_shares=2.0, total_cost=1.0),
            fills_before=[],
        )
    )

    assert result.status == "REJECTED"
    assert result.reason == "live_sell_orders_not_armed"
    assert client.placed == []


def test_live_redeem_requires_separate_arming(tmp_path):
    executor, _, client = make_executor(tmp_path)

    try:
        asyncio.run(executor.redeem(token_id="up-token"))
    except RuntimeError as error:
        assert str(error) == "Live redeem is not armed."
    else:
        raise AssertionError("expected redeem arming guard")

    assert client.redeemed == []


def test_armed_live_redeem_calls_client(tmp_path):
    executor, _, client = make_executor(tmp_path, allow_redeem_orders=True)

    result = asyncio.run(
        executor.redeem(
            validated=True,
            token_id="up-token",
            market_id="market-1",
            shape_after=PositionShape(
                up_shares=1.0,
                down_shares=1.0,
                total_cost=0.5,
                pnl_if_up=0.5,
                pnl_if_down=0.5,
                worst_case_pnl=0.5,
                locked=True,
            ),
        )
    )

    assert result == {"ok": True, "redemption_id": "redeem-1"}
    assert client.redeemed == [
        {
            "args": (),
            "kwargs": {
                "token_id": "up-token",
                "market_id": "market-1",
                "shares": 1.0,
                "size": 1.0,
                "amount": 1.0,
                "quantity": 1.0,
                "market": "market-1",
                "asset_id": "up-token",
                "condition_id": "market-1",
            },
        }
    ]


def test_armed_live_inventory_trim_sells_at_selected_bid(tmp_path):
    executor, db, client = make_executor(tmp_path, allow_sell_orders=True)
    client.order_response = {
        "ok": True,
        "order_id": "sell-1",
        "status": "matched",
        "making_amount": "1",
        "taking_amount": "0.5",
    }

    result = asyncio.run(
        executor.place_order(
            timestamp=100.0,
            window_start=0,
            window_end=300,
            market_id="market-1",
            token_id="up-token",
            side="UP",
            action="SELL",
            price=0.5,
            notional_usdc=0.5,
            shares=1.0,
            decision_id="decision-sell",
            quote_ts=100.0,
            reason="late_weak_inventory_trim",
            shape_before=PositionShape(
                up_shares=4.0,
                down_shares=2.0,
                total_cost=2.0,
                pnl_if_up=2.0,
                pnl_if_down=0.0,
                worst_case_pnl=0.0,
            ),
            fills_before=[],
            metadata={"role": "INVENTORY_TRIM"},
        )
    )

    assert result.status == "MATCHED"
    assert client.placed[-1]["side"] == "SELL"
    assert client.placed[-1]["price"] == 0.5
    assert client.placed[-1]["size"] == 1.0
    assert client.balance_calls[-1] == {"asset_type": "CONDITIONAL", "token_id": "up-token"}
    audit = db.list_matched_live_orders("market-1")[-1]
    assert audit["action"] == "SELL"
    assert audit["shares"] == 1.0
    assert audit["notional_usdc"] == 0.5


def test_armed_live_directional_exit_can_sell_smaller_side(tmp_path):
    executor, _, client = make_executor(tmp_path, allow_sell_orders=True)
    client.order_response = {
        "ok": True,
        "order_id": "sell-down-1",
        "status": "matched",
        "making_amount": "1",
        "taking_amount": "0.5",
    }

    result = asyncio.run(
        executor.place_order(
            timestamp=100.0,
            window_start=0,
            window_end=300,
            market_id="market-1",
            token_id="down-token",
            side="DOWN",
            action="SELL",
            price=0.5,
            notional_usdc=0.5,
            shares=1.0,
            decision_id="decision-directional-sell",
            quote_ts=100.0,
            reason="directional_weak_side_exit",
            shape_before=PositionShape(
                up_shares=4.0,
                down_shares=2.0,
                total_cost=2.0,
                pnl_if_up=2.0,
                pnl_if_down=0.0,
                worst_case_pnl=0.0,
            ),
            fills_before=[],
            metadata={
                "role": "DIRECTIONAL_WEAK_SIDE_EXIT",
                "model_exit_edge": 0.10,
            },
        )
    )

    assert result.status == "MATCHED"
    assert client.placed[-1]["side"] == "SELL"
    assert client.placed[-1]["token_id"] == "down-token"


def test_live_sell_rejects_when_conditional_balance_is_too_small(tmp_path):
    executor, _, client = make_executor(tmp_path, allow_sell_orders=True)
    client.conditional_balance = 500_000

    result = asyncio.run(
        executor.place_order(
            timestamp=100.0,
            window_start=0,
            window_end=300,
            market_id="market-1",
            token_id="up-token",
            side="UP",
            action="SELL",
            price=0.5,
            notional_usdc=0.5,
            shares=1.0,
            decision_id="decision-sell",
            quote_ts=100.0,
            reason="late_weak_inventory_trim",
            shape_before=PositionShape(
                up_shares=4.0,
                down_shares=2.0,
                total_cost=2.0,
                pnl_if_up=2.0,
                pnl_if_down=0.0,
                worst_case_pnl=0.0,
            ),
            fills_before=[],
            metadata={"role": "INVENTORY_TRIM"},
        )
    )

    assert result.status == "REJECTED"
    assert result.reason == "live_conditional_balance_insufficient"
    assert client.placed == []


def test_live_account_trades_reconstruct_sell_proceeds(tmp_path):
    executor, _, client = make_executor(tmp_path, mode="live_monitor")
    market = MarketInfo(
        slug="btc-updown-5m-0",
        market_id="market-1",
        up_token_id="up-token",
        down_token_id="down-token",
        window_start_ts=0,
        window_end_ts=300,
    )
    client.positions = [
        SimpleNamespace(token_id="up-token", size=2.0, initial_value=1.0, avg_price=0.5),
    ]
    client.trades = [
        SimpleNamespace(side="SELL", token_id="up-token", size=2.0, price=0.5, matched_at=datetime.fromtimestamp(20, tz=UTC)),
        SimpleNamespace(side="BUY", token_id="up-token", size=4.0, price=0.5, matched_at=datetime.fromtimestamp(10, tz=UTC)),
    ]

    asyncio.run(executor.refresh_account(market))

    shape = executor.get_position("market-1")
    assert shape.up_shares == 2.0
    assert shape.total_cost == 1.0
    assert [fill.action for fill in executor.get_fills("market-1")] == ["BUY", "SELL"]


def test_new_sell_audit_wins_while_account_positions_are_stale(tmp_path):
    executor, db, client = make_executor(tmp_path, mode="live_monitor")
    market = MarketInfo(
        slug="btc-updown-5m-0",
        market_id="market-1",
        up_token_id="up-token",
        down_token_id="down-token",
        window_start_ts=0,
        window_end_ts=300,
    )
    for created_at, action, shares, notional in (
        (10.0, "BUY", 4.0, 2.0),
        (20.0, "SELL", 2.0, 1.0),
    ):
        db.insert_live_order_audit(
            {
                "created_at": created_at,
                "decision_id": f"d-{action}",
                "window_start": 0,
                "window_end": 300,
                "market_id": "market-1",
                "token_id": "up-token",
                "side": "UP",
                "action": action,
                "price": 0.5,
                "notional_usdc": notional,
                "shares": shares,
                "status": "MATCHED",
                "external_order_id": f"o-{action}",
                "reason": "matched",
                "response_json": {},
            }
        )
    client.positions = [
        SimpleNamespace(token_id="up-token", size=4.0, initial_value=2.0, avg_price=0.5),
    ]
    client.trades = [
        SimpleNamespace(side="BUY", token_id="up-token", size=4.0, price=0.5, matched_at=datetime.fromtimestamp(10, tz=UTC)),
    ]

    asyncio.run(executor.refresh_account(market))

    shape = executor.get_position("market-1")
    assert shape.up_shares == 2.0
    assert shape.total_cost == 1.0


def test_partially_matched_live_sell_records_only_matched_shares(tmp_path):
    executor, db, client = make_executor(tmp_path, allow_sell_orders=True)
    client.order_response = {"ok": True, "order_id": "partial-sell", "status": "live"}
    client.order_details["partial-sell"] = {"size_matched": "0.4"}

    result = asyncio.run(
        executor.place_order(
            timestamp=100.0,
            window_start=0,
            window_end=300,
            market_id="market-1",
            token_id="up-token",
            side="UP",
            action="SELL",
            price=0.5,
            notional_usdc=0.5,
            shares=1.0,
            decision_id="decision-partial-sell",
            quote_ts=100.0,
            reason="late_weak_inventory_trim",
            shape_before=PositionShape(
                up_shares=4.0,
                down_shares=2.0,
                total_cost=2.0,
                pnl_if_up=2.0,
                pnl_if_down=0.0,
                worst_case_pnl=0.0,
            ),
            fills_before=[],
            metadata={"role": "INVENTORY_TRIM"},
        )
    )

    audit = db.list_matched_live_orders("market-1")[-1]
    assert result.status == "MATCHED"
    assert result.reason == "partially_matched_then_canceled"
    assert audit["shares"] == 0.4
    assert audit["notional_usdc"] == 0.2


def test_risk_reducing_live_sell_is_allowed_below_buy_balance_floor(tmp_path):
    executor, _, client = make_executor(tmp_path, allow_sell_orders=True)
    executor.snapshot.collateral_balance_usdc = 0.0
    executor.snapshot.session_start_balance_usdc = 100.0
    client.order_response = {
        "ok": True,
        "order_id": "sell-low-cash",
        "status": "matched",
        "making_amount": "1",
        "taking_amount": "0.5",
    }

    result = asyncio.run(
        executor.place_order(
            timestamp=100.0,
            window_start=0,
            window_end=300,
            market_id="market-1",
            token_id="up-token",
            side="UP",
            action="SELL",
            price=0.5,
            notional_usdc=0.5,
            shares=1.0,
            decision_id="decision-sell-low-cash",
            quote_ts=100.0,
            reason="late_weak_inventory_trim",
            shape_before=PositionShape(
                up_shares=4.0,
                down_shares=2.0,
                total_cost=2.0,
                pnl_if_up=2.0,
                pnl_if_down=0.0,
                worst_case_pnl=0.0,
            ),
            fills_before=[],
            metadata={"role": "INVENTORY_TRIM"},
        )
    )

    assert result.status == "MATCHED"


def test_locked_live_buy_triggers_separately_armed_redeem(tmp_path):
    executor, _, client = make_executor(tmp_path, allow_redeem_orders=True)
    client.order_response = {
        "ok": True,
        "order_id": "buy-lock-1",
        "status": "matched",
        "making_amount": "0.2",
        "taking_amount": "2",
    }

    result = asyncio.run(
        executor.place_order(
            timestamp=100.0,
            window_start=0,
            window_end=300,
            market_id="market-1",
            token_id="up-token",
            side="UP",
            action="BUY",
            price=0.1,
            notional_usdc=0.2,
            shares=2.0,
            decision_id="decision-buy-lock",
            quote_ts=100.0,
            reason="second_side_lock",
            shape_before=PositionShape(
                down_shares=2.0,
                total_cost=0.4,
                pnl_if_up=-0.4,
                pnl_if_down=1.6,
                worst_case_pnl=-0.4,
            ),
            fills_before=[],
        )
    )

    assert result.status == "MATCHED"
    assert client.redeemed == [
        {
            "args": (),
            "kwargs": {
                "market_id": "market-1",
                "token_id": "up-token",
                "side": "UP",
                "shares": 2.0,
                "size": 2.0,
                "amount": 2.0,
                "quantity": 2.0,
                "market": "market-1",
                "asset_id": "up-token",
                "condition_id": "market-1",
            },
        }
    ]


def test_live_queen_entry_gates_use_seen_ask_not_the_limit(tmp_path):
    """The deployed live config (S4X): 5 shares, seen ask 0.82, model limit 0.93 (above max_pm_ask 0.85)."""
    from aries.config import load_config
    from aries.queen_of_heaven import ENTRY_REASON

    config = load_config("config_live.yaml")
    config["mode"] = "live"
    config["live"].update(enabled=True, allow_real_orders=True, confirm_real_orders=LIVE_CONFIRMATION)
    db = Database(str(tmp_path / "aries.db"))
    logger = JsonlLogger(str(tmp_path / "decisions.jsonl"), str(tmp_path / "fills.jsonl"), console=False)
    client = FakeClient()
    client.order_response = {"ok": True, "order_id": "o1", "status": "matched",
                             "making_amount": "4.40", "taking_amount": "5"}
    executor = LiveExecutor(config, db, logger, client=client)
    executor.snapshot.connected = True
    executor.snapshot.refreshed_at = time.time()
    executor.snapshot.collateral_balance_usdc = 50.0
    executor.snapshot.session_start_balance_usdc = 50.0
    now = time.time()
    candidate = {"model_probability": 0.97, "edge": 0.09, "net_edge": 0.08, "role": "FIRST_ENTRY"}
    kwargs = dict(timestamp=now, window_start=int(now) - 250, window_end=int(now) + 50, market_id="m1",
                  token_id="up-token", side="UP", action="BUY", price=0.93, notional_usdc=5 * 0.93, shares=5.0,
                  decision_id="d1", quote_ts=now, reason=ENTRY_REASON, shape_before=PositionShape(),
                  fills_before=[], metadata={**candidate, "seconds_since_open": 250, "seconds_remaining": 50})

    rejected = asyncio.run(executor.place_order(**kwargs))  # no seen price: gated at the 0.93 limit
    assert rejected.status == "REJECTED" and rejected.reason.startswith("queen_")
    accepted = asyncio.run(executor.place_order(**{**kwargs, "decision_id": "d2", "seen_price": 0.82}))
    assert accepted.status == "MATCHED", accepted.reason
    assert client.placed[-1]["price"] == 0.93 and client.placed[-1]["size"] == 5.0


class RedeemClient(FakeClient):
    """Fake client whose redeemable listing differs from the current-market listing."""

    def __init__(self):
        super().__init__()
        self.redeemable = []
        self.redeem_calls = []

    def list_positions(self, **kwargs):
        # wallet-wide listing (no market filter) vs the current-market listing
        return FakePaginator(self.positions if kwargs.get("market") else self.redeemable)

    async def redeem_positions(self, **kwargs):
        self.redeem_calls.append(kwargs)

        class Handle:
            async def wait(self):
                return {"transaction_hash": "0xabc", "transaction_id": "t1"}

        return Handle()


def test_unredeemed_winnings_count_toward_equity_and_get_redeemed(tmp_path):
    executor, db, client = make_executor(tmp_path, max_session_drawdown_fraction=0.10)
    redeem_client = RedeemClient()
    executor.client = redeem_client
    executor._relayer_configured = True
    win = SimpleNamespace(condition_id="0x" + "1" * 64, size=5.0, current_value=5.0, redeemable=True)
    lose = SimpleNamespace(condition_id="0x" + "2" * 64, size=5.0, current_value=0.0, redeemable=True)
    unresolved = SimpleNamespace(condition_id="0x" + "3" * 64, size=5.0, current_value=4.0, redeemable=False)
    redeem_client.redeemable = [win, unresolved, lose]

    async def run():
        snap = await executor.refresh_account(force=True)
        await executor._redeem_task
        return snap

    snap = asyncio.run(run())
    assert snap.collateral_balance_usdc == 100.0
    assert snap.redeemable_value_usdc == 5.0 and snap.open_position_value_usdc == 4.0
    assert snap.equity_usdc == 109.0 and snap.session_start_balance_usdc == 109.0
    assert redeem_client.redeem_calls == [{"condition_id": win.condition_id}]  # resolved winners only
    events = db._fetchall("select event_type, external_id from live_account_events")
    assert events == [{"event_type": "redeem_confirmed", "external_id": "0xabc"}]


def test_drawdown_halt_uses_equity_and_cash_shortfall_is_skipped(tmp_path):
    executor, db, client = make_executor(tmp_path, max_session_drawdown_fraction=0.10)
    executor.snapshot.session_start_balance_usdc = 100.0
    # cash fell to 85 but 15 of winnings await redemption: equity 100, no drawdown halt
    executor.snapshot.collateral_balance_usdc = 85.0
    executor.snapshot.equity_usdc = 100.0
    assert submit(executor).status == "MATCHED"
    # equity really fell: halt
    executor.snapshot.equity_usdc = 85.0
    assert submit(executor, now=101.0).reason == "live_session_drawdown_limit"
    # equity fine but not enough cash for the order: skipped, not halted
    executor.snapshot.equity_usdc = 100.0
    executor.snapshot.collateral_balance_usdc = 0.5
    result = submit(executor, now=102.0)
    assert result.reason == "live_collateral_below_order"
    assert executor._orders_halted_reason is None


def test_live_config_builds_a_tradeable_queen_candidate_end_to_end():
    """The deployed config_live.yaml in live mode, through the real candidate builder and both gate layers.

    Regression: the fixed 5-share sizing returned no net_price, so net_edge was None and every live entry
    failed queen_net_edge_too_low (caught by research/live_rehearsal.py on Nov 2, 4 missed V5 entries).
    """
    from dataclasses import asdict

    import pytest
    from types import SimpleNamespace

    from aries.config import load_config
    from aries.queen_of_heaven import ENTRY_REASON, order_reject_reason, strategy_reject_reason
    from aries.strategy import AriesBot

    config = load_config("config_live.yaml")
    config["mode"] = "live"
    bot = SimpleNamespace(config=config, mode="live", live_executor=SimpleNamespace(
        snapshot=SimpleNamespace(collateral_balance_usdc=200.0, session_start_balance_usdc=200.0)))
    bot._sizing_bankroll = lambda: AriesBot._sizing_bankroll(bot)

    candidate = AriesBot._build_candidate(bot, "UP", None, 0.85, 0.94, PositionShape(), [],
                                          seconds_since_open=250, seconds_remaining=50)
    assert candidate.valid, candidate.reason
    assert candidate.shares == 5.0 and candidate.notional_usdc == pytest.approx(4.25)
    assert candidate.net_edge == pytest.approx(0.94 - candidate.net_price) and candidate.net_edge > 0

    prob = SimpleNamespace(p_up=0.94, p_down=0.06, confidence=0.88)
    assert strategy_reject_reason(config, mode="live", candidate=candidate, prob=prob, indicators=object(),
                                  binance_state=object(), market=object(), seconds_since_open=250,
                                  seconds_remaining=50) is None
    assert order_reject_reason(config, mode="live", action="BUY", price=0.85, notional_usdc=candidate.notional_usdc,
                               reason=ENTRY_REASON, metadata={"candidate": asdict(candidate),
                                                              "seconds_since_open": 250, "seconds_remaining": 50}) is None


def test_live_config_trades_the_same_strategy_as_a_paper_bot():
    """config_live.yaml must trade exactly one paper bot's rule (V4 config_5m_v4.yaml; V1 or V5 if the
    owner switches), so that paper bot and the daily report show what live does. Only the mode, storage/report
    paths, the live block, the live stake keys and the live-only per-order equity floor may differ. The
    preflight prints which bot it matches."""
    import yaml

    skip = ("mode", "live", "logging", "live_html", "database", "storage", "reports")
    strip = lambda c: {k: v for k, v in c.items() if k not in skip}

    def comparable(config):
        # The live session may use a tighter per-order equity floor and its own account baseline; those
        # are capital settings, not strategy gates (docs/LIVE.md "Hard limits"). Everything else in
        # `risk` must still match, and the paper twin keeps its cumulative-experiment balance.
        config.get("risk", {}).pop("min_account_equity_fraction", None)
        config.get("account", {}).pop("balance_usdc", None)
        return config

    live = comparable(strip(yaml.safe_load(open("config_live.yaml"))))
    for key in ("fixed_order_shares", "kelly_probability_shrink"):
        live["queen_of_heaven"].pop(key)
    twins = [path for path in ("config_5m_v1.yaml", "config_5m_v4.yaml", "config.yaml")
             if comparable(strip(yaml.safe_load(open(path)))) == live]
    assert twins, "config_live.yaml matches no paper bot"
