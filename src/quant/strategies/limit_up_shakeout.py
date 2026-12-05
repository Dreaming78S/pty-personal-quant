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


def _consecutive_event_sequence(market: pd.DataFrame,
                                event: pd.Series) -> pd.Series:
    """按交易日历计算连续事件天数；停牌/缺行/断板后从 1 重新开始。

    与 engine.limits._streak_series 同口径：用全市场交易日作为日历，
    相邻两行必须是相邻交易日才算延续。
    """
    if market.empty:
        return pd.Series(dtype="int64", index=market.index)
    dates = sorted(market["trade_date"].astype(str).unique())
    rank_of = {d: i for i, d in enumerate(dates)}
    work = pd.DataFrame({
        "ts_code": market["ts_code"].astype(str).to_numpy(),
        "rank": market["trade_date"].astype(str).map(rank_of).to_numpy(),
        "event": event.to_numpy(dtype=bool),
    }, index=market.index)
    work = work.sort_values(["ts_code", "rank"], kind="stable")

    grouped = work.groupby("ts_code", sort=False)
    prev_event = grouped["event"].shift(1).fillna(False).astype(bool)
    prev_rank = grouped["rank"].shift(1)
    continued = (work["event"] & prev_event
                 & (work["rank"] == prev_rank + 1))
    work["segment"] = (work["event"] & ~continued).groupby(
        work["ts_code"], sort=False).cumsum()
    streak = work.groupby(["ts_code", "segment"], sort=False)["event"].cumsum()
    return streak.sort_index().reindex(market.index).fillna(0).astype(int)


def _consecutive_by_rows(event: pd.Series) -> pd.Series:
    """没有交易日历时的兜底：只按当前股票的相邻行计算连续天数。"""
    values = []
    run = 0
    for flag in event.fillna(False).astype(bool):
        run = run + 1 if flag else 0
        values.append(run)
    return pd.Series(values, index=event.index, dtype="int64")


@register_strategy("limit_up_shakeout")
class LimitUpShakeout(Strategy):
    """昨日涨停、今日放量收阴但收盘不破昨收（洗盘回踩）。"""

    Params = LimitUpShakeoutParams
    hit_rank_column = "signal_day_amt"

    def __init__(self, **params):
        super().__init__(**params)
        # 信号本身只需 3 根 K 线；命中明细要算 MA24，多留一天暖机。
        self.warmup_days = 25

    def _limit_up_mask(self, bars: pd.DataFrame) -> pd.Series:
        """按交易所精确涨停价判定：raw_close >= stk_limit.up_limit。

        不使用 9.5% 涨幅阈值；up_limit 缺失的交易日不视为涨停。
        """
        raw_close = _numeric(bars, "raw_close", bars["close"])
        up_limit = _numeric(bars, "up_limit")
        return ((up_limit > 0)
                & (raw_close >= up_limit - 1e-9)).fillna(False)

    def prepare(self, market: pd.DataFrame) -> pd.DataFrame:
        """预计算涨停标记与连板数，供 hit_details 使用。"""
        market = market.copy()
        market["trade_date"] = market["trade_date"].astype(str)
        limit_up = self._limit_up_mask(market)
        market["_limit_up_flag"] = limit_up
        market["_limit_up_board_seq"] = _consecutive_event_sequence(
            market, limit_up)
        return market

    def generate_signals(self, bars: pd.DataFrame) -> pd.Series:
        p = self.p
        if "_limit_up_flag" in bars.columns:
            limit_up = bars["_limit_up_flag"].astype(bool)
        else:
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

        ma5 = close.rolling(5).mean()
        ma10 = close.rolling(10).mean()
        ma24 = close.rolling(24).mean()
        ma5_turn_up = (ma5 > ma5.shift(1)).fillna(False).astype(int)
        ma10_turn_up = (ma10 > ma10.shift(1)).fillna(False).astype(int)
        ma24_turn_up = (ma24 > ma24.shift(1)).fillna(False).astype(int)

        if "_limit_up_board_seq" in bars.columns:
            board_seq = pd.to_numeric(
                bars["_limit_up_board_seq"], errors="coerce")
        else:
            board_seq = _consecutive_by_rows(self._limit_up_mask(bars))
        limit_up_board_seq = board_seq.shift(1).fillna(0).astype(int)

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
            "ma5": ma5,
            "ma5_turn_up": ma5_turn_up,
            "ma10": ma10,
            "ma10_turn_up": ma10_turn_up,
            "ma24": ma24,
            "ma24_turn_up": ma24_turn_up,
            "limit_up_day_amt": limit_up_day_amt,
            "limit_up_day_turnover_rate": limit_up_day_turnover,
            "limit_up_day_body_gain_pct": limit_up_day_body_gain_pct,
            "limit_up_board_seq": limit_up_board_seq,
            "volume_ratio": volume_ratio,
            "amount_ratio": amount_ratio,
            "low_break_pre_close_pct": low_break_pre_close_pct,
        }, index=bars.index)
