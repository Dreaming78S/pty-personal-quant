from __future__ import annotations

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view
from pydantic import BaseModel, model_validator

from quant.strategies.base import Strategy, register_strategy

# 沪深主板涨停幅度的兜底值；优先使用 stk_limit.up_limit 精确价。
_MAIN_BOARD_LIMIT_PCT = 0.095


class LimitUpPullbackParams(BaseModel):
    """涨停回马枪参数（百分比参数使用小数：0.30 = 30%）。"""

    limit_up_lookback_days: int = 15
    limit_up_day_volume_ratio_threshold: float = 1.5
    pullback_range_max: float = 0.30
    volume_shrinkage_ratio_threshold: float = 0.5
    support_ratio_threshold: float = 0.85
    resistance_ratio_threshold: float = 1.15
    selection_day_rise_threshold: float = 0.02
    selection_day_volume_ratio_threshold: float = 1.5
    enable_over_ma5: bool = False

    @model_validator(mode="after")
    def _validate_ranges(self):
        if self.limit_up_lookback_days < 1:
            raise ValueError("limit_up_lookback_days 必须 >= 1")
        if self.limit_up_day_volume_ratio_threshold < 0:
            raise ValueError("limit_up_day_volume_ratio_threshold 必须 >= 0")
        if self.pullback_range_max < 0:
            raise ValueError("pullback_range_max 必须 >= 0")
        if self.volume_shrinkage_ratio_threshold < 0:
            raise ValueError("volume_shrinkage_ratio_threshold 必须 >= 0")
        if self.support_ratio_threshold < 0:
            raise ValueError("support_ratio_threshold 必须 >= 0")
        if self.resistance_ratio_threshold < 0:
            raise ValueError("resistance_ratio_threshold 必须 >= 0")
        if self.support_ratio_threshold > self.resistance_ratio_threshold:
            raise ValueError("support_ratio_threshold 不能大于 resistance_ratio_threshold")
        if self.selection_day_rise_threshold < 0:
            raise ValueError("selection_day_rise_threshold 必须 >= 0")
        if self.selection_day_volume_ratio_threshold < 0:
            raise ValueError("selection_day_volume_ratio_threshold 必须 >= 0")
        return self


@register_strategy("limit_up_pullback")
class LimitUpPullback(Strategy):
    """涨停后回调企稳，今日放量上涨的“回马枪”形态。

    回调窗口 = 涨停日的次日 .. 今日（含今日，不含涨停日）。
    找到的“涨停”是最近一根同时满足放量条件的涨停；如果最近一根涨停
    不满足放量条件，会继续向更早的涨停寻找（对应“至少有一根”口径）。
    """

    Params = LimitUpPullbackParams
    hit_rank_column = "selection_day_volume_ratio"

    def __init__(self, **params):
        super().__init__(**params)
        # 需要回看 limit_up_lookback_days 天，且涨停日量比还要再回看 5 天。
        self.warmup_days = max(self.p.limit_up_lookback_days + 5, 5) + 1
        self._scan_cache: tuple[
            pd.DataFrame, tuple[pd.Series, pd.DataFrame]
        ] | None = None

    def _limit_up_mask(self, bars: pd.DataFrame) -> pd.Series:
        """优先用 stk_limit.up_limit 精确判定；缺失时回落到主板 9.5%。"""
        raw_close = pd.to_numeric(bars["raw_close"], errors="coerce")
        raw_pre_close = pd.to_numeric(bars["raw_pre_close"], errors="coerce")
        fallback = raw_close >= raw_pre_close * (1.0 + _MAIN_BOARD_LIMIT_PCT)
        if "up_limit" not in bars.columns:
            return fallback.fillna(False)
        up_limit = pd.to_numeric(bars["up_limit"], errors="coerce")
        exact = raw_close >= up_limit - 1e-9
        return exact.where(up_limit.notna(), fallback).fillna(False)

    def _window_extremes(self, values: np.ndarray,
                         fill: float, fn) -> np.ndarray:
        """返回 shape=(n, lookback) 的窗口累计极值矩阵。

        第 t 行是 t-lookback+1..t 的值；``fn`` 从右往左累计后，第
        ``lookback-k`` 列即“以 t 结尾、长度 k”的窗口极值。
        """
        lookback = self.p.limit_up_lookback_days
        padded = np.concatenate([np.full(lookback - 1, fill), values])
        windows = sliding_window_view(padded, lookback)
        return fn(windows[:, ::-1], axis=1)[:, ::-1]

    def _scan(self, bars: pd.DataFrame) -> tuple[pd.Series, pd.DataFrame]:
        # compute_signals_with_details 会先调 generate_signals 再调
        # hit_details（同一只股票的同一个 bars），缓存避免重复扫描。
        cached = self._scan_cache
        if cached is not None and cached[0] is bars:
            return cached[1]
        result = self._scan_uncached(bars)
        self._scan_cache = (bars, result)
        return result

    def _scan_uncached(
            self, bars: pd.DataFrame) -> tuple[pd.Series, pd.DataFrame]:
        p = self.p
        close = pd.to_numeric(bars["close"], errors="coerce").to_numpy(float)
        high = pd.to_numeric(bars["high"], errors="coerce").to_numpy(float)
        low = pd.to_numeric(bars["low"], errors="coerce").to_numpy(float)
        vol = pd.to_numeric(bars["vol"], errors="coerce").to_numpy(float)
        n = len(close)

        prev_close = np.r_[np.nan, close[:-1]]
        vol_base = (pd.Series(vol).shift(1).rolling(5).mean()
                    .to_numpy(float))
        selection_day_rise = close / prev_close - 1.0
        selection_day_volume_ratio = vol / vol_base
        ma5 = pd.Series(close).rolling(5).mean().to_numpy(float)
        over_ma5 = close > ma5

        select_ok = (
            (prev_close > 0) & (vol_base > 0)
            # 浮点容差：10.20/10.00-1 会算出 2.0000000000000018，
            # 不能把“正好 2%”误判成严格大于 2%。
            & (selection_day_rise
               > p.selection_day_rise_threshold + 1e-9)
            & (selection_day_volume_ratio
               >= p.selection_day_volume_ratio_threshold)
        )
        if p.enable_over_ma5:
            select_ok = select_ok & over_ma5

        limit_up = self._limit_up_mask(bars).to_numpy(bool)
        limit_up_volume_ratio = vol / vol_base

        # 窗口极值一次算好，循环里按 k 取列，避免每只股票做 O(k) 次 rolling。
        lookback = p.limit_up_lookback_days
        win_high = self._window_extremes(high, -np.inf, np.maximum.accumulate)
        win_low = self._window_extremes(low, np.inf, np.minimum.accumulate)
        win_close_max = self._window_extremes(
            close, -np.inf, np.maximum.accumulate)
        win_close_min = self._window_extremes(
            close, np.inf, np.minimum.accumulate)
        win_vol_min = self._window_extremes(vol, np.inf, np.minimum.accumulate)

        signal = np.zeros(n, dtype=bool)
        anchor = np.full(n, -1, dtype=np.int64)
        limit_up_volume_out = np.full(n, np.nan, dtype=float)
        pullback_range_out = np.full(n, np.nan, dtype=float)

        for k in range(1, min(lookback, n - 1) + 1):
            idx = np.arange(k, n)
            lu_ok = (
                limit_up[idx - k]
                & (close[idx - k] > 0)
                & (vol[idx - k] > 0)
                & (limit_up_volume_ratio[idx - k]
                   >= p.limit_up_day_volume_ratio_threshold)
            )

            col = lookback - k
            hi = win_high[idx, col]
            lo = win_low[idx, col]
            cmin = win_close_min[idx, col]
            cmax = win_close_max[idx, col]
            vmin = win_vol_min[idx, col]
            lu_close = close[idx - k]
            lu_volume = vol[idx - k]

            with np.errstate(invalid="ignore", divide="ignore"):
                pullback_range = (hi - lo) / hi
            cond = (
                lu_ok
                & (pullback_range <= p.pullback_range_max)
                & (cmin >= lu_close * p.support_ratio_threshold)
                & (cmax <= lu_close * p.resistance_ratio_threshold)
                & (cmin < lu_close)
                & (vmin <= lu_volume * p.volume_shrinkage_ratio_threshold)
                & select_ok[idx]
            )
            new = cond & ~signal[idx]
            picked = idx[new]
            signal[picked] = True
            anchor[picked] = k
            limit_up_volume_out[picked] = limit_up_volume_ratio[picked - k]
            pullback_range_out[picked] = pullback_range[new]

        if "circ_mv" in bars.columns:
            market_capitalization = (
                pd.to_numeric(bars["circ_mv"], errors="coerce")
                .to_numpy(float) / 10000.0)
        else:
            market_capitalization = np.full(n, np.nan, dtype=float)

        details = pd.DataFrame({
            "trading_days_since_limit_up": pd.Series(
                anchor, index=bars.index).replace(-1, pd.NA).astype("Int64"),
            "limit_up_day_volume_ratio": limit_up_volume_out,
            "selection_day_rise": selection_day_rise * 100.0,
            "selection_day_volume_ratio": selection_day_volume_ratio,
            "is_over_ma5": np.where(over_ma5, "是", "否"),
            "market_capitalization": market_capitalization,
            "pullback_range": pullback_range_out,
        }, index=bars.index)
        return pd.Series(signal, index=bars.index), details

    def generate_signals(self, bars: pd.DataFrame) -> pd.Series:
        return self._scan(bars)[0]

    def rank(self, bars: pd.DataFrame) -> pd.Series | None:
        vol = pd.to_numeric(bars["vol"], errors="coerce")
        return vol / vol.shift(1).rolling(5).mean()

    def hit_details(self, bars: pd.DataFrame,
                    signal: pd.Series) -> pd.DataFrame:
        return self._scan(bars)[1]
