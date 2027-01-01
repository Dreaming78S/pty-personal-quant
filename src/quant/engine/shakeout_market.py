"""涨停洗盘实盘卡的盘后市场观察。只读信号日及之前的行情，不参与分组。"""
from __future__ import annotations

import logging
from math import isclose, isfinite

import numpy as np
import pandas as pd

from quant.data import db
from quant.data.ingest import CSI_2000

logger = logging.getLogger(__name__)
WINDOW = 20
INDEXES = ("000001.SH", "000852.SH", CSI_2000)


def _window(target: str, dates: list[str]) -> list[str]:
    return [day for day in dates if day < target][-(WINDOW - 1):] + [target]


def _index_moves(indexes: pd.DataFrame, dates: list[str]) -> pd.DataFrame:
    if indexes.empty:
        return pd.DataFrame(index=dates, columns=INDEXES, dtype=float)
    frame = indexes.loc[indexes.trade_date.isin(dates) & indexes.ts_code.isin(INDEXES)]
    close = pd.to_numeric(frame.close, errors="coerce")
    prev = pd.to_numeric(frame.pre_close, errors="coerce")
    moves = (close / prev.where(prev > 0) - 1).where(close > 0)
    # 用交易日历对齐，窗口中间缺行情不能用更早的一天替补。
    return (frame.assign(move=moves).pivot(index="trade_date", columns="ts_code", values="move")
            .reindex(index=dates, columns=INDEXES).replace([np.inf, -np.inf], np.nan))


def _breadth(stocks: pd.DataFrame, target: str) -> tuple[int, int]:
    if stocks.empty:
        return 0, 0
    change = pd.to_numeric(stocks.pct_chg, errors="coerce")
    valid = (stocks.trade_date.eq(target) & stocks.ts_code.str.startswith(("00", "60"))
             & pd.to_numeric(stocks.vol, errors="coerce").gt(0) & np.isfinite(change))
    return int((valid & change.gt(0)).sum()), int(valid.sum())


def _pct(value: float, *, signed: bool = False, boundary: float | None = None) -> str:
    if not isfinite(value):
        return "暂无"
    if boundary is not None and round(value * 100, 2) == boundary * 100:
        # 例如 29.999% 不能显示成已经达到 30%。
        if not isclose(value, boundary, abs_tol=1e-12, rel_tol=0):
            return ("低于" if value < boundary else "高于") + f"{boundary:.0%}"
    return f"{value:+.2%}" if signed else f"{value:.2%}"


def format_market(target: str, dates: list[str], indexes: pd.DataFrame,
                  stocks: pd.DataFrame) -> str:
    days = _window(target, dates)
    moves = _index_moves(indexes, days)
    sh, small, micro = moves.loc[target]
    vol = moves["000852.SH"].std(ddof=1, skipna=False) if len(days) == WINDOW else np.nan
    up, count = _breadth(stocks, target)
    breadth = up / count if count else np.nan
    # 使用未舍入的比例判断；仅消除 99 / 100 - 1 等计算的机器误差。
    falling = small <= -.01 or isclose(small, -.01, abs_tol=1e-12, rel_tol=0)
    narrow = count > 0 and up * 10 < count * 3
    volatile = vol >= .02 or isclose(vol, .02, abs_tol=1e-12, rel_tol=0)
    lines = [
        f"**大盘环境 · {target[:4]}-{target[4:6]}-{target[6:]}**",
        f"上证 {_pct(sh, signed=True)}　中证1000 {_pct(small, signed=True, boundary=-.01)}"
        f"　中证2000 {_pct(micro, signed=True)}",
        f"主板上涨占比 **{_pct(breadth, boundary=.3)}**" + (f"（{up}/{count} 家）" if count else ""),
        f"中证1000 近 20 日波动率 **{_pct(vol, boundary=.02)}**",
    ]
    if falling or narrow:
        alerts = []
        if falling:
            alerts.append("中证1000跌幅 ≥1%")
        if narrow:
            alerts.append("主板上涨不足三成")
        combined = falling and narrow and isfinite(vol) and not volatile
        label = "组合风险" if combined else "风险观察"
        lines.append(f"🟠 **{label}**　" + "、".join(alerts) + ("，且波动率低于 2%" if combined else ""))
    if volatile:
        lines.append("🔵 **高波动**　近 20 日波动率 ≥2%，历史笔均收益较高")
    if not all(map(isfinite, (small, breadth, vol))):
        lines.append("观察指标不全，仅提示可核验的条件")
    elif not (falling or narrow or volatile):
        lines.append("三项观察条件均未触发")
    lines.append("仅供观察，不改变 A/B 组名单、仓位和买卖规则。")
    return "\n".join(lines)


def market_section(target: str, dates: list[str]) -> str:
    """大盘区块独立降级，指数或主板数据读取失败时不影响原实盘计划。"""
    days = _window(target, dates)
    try:
        indexes = db.read_df(
            "SELECT ts_code, trade_date, close, pre_close FROM index_daily "
            "WHERE ts_code IN (%s, %s, %s) AND trade_date BETWEEN %s AND %s",
            (*INDEXES, days[0], target),
        )
    except Exception:
        logger.warning("实盘卡指数行情读取失败 %s", target, exc_info=True)
        indexes = pd.DataFrame()
    try:
        stocks = db.read_df(
            "SELECT ts_code, trade_date, vol, pct_chg FROM daily "
            "WHERE trade_date=%s AND LEFT(ts_code, 2) IN ('00', '60') "
            "AND vol>0 AND pct_chg IS NOT NULL", (target,),
        )
    except Exception:
        logger.warning("实盘卡主板行情读取失败 %s", target, exc_info=True)
        stocks = pd.DataFrame()
    return format_market(target, days, indexes, stocks)
