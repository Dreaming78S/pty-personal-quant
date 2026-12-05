import pandas as pd
import pytest
from pydantic import ValidationError

from quant.strategies import get_strategy


def make_bars(n=30, lu_close=11.0, lu_vol=2000.0,
              pullback_close=10.6, pullback_high=10.9,
              pullback_low=10.4, pullback_vol=800.0,
              signal_close=10.9, signal_open=10.6,
              signal_high=10.95, signal_low=10.55,
              signal_vol=2000.0):
    """构造 30 根日线：T-2 涨停、T-1 回调、T 信号日。"""
    rows = []
    start = pd.Timestamp("2024-01-01")
    lu_idx = n - 3
    for i in range(n):
        close = 10.0
        open_ = 10.0
        high = 10.1
        low = 9.9
        vol = 1000.0
        raw_close = 10.0
        raw_pre_close = 10.0
        up_limit = 11.0
        if i == lu_idx:
            close, open_ = lu_close, 10.2
            high, low = lu_close, 10.1
            vol = lu_vol
            raw_close, raw_pre_close = lu_close, 10.0
            up_limit = 11.0
        elif i == n - 2:
            close, open_ = pullback_close, 11.0
            high, low = pullback_high, pullback_low
            vol = pullback_vol
            raw_close, raw_pre_close = pullback_close, lu_close
            up_limit = lu_close * 1.10
        elif i == n - 1:
            close, open_ = signal_close, signal_open
            high, low = signal_high, signal_low
            vol = signal_vol
            raw_close, raw_pre_close = signal_close, pullback_close
            up_limit = pullback_close * 1.10
        rows.append({
            "trade_date": (start + pd.Timedelta(days=i)).strftime("%Y%m%d"),
            "open": open_, "high": high, "low": low, "close": close,
            "raw_close": raw_close, "raw_pre_close": raw_pre_close,
            "up_limit": up_limit, "vol": vol,
            "amount": close * vol * 100.0,
            "circ_mv": 1_000_000.0,
        })
    return pd.DataFrame(rows)


def signals_for(**kwargs):
    params = kwargs.pop("params", {})
    s = get_strategy("limit_up_pullback", **params)
    return s.generate_signals(make_bars(**kwargs))


def test_limit_up_pullback_true_on_signal_day():
    signals = signals_for()
    assert not signals.iloc[:-1].any()
    assert bool(signals.iloc[-1])


def test_limit_up_pullback_false_without_limit_up():
    signals = signals_for(lu_close=10.5)
    assert not signals.any()


def test_limit_up_pullback_false_when_limit_up_volume_too_low():
    signals = signals_for(lu_vol=1200.0)
    assert not signals.any()


def test_limit_up_pullback_false_when_pullback_range_too_wide():
    signals = signals_for(params={"pullback_range_max": 0.01})
    assert not signals.any()


def test_limit_up_pullback_false_when_support_broken():
    signals = signals_for(pullback_close=9.0, pullback_low=8.9)
    assert not signals.any()


def test_limit_up_pullback_false_when_resistance_exceeded():
    signals = signals_for(pullback_close=13.0, pullback_high=13.1,
                          signal_close=13.3, signal_open=13.0,
                          signal_high=13.4, signal_low=12.9)
    assert not signals.any()


def test_limit_up_pullback_false_without_shrink_day():
    signals = signals_for(pullback_vol=1200.0)
    assert not signals.any()


def test_limit_up_pullback_false_when_selection_day_rise_too_low():
    signals = signals_for(signal_close=10.7)
    assert not signals.any()


def test_limit_up_pullback_exact_rise_boundary_does_not_pass():
    # 10.20/10.00-1 在浮点下是 2.0000000000000018；严格大于 2% 应不命中。
    signals = signals_for(pullback_close=10.0, pullback_high=10.2,
                          pullback_low=9.9, signal_close=10.2,
                          signal_open=10.0, signal_high=10.3,
                          signal_low=10.0)
    assert not signals.any()


def test_limit_up_pullback_false_when_selection_volume_too_low():
    signals = signals_for(signal_vol=1000.0)
    assert not signals.any()


def test_limit_up_pullback_optional_over_ma5_filter():
    # 10.21 / 10.00 - 1 = 2.1% > 2%，但 MA5 =
    # (10+10+11+10+10.21)/5 = 10.242，收盘未站上 MA5。
    kwargs = dict(pullback_close=10.0, pullback_high=10.2,
                  pullback_low=9.9, signal_close=10.21,
                  signal_open=10.0, signal_high=10.3,
                  signal_low=10.0)
    assert bool(signals_for(**kwargs).iloc[-1])
    kwargs["params"] = {"enable_over_ma5": True}
    assert not bool(signals_for(**kwargs).iloc[-1])


def test_limit_up_pullback_hit_details():
    s = get_strategy("limit_up_pullback")
    bars = make_bars()
    details = s.hit_details(bars, s.generate_signals(bars))
    last = details.iloc[-1]

    assert last["trading_days_since_limit_up"] == 2
    assert last["limit_up_day_volume_ratio"] == pytest.approx(2.0)
    assert last["selection_day_rise"] == pytest.approx((10.9 / 10.6 - 1) * 100)
    assert last["selection_day_volume_ratio"] == pytest.approx(2000 / 1160)
    assert last["is_over_ma5"] == "是"
    assert last["market_capitalization"] == pytest.approx(100.0)
    assert last["pullback_range"] == pytest.approx((10.95 - 10.4) / 10.95)


def test_limit_up_pullback_rank_is_selection_volume_ratio():
    s = get_strategy("limit_up_pullback")
    bars = make_bars()
    ranks = s.rank(bars)
    assert ranks.iloc[-1] == pytest.approx(2000 / 1160)


def test_limit_up_pullback_no_lookahead_on_truncated_bars():
    s = get_strategy("limit_up_pullback")
    bars = make_bars()
    full = s.generate_signals(bars)
    truncated = s.generate_signals(bars.iloc[:-1].copy())
    pd.testing.assert_series_equal(full.iloc[:-1], truncated)


def test_limit_up_pullback_defaults_and_warmup():
    s = get_strategy("limit_up_pullback")
    assert s.p.limit_up_lookback_days == 15
    assert s.p.limit_up_day_volume_ratio_threshold == 1.5
    assert s.p.pullback_range_max == 0.30
    assert s.p.volume_shrinkage_ratio_threshold == 0.5
    assert s.p.support_ratio_threshold == 0.85
    assert s.p.resistance_ratio_threshold == 1.15
    assert s.p.selection_day_rise_threshold == 0.02
    assert s.p.selection_day_volume_ratio_threshold == 1.5
    assert s.p.enable_over_ma5 is False
    assert s.warmup_days == 21


def test_limit_up_pullback_rejects_invalid_params():
    for params in (
        {"limit_up_lookback_days": 0},
        {"limit_up_day_volume_ratio_threshold": -1},
        {"pullback_range_max": -1},
        {"volume_shrinkage_ratio_threshold": -1},
        {"support_ratio_threshold": -1},
        {"resistance_ratio_threshold": -1},
        {"selection_day_rise_threshold": -1},
        {"selection_day_volume_ratio_threshold": -1},
        {"support_ratio_threshold": 1.2, "resistance_ratio_threshold": 1.1},
    ):
        with pytest.raises(ValidationError):
            get_strategy("limit_up_pullback", **params)
