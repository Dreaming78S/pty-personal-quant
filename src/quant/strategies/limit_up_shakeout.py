from __future__ import annotations

import numpy as np
import pandas as pd
from pydantic import BaseModel

from quant.strategies.base import Strategy, register_strategy


class LimitUpShakeoutParams(BaseModel):
    vol_ratio: float = 2.0


def _numeric(bars: pd.DataFrame, column: str,
             fallback: pd.Series | None = None) -> pd.Series:
    if column in bars.columns:
        return pd.to_numeric(bars[column], errors="coerce")
    if fallback is not None:
        return fallback
    return pd.Series(np.nan, index=bars.index, dtype="float64")


@register_strategy("limit_up_shakeout")
class LimitUpShakeout(Strategy):
    """昨日涨停、今日放量收阴但收盘不破昨收（洗盘回踩）。"""

    Params = LimitUpShakeoutParams
    hit_rank_column = "signal_day_amt"

    def __init__(self, **params):
        super().__init__(**params)
        # 信号与命中明细都只需要 T-1 与 T 两根 K 线，留一根余量。
        self.warmup_days = 3

    def _limit_up_mask(self, bars: pd.DataFrame) -> pd.Series:
        """按交易所精确涨停价判定：raw_close >= stk_limit.up_limit。

        不使用 9.5% 涨幅阈值；up_limit 缺失的交易日不视为涨停。
        """
        raw_close = _numeric(bars, "raw_close", bars["close"])
        up_limit = _numeric(bars, "up_limit")
        return ((up_limit > 0)
                & (raw_close >= up_limit - 1e-9)).fillna(False)

    def generate_signals(self, bars: pd.DataFrame) -> pd.Series:
        p = self.p
        limit_up = self._limit_up_mask(bars)
        close, open_ = bars["close"], bars["open"]
        vol = bars["vol"]

        # 对比交易所除权后的昨收，避免除权日漏掉或误判涨停。
        limit_up_prev = limit_up.shift(1).fillna(False).astype(bool)
        bearish = close < open_
        heavy = vol > p.vol_ratio * vol.shift(1)
        # 支撑看收盘而非最低价：盘中允许跌破昨收，收盘守住即可。
        support = close >= close.shift(1)

        return (limit_up_prev & bearish & heavy & support).fillna(False)

    def hit_details(self, bars: pd.DataFrame,
                    signal: pd.Series) -> pd.DataFrame:
        close = _numeric(bars, "close")
        open_ = _numeric(bars, "open")
        raw_close = _numeric(bars, "raw_close", close)
        raw_open = _numeric(bars, "raw_open", open_)
        raw_pre_close = _numeric(
            bars, "raw_pre_close",
            _numeric(bars, "pre_close", raw_close.shift(1)))
        raw_low = _numeric(bars, "raw_low", _numeric(bars, "low"))
        vol = _numeric(bars, "vol")
        amount = _numeric(bars, "amount")
        turnover = _numeric(bars, "turnover_rate")
        circ_mv = _numeric(bars, "circ_mv")

        # 成交额统一从千元换算为亿元。
        signal_day_amt = amount / 100000.0
        limit_up_day_amt = signal_day_amt.shift(1)
        limit_up_day_turnover = turnover.shift(1)

        # 百分比字段统一按百分数存储：5.0 表示 5%。
        with np.errstate(invalid="ignore", divide="ignore"):
            retreat = (open_ - close) / open_ * 100.0
        close_retreat_pct = retreat.where(close < open_, 0.0)
        close_retreat_pct = close_retreat_pct.where(open_ > 0)

        change_pct = (raw_close / raw_pre_close - 1.0) * 100.0
        high_open_pct = (raw_open / raw_pre_close - 1.0) * 100.0

        limit_up_day_body_gain_pct = (
            (close.shift(1) / open_.shift(1) - 1.0) * 100.0)

        # 量比/额比：成交量与成交额分别相对涨停日。
        volume_ratio = vol / vol.shift(1)
        amount_ratio = signal_day_amt / limit_up_day_amt

        # 用信号日的交易所除权后昨收，而不是 T-1 的 raw_close：
        # 除权日两者不同，直接拿 T-1 raw_close 会把除权缺口算成“刺破”。
        prev_raw_close = raw_pre_close
        low_break = (prev_raw_close - raw_low) / prev_raw_close * 100.0
        low_break_pre_close_pct = low_break.where(
            raw_low < prev_raw_close, 0.0)
        low_break_pre_close_pct = low_break_pre_close_pct.where(
            prev_raw_close > 0)

        market_capitalization = circ_mv / 10000.0

        return pd.DataFrame({
            "market_capitalization": market_capitalization,
            "close_retreat_pct": close_retreat_pct,
            "change_pct": change_pct,
            "high_open_pct": high_open_pct,
            "turnover_rate": turnover,
            "signal_day_amt": signal_day_amt,
            "limit_up_day_amt": limit_up_day_amt,
            "limit_up_day_turnover_rate": limit_up_day_turnover,
            "limit_up_day_body_gain_pct": limit_up_day_body_gain_pct,
            "volume_ratio": volume_ratio,
            "amount_ratio": amount_ratio,
            "low_break_pre_close_pct": low_break_pre_close_pct,
        }, index=bars.index)
