from __future__ import annotations

import numpy as np
import pandas as pd
from pydantic import BaseModel, model_validator

from quant.strategies.base import Strategy, register_strategy


class ResistanceBreakoutParams(BaseModel):
    """阻力位突破参数。

    平台窗口为信号日 T 之前的 lookback_days 个交易日（不含 T）；
    所有百分比参数均使用百分数口径：25.0 = 25%，5.0 = 5%。
    """

    lookback_days: int = 70
    min_peak_days: int = 10
    max_range_pct: float = 25.0
    breakout_ratio: float = 0.0
    min_change_pct: float = 5.0
    volume_ratio: float = 1.8
    volume_ma_period: int = 5
    enable_ma_bullish: bool = False
    ma_short_period: int = 5
    ma_mid_period: int = 10
    ma_long_period: int = 20

    @model_validator(mode="after")
    def _validate_thresholds(self):
        if self.lookback_days < 2:
            raise ValueError("lookback_days 必须 >= 2")
        if self.min_peak_days < 0:
            raise ValueError("min_peak_days 必须 >= 0")
        if self.min_peak_days > self.lookback_days:
            raise ValueError("min_peak_days 不能大于 lookback_days")
        if self.max_range_pct < 0:
            raise ValueError("max_range_pct 必须 >= 0")
        if self.breakout_ratio <= -1.0:
            raise ValueError("breakout_ratio 必须 > -1")
        if self.min_change_pct < 0:
            raise ValueError("min_change_pct 必须 >= 0")
        if self.volume_ratio < 0:
            raise ValueError("volume_ratio 必须 >= 0")
        if self.volume_ma_period < 1:
            raise ValueError("volume_ma_period 必须 >= 1")
        if self.enable_ma_bullish and not (
                0 < self.ma_short_period < self.ma_mid_period < self.ma_long_period):
            raise ValueError(
                "启用均线过滤时需满足 0 < ma_short_period < ma_mid_period "
                "< ma_long_period")
        return self


@register_strategy("resistance_breakout")
class ResistanceBreakout(Strategy):
    """前 N 日窄幅平台后，今日放量长阳突破平台高点。

    信号日 T 的全部条件：
    1. 平台窗口 = T-lookback_days .. T-1，平台振幅
       (平台最高 - 平台最低) / 平台最低 <= max_range_pct；
    2. 平台最高点“陈旧”：最近 min_peak_days-1 个交易日内没有出现平台最高价
       （等价于平台高点距今 >= min_peak_days，对并列高点更严格）；
    3. 今日收盘 >= 平台最高 * (1 + breakout_ratio)；
    4. 今日涨幅 > min_change_pct；
    5. 今日成交量 >= 前 volume_ma_period 日均量 * volume_ratio；
    6. 可选：MA短 > MA中 > MA长。

    价格/成交量只用 trade_date 及之前的数据，无未来函数。
    """

    Params = ResistanceBreakoutParams
    hit_rank_column = "change_pct"

    def __init__(self, **params):
        super().__init__(**params)
        extra = self.p.ma_long_period if self.p.enable_ma_bullish else 0
        self.warmup_days = max(
            self.p.lookback_days, self.p.volume_ma_period, extra) + 1

    def generate_signals(self, bars: pd.DataFrame) -> pd.Series:
        p = self.p
        high, low = bars["high"], bars["low"]
        close, vol = bars["close"], bars["vol"]

        # 平台窗口不含今日：先 shift(1)，再滚动。
        prev_high = high.shift(1)
        prev_low = low.shift(1)
        win_high = prev_high.rolling(p.lookback_days).max()
        win_low = prev_low.rolling(p.lookback_days).min()

        # 平台振幅；max_range_pct=0 表示关闭该条件。
        range_pct = (win_high - win_low) / win_low * 100.0
        range_ok = (range_pct <= p.max_range_pct) if p.max_range_pct > 0 else True

        # 平台最高点必须至少 min_peak_days 个交易日前。
        # 最近 min_peak_days-1 天不含平台最高价 <=> 高点距今 >= min_peak_days。
        if p.min_peak_days > 1:
            recent_high = prev_high.rolling(p.min_peak_days - 1).max()
            peak_old = recent_high < win_high
        else:
            peak_old = True

        breakout = close >= win_high * (1.0 + p.breakout_ratio)

        prev_close = close.shift(1)
        change_pct = (close / prev_close - 1.0) * 100.0
        # 浮点容差：10.30/10.00-1 会算出 3.0000000000000027，
        # 不能把“正好 3%”误判成严格大于 3%。
        strong = (prev_close > 0) & (change_pct > p.min_change_pct + 1e-9)

        vol_base = vol.shift(1).rolling(p.volume_ma_period).mean()
        volume_ok = (vol_base > 0) & (vol >= vol_base * p.volume_ratio)

        valid_platform = (win_high > 0) & (win_low > 0)
        signal = (valid_platform & breakout & range_ok & peak_old
                  & strong & volume_ok)

        if p.enable_ma_bullish:
            ma_short = close.rolling(p.ma_short_period).mean()
            ma_mid = close.rolling(p.ma_mid_period).mean()
            ma_long = close.rolling(p.ma_long_period).mean()
            signal = signal & (ma_short > ma_mid) & (ma_mid > ma_long)

        return signal.fillna(False)

    def rank(self, bars: pd.DataFrame) -> pd.Series | None:
        """以信号日涨幅作为排序分；命中表 rank 也按 change_pct 降序。"""
        return (bars["close"] / bars["close"].shift(1) - 1.0) * 100.0

    def hit_details(self, bars: pd.DataFrame,
                    signal: pd.Series) -> pd.DataFrame:
        """命中表专用明细：峰值年龄 / 振幅 / 涨幅 / 量比 / 多头排列 / 流通市值。"""
        p = self.p
        high, low = bars["high"], bars["low"]
        close, vol = bars["close"], bars["vol"]

        prev_high = high.shift(1)
        prev_low = low.shift(1)
        win_high = prev_high.rolling(p.lookback_days).max()
        win_low = prev_low.rolling(p.lookback_days).min()

        range_pct = (win_high - win_low) / win_low * 100.0
        change_pct = (close / close.shift(1) - 1.0) * 100.0
        volume_ratio = vol / vol.shift(1).rolling(p.volume_ma_period).mean()

        ma_short = close.rolling(p.ma_short_period).mean()
        ma_mid = close.rolling(p.ma_mid_period).mean()
        ma_long = close.rolling(p.ma_long_period).mean()
        is_ma_bullish = (ma_short > ma_mid) & (ma_mid > ma_long)

        if "circ_mv" in bars.columns:
            market_cap = (pd.to_numeric(bars["circ_mv"], errors="coerce")
                          / 10000.0)
        else:
            market_cap = pd.Series(np.nan, index=bars.index)

        # peak_days 只对命中行计算：最近一次平台最高价距今天数。
        peak_days = pd.Series(pd.NA, index=bars.index, dtype="Int64")
        highs = high.to_numpy(dtype=float)
        flags = signal.to_numpy(dtype=bool)
        for i in np.flatnonzero(flags):
            start = max(0, i - p.lookback_days)
            window = highs[start:i]
            if len(window) < p.lookback_days:
                continue
            win = float(window.max())
            for k in range(1, p.lookback_days + 1):
                if highs[i - k] == win:
                    peak_days.iat[i] = k
                    break

        return pd.DataFrame({
            "peak_days": peak_days,
            "range_pct": range_pct,
            "change_pct": change_pct,
            "volume_ratio": volume_ratio,
            "is_ma_bullish": is_ma_bullish.fillna(False).map(
                {True: "是", False: "否"}),
            "market_cap": market_cap,
        }, index=bars.index)
