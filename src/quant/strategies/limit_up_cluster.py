from __future__ import annotations

import pandas as pd
from pydantic import BaseModel, model_validator

from quant.strategies.base import Strategy, register_strategy


def _numeric(bars: pd.DataFrame, column: str,
             fallback: pd.Series | None = None) -> pd.Series:
    if column in bars.columns:
        return pd.to_numeric(bars[column], errors="coerce")
    if fallback is not None:
        return fallback
    return pd.Series(float("nan"), index=bars.index, dtype="float64")


class LimitUpClusterParams(BaseModel):
    """涨停集群参数（window 同时用于集群判定与均量基准）。"""

    window: int = 5
    streak_min_days: int = 2
    min_limit_up_days: int = 3
    vol_ratio: float = 2.0

    @model_validator(mode="after")
    def _validate_ranges(self):
        if self.window < 2:
            raise ValueError("window 必须 >= 2（至少要能容纳一个 2 连板）")
        if not 2 <= self.streak_min_days <= self.window:
            raise ValueError("streak_min_days 必须在 2 到 window 之间")
        if not 1 <= self.min_limit_up_days <= self.window:
            raise ValueError("min_limit_up_days 必须在 1 到 window 之间")
        if self.vol_ratio <= 0:
            raise ValueError("vol_ratio 必须 > 0")
        return self


@register_strategy("limit_up_cluster")
class LimitUpCluster(Strategy):
    """近 N 日涨停密集 + 昨日涨停 + 今日放量未封板的分歧形态。

    窗口 T-1..T-window 满足“存在 >= streak_min_days 连板”或
    “涨停家数 >= min_limit_up_days”之一；T 日不涨停不跌停、
    成交量 >= vol_ratio × 窗口均量；且 T-1 涨停。
    streak_min_days 默认 2 时，“存在2/3/4/5连板”四个条件必然
    等价于并集“存在 >=2 连板”（更长连板必含一个 2 连板）。
    """

    Params = LimitUpClusterParams

    def __init__(self, **params):
        super().__init__(**params)
        # 需要回看 window 根 K 线（T-1..T-window），再加 1 根余量。
        self.warmup_days = self.p.window + 1

    def _limit_up_mask(self, bars: pd.DataFrame) -> pd.Series:
        """按交易所精确涨停价判定（与 limit_up_shakeout 同口径）：
        raw_close >= stk_limit.up_limit；up_limit 缺失的交易日不视为涨停。"""
        raw_close = _numeric(bars, "raw_close", bars["close"])
        up_limit = _numeric(bars, "up_limit")
        return ((up_limit > 0)
                & (raw_close >= up_limit - 1e-9)).fillna(False)

    def _limit_down_mask(self, bars: pd.DataFrame) -> pd.Series:
        raw_close = _numeric(bars, "raw_close", bars["close"])
        down_limit = _numeric(bars, "down_limit")
        return ((down_limit > 0)
                & (raw_close <= down_limit + 1e-9)).fillna(False)

    def generate_signals(self, bars: pd.DataFrame) -> pd.Series:
        p = self.p
        w = p.window
        limit_up = self._limit_up_mask(bars)
        limit_down = self._limit_down_mask(bars)
        vol = pd.to_numeric(bars["vol"], errors="coerce")

        # 条件(4)：T-1 涨停。
        lu_prev = limit_up.shift(1).fillna(False).astype(bool)

        # 条件(1)：窗口 T-1..T-window 的涨停集群（两个子条件取并集）。
        lu = limit_up.astype("float64")
        # (1a) 窗口内存在 >= streak_min_days 的连板：
        # run_end[j] = j-1 处存在长度 L=streak_min_days、完全由涨停
        # 组成的连续段（lu[j-L..j-1] 全为涨停）。
        L = p.streak_min_days
        run_end = lu.shift(1).rolling(L, min_periods=L).min()
        # 该连续段要整体落在 T-window..T-1 内，等价于 run_end 在行
        # T-window+L-1..T（共 window-L+1 根，含 T）中出现过一次。
        streak_ok = (run_end.rolling(w - L + 1, min_periods=w - L + 1).max() > 0)
        # (1b) 窗口内涨停家数 >= min_limit_up_days。
        prev_count = lu.shift(1).rolling(w, min_periods=w).sum()
        count_ok = prev_count >= p.min_limit_up_days
        cluster = streak_ok | count_ok

        # 条件(2)：T 不涨停、不跌停（涨跌停价缺失时按未封板处理）。
        not_limit = ~(limit_up | limit_down)

        # 条件(3)：T 放量（成交量口径，非成交额；>= 为闭合边界）。
        vol_base = vol.shift(1).rolling(w, min_periods=w).mean()
        heavy = vol >= p.vol_ratio * vol_base

        return (lu_prev & cluster & not_limit & heavy).fillna(False)
