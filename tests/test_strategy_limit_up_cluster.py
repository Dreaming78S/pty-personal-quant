import pandas as pd
import pytest
from pydantic import ValidationError

from quant.strategies import get_strategy


def make_bars(raw_close, vols, up_limit=None, down_limit=None, n=None):
    """构造单只股票的 K 线；涨停/跌停价缺省按 10%/昨收模拟主板制度。

    up_limit / down_limit 传 None 时默认给“永远封不着”的价格（NaN 的
    down_limit 表示不跌停，up_limit 按 raw_close×1.1 给出交易所价）。
    """
    if n is None:
        n = len(raw_close)
    if up_limit is None:
        up_limit = [c * 1.1 for c in raw_close]
    if down_limit is None:
        down_limit = [float("nan")] * n
    return pd.DataFrame({
        "ts_code": "600000.SH",
        "trade_date": [f"202501{i + 1:02d}" for i in range(n)],
        "open": raw_close,
        "high": raw_close,
        "low": raw_close,
        "close": raw_close,
        "raw_close": raw_close,
        "up_limit": up_limit,
        "down_limit": down_limit,
        "vol": vols,
    })


def window_bars(limit_up_rows, signal_vol, n=6):
    """n=6 根 K 线，信号日 T=下标 5，窗口为下标 0..4（T-5..T-1）。

    limit_up_rows 为窗口内涨停行的下标集合（T-1 必须含在内由调用方
    自己保证）；信号日成交量固定为 signal_vol，窗口内每日成交量 100。
    """
    raw = [10.0] * n
    up = [11.0] * n  # 默认所有行都封不着（10 < 11）
    for i in limit_up_rows:
        up[i] = 10.0  # 收盘 10.0 >= 涨停价 10.0 → 涨停
    raw[5] = 10.5
    up[5] = 11.55
    vols = [100.0] * n
    vols[5] = signal_vol
    return make_bars(raw, vols, up_limit=up)


def test_limit_up_cluster_true_on_isolated_three_boards():
    # 窗口内 3 个互不相邻的涨停（无连板），靠“至少 3 板”命中。
    s = get_strategy("limit_up_cluster")
    bars = window_bars({0, 2, 4}, signal_vol=200.0)

    signals = s.generate_signals(bars)

    assert list(signals) == [False] * 5 + [True]


def test_limit_up_cluster_true_on_single_pair_with_only_two_boards():
    # 窗口内只有 T-1 与 T-2 两根涨停（2 连板，家数 2 < 3），靠连板命中。
    s = get_strategy("limit_up_cluster")
    bars = window_bars({3, 4}, signal_vol=200.0)

    signals = s.generate_signals(bars)

    assert bool(signals.iloc[-1]) is True
    assert list(signals.iloc[:-1]) == [False] * 5


def test_limit_up_cluster_longer_streak_also_counts():
    # 3 连板（含 T-1）：默认 streak_min_days=2 已覆盖“存在3连板”。
    s = get_strategy("limit_up_cluster")
    bars = window_bars({2, 3, 4}, signal_vol=200.0)

    assert bool(s.generate_signals(bars).iloc[-1]) is True


def test_limit_up_cluster_false_without_cluster():
    # 窗口内只有 T-1 一个涨停：无连板、家数不足。
    s = get_strategy("limit_up_cluster")
    bars = window_bars({4}, signal_vol=200.0)

    assert not s.generate_signals(bars).any()


def test_limit_up_cluster_false_when_t_minus_1_not_limit_up():
    # 窗口内 3 个涨停 + 一组 2 连板，但 T-1 不涨停 → 不命中。
    s = get_strategy("limit_up_cluster")
    bars = window_bars({0, 1, 3}, signal_vol=200.0)

    assert not s.generate_signals(bars).any()


def test_limit_up_cluster_false_when_signal_day_limit_up():
    # 信号日自己也封上涨停（T-2、T-1 连板 + T 涨停）→ 排除。
    s = get_strategy("limit_up_cluster")
    bars = window_bars({3, 4}, signal_vol=200.0)
    bars.loc[5, "up_limit"] = 10.5  # 10.5 >= 10.5 → T 涨停

    assert not s.generate_signals(bars).any()


def test_limit_up_cluster_false_when_signal_day_limit_down():
    s = get_strategy("limit_up_cluster")
    bars = window_bars({3, 4}, signal_vol=200.0)
    bars.loc[5, "down_limit"] = 10.5  # 10.5 <= 10.5 → T 跌停

    assert not s.generate_signals(bars).any()


def test_limit_up_cluster_exact_volume_boundary_passes():
    # 用户口径为 >=：成交量恰为均量 2 倍时命中。
    s = get_strategy("limit_up_cluster")
    bars = window_bars({0, 2, 4}, signal_vol=200.0)  # 均量 100 × 2 = 200

    assert bool(s.generate_signals(bars).iloc[-1]) is True


def test_limit_up_cluster_false_when_volume_below_ratio():
    s = get_strategy("limit_up_cluster")
    bars = window_bars({0, 2, 4}, signal_vol=199.9)

    assert not s.generate_signals(bars).any()


def test_limit_up_cluster_missing_up_limit_never_counts_as_limit_up():
    # up_limit 缺失的交易日不视为涨停（与 limit_up_shakeout 同口径）。
    s = get_strategy("limit_up_cluster")
    bars = window_bars({3, 4}, signal_vol=200.0)
    bars.loc[4, "up_limit"] = float("nan")  # T-1 涨停价缺失 → 不算涨停

    assert not s.generate_signals(bars).any()


def test_limit_up_cluster_streak_must_fully_fit_in_window():
    # 2 连板落在 T-6..T-5（起点在窗口之外）：家数也只有 1，不命中。
    s = get_strategy("limit_up_cluster")
    n = 7
    raw = [10.0] * n
    up = [11.0] * n
    up[0] = 10.0
    up[1] = 10.0  # 下标 0、1 = T-6、T-5，仅 T-5 落在窗口内
    up[5] = 10.0  # T-1（下标 5）涨停
    raw[6] = 10.5
    up[6] = 11.55
    vols = [100.0] * n
    vols[6] = 200.0
    bars = make_bars(raw, vols, up_limit=up)

    assert not s.generate_signals(bars).any()


def test_limit_up_cluster_streak_min_days_three_requires_triple():
    # 调紧为“存在3连板”：仅 2 连板不再命中，3 连板命中。
    # （min_limit_up_days 提到 window 上限以关闭家数条件。）
    s2 = get_strategy("limit_up_cluster", streak_min_days=3,
                      min_limit_up_days=5)
    only_pair = window_bars({3, 4}, signal_vol=200.0)
    assert not s2.generate_signals(only_pair).any()

    s3 = get_strategy("limit_up_cluster", streak_min_days=3,
                      min_limit_up_days=5)
    triple = window_bars({2, 3, 4}, signal_vol=200.0)
    assert bool(s3.generate_signals(triple).iloc[-1]) is True


def test_limit_up_cluster_needs_full_window():
    # K 线不足 window+1 根时窗口统计为 NaN，不产生信号。
    s = get_strategy("limit_up_cluster")
    raw = [10.0] * 5
    up = [10.0] * 5  # 全部涨停（前 5 根）
    vols = [100.0] * 5
    vols[4] = 200.0
    bars = make_bars(raw, vols, up_limit=up)

    assert not s.generate_signals(bars).any()


def test_limit_up_cluster_no_lookahead_on_truncated_bars():
    s = get_strategy("limit_up_cluster")
    bars = window_bars({0, 2, 4}, signal_vol=200.0)
    longer = pd.concat([bars, bars.iloc[[-1]].assign(
        trade_date="20250131", vol=50.0)], ignore_index=True)

    full = s.generate_signals(longer)
    truncated = s.generate_signals(longer.iloc[:-1].copy())

    pd.testing.assert_series_equal(full.iloc[:-1], truncated)
    assert bool(full.iloc[-2]) is True  # 原 T 仍是信号日


def test_limit_up_cluster_defaults_and_warmup():
    s = get_strategy("limit_up_cluster")
    assert s.p.window == 5
    assert s.p.streak_min_days == 2
    assert s.p.min_limit_up_days == 3
    assert s.p.vol_ratio == 2.0
    assert s.warmup_days == 6


def test_limit_up_cluster_rejects_invalid_params():
    for params in (
        {"window": 1},
        {"streak_min_days": 1},
        {"streak_min_days": 6},          # 超出 window
        {"min_limit_up_days": 0},
        {"min_limit_up_days": 6},        # 超出 window
        {"vol_ratio": 0.0},
        {"vol_ratio": -1.0},
    ):
        with pytest.raises(ValidationError):
            get_strategy("limit_up_cluster", **params)
