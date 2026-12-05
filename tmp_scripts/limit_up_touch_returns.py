"""按“T 日触板买入、T+1 止盈/收盘卖出”的口径计算打板策略现金收益。

策略口径
--------
1. 股票池与筛选条件沿用 ``limit_up_promotion_stats.py`` 的
   ``SampleFilters`` / ``DEFAULT_FILTERS``（流通市值、一字板、MA5/10/20、
   近 N 日涨幅）。
2. T 日只要 ``raw_high >= stk_limit.up_limit``，就按涨停价 ``up_limit``
   买入；不要求 T 日收盘封板，因此包含“炸板”样本。
3. 默认每样本投入 100,000 元，按 100 股整手向下取整；买不起 1 手则跳过。
4. T+1 卖出规则：
   - T+1 开盘 >= 止盈价：按开盘价卖出（高开直接兑现）；
   - 否则 T+1 最高 >= 止盈价：按止盈价卖出；
   - 否则 T+1 收盘卖出；
   - 若 T+1 收盘跌停无法卖出，则顺延到之后交易日开盘，直到开盘不跌停；
     超过 ``--max-delay-days`` 仍无法卖出，按最后收盘价估值。
5. 费用参考 ``tmp_scripts/limitup_shakeout_returns.py``：
   - 佣金双边，默认 0.015%，单边最低 5 元；
   - 印花税卖出 0.05%；
   - 过户费双边 0.001%；
   - 卖出滑点默认 0。

默认 ``DEFAULT_PREV_STREAK = "unlimited"``：不限制 T-1 日板数。
如果只想做“二板尝试”（T-1 日为首板），使用 ``--prev-streak 1``。

用法：
    uv run python tmp_scripts/limit_up_touch_returns.py
    uv run python tmp_scripts/limit_up_touch_returns.py --prev-streak 1
    uv run python tmp_scripts/limit_up_touch_returns.py --take-profit 0.05 --report
    uv run python tmp_scripts/limit_up_touch_returns.py --position 100000 \
        --circ-mv 20 100 --one-word exclude --ma5 above --n-days-rise 10 0.2 none
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from bisect import bisect_left
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
TMP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(TMP_DIR))
os.chdir(ROOT)

from quant.data import db  # noqa: E402
from quant.engine import loader  # noqa: E402
from quant.engine.loader import UniverseFilters  # noqa: E402

from limit_up_promotion_stats import (  # noqa: E402
    DEFAULT_FILTERS,
    MA_WINDOWS,
    SampleFilters,
    apply_filters,
    attach_t_features,
    compact_date,
    df_to_markdown,
    fmt_pct,
    fmt_rate,
    format_filter_summary,
    normalize_n_days_rise,
    resolve_cli_filters,
)

# ==============================================================================
# 默认参数
# ==============================================================================

DEFAULT_START = "20241101"
DEFAULT_END = "latest"
DEFAULT_POSITION = 100_000.0
DEFAULT_LOT_MODE = "floor"
DEFAULT_TAKE_PROFIT = 0.05
DEFAULT_MAX_DELAY_DAYS = 10

# T-1 日板数限制："unlimited" 表示不限；0=前一日没有涨停；1=前一日首板（T 日打二板）……
DEFAULT_PREV_STREAK: int | str = 1

DEFAULT_GENERATE_REPORT = True

DEFAULT_COMMISSION = 0.00015
DEFAULT_MIN_COMMISSION = 5.0
DEFAULT_STAMP = 0.0005
DEFAULT_TRANSFER = 0.00001
DEFAULT_SLIPPAGE = 0.0

EPS = 1e-6

TRADE_COLUMNS = [
    "trade_date",
    "next_date",
    "ts_code",
    "name",
    "industry",
    "prev_streak",
    "sealed",
    "is_one_word",
    "t_open",
    "t_high",
    "t_low",
    "t_close",
    "limit_price",
    "t_close_ret",
    "t_adj",
    "next_adj",
    "circ_mv_yi",
    "ma5",
    "ma10",
    "ma20",
    "rise_ret",
    "buy_price",
    "target_price",
    "lots",
    "shares",
    "buy_amount",
    "buy_fee",
    "next_open",
    "next_high",
    "next_close",
    "sell_date",
    "sell_reason",
    "sell_price",
    "sell_value",
    "sell_amount",
    "sell_fee",
    "sell_return",
    "total_fee",
    "net_pnl",
    "net_return",
    "gross_return",
    "hold_days",
    "target_hit",
    "t1_open_ret",
    "t1_close_ret",
    "t1_high_ret",
]


# ==============================================================================
# 参数与数据
# ==============================================================================


def normalize_prev_streak(value: int | str | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"", "unlimited", "none", "all"}:
            return None
        try:
            value = int(text)
        except ValueError as exc:
            raise ValueError(
                f"--prev-streak 必须是整数或 unlimited（当前：{value!r}）"
            ) from exc
    value = int(value)
    if value < 0:
        raise ValueError("--prev-streak 不能小于 0")
    return value


def resolve_end_date(value: str) -> str:
    if str(value).strip().lower() in {"", "latest", "none"}:
        max_date = db.scalar("SELECT MAX(trade_date) FROM limit_up_daily")
        if not max_date:
            raise SystemExit("limit_up_daily 为空，请先执行 quant limit update")
        return str(max_date)
    return compact_date(value, "--end")


def load_prev_events(start: str, end: str) -> pd.DataFrame:
    df = db.read_df(
        """
        SELECT ts_code, trade_date, streak
        FROM limit_up_daily
        WHERE trade_date BETWEEN %s AND %s
        """,
        (start, end),
    )
    if df.empty:
        return pd.DataFrame(columns=["ts_code", "prev_date", "prev_streak"])
    df["trade_date"] = df["trade_date"].astype(str)
    df["ts_code"] = df["ts_code"].astype(str)
    df["streak"] = pd.to_numeric(df["streak"], errors="coerce").fillna(0).astype(int)
    return df.rename(columns={"trade_date": "prev_date", "streak": "prev_streak"})


def build_touched_samples(
    market: pd.DataFrame,
    calendar: list[str],
    start: str,
    end: str,
    filters: SampleFilters,
    prev_streak_filter: int | None,
) -> tuple[pd.DataFrame, list[tuple[str, int]], int]:
    """构造 T 日触板样本，并应用与 promotion 脚本相同的筛选。"""
    pos = {d: i for i, d in enumerate(calendar)}
    for col in (
        "raw_open",
        "raw_high",
        "raw_low",
        "raw_close",
        "up_limit",
        "down_limit",
        "adj_factor",
        "circ_mv",
    ):
        if col in market.columns:
            market[col] = pd.to_numeric(market[col], errors="coerce")

    main_mask = (
        market["ts_code"]
        .astype(str)
        .str.split(".")
        .str[0]
        .str.match(r"^(60|00)\d{4}$")
        .fillna(False)
    )
    eligible = (
        loader.eligibility_mask(
            market,
            UniverseFilters(
                exclude_st=True,
                min_list_days=60,
                exclude_suspended=True,
                allowed_boards=("main",),
            ),
        )
        & main_mask
    )

    touched = (
        eligible
        & market["up_limit"].gt(0)
        & market["raw_high"].ge(market["up_limit"] - EPS)
        & market["trade_date"].ge(start)
        & market["trade_date"].le(end)
    )
    base = market.loc[touched].copy()
    touched_n = len(base)
    funnel: list[tuple[str, int]] = [("T日触板", touched_n)]
    if base.empty:
        return base, funnel, touched_n

    names = loader.load_stock_names()
    industries = loader.load_stock_industries()
    base = base.merge(names, on="ts_code", how="left")
    base = base.merge(industries, on="ts_code", how="left")
    base["name"] = base["name"].fillna("").astype(str)
    base["industry"] = base["industry"].fillna("").astype(str)
    base["t_open"] = base["raw_open"]
    base["t_high"] = base["raw_high"]
    base["t_low"] = base["raw_low"]
    base["t_close"] = base["raw_close"]
    base["limit_price"] = base["up_limit"]
    base["t_adj"] = pd.to_numeric(base["adj_factor"], errors="coerce").fillna(1.0)
    base["is_one_word"] = base["raw_low"].ge(base["up_limit"] - EPS).astype(int)
    base["sealed"] = base["raw_close"].ge(base["up_limit"] - EPS)
    base["t_close_ret"] = base["raw_close"] / base["up_limit"] - 1.0
    base["circ_mv_yi"] = base["circ_mv"] / 10000.0
    base["prev_date"] = base["trade_date"].map(
        lambda d: calendar[pos[d] - 1] if d in pos and pos[d] > 0 else None
    )

    prev_start = calendar[max(0, bisect_left(calendar, start) - 1)]
    prev_events = load_prev_events(prev_start, end)
    base = base.merge(prev_events, on=["ts_code", "prev_date"], how="left")
    base["prev_streak"] = (
        pd.to_numeric(base["prev_streak"], errors="coerce").fillna(0).astype(int)
    )
    if prev_streak_filter is not None:
        base = base.loc[base["prev_streak"].eq(prev_streak_filter)].copy()
        funnel.append((f"T-1日{prev_streak_filter}板", len(base)))

    # 与 promotion 脚本相同的 MA / 近 N 日涨幅特征
    wide_close = market.pivot(index="trade_date", columns="ts_code", values="close")
    wide_close.index = wide_close.index.astype(str)
    wide_close = wide_close.reindex(
        [d for d in calendar if d in wide_close.index]
    ).sort_index()
    rise_cfg = normalize_n_days_rise(filters.n_days_rise)
    base = attach_t_features(base, {"close": wide_close}, calendar, rise_cfg)
    filtered, filter_funnel = apply_filters(base, filters)
    # apply_filters 的第一个漏斗项是它自己的“当日 N 板”计数，这里已经统计过触板样本，避免重复。
    if filter_funnel and filter_funnel[0][0] == "当日 N 板":
        filter_funnel = filter_funnel[1:]
    funnel.extend(filter_funnel)
    return filtered, funnel, touched_n


def load_prices_for_t1(
    market: pd.DataFrame,
    samples: pd.DataFrame,
    calendar: list[str],
    end: str,
) -> pd.DataFrame:
    pos = {d: i for i, d in enumerate(calendar)}
    out = samples.copy()
    out["next_date"] = out["trade_date"].map(
        lambda d: (
            calendar[pos[d] + 1] if d in pos and pos[d] + 1 < len(calendar) else None
        )
    )
    out = out.loc[out["next_date"].notna() & out["next_date"].le(end)].copy()

    n = market[
        [
            "ts_code",
            "trade_date",
            "raw_open",
            "raw_high",
            "raw_close",
            "down_limit",
            "adj_factor",
        ]
    ].rename(
        columns={
            "trade_date": "next_date",
            "raw_open": "next_open",
            "raw_high": "next_high",
            "raw_close": "next_close",
            "down_limit": "next_down_limit",
            "adj_factor": "next_adj",
        }
    )
    out = out.merge(n, on=["ts_code", "next_date"], how="left")
    return out


def apply_take_profit_and_fees(
    samples: pd.DataFrame,
    args: argparse.Namespace,
    calendar: list[str],
    market: pd.DataFrame,
) -> pd.DataFrame:
    """计算止盈/收盘卖出、跌停顺延、手数和现金盈亏。"""
    out = samples.copy()
    out["buy_price"] = pd.to_numeric(out["up_limit"], errors="coerce")
    out["t_adj"] = pd.to_numeric(out["t_adj"], errors="coerce").fillna(1.0)
    out["next_adj"] = pd.to_numeric(out["next_adj"], errors="coerce").fillna(1.0)
    out["next_open"] = pd.to_numeric(out["next_open"], errors="coerce")
    out["next_high"] = pd.to_numeric(out["next_high"], errors="coerce")
    out["next_close"] = pd.to_numeric(out["next_close"], errors="coerce")
    out["next_down_limit"] = pd.to_numeric(out["next_down_limit"], errors="coerce")
    out["buy_adj"] = out["buy_price"] * out["t_adj"]

    # 用后复权价计算经济收益，避免除权日把分红/拆股误算成暴跌或暴涨。
    out["t1_open_ret"] = out["next_open"] * out["next_adj"] / out["buy_adj"] - 1.0
    out["t1_close_ret"] = out["next_close"] * out["next_adj"] / out["buy_adj"] - 1.0
    out["t1_high_ret"] = out["next_high"] * out["next_adj"] / out["buy_adj"] - 1.0

    target = args.take_profit
    open_hit = out["t1_open_ret"].ge(target)
    high_hit = out["t1_high_ret"].ge(target)
    # 目标价对应 T+1 的原始价；正常交易日等于 买入价×(1+止盈率)。
    out["target_price"] = (
        out["buy_price"] * (1.0 + target) * out["t_adj"] / out["next_adj"]
    )
    out["target_hit"] = open_hit | high_hit
    out["sell_reason"] = np.select(
        [open_hit, high_hit], ["open", "target"], default="close"
    )
    out["sell_return"] = np.select(
        [open_hit, high_hit],
        [out["t1_open_ret"], target],
        default=out["t1_close_ret"],
    )
    out["sell_price"] = np.select(
        [open_hit, high_hit],
        [out["next_open"], out["target_price"]],
        default=out["next_close"],
    )
    out["sell_date"] = out["next_date"]

    # 收盘跌停无法卖出：顺延到下一个非跌停开盘
    close_reason = out["sell_reason"].eq("close")
    close_limit_down = (
        out["next_close"].notna()
        & out["next_down_limit"].notna()
        & out["next_close"].le(out["next_down_limit"] + EPS)
    )
    delay_mask = close_reason & close_limit_down & (args.max_delay_days > 0)
    if delay_mask.any():
        pos = {d: i for i, d in enumerate(calendar)}
        delay_codes = set(out.loc[delay_mask, "ts_code"].astype(str))
        min_t1 = out.loc[delay_mask, "next_date"].min()
        delay_prices = market.loc[
            market["ts_code"].astype(str).isin(delay_codes)
            & market["trade_date"].astype(str).gt(min_t1),
            [
                "ts_code",
                "trade_date",
                "raw_open",
                "raw_close",
                "down_limit",
                "adj_factor",
            ],
        ]
        delay_map = {
            (str(row.ts_code), str(row.trade_date)): (
                row.raw_open,
                row.raw_close,
                row.down_limit,
                1.0 if pd.isna(row.adj_factor) else row.adj_factor,
            )
            for row in delay_prices.itertuples(index=False)
        }

        for idx in out.index[delay_mask]:
            t1_date = str(out.at[idx, "next_date"])
            p = pos.get(t1_date)
            if p is None:
                continue
            last_close = out.at[idx, "next_close"]
            last_adj = out.at[idx, "next_adj"]
            last_date = t1_date
            filled = False
            for days in range(1, int(args.max_delay_days) + 1):
                if p + days >= len(calendar):
                    break
                date = calendar[p + days]
                px = delay_map.get((str(out.at[idx, "ts_code"]), date))
                if px is None:
                    continue
                open_price, close_price, down_limit, adj = px
                last_close = close_price
                last_adj = adj
                last_date = date
                if (
                    pd.notna(open_price)
                    and open_price > 0
                    and (pd.isna(down_limit) or open_price > float(down_limit) + EPS)
                ):
                    ret = float(open_price) * float(adj) / out.at[idx, "buy_adj"] - 1.0
                    out.at[idx, "sell_return"] = ret
                    out.at[idx, "sell_price"] = float(open_price)
                    out.at[idx, "sell_date"] = date
                    out.at[idx, "sell_reason"] = "delay_open"
                    filled = True
                    break
            if not filled:
                if pd.notna(last_close) and pd.notna(last_adj):
                    ret = (
                        float(last_close) * float(last_adj) / out.at[idx, "buy_adj"]
                        - 1.0
                    )
                    out.at[idx, "sell_return"] = ret
                    out.at[idx, "sell_price"] = float(last_close)
                out.at[idx, "sell_date"] = last_date
                out.at[idx, "sell_reason"] = "delay_valuation"

    # 现金与费用
    valid_buy = (
        out["buy_price"].notna()
        & out["buy_price"].gt(0)
        & out["buy_adj"].gt(0)
        & out["sell_return"].notna()
    )
    lot_ratio = pd.Series(np.nan, index=out.index, dtype="float64")
    lot_ratio.loc[valid_buy] = args.position / (out.loc[valid_buy, "buy_price"] * 100.0)
    lots_raw = (
        np.round(lot_ratio) if args.lot_mode == "nearest" else np.floor(lot_ratio)
    )
    out["lots"] = np.where(np.isfinite(lots_raw) & (lots_raw > 0), lots_raw, 0).astype(
        "int64"
    )
    out["shares"] = out["lots"] * 100
    out["buy_amount"] = out["shares"] * out["buy_price"]
    out["buy_fee"] = np.where(
        out["lots"] > 0,
        np.maximum(out["buy_amount"] * args.commission, args.min_commission)
        + out["buy_amount"] * args.transfer,
        0.0,
    )

    out["sell_value"] = np.where(
        out["lots"] > 0, out["buy_amount"] * (1.0 + out["sell_return"]), 0.0
    )
    out["sell_amount"] = out["sell_value"] * (1.0 - args.slippage)
    out["sell_fee"] = np.where(
        (out["lots"] > 0) & out["sell_amount"].gt(0),
        np.maximum(out["sell_amount"] * args.commission, args.min_commission)
        + out["sell_amount"] * args.stamp
        + out["sell_amount"] * args.transfer,
        0.0,
    )
    out["total_fee"] = out["buy_fee"] + out["sell_fee"]
    out["net_pnl"] = np.where(
        (out["lots"] > 0) & out["sell_amount"].gt(0),
        out["sell_amount"] - out["sell_fee"] - out["buy_amount"] - out["buy_fee"],
        np.nan,
    )
    out["net_return"] = np.where(
        out["net_pnl"].notna(),
        out["net_pnl"] / (out["buy_amount"] + out["buy_fee"]),
        np.nan,
    )
    out["gross_return"] = np.where(
        out["sell_amount"].gt(0),
        out["sell_amount"] / out["buy_amount"] - 1.0,
        np.nan,
    )

    pos = {d: i for i, d in enumerate(calendar)}
    out["hold_days"] = [
        (pos.get(str(sd), -1) - pos.get(str(td), -1))
        if str(sd) in pos and str(td) in pos
        else np.nan
        for sd, td in zip(out["sell_date"], out["trade_date"])
    ]
    return out


# ==============================================================================
# 统计与报告
# ==============================================================================


def trade_stats(trades: pd.DataFrame) -> dict[str, float | int | None]:
    realized = trades.loc[trades["net_pnl"].notna()].copy()
    n = len(realized)
    if n == 0:
        return {
            "n": 0,
            "total_buy": 0.0,
            "total_pnl": 0.0,
            "total_fee": 0.0,
            "avg_pnl": None,
            "avg_return": None,
            "total_return": None,
            "win_rate": None,
            "profit_factor": None,
            "avg_win": None,
            "avg_loss": None,
            "max_win": None,
            "max_loss": None,
            "median_return": None,
            "p5_return": None,
            "p95_return": None,
        }
    pnl = realized["net_pnl"]
    ret = realized["net_return"]
    win = ret[ret > 0]
    loss = ret[ret <= 0]
    total_buy = realized["buy_amount"].sum()
    total_pnl = pnl.sum()
    gross_profit = pnl[pnl > 0].sum()
    gross_loss = pnl[pnl < 0].sum()
    return {
        "n": n,
        "total_buy": float(total_buy),
        "total_pnl": float(total_pnl),
        "total_fee": float(realized["total_fee"].sum()),
        "avg_pnl": float(pnl.mean()),
        "avg_return": float(ret.mean()),
        "total_return": float(total_pnl / total_buy) if total_buy else None,
        "win_rate": float((ret > 0).mean()),
        "profit_factor": (
            float(gross_profit / abs(gross_loss)) if gross_loss else None
        ),
        "avg_win": float(win.mean()) if len(win) else None,
        "avg_loss": float(loss.mean()) if len(loss) else None,
        "max_win": float(pnl.max()),
        "max_loss": float(pnl.min()),
        "median_return": float(ret.median()),
        "p5_return": float(ret.quantile(0.05)),
        "p95_return": float(ret.quantile(0.95)),
    }


def build_summary(trades: pd.DataFrame) -> pd.DataFrame:
    stats = trade_stats(trades)

    def money(value: float | None) -> str:
        return "-" if value is None or pd.isna(value) else f"{value:,.0f}"

    def pct(value: float | None, signed: bool = True) -> str:
        return fmt_pct(value, signed=signed)

    rows = [
        ("有效成交样本", f"{stats['n']:,}"),
        ("买入金额合计", money(stats["total_buy"])),
        ("手续费合计", money(stats["total_fee"])),
        ("净利润合计", money(stats["total_pnl"])),
        ("平均每样本净利润", money(stats["avg_pnl"])),
        ("平均净收益率", pct(stats["avg_return"])),
        ("资金加权净收益率", pct(stats["total_return"])),
        ("胜率", fmt_rate(stats["win_rate"])),
        (
            "盈亏比",
            "-" if stats["profit_factor"] is None else f"{stats['profit_factor']:.2f}",
        ),
        ("平均盈利", pct(stats["avg_win"])),
        ("平均亏损", pct(stats["avg_loss"])),
        ("最大盈利", money(stats["max_win"])),
        ("最大亏损", money(stats["max_loss"])),
        ("收益率中位数", pct(stats["median_return"])),
        ("收益率P5", pct(stats["p5_return"])),
        ("收益率P95", pct(stats["p95_return"])),
    ]
    return pd.DataFrame(rows, columns=["指标", "数值"])


def build_group_table(trades: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for sealed, group in trades.loc[trades["net_pnl"].notna()].groupby("sealed"):
        s = trade_stats(group)
        label = "T日封板" if bool(sealed) else "T日炸板"
        rows.append(
            {
                "分组": label,
                "样本数": s["n"],
                "平均净收益率": fmt_pct(s["avg_return"]),
                "胜率": fmt_rate(s["win_rate"]),
                "平均净利润": f"{s['avg_pnl']:,.0f}"
                if s["avg_pnl"] is not None
                else "-",
                "净利润合计": f"{s['total_pnl']:,.0f}",
                "T日收盘相对买价": fmt_pct(group["t_close_ret"].mean()),
            }
        )
    return pd.DataFrame(rows)


def build_sell_reason_table(trades: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for reason, group in trades.loc[trades["net_pnl"].notna()].groupby("sell_reason"):
        s = trade_stats(group)
        rows.append(
            {
                "卖出方式": reason,
                "样本数": s["n"],
                "平均净收益率": fmt_pct(s["avg_return"]),
                "胜率": fmt_rate(s["win_rate"]),
                "平均净利润": f"{s['avg_pnl']:,.0f}"
                if s["avg_pnl"] is not None
                else "-",
            }
        )
    return pd.DataFrame(rows)


def build_yearly_table(trades: pd.DataFrame) -> pd.DataFrame:
    work = trades.loc[trades["net_pnl"].notna()].copy()
    work["year"] = work["trade_date"].astype(str).str[:4]
    rows = []
    for year, group in work.groupby("year", sort=True):
        s = trade_stats(group)
        rows.append(
            {
                "年份": year,
                "样本数": s["n"],
                "平均净收益率": fmt_pct(s["avg_return"]),
                "胜率": fmt_rate(s["win_rate"]),
                "平均净利润": f"{s['avg_pnl']:,.0f}",
                "净利润合计": f"{s['total_pnl']:,.0f}",
            }
        )
    return pd.DataFrame(rows)


def build_report_markdown(
    trades: pd.DataFrame,
    filters: SampleFilters,
    args: argparse.Namespace,
    start: str,
    end: str,
    funnel: list[tuple[str, int]],
    summary: pd.DataFrame,
    groups: pd.DataFrame,
    reasons: pd.DataFrame,
    yearly: pd.DataFrame,
) -> str:
    lines: list[str] = []
    add = lines.append
    add("# 打板策略现金收益")
    add("")
    add(f"- 区间：`{start}` ~ `{end}`（T 日）")
    add(f"- T-1 日板数限制：`{args.prev_streak}`")
    add(f"- 每样本预算：`{args.position:,.0f}` 元，整手模式 `{args.lot_mode}`")
    add(f"- 止盈：`{args.take_profit:.2%}`；未触及则 T+1 收盘卖出")
    add(
        f"- 费用：佣金 `{args.commission:.5%}`（最低 `{args.min_commission:.0f}` 元）、"
        f"印花税 `{args.stamp:.3%}`、过户费 `{args.transfer:.5%}`、滑点 `{args.slippage:.3%}`"
    )
    add("")
    add("## 筛选条件")
    add("")
    for line in format_filter_summary(filters):
        add(f"- {line}")
    add("")
    add("## 筛选漏斗")
    add("")
    add("| 步骤 | 样本数 |")
    add("| --- | ---: |")
    for label, count in funnel:
        add(f"| {label} | {count:,} |")
    has_next = int(trades["next_close"].notna().sum())
    no_next = len(trades) - has_next
    no_lot = int(((trades["lots"] == 0) & trades["next_close"].notna()).sum())
    add(f"| 有 T+1 行情 | {has_next:,} |")
    if no_next:
        add(f"| 无 T+1 行情 | {no_next:,} |")
    add(f"| 买不起 1 手 | {no_lot:,} |")
    add(f"| 有效成交样本 | {int(trades['net_pnl'].notna().sum()):,} |")
    add("")
    add("## 总体收益")
    add("")
    add(df_to_markdown(summary))
    add("")
    add("## 封板 / 炸板分组")
    add("")
    add(df_to_markdown(groups))
    add("")
    add("## 卖出方式")
    add("")
    add(df_to_markdown(reasons))
    add("")
    add("## 分年度")
    add("")
    add(df_to_markdown(yearly))
    add("")
    add("## 口径说明")
    add("")
    add("- T 日 `raw_high >= up_limit` 即按 `up_limit` 买入，包含炸板样本。")
    add(
        "- 止盈价 = 买入价 × (1 + 止盈率)；开盘高于止盈价按开盘价卖，否则盘中触及按止盈价卖。"
    )
    add("- 未触及止盈则 T+1 收盘卖；收盘跌停无法卖出时顺延到之后非跌停开盘。")
    add("- 现金损益已扣除佣金、印花税、过户费和卖出滑点；未计买入滑点。")
    add(
        "- 收益按后复权价计算，`trades.csv` 的 `sell_price` 为原始成交价，"
        "`sell_value` 为对应经济现金价值。"
    )
    add("- 逐样本等额 10 万元，不代表组合资金曲线；同一天多个样本会重复占用资金。")
    add("")
    return "\n".join(lines)


def write_report(
    trades: pd.DataFrame,
    report_markdown: str,
    args: argparse.Namespace,
    summary: pd.DataFrame,
    groups: pd.DataFrame,
    reasons: pd.DataFrame,
    yearly: pd.DataFrame,
) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = (
        Path(args.out_dir) / f"limit_up_touch_returns_{args.start}_{args.end}_{stamp}"
    )
    run_dir.mkdir(parents=True, exist_ok=True)
    columns = [c for c in TRADE_COLUMNS if c in trades.columns]
    trades.loc[:, columns].to_csv(
        run_dir / "trades.csv", index=False, encoding="utf-8-sig"
    )
    summary.to_csv(run_dir / "summary.csv", index=False, encoding="utf-8-sig")
    groups.to_csv(run_dir / "sealed_vs_failed.csv", index=False, encoding="utf-8-sig")
    reasons.to_csv(run_dir / "sell_reasons.csv", index=False, encoding="utf-8-sig")
    yearly.to_csv(run_dir / "yearly.csv", index=False, encoding="utf-8-sig")
    (run_dir / "report.md").write_text(report_markdown + "\n", encoding="utf-8")
    config = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "start": args.start,
        "end": args.end,
        "position": args.position,
        "lot_mode": args.lot_mode,
        "take_profit": args.take_profit,
        "prev_streak": args.prev_streak,
        "commission": args.commission,
        "min_commission": args.min_commission,
        "stamp": args.stamp,
        "transfer": args.transfer,
        "slippage": args.slippage,
        "max_delay_days": args.max_delay_days,
    }
    (run_dir / "config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return run_dir


# ==============================================================================
# CLI
# ==============================================================================


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="T日触板买入、T+1止盈卖出的打板策略现金收益",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument(
        "--prev-streak",
        default=DEFAULT_PREV_STREAK,
        help="T-1日板数限制；unlimited=不限，0=前一日无涨停，1=打二板",
    )
    parser.add_argument(
        "--position",
        type=float,
        default=DEFAULT_POSITION,
        help="每样本投入资金，默认 100000",
    )
    parser.add_argument(
        "--lot-mode", choices=["floor", "nearest"], default=DEFAULT_LOT_MODE
    )
    parser.add_argument(
        "--take-profit",
        type=float,
        default=DEFAULT_TAKE_PROFIT,
        help="次日止盈率，小数；0.05=5%%",
    )
    parser.add_argument(
        "--max-delay-days",
        type=int,
        default=DEFAULT_MAX_DELAY_DAYS,
        help="收盘跌停无法卖出时最多顺延交易日数",
    )
    parser.add_argument("--commission", type=float, default=DEFAULT_COMMISSION)
    parser.add_argument("--min-commission", type=float, default=DEFAULT_MIN_COMMISSION)
    parser.add_argument("--stamp", type=float, default=DEFAULT_STAMP)
    parser.add_argument("--transfer", type=float, default=DEFAULT_TRANSFER)
    parser.add_argument("--slippage", type=float, default=DEFAULT_SLIPPAGE)
    parser.add_argument(
        "--circ-mv",
        nargs=2,
        metavar=("LO", "HI"),
        default=None,
        help="流通市值范围（亿元），单侧不限写 none",
    )
    parser.add_argument(
        "--one-word", choices=["unlimited", "exclude", "only"], default=None
    )
    for window in MA_WINDOWS:
        parser.add_argument(
            f"--ma{window}",
            choices=["unlimited", "above", "below"],
            default=None,
        )
    parser.add_argument("--n-days-rise", nargs="+", default=None, metavar="DAY")
    parser.add_argument(
        "--report",
        "--export",
        dest="generate_report",
        action="store_true",
        help="生成 trades.csv / report.md",
    )
    parser.add_argument("--no-report", dest="generate_report", action="store_false")
    parser.set_defaults(generate_report=DEFAULT_GENERATE_REPORT)
    parser.add_argument("--out-dir", default="outputs")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.position <= 0:
        raise SystemExit("--position 必须大于 0")
    if args.take_profit <= 0:
        raise SystemExit("--take-profit 必须大于 0")
    if args.max_delay_days < 0:
        raise SystemExit("--max-delay-days 不能小于 0")
    for name in ("commission", "min_commission", "stamp", "transfer", "slippage"):
        if getattr(args, name) < 0:
            raise SystemExit(f"--{name.replace('_', '-')} 不能小于 0")

    try:
        start = compact_date(args.start, "--start")
        end = resolve_end_date(args.end)
        prev_streak = normalize_prev_streak(args.prev_streak)
        filters = resolve_cli_filters(args)
        normalize_n_days_rise(filters.n_days_rise)
    except ValueError as exc:
        raise SystemExit(f"参数错误：{exc}") from exc
    args.start = start
    args.end = end
    if start > end:
        raise SystemExit(f"--start ({start}) 不能晚于 --end ({end})")

    calendar = loader.open_trade_dates()
    print(f"加载行情面板：{start} ~ {end} ...")
    market = loader.load_market_data(
        start,
        end,
        warmup_days=loader.history_warmup_days(start),
        ensure=True,
    )
    market["trade_date"] = market["trade_date"].astype(str)
    market["ts_code"] = market["ts_code"].astype(str)
    print(f"行情面板：{len(market):,} 行")

    samples, funnel, before_filters = build_touched_samples(
        market, calendar, start, end, filters, prev_streak
    )
    print(f"T日触板样本：{before_filters:,} 条；筛选后：{len(samples):,} 条")
    print("筛选条件：")
    for line in format_filter_summary(filters):
        print(f"  - {line}")
    print("筛选漏斗：")
    for label, count in funnel:
        print(f"  {label:<20} {count:>8,}")
    if samples.empty:
        raise SystemExit("筛选后没有样本")

    samples = load_prices_for_t1(market, samples, calendar, end)
    trades = apply_take_profit_and_fees(samples, args, calendar, market)

    summary = build_summary(trades)
    groups = build_group_table(trades)
    reasons = build_sell_reason_table(trades)
    yearly = build_yearly_table(trades)

    print()
    print("=" * 100)
    print("打板策略现金收益")
    print("=" * 100)
    print(f"区间：{start} ~ {end}；T-1板数：{args.prev_streak}")
    print(f"每样本预算：{args.position:,.0f} 元；止盈：{args.take_profit:.2%}")
    print()
    print(summary.to_string(index=False))
    print()
    print("封板 / 炸板：")
    print(groups.to_string(index=False))
    print()
    print("卖出方式：")
    print(reasons.to_string(index=False))
    print()
    if not yearly.empty:
        print("分年度：")
        print(yearly.to_string(index=False))
        print()

    report_markdown = build_report_markdown(
        trades, filters, args, start, end, funnel, summary, groups, reasons, yearly
    )
    if args.generate_report:
        run_dir = write_report(
            trades, report_markdown, args, summary, groups, reasons, yearly
        )
        print(f"报告目录：{run_dir.resolve()}")
    else:
        print("报告目录：未生成（加 --report 可生成）")


if __name__ == "__main__":
    main()
