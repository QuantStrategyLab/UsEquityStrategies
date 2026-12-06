"""Synthetic causal and accounting checks for the separate research candidate."""

from __future__ import annotations

import pytest
import pandas as pd

import importlib.util

if importlib.util.find_spec("quant_strategy_plugins") is None:
    pytest.skip("quant_strategy_plugins is retired", allow_module_level=True)

from us_equity_strategies.research import tqqq_qqq_guard_cash_research as candidate  # noqa: E402
from us_equity_strategies.research.tqqq_qqq_guard_cash_research import _decision, _simulate  # noqa: E402



def _raw_bars() -> tuple[list[dict], list[dict]]:
    # Synthetic session used only to exercise numeric OHLCV validation.
    qqq = [{"t": "2023-01-03T00:00:00Z", "o": 100, "h": 102,
            "l": 99, "c": 101, "v": 1000}]
    tqqq = [{"t": "2023-01-03T00:00:00Z", "o": 50.0, "h": 52.0,
             "l": 49.0, "c": 51.0, "v": 2000.0}]
    return qqq, tqqq


@pytest.mark.parametrize("leg", ["qqq", "tqqq"])
@pytest.mark.parametrize("field", ["o", "h", "l", "c"])
@pytest.mark.parametrize("value", [True, False, None, 10**400, float("nan"), float("inf"), float("-inf"), "100", 0, -1])
def test_validated_bars_rejects_invalid_prices_with_price_error(leg: str, field: str, value: object) -> None:
    qqq, tqqq = _raw_bars()
    (qqq if leg == "qqq" else tqqq)[0][field] = value

    with pytest.raises(ValueError, match="^RAW_PRICE_INVALID$"):
        candidate._validated_bars(qqq, tqqq)


@pytest.mark.parametrize("leg", ["qqq", "tqqq"])
@pytest.mark.parametrize("value", [True, False, None, 10**400, float("nan"), float("inf"), float("-inf"), "100", 0, -1])
def test_validated_bars_rejects_invalid_volumes_with_ohlcv_error(leg: str, value: object) -> None:
    qqq, tqqq = _raw_bars()
    (qqq if leg == "qqq" else tqqq)[0]["v"] = value

    with pytest.raises(ValueError, match="^RAW_OHLCV_INVALID$"):
        candidate._validated_bars(qqq, tqqq)


def test_validated_bars_preserves_valid_finite_positive_numeric_bars() -> None:
    qqq, tqqq = _raw_bars()

    assert candidate._validated_bars(qqq, tqqq) == [{
        "date": "2023-01-03", "qqq_close": 101.0,
        "tqqq_open": 50.0, "tqqq_close": 51.0,
    }]


def _contract() -> dict:
    return {
        "candidate_id": "tqqq_qqq_guard_cash_research_v1",
        "core": {"first_signal_min_qqq_bars": 257},
        "qqq_guard": {"lookback_sessions": 20, "soft_drawdown": -0.05,
                      "hard_drawdown": -0.10, "soft_scalar": 0.5,
                      "hard_scalar": 0.0, "max_price_age_days": 3},
        "portfolio": {"research_initial_usd": 10000},
        "window": {"first_signal_rule": "index 256 after 257 complete common bars"},
    }


def _rows(n: int = 265) -> list[dict]:
    days = pd.bdate_range("2023-01-02", periods=n)
    return [{"date": day.date().isoformat(), "qqq_close": 100 + i * 0.1,
             "tqqq_open": 50.0, "tqqq_close": 50.0} for i, day in enumerate(days)]


def test_prefix_decision_ignores_future_bars() -> None:
    rows = _rows()
    first = _decision(rows, 256, shares=0, nav=10000, use_guard=True, config=_contract())
    rows[-1]["qqq_close"] *= 0.7
    rows[-1]["tqqq_close"] *= 1.5
    assert _decision(rows, 256, shares=0, nav=10000, use_guard=True, config=_contract()) == first
    assert first["signal_date"] == rows[256]["date"]
    assert first["target_tqqq_ratio"] == 0.45


def test_split_and_dividend_conserve_wealth_with_no_price_return() -> None:
    rows = _rows()
    rows[258]["tqqq_open"] = rows[258]["tqqq_close"] = 25.0
    for row in rows[259:]:
        row["tqqq_open"] = row["tqqq_close"] = 24.0
    actions = {"forward_splits": [{"ex_date": rows[258]["date"], "new_rate": 2, "old_rate": 1}],
               "cash_dividends": [{"ex_date": rows[259]["date"],
                                   "payable_date": rows[261]["date"], "rate": 1.0}]}
    _, ledger = _simulate(rows, actions, _contract(), cost_bps=0, use_guard=True, sessions=5)
    assert ledger[0]["shares"] == 90
    assert ledger[1]["split_ratio"] == 2
    assert ledger[1]["trade_shares"] == 0
    assert ledger[1]["nav_close"] == ledger[0]["nav_close"]
    assert ledger[2]["dividend_accrued_usd"] == 180
    assert ledger[2]["nav_close"] == ledger[1]["nav_close"]
    assert ledger[4]["receivable_usd"] == 0
    assert all(row["identity_error_usd"] < 1e-6 for row in ledger)


def test_guard_hard_drawdown_blocks_tqqq_even_when_core_trend_is_up() -> None:
    rows = _rows()
    rows[256]["qqq_close"] *= 0.89
    decision = _decision(rows, 256, shares=0, nav=10000, use_guard=True, config=_contract())
    assert decision["guard_route"] == "risk_off"
    assert decision["target_tqqq_usd"] == 0


def test_soft_guard_applies_both_scalars_without_volatility_veto(monkeypatch) -> None:
    rows = _rows()
    rows[256]["qqq_close"] *= 0.94
    monkeypatch.setattr(candidate, "_resolve_volatility_delever_thresholds", lambda *_args, **_kwargs: {
        "dynamic_sample_count": 252, "metric": 0.01,
        "entry_threshold": 0.24, "exit_threshold": 0.24,
    })
    guarded = _decision(rows, 256, shares=1, nav=10000, use_guard=True, config=_contract())
    unguarded = _decision(rows, 256, shares=1, nav=10000, use_guard=False, config=_contract())
    assert guarded["guard_route"] == "risk_reduced"
    assert guarded["target_tqqq_ratio"] == 0.1125
    assert unguarded["target_tqqq_ratio"] == 0.45


def test_no_action_guard_preserves_the_disabled_control_decision() -> None:
    rows = _rows()
    kwargs = dict(shares=1, nav=10000, config=_contract(), member_budget_usd=4000)
    assert _decision(rows, 256, use_guard=True, **kwargs) == _decision(
        rows, 256, use_guard=False, **kwargs
    )


@pytest.mark.parametrize("use_guard", [True, False])
@pytest.mark.parametrize("budget", [0.0, 1000.0, 10000.0])
def test_guard_consumer_keeps_member_budget_and_residual_account_cash(
    use_guard: bool, budget: float
) -> None:
    result = _decision(
        _rows(), 256, shares=1, nav=10000, use_guard=use_guard,
        config=_contract(), member_budget_usd=budget,
    )
    assert 0 <= result["target_tqqq_usd"] <= budget
    assert result["target_tqqq_usd"] + result["target_cash_usd"] == pytest.approx(10000)
    assert result["member_budget_ratio"] == pytest.approx(budget / 10000)


@pytest.mark.parametrize("budget", [-1.0, 10001.0, float("nan"), float("inf")])
def test_guard_consumer_rejects_an_unfunded_or_invalid_member_budget(budget: float) -> None:
    with pytest.raises(ValueError, match="^MEMBER_BUDGET_OUTSIDE_NAV$"):
        _decision(
            _rows(), 256, shares=1, nav=10000, use_guard=True,
            config=_contract(), member_budget_usd=budget,
        )


@pytest.mark.parametrize("use_guard", [True, False])
@pytest.mark.parametrize("missing", ["all_history", "latest_price"])
def test_both_comparison_arms_preserve_the_shared_benchmark_quality_requirement(
    use_guard: bool, missing: str
) -> None:
    rows = _rows()
    config = _contract()
    config["qqq_guard"]["max_price_age_days"] = 0
    if missing == "all_history":
        for row in rows:
            row["qqq_close"] = float("nan")
    else:
        rows[256]["qqq_close"] = float("nan")
    with pytest.raises(ValueError, match="^QQQ_GUARD_BLOCKED$"):
        _decision(rows, 256, shares=1, nav=10000, use_guard=use_guard, config=config)


@pytest.mark.parametrize("fault", ["unsupported_route", "leverage_scalar", "risk_asset_scalar"])
def test_guard_consumer_rejects_incoherent_arbiter_output(monkeypatch, fault: str) -> None:
    build_regime = candidate.build_market_regime_control_signal

    def incoherent_regime(*args, **kwargs):
        result = build_regime(*args, **kwargs)
        if fault == "unsupported_route":
            result["position_control"]["final_route"] = "unrecognized"
        else:
            result["position_control"][fault] = 0.5
        return result

    monkeypatch.setattr(candidate, "build_market_regime_control_signal", incoherent_regime)
    expected = "REGIME_ROUTE_UNSUPPORTED" if fault == "unsupported_route" else "GUARD_ARBITER_SCALAR_MISMATCH"
    with pytest.raises(ValueError, match=f"^{expected}$"):
        _decision(_rows(), 256, shares=1, nav=10000, use_guard=True, config=_contract())
