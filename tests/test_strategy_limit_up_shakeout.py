import pandas as pd
import pytest

from quant.strategies import get_strategy


def make_bars(raw_close, open_, close, low, vols, raw_pre_close=None,
              raw_open=None, raw_low=None, amount=None, turnover_rate=None,
              circ_mv=None, up_limit=None):
    n = len(close)
    if raw_pre_close is None:
        raw_pre_close = [float("nan")] + list(raw_close[:-1])
    if raw_open is None:
        raw_open = open_
    if raw_low is None:
        raw_low = low
    if amount is None:
        amount = [1e5] * n
    if turnover_rate is None:
        turnover_rate = [1.0] * n
    if circ_mv is None:
        circ_mv = [800000.0] * n
    if up_limit is None:
        # 默认按主板 10% 涨停价模拟交易所精确价；首行昨收未知。
        up_limit = [p * 1.1 for p in raw_pre_close]
    return pd.DataFrame({
        "ts_code": "600000.SH",
        "trade_date": [f"202401{i + 1:02d}" for i in range(n)],
        "open": open_,
        "high": [max(o, c) + 0.1 for o, c in zip(open_, close)],
        "low": low,
        "close": close,
        "raw_open": raw_open,
        "raw_close": raw_close,
        "raw_low": raw_low,
        "raw_pre_close": raw_pre_close,
        "up_limit": up_limit,
        "vol": vols,
        "amount": amount,
        "turnover_rate": turnover_rate,
        "circ_mv": circ_mv,
    })


def test_limit_up_shakeout_true_on_pullback():
    raw_close = [10.0, 11.0, 11.2]
    close = [10.0, 11.0, 11.2]
    open_ = [10.0, 10.8, 11.5]
    low = [9.9, 10.9, 11.05]
    vols = [100, 100, 300]
    s = get_strategy("limit_up_shakeout")

    signals = s.generate_signals(make_bars(raw_close, open_, close, low, vols))

    assert list(signals) == [False, False, True]


def test_limit_up_shakeout_uses_ex_rights_adjusted_pre_close():
    # 除权日：前一日原始收盘 10.5，除权后昨收 10.0；11.0 相对昨收是 +10% 涨停。
    raw_close = [10.5, 11.0, 11.2]
    raw_pre_close = [float("nan"), 10.0, 11.0]
    close = [10.5, 11.0, 11.2]
    open_ = [10.5, 10.8, 11.5]
    low = [10.4, 10.9, 11.0]
    vols = [100, 100, 300]
    s = get_strategy("limit_up_shakeout")

    signals = s.generate_signals(
        make_bars(raw_close, open_, close, low, vols, raw_pre_close))

    assert list(signals) == [False, False, True]


def test_limit_up_shakeout_false_without_volume_spike():
    raw_close = [10.0, 11.0, 11.2]
    close = [10.0, 11.0, 11.2]
    open_ = [10.0, 10.8, 11.5]
    low = [9.9, 10.9, 11.05]
    vols = [100, 100, 150]
    s = get_strategy("limit_up_shakeout")
    assert not s.generate_signals(
        make_bars(raw_close, open_, close, low, vols)).any()


def test_limit_up_shakeout_false_when_close_below_prev_close():
    raw_close = [10.0, 11.0, 10.9]
    close = [10.0, 11.0, 10.9]
    open_ = [10.0, 10.8, 11.5]
    low = [9.9, 10.9, 10.7]
    vols = [100, 100, 300]
    s = get_strategy("limit_up_shakeout")
    assert not s.generate_signals(
        make_bars(raw_close, open_, close, low, vols)).any()


def test_limit_up_shakeout_low_below_prev_close_still_signals():
    # 支撑只看收盘：盘中最低跌破昨收、收盘守住，仍算命中。
    raw_close = [10.0, 11.0, 11.2]
    close = [10.0, 11.0, 11.2]
    open_ = [10.0, 10.8, 11.5]
    low = [9.9, 10.9, 10.5]
    vols = [100, 100, 300]
    s = get_strategy("limit_up_shakeout")

    signals = s.generate_signals(make_bars(raw_close, open_, close, low, vols))

    assert list(signals) == [False, False, True]


def test_limit_up_shakeout_exact_volume_boundary_not_signaled():
    raw_close = [10.0, 11.0, 11.2]
    close = [10.0, 11.0, 11.2]
    open_ = [10.0, 10.8, 11.5]
    low = [9.9, 10.9, 11.05]
    vols = [100, 100, 200]  # 200 == 2.0 × 昨日 100，严格大于才放量
    s = get_strategy("limit_up_shakeout")
    signals = s.generate_signals(make_bars(raw_close, open_, close, low, vols))
    assert not signals.any()


def test_limit_up_shakeout_false_without_limit_up():
    raw_close = [10.0, 10.5, 10.0]
    close = [10.0, 10.5, 10.0]
    open_ = [9.8, 10.3, 10.4]
    low = [9.7, 10.2, 9.9]
    vols = [100, 100, 300]
    s = get_strategy("limit_up_shakeout")
    assert not s.generate_signals(
        make_bars(raw_close, open_, close, low, vols)).any()


def test_limit_up_shakeout_defaults_and_warmup():
    s = get_strategy("limit_up_shakeout")
    assert s.p.vol_ratio == 2.0
    assert not hasattr(s.p, "limit_pct")
    assert s.warmup_days == 25


def test_limit_up_shakeout_uses_exchange_up_limit_not_pct_threshold():
    # 昨日涨幅 9.6%，但低于交易所涨停价 11.0，不能算涨停。
    raw_close = [10.0, 10.96, 11.2]
    raw_pre_close = [float("nan"), 10.0, 10.96]
    bars = make_bars(
        raw_close, [10.0, 10.8, 11.5], [10.0, 10.96, 11.2],
        [9.9, 10.7, 11.0], [100, 100, 300],
        raw_pre_close=raw_pre_close,
        up_limit=[float("nan"), 11.0, 12.056])

    signals = get_strategy("limit_up_shakeout").generate_signals(bars)

    assert not signals.any()


def test_limit_up_shakeout_signal_still_fires_at_exact_up_limit():
    raw_close = [10.0, 11.0, 11.2]
    raw_pre_close = [float("nan"), 10.0, 11.0]
    bars = make_bars(
        raw_close, [10.0, 10.8, 11.5], [10.0, 11.0, 11.2],
        [9.9, 10.7, 11.0], [100, 100, 300],
        raw_pre_close=raw_pre_close,
        up_limit=[float("nan"), 11.0, 12.1])

    signals = get_strategy("limit_up_shakeout").generate_signals(bars)

    assert list(signals) == [False, False, True]


def _detail_bars(two_boards=False):
    n = 25
    raw_close = [10.0] * n
    close = [10.0] * n
    open_ = [10.0] * n
    low = [9.9] * n
    vols = [100.0] * n
    amount = [2e5] * n
    turnover = [1.2] * n

    # 信号日 T=24，涨停日 T-1=23；后复权 close/open 与 raw_* 故意不同。
    raw_open = list(open_)
    raw_open[23] = 10.8
    raw_open[24] = 11.5
    raw_low = list(low)
    raw_low[24] = 10.5
    raw_close[23] = 11.0
    raw_close[24] = 11.2
    close[23] = 20.0
    open_[23] = 19.6
    close[24] = 21.0       # 收盘守住涨停日收盘
    open_[24] = 22.0       # 收阴
    vols[24] = 300.0       # 3 倍量
    amount[24] = 3e5

    if two_boards:
        # 22、23 连续两天涨停；信号日 24 的昨收随之上移。
        raw_close[22] = 11.0
        raw_open[22] = 10.8
        raw_close[23] = 12.1
        raw_open[23] = 11.8
        raw_close[24] = 12.3
        raw_open[24] = 12.6
        raw_low[24] = 11.5
        close[22] = 18.0
        open_[22] = 17.6
    raw_pre = [float("nan")] + raw_close[:-1]

    return make_bars(raw_close, open_, close, low, vols, raw_pre,
                     raw_open=raw_open, raw_low=raw_low, amount=amount,
                     turnover_rate=turnover)


def test_limit_up_shakeout_hit_details_percent_and_raw_price_contracts():
    s = get_strategy("limit_up_shakeout")
    bars = _detail_bars()
    signal = s.generate_signals(bars)
    assert bool(signal.iloc[-1]) is True

    details = s.hit_details(bars, signal).iloc[-1]

    # 所有 *_pct 字段统一为百分数；high_open/change 用 raw_open/raw_close
    # 对交易所除权后的 raw_pre_close，不能混用后复权 open。
    assert details["high_open_pct"] == pytest.approx((11.5 / 11.0 - 1) * 100)
    assert details["change_pct"] == pytest.approx((11.2 / 11.0 - 1) * 100)
    assert details["close_retreat_pct"] == pytest.approx(
        (22.0 - 21.0) / 22.0 * 100)
    assert details["low_break_pre_close_pct"] == pytest.approx(
        (11.0 - 10.5) / 11.0 * 100)
    assert details["signal_day_amt"] == pytest.approx(3.0)
    assert details["limit_up_day_amt"] == pytest.approx(2.0)
    assert details["amount_ratio"] == pytest.approx(1.5)
    assert details["volume_ratio"] == pytest.approx(3.0)
    assert details["limit_up_day_turnover_rate"] == pytest.approx(1.2)
    assert details["limit_up_board_seq"] == 1
    assert details["market_capitalization"] == pytest.approx(80.0)
    assert details["ma5_turn_up"] in (0, 1)
    assert details["ma24_turn_up"] in (0, 1)


def test_limit_up_shakeout_low_break_uses_ex_rights_pre_close():
    s = get_strategy("limit_up_shakeout")
    bars = _detail_bars()
    # 信号日除权：T-1 raw_close=11.0，T 的交易所除权后昨收=10.0。
    bars.loc[24, "raw_pre_close"] = 10.0
    bars.loc[24, "raw_low"] = 9.5

    details = s.hit_details(bars, s.generate_signals(bars))

    assert details.iloc[-1]["low_break_pre_close_pct"] == pytest.approx(5.0)


def test_limit_up_shakeout_hit_details_counts_consecutive_boards():
    s = get_strategy("limit_up_shakeout")
    bars = _detail_bars(two_boards=True)
    prepared = s.prepare(bars)
    signal = s.generate_signals(prepared)
    assert bool(signal.iloc[-1]) is True

    details = s.hit_details(prepared, signal).iloc[-1]

    assert details["limit_up_board_seq"] == 2
