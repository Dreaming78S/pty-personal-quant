import pandas as pd
import pytest
from pydantic import ValidationError

from quant.strategies import get_strategy


def make_bars(n=71, platform_close=10.0, platform_high=10.5,
              platform_low=9.8, platform_trend=0.0, peak_index=0,
              signal_close=11.0, signal_open=10.3, signal_vol=3000):
    """构造 n-1 根平台 K 线 + 1 根信号日 K 线。"""
    rows = []
    start = pd.Timestamp("2025-01-01")
    for i in range(n - 1):
        close = platform_close + platform_trend * i
        high = platform_high if i == peak_index else close
        rows.append({
            "trade_date": (start + pd.Timedelta(days=i)).strftime("%Y%m%d"),
            "open": close,
            "high": high,
            "low": min(platform_low, close),
            "close": close,
            "vol": 1000.0,
            "amount": close * 1000.0,
            "circ_mv": 1_000_000.0,
        })
    rows.append({
        "trade_date": (start + pd.Timedelta(days=n - 1)).strftime("%Y%m%d"),
        "open": signal_open,
        "high": max(signal_open, signal_close),
        "low": min(signal_open, signal_close, platform_low),
        "close": signal_close,
        "vol": signal_vol,
        "amount": signal_close * signal_vol,
        "circ_mv": 1_000_000.0,
    })
    return pd.DataFrame(rows)


def signals_for(**kwargs):
    params = kwargs.pop("params", {})
    s = get_strategy("resistance_breakout", **params)
    return s.generate_signals(make_bars(**kwargs))


def test_resistance_breakout_true_on_breakout_day():
    signals = signals_for()
    assert not signals.iloc[:-1].any()
    assert bool(signals.iloc[-1])


def test_resistance_breakout_false_when_platform_too_wide():
    signals = signals_for(platform_low=7.0)
    assert not bool(signals.iloc[-1])


def test_resistance_breakout_peak_must_be_old_enough():
    # 高点在昨天 -> 不满足“至少 10 个交易日前”。
    assert not bool(signals_for(peak_index=69).iloc[-1])
    # 高点在 10 个交易日前（index=60）-> 满足。
    assert bool(signals_for(peak_index=60).iloc[-1])


def test_resistance_breakout_false_when_gain_too_small():
    signals = signals_for(params={"min_change_pct": 15.0})
    assert not bool(signals.iloc[-1])


def test_resistance_breakout_false_when_volume_too_low():
    signals = signals_for(signal_vol=1500)
    assert not bool(signals.iloc[-1])


def test_resistance_breakout_false_when_close_below_platform_high():
    signals = signals_for(signal_close=10.4, signal_open=10.0,
                          params={"min_change_pct": 0.0})
    assert not bool(signals.iloc[-1])


def test_resistance_breakout_exact_min_change_boundary_does_not_pass():
    # 10.30 / 10.00 - 1 在浮点下是 3.0000000000000027；严格大于 3% 应不命中。
    signals = signals_for(signal_close=10.3, signal_open=10.0,
                          params={"min_change_pct": 3.0,
                                  "breakout_ratio": -0.03})
    assert not bool(signals.iloc[-1])


def test_resistance_breakout_breakout_ratio_allows_early_entry():
    signals = signals_for(signal_close=10.3, signal_open=10.0,
                          params={"min_change_pct": 2.0,
                                  "breakout_ratio": -0.03})
    assert bool(signals.iloc[-1])


def test_resistance_breakout_optional_ma_filter():
    kwargs = dict(platform_close=11.5, platform_high=11.6,
                  platform_low=11.0, platform_trend=-0.007,
                  signal_close=11.6, signal_open=11.0,
                  params={"min_change_pct": 5.0})
    assert bool(signals_for(**kwargs).iloc[-1])

    kwargs["params"] = {"min_change_pct": 5.0, "enable_ma_bullish": True}
    assert not bool(signals_for(**kwargs).iloc[-1])


def test_resistance_breakout_zero_range_disables_filter():
    signals = signals_for(platform_low=7.0,
                          params={"max_range_pct": 0.0})
    assert bool(signals.iloc[-1])


def test_resistance_breakout_zero_min_peak_disables_filter():
    signals = signals_for(peak_index=69, params={"min_peak_days": 0})
    assert bool(signals.iloc[-1])


def test_resistance_breakout_rank_is_change_pct():
    s = get_strategy("resistance_breakout")
    bars = make_bars()
    ranks = s.rank(bars)
    assert ranks.iloc[-1] == pytest.approx(10.0)


def test_resistance_breakout_hit_details():
    s = get_strategy("resistance_breakout")
    bars = make_bars()
    details = s.hit_details(bars, s.generate_signals(bars))
    last = details.iloc[-1]

    assert last["peak_days"] == 70
    assert last["range_pct"] == pytest.approx((10.5 - 9.8) / 9.8 * 100.0)
    assert last["change_pct"] == pytest.approx(10.0)
    assert last["volume_ratio"] == pytest.approx(3.0)
    assert last["is_ma_bullish"] == "是"
    assert last["market_cap"] == pytest.approx(100.0)


def test_resistance_breakout_hit_details_peak_days_boundary():
    s = get_strategy("resistance_breakout")
    bars = make_bars(peak_index=60)
    details = s.hit_details(bars, s.generate_signals(bars))
    assert details.iloc[-1]["peak_days"] == 10


def test_resistance_breakout_no_lookahead_on_truncated_bars():
    s = get_strategy("resistance_breakout")
    bars = make_bars()
    full = s.generate_signals(bars)
    truncated = s.generate_signals(bars.iloc[:70].copy())
    pd.testing.assert_series_equal(full.iloc[:70], truncated)


def test_resistance_breakout_defaults_and_warmup():
    s = get_strategy("resistance_breakout")
    assert s.p.lookback_days == 70
    assert s.p.min_peak_days == 10
    assert s.p.max_range_pct == 25.0
    assert s.p.breakout_ratio == 0.0
    assert s.p.min_change_pct == 5.0
    assert s.p.volume_ratio == 1.8
    assert s.p.volume_ma_period == 5
    assert s.p.enable_ma_bullish is False
    assert s.warmup_days == 71


def test_resistance_breakout_rejects_invalid_params():
    for params in (
        {"lookback_days": 1},
        {"min_peak_days": -1},
        {"min_peak_days": 71},
        {"max_range_pct": -1},
        {"breakout_ratio": -1.0},
        {"min_change_pct": -1},
        {"volume_ratio": -1},
        {"volume_ma_period": 0},
        {"enable_ma_bullish": True, "ma_short_period": 10,
         "ma_mid_period": 5, "ma_long_period": 20},
    ):
        with pytest.raises(ValidationError):
            get_strategy("resistance_breakout", **params)
