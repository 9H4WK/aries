import pytest

from aries.config import Config
from aries.growth_sizing import candidate_growth_score
from aries.models import PositionShape
from aries.position_shape import apply_buy
from aries.risk import scaled_risk_cap


def test_scaled_risk_cap_tracks_settled_account_growth():
    config = Config(
        {
            "account": {"balance_usdc": 100.0},
            "growth_sizing": {
                "enabled": True,
                "scale_with_account_balance": True,
                "min_account_scale": 0.25,
                "max_account_scale": 3.0,
            },
        }
    )

    assert scaled_risk_cap(config, 3.0, current_balance=150.0) == 4.5


def test_inventory_repair_candidate_has_positive_growth_score():
    config = {
        "growth_sizing": {
            "enabled": True,
            "worst_case_weight": 0.50,
            "inventory_weight": 0.10,
            "order_cost_weight": 0.01,
        }
    }
    before = apply_buy(PositionShape(), "UP", shares=2.0, cost=1.0)
    after = apply_buy(before, "DOWN", shares=2.0, cost=1.0)

    log_delta, score, imbalance = candidate_growth_score(
        config,
        bankroll=100.0,
        p_up=0.50,
        p_down=0.50,
        shape_before=before,
        shape_after=after,
        order_cost=1.0,
    )

    assert log_delta is not None
    assert score is not None and score > 0
    assert imbalance == pytest.approx(0.0)


def test_queen_kelly_probability_shrink_sizes_on_shrunk_probability():
    from aries.growth_sizing import growth_sizing_metrics

    def kelly(shrink):
        config = {
            "growth_sizing": {"enabled": True, "fractional_kelly": 0.10, "safety_buffer_pp": 0.0},
            "queen_of_heaven": {"enabled": True, "fractional_kelly": 0.10, "kelly_probability_shrink": shrink},
        }
        return growth_sizing_metrics(
            config, price=0.80, p_side=0.96, side="UP", role="FIRST_ENTRY", shape=PositionShape(),
            bankroll=50.0, starting_bankroll=50.0, max_window_notional_usdc=5.0,
        ).full_kelly_fraction

    assert kelly(1.0) == pytest.approx((0.96 - 0.80) / 0.20)
    assert kelly(0.75) == pytest.approx((0.92 - 0.80) / 0.20)
    assert kelly(0.0) == 0.0


def test_queen_fixed_order_shares_flat_stake_within_window_cap():
    from aries.config import load_config
    from aries.sizing import size_for_price

    config = load_config("config_live.yaml")
    config["queen_of_heaven"]["fixed_order_shares"] = 5.0
    kwargs = dict(side="UP", p_side=0.97, shape=PositionShape(), bankroll=50.0, starting_bankroll=50.0,
                  max_window_notional_usdc=5.0, min_order_shares_override=5.0)
    sizing = size_for_price(config, 0.85, "FIRST_ENTRY", 0, 0, **kwargs)
    assert sizing.valid and sizing.reason == "sized_fixed_shares"
    assert sizing.shares == 5.0 and sizing.notional_usdc == pytest.approx(4.25)
    # an order whose notional would exceed the remaining window cap is refused
    kwargs["max_window_notional_usdc"] = 4.0
    assert not size_for_price(config, 0.85, "FIRST_ENTRY", 0, 0, **kwargs).valid
