"""limit_up_shakeout 参数网格搜索（收益/稳健性）。

搜索维度：
1. T+1 高开区间（DEFAULT_ENTRY_GAP）：多组低开/平开/高开区间；
2. 固定止盈率：2% ~ 8%（每 1%）；
3. 信号日最低价支撑：True / False；
4. 最长持有到 T+N：N = 2 / 3 / 4 / 5；
5. T 日量比下限：1.5 / 2.0。

固定条件（与 limitup_shakeout_returns.py 默认口径一致）：
- T 日高开：raw_open(T) / raw_pre_close(T) - 1 ∈ [0%, 11%]；
- T 日收盘涨跌：raw_close(T) / raw_pre_close(T) - 1 ∈ [0%, 11%]；
- 近 N 日涨幅：不限；
- 买入：T+1 开盘价（delta=0），每笔预算 10 万元，floor 手数；
- 卖出：T+2..T+N 逐日检查固定止盈价，未触发则 T+N 收盘卖出；
- T+N 收盘跌停时按已有逻辑顺延，最多 10 个交易日；
- 佣金/印花税/过户费与主脚本一致，滑点 0。

输出：
- grid_results.csv：每个组合的汇总指标；
- grid_yearly.csv：每个组合 × 年度；
- grid_periods.csv：每个组合 × 半年度 / 季度；
- grid_best.md：稳健组合排名与说明；
- grid_run_meta.json：运行参数与数据规模。

用法：
    uv run python tmp_scripts/limitup_shakeout_param_grid.py
    uv run python tmp_scripts/limitup_shakeout_param_grid.py --start 2018-01-01 --end latest
    uv run python tmp_scripts/limitup_shakeout_param_grid.py --output-dir outputs/my_grid
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pymysql

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tmp_scripts"))
os.chdir(ROOT)

import limitup_shakeout_returns as cash  # noqa: E402
from quant.data import db  # noqa: E402

# ==============================================================================
# 固定条件与搜索网格
# ==============================================================================

DEFAULT_START = "2018-01-01"
DEFAULT_END = "latest"
DEFAULT_POSITION = 100_000.0
DEFAULT_LOT_MODE = "floor"
DEFAULT_MAX_DELAY_DAYS = 10
DEFAULT_COMMISSION = cash.DEFAULT_COMMISSION
DEFAULT_MIN_COMMISSION = cash.DEFAULT_MIN_COMMISSION
DEFAULT_STAMP = cash.DEFAULT_STAMP
DEFAULT_TRANSFER = cash.DEFAULT_TRANSFER
DEFAULT_SLIPPAGE = cash.DEFAULT_SLIPPAGE

DEFAULT_GAP = (0.0, 0.11)
DEFAULT_CLOSE_CHG = (0.0, 0.11)
DEFAULT_N_DAYS_RISE = "unlimited"

# 高开区间：名称 -> (下限, 上限)，闭区间。
# 负值=低开，0=平开，正值=高开。
GAP_INTERVALS: list[tuple[str, float, float]] = [
    ("all", -0.11, 0.11),
    ("ex_extreme", -0.085, -0.015),
    ("all_down", -0.11, -0.015),
    ("down_07", -0.07, -0.015),
    ("down_06", -0.06, -0.015),
    ("down_05", -0.05, -0.015),
    ("down_045", -0.045, -0.015),
    ("down_04", -0.04, -0.015),
    ("down_035", -0.035, -0.015),
    ("down_03", -0.03, -0.015),
    ("down_025", -0.025, -0.015),
    ("down_02", -0.02, -0.015),
    ("down_06_02", -0.06, -0.02),
    ("down_05_02", -0.05, -0.02),
    ("down_04_02", -0.04, -0.02),
    ("down_03_02", -0.03, -0.02),
    ("down_05_01", -0.05, -0.01),
    ("down_04_01", -0.04, -0.01),
    ("down_03_01", -0.03, -0.01),
    ("down_02_00", -0.02, 0.0),
    ("flat_15", -0.015, 0.015),
    ("flat_10", -0.01, 0.01),
    ("up_00_04", 0.0, 0.04),
    ("up_15_04", 0.015, 0.04),
    ("up_04_11", 0.04, 0.11),
    ("all_up", 0.0, 0.11),
]

TAKE_PROFITS = [0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08]
LOW_SUPPORTS = [True, False]
SELL_NS = [2, 3, 4, 5]
VOL_LOWERS = [1.5, 2.0]

# 统计口径
YEAR_MIN_N = 20
HALF_MIN_N = 10
QUARTER_MIN_N = 5
TARGET_PER_YEAR_MIN = 180.0
TARGET_PER_YEAR_MAX = 450.0


# ==============================================================================
# 基础工具
# ==============================================================================


def with_retry(fn, desc: str, attempts: int = 4, wait: float = 10.0):
    """带重试的 DB 调用包装，避免 RDS 偶发超时导致长跑中断。"""
    for i in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - 网络/连接类错误统一重试
            if i == attempts:
                raise
            print(f"  {desc} 第 {i}/{attempts} 次尝试失败：{exc}；{wait:g}s 后重试 ...")
            time.sleep(wait)


def fmt_pct(value: float | None, digits: int = 2, signed: bool = True) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return "-"
    return f"{value:+.{digits}f}%" if signed else f"{value:.{digits}f}%"


def fmt_wan(value: float | None, digits: int = 1) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return "-"
    return f"{value:+,.{digits}f} 万"


def make_args(sell_n: int) -> argparse.Namespace:
    return argparse.Namespace(
        delta=0.0,
        slippage=DEFAULT_SLIPPAGE,
        position=DEFAULT_POSITION,
        lot_mode=DEFAULT_LOT_MODE,
        max_delay_days=DEFAULT_MAX_DELAY_DAYS,
        commission=DEFAULT_COMMISSION,
        min_commission=DEFAULT_MIN_COMMISSION,
        stamp=DEFAULT_STAMP,
        transfer=DEFAULT_TRANSFER,
        sell_n=sell_n,
    )


# ==============================================================================
# 数据加载与基础样本
# ==============================================================================


def build_base(start: str, end: str) -> tuple[pd.DataFrame, list[str]]:
    t0 = time.time()
    print(f"读取命中样本 {start} ~ {end} ...")
    hits = with_retry(lambda: cash.load_hits(start, end), "读取命中样本")
    if hits.empty:
        raise SystemExit("指定区间没有 limit_up_shakeout 命中样本")
    print(f"命中样本：{len(hits):,} 条")

    calendar = with_retry(cash.load_calendar, "读取交易日历")
    hits = cash.attach_dates(hits, calendar, DEFAULT_N_DAYS_RISE, sell_n=max(SELL_NS))
    print("读取行情（按样本角色日期精确取数）...")
    prices = with_retry(
        lambda: cash.load_prices_by_keys(cash.price_keys_for_hits(hits)),
        "读取行情",
    )
    if prices.empty:
        raise SystemExit("没有读取到行情数据")
    print(f"行情行数：{len(prices):,}（耗时 {time.time() - t0:.1f}s）")

    # 用最宽 Gap + 固定 4% 占位分档构建一次基础样本；
    # 后续所有组合只重算卖出路径与现金盈亏，避免反复 merge 行情。
    t1 = time.time()
    base = cash.build_samples(
        hits,
        prices,
        DEFAULT_GAP,
        DEFAULT_CLOSE_CHG,
        DEFAULT_N_DAYS_RISE,
        ((None, None, 0.04),),
        ((-0.11, 0.11),),
        delta_pct=0.0,
        require_low_support=False,
        compute_reasons=False,
        sell_n=max(SELL_NS),
        volume_ratio_lower_bound=None,
    )
    base["year"] = base["hit_date"].str[:4].astype(int)
    month = base["hit_date"].str[4:6].astype(int)
    base["half"] = base["year"].astype(str) + np.where(month <= 6, "H1", "H2")
    base["quarter"] = (
        base["year"].astype(str) + "Q" + ((month - 1) // 3 + 1).astype(str)
    )
    print(f"基础样本：{len(base):,} 行，{time.time() - t1:.1f}s")
    return base, calendar


def wanted_delay_pairs(base: pd.DataFrame, calendar: list[str], max_delay_days: int) -> set:
    """所有可能触发“T+N 收盘跌停顺延”的 (代码, 日期) 超集。

    只要 T+2..T+5 任一日收盘跌停，就把该日之后 max_delay_days 个交易日
    加入缓存；覆盖 sell_n=2..5 的所有可能最终卖出日。
    """
    date_pos = {d: i for i, d in enumerate(calendar)}
    delay_any = np.zeros(len(base), dtype=bool)
    for k in range(2, max(SELL_NS) + 1):
        close = base[f"t{k}_close_raw"].to_numpy(dtype=float)
        down = base[f"t{k}_down_limit"].to_numpy(dtype=float)
        delay_any |= (
            np.isfinite(close)
            & np.isfinite(down)
            & (down > 0)
            & (close <= down + cash.LIMIT_EPS)
        )
    date_cols = [f"t{k}_date" for k in range(2, max(SELL_NS) + 1)]
    cand = base.loc[delay_any, ["ts_code", *date_cols]]
    wanted: set[tuple[str, str]] = set()
    for row in cand.itertuples(index=False):
        code = str(row[0])
        for date in row[1:]:
            if pd.isna(date):
                continue
            pos = date_pos.get(str(date))
            if pos is None:
                continue
            for d in calendar[pos + 1 : pos + 1 + max_delay_days]:
                wanted.add((code, d))
    return wanted


def preload_delay_cache(wanted: set[tuple[str, str]]) -> dict:
    """按代码精确预取顺延行情；复用单连接，避免逐行查库。"""
    if not wanted:
        print("顺延行情缓存：无候选")
        return {}
    by_code: dict[str, set[str]] = defaultdict(set)
    for code, date in wanted:
        by_code[code].add(date)
    print(
        f"顺延行情缓存：{len(by_code):,} 个代码 / {len(wanted):,} 个 (代码, 日期) ..."
    )
    cache: dict = {}
    conn = db.get_connection()
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cur:
            for i, (code, dates) in enumerate(by_code.items(), 1):
                date_list = sorted(dates)
                placeholders = ",".join(["%s"] * len(date_list))
                cur.execute(
                    "SELECT d.ts_code, d.trade_date, d.open, d.high, d.close, "
                    "d.pre_close, a.adj_factor, l.down_limit "
                    "FROM daily d "
                    "LEFT JOIN adj_factor a ON a.ts_code = d.ts_code "
                    "  AND a.trade_date = d.trade_date "
                    "LEFT JOIN stk_limit l ON l.ts_code = d.ts_code "
                    "  AND l.trade_date = d.trade_date "
                    f"WHERE d.ts_code = %s AND d.trade_date IN ({placeholders})",
                    (code, *date_list),
                )
                for row in cur.fetchall():
                    cache[(str(row["ts_code"]), str(row["trade_date"]))] = {
                        "ts_code": row["ts_code"],
                        "trade_date": row["trade_date"],
                        **{
                            col: pd.to_numeric(row.get(col), errors="coerce")
                            for col in (
                                "open",
                                "high",
                                "close",
                                "pre_close",
                                "adj_factor",
                                "down_limit",
                            )
                        },
                    }
                if i % 200 == 0:
                    print(f"  已读取 {i:,}/{len(by_code):,} 个代码 ...")
    finally:
        conn.close()
    for key in wanted:
        cache.setdefault(key, None)
    hit = sum(1 for v in cache.values() if v is not None)
    print(f"顺延行情缓存完成：命中 {hit:,} / {len(wanted):,}")
    return cache


# ==============================================================================
# 卖出路径与单组合计算
# ==============================================================================


def build_exit_plan(sub: pd.DataFrame, tp: float, sell_n: int) -> pd.DataFrame:
    """按固定止盈率和 sell_n 生成 T+2..T+N 卖出计划。"""
    out = sub.copy()
    out["exit_threshold"] = tp
    out["exit_tier"] = f"固定{tp * 100:g}%"
    out["final_sell_date"] = out[f"t{sell_n}_date"]
    out["exit_at_open"] = False
    out["exit_intraday"] = False
    out["exit_offset"] = np.nan
    out["exit_date"] = None
    out["exit_price_raw"] = np.nan
    out["return_adj"] = np.nan
    out["return_raw"] = np.nan
    out["exit_type"] = None
    out["exit_status"] = "已卖出"
    out["exit_error"] = ""

    target_raw = out["buy_price_raw"] * (1.0 + tp)
    remaining = np.array(out["buy_filled"].astype(bool), dtype=bool, copy=True)

    for k in range(2, sell_n + 1):
        open_ret = out[f"t{k}_open_ret"].to_numpy(dtype=float)
        high_ret = out[f"t{k}_high_ret"].to_numpy(dtype=float)
        open_raw = out[f"t{k}_open_raw"].to_numpy(dtype=float)
        high_raw = out[f"t{k}_high_raw"].to_numpy(dtype=float)
        date_col = out[f"t{k}_date"].to_numpy(dtype=object)

        hit_open = remaining & np.isfinite(open_ret) & (open_ret > tp)
        hit_intraday = (
            remaining & ~hit_open & np.isfinite(high_ret) & (high_ret >= tp)
        )

        out.loc[hit_open, "exit_at_open"] = True
        out.loc[hit_open, "return_adj"] = open_ret[hit_open]
        out.loc[hit_open, "return_raw"] = (
            open_raw[hit_open] / out.loc[hit_open, "buy_price_raw"].to_numpy() - 1.0
        )
        out.loc[hit_open, "exit_price_raw"] = open_raw[hit_open]
        out.loc[hit_open, "exit_type"] = f"T+{k} 开盘"
        out.loc[hit_open, "exit_date"] = date_col[hit_open]
        out.loc[hit_open, "exit_offset"] = k

        out.loc[hit_intraday, "exit_intraday"] = True
        out.loc[hit_intraday, "return_adj"] = tp
        out.loc[hit_intraday, "return_raw"] = tp
        out.loc[hit_intraday, "exit_price_raw"] = np.minimum(
            target_raw.to_numpy()[hit_intraday], high_raw[hit_intraday]
        )
        out.loc[hit_intraday, "exit_type"] = f"T+{k} 盘中"
        out.loc[hit_intraday, "exit_date"] = date_col[hit_intraday]
        out.loc[hit_intraday, "exit_offset"] = k

        remaining &= ~(hit_open | hit_intraday)

    last_k = sell_n
    last_close_ret = out[f"t{last_k}_close_ret"].to_numpy(dtype=float)
    hit_close = remaining & np.isfinite(last_close_ret)
    out.loc[hit_close, "return_adj"] = last_close_ret[hit_close]
    out.loc[hit_close, "return_raw"] = (
        out.loc[hit_close, f"t{last_k}_close_raw"].to_numpy()
        / out.loc[hit_close, "buy_price_raw"].to_numpy()
        - 1.0
    )
    out.loc[hit_close, "exit_price_raw"] = out.loc[hit_close, f"t{last_k}_close_raw"]
    out.loc[hit_close, "exit_type"] = f"T+{last_k} 收盘"
    out.loc[hit_close, "exit_date"] = out.loc[hit_close, f"t{last_k}_date"]
    out.loc[hit_close, "exit_offset"] = last_k

    last_down = out[f"t{last_k}_down_limit"].to_numpy(dtype=float)
    last_close = out[f"t{last_k}_close_raw"].to_numpy(dtype=float)
    out["sell_limit_down"] = False
    out.loc[hit_close, "sell_limit_down"] = (
        np.isfinite(last_down[hit_close])
        & (last_down[hit_close] > 0)
        & (last_close[hit_close] <= last_down[hit_close] + cash.LIMIT_EPS)
    )

    no_exit = remaining & ~hit_close
    out.loc[no_exit, "exit_status"] = f"无T+{sell_n}行情"
    out.loc[no_exit, "exit_error"] = f"缺少T+2..T+{sell_n}卖出行情"
    return out


def period_stats(realized: pd.DataFrame, period_col: str, min_n: int) -> dict:
    if realized.empty:
        return {
            "n": 0,
            "pos": 0,
            "min_mean": np.nan,
            "worst": None,
            "min_n": 0,
            "max_n": 0,
            "ratio": np.nan,
        }
    grouped = realized.groupby(period_col)["net_return"].agg(["mean", "count"])
    grouped = grouped[grouped["count"] >= min_n]
    if grouped.empty:
        return {
            "n": 0,
            "pos": 0,
            "min_mean": np.nan,
            "worst": None,
            "min_n": 0,
            "max_n": 0,
            "ratio": np.nan,
        }
    pos = int((grouped["mean"] > 0).sum())
    return {
        "n": int(len(grouped)),
        "pos": pos,
        "min_mean": float(grouped["mean"].min()),
        "worst": str(grouped["mean"].idxmin()),
        "min_n": int(grouped["count"].min()),
        "max_n": int(grouped["count"].max()),
        "ratio": float(pos / len(grouped)),
    }


def summarize(
    trades: pd.DataFrame,
    gap_name: str,
    gap_lo: float,
    gap_hi: float,
    tp: float,
    low_support: bool,
    sell_n: int,
    vol_lower: float,
) -> dict:
    realized = trades[trades["exit_status"] == "已卖出"].copy()
    n_realized = len(realized)
    if n_realized:
        realized["year"] = realized["hit_date"].str[:4].astype(int)
        month = realized["hit_date"].str[4:6].astype(int)
        realized["half"] = realized["year"].astype(str) + np.where(
            month <= 6, "H1", "H2"
        )
        realized["quarter"] = (
            realized["year"].astype(str) + "Q" + ((month - 1) // 3 + 1).astype(str)
        )
        mean_ret = float(realized["net_return"].mean())
        median_ret = float(realized["net_return"].median())
        win = float((realized["net_return"] > 0).mean())
        std = float(realized["net_return"].std(ddof=1))
        total = float(realized["net_pnl"].sum())
        avg_pnl = float(realized["net_pnl"].mean())
    else:
        mean_ret = median_ret = win = std = total = avg_pnl = np.nan

    y = period_stats(realized, "year", YEAR_MIN_N)
    h = period_stats(realized, "half", HALF_MIN_N)
    q = period_stats(realized, "quarter", QUARTER_MIN_N)
    n_total = len(trades)
    n_unsold = int(trades["exit_status"].astype(str).str.startswith("超期未卖出").sum())
    n_no_exit = int(trades["exit_status"].astype(str).str.startswith("无T+").sum())
    return {
        "gap_name": gap_name,
        "gap_lo": gap_lo,
        "gap_hi": gap_hi,
        "tp": tp,
        "tp_pct": tp * 100.0,
        "low_support": low_support,
        "sell_n": sell_n,
        "vol_lower": vol_lower,
        "n_total": n_total,
        "n_realized": n_realized,
        "n_unsold": n_unsold,
        "n_no_exit": n_no_exit,
        "n_per_year": n_realized / 9.0,
        "mean_net_return": mean_ret,
        "mean_pct": mean_ret * 100.0 if not np.isnan(mean_ret) else np.nan,
        "median_pct": median_ret * 100.0 if not np.isnan(median_ret) else np.nan,
        "win_rate": win,
        "std_pct": std * 100.0 if not np.isnan(std) else np.nan,
        "sharpe": mean_ret / std if std and not np.isnan(std) else np.nan,
        "total_net_pnl": total,
        "total_net_pnl_wan": total / 1e4 if not np.isnan(total) else np.nan,
        "avg_net_pnl": avg_pnl,
        "n_years": y["n"],
        "pos_years": y["pos"],
        "min_year_mean_pct": y["min_mean"] * 100.0 if not np.isnan(y["min_mean"]) else np.nan,
        "worst_year": y["worst"],
        "n_halves": h["n"],
        "pos_halves": h["pos"],
        "min_half_mean_pct": h["min_mean"] * 100.0 if not np.isnan(h["min_mean"]) else np.nan,
        "worst_half": h["worst"],
        "n_quarters": q["n"],
        "pos_quarters": q["pos"],
        "min_quarter_mean_pct": q["min_mean"] * 100.0 if not np.isnan(q["min_mean"]) else np.nan,
        "worst_quarter": q["worst"],
        "quarter_positive_ratio": q["ratio"],
        "min_year_n": y["min_n"],
        "max_year_n": y["max_n"],
        "min_half_n": h["min_n"],
        "min_quarter_n": q["min_n"],
    }


def period_rows(
    trades: pd.DataFrame,
    gap_name: str,
    tp: float,
    low_support: bool,
    sell_n: int,
    vol_lower: float,
) -> list[dict]:
    realized = trades[trades["exit_status"] == "已卖出"].copy()
    if realized.empty:
        return []
    realized["year"] = realized["hit_date"].str[:4].astype(int)
    month = realized["hit_date"].str[4:6].astype(int)
    realized["half"] = realized["year"].astype(str) + np.where(month <= 6, "H1", "H2")
    realized["quarter"] = (
        realized["year"].astype(str) + "Q" + ((month - 1) // 3 + 1).astype(str)
    )
    rows = []
    for ptype, col in (("year", "year"), ("half", "half"), ("quarter", "quarter")):
        for period, g in realized.groupby(col):
            rows.append(
                {
                    "gap_name": gap_name,
                    "tp": tp,
                    "low_support": low_support,
                    "sell_n": sell_n,
                    "vol_lower": vol_lower,
                    "period_type": ptype,
                    "period": str(period),
                    "n": len(g),
                    "mean_pct": float(g["net_return"].mean()) * 100.0,
                    "win_rate": float((g["net_return"] > 0).mean()),
                    "total_net_pnl_wan": float(g["net_pnl"].sum()) / 1e4,
                }
            )
    return rows


# ==============================================================================
# 主流程
# ==============================================================================


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="limit_up_shakeout 参数网格搜索")
    parser.add_argument("--start", default=DEFAULT_START, help=f"开始日期，默认 {DEFAULT_START}")
    parser.add_argument("--end", default=DEFAULT_END, help=f"结束日期，默认 {DEFAULT_END}")
    parser.add_argument(
        "--output-dir",
        default=None,
        help="输出目录；默认 outputs/limitup_shakeout_param_grid_YYYYMMDD_HHMMSS",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    start = cash.compact_date(args.start)
    end = with_retry(lambda: cash.resolve_end_date(args.end), "解析结束日期")
    if start > end:
        raise SystemExit(f"开始日期 {start} 晚于结束日期 {end}")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = (
        Path(args.output_dir)
        if args.output_dir
        else Path("outputs") / f"limitup_shakeout_param_grid_{stamp}"
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    total_combos = (
        len(GAP_INTERVALS) * len(TAKE_PROFITS) * len(LOW_SUPPORTS) * len(SELL_NS) * len(VOL_LOWERS)
    )
    print("=" * 96)
    print("limit_up_shakeout 参数网格搜索")
    print(f"  区间：{start} ~ {end}")
    print(
        f"  网格：{len(GAP_INTERVALS)} 个 Gap 区间 × {len(TAKE_PROFITS)} 个止盈率 × "
        f"{len(LOW_SUPPORTS)} 个支撑条件 × {len(SELL_NS)} 个持有期 × "
        f"{len(VOL_LOWERS)} 个量比下限 = {total_combos:,} 个组合"
    )
    print(f"  输出：{out_dir}")
    print("=" * 96)

    base, calendar = build_base(start, end)

    print("构建 Gap/量比/支撑条件子集 ...")
    t0 = time.time()
    subsets: dict[tuple[str, float, bool], pd.DataFrame] = {}
    for gap_name, gap_lo, gap_hi in GAP_INTERVALS:
        gap_mask = base["entry_gap"].between(gap_lo, gap_hi, inclusive="both")
        for vol_lower in VOL_LOWERS:
            vol_mask = base["volume_ratio"].ge(vol_lower - cash.GAP_EPS)
            for low_support in LOW_SUPPORTS:
                mask = (
                    base["passed_gap"]
                    & base["passed_close"]
                    & base["passed_rise"]
                    & base["buy_filled"]
                    & gap_mask
                    & vol_mask
                )
                if low_support:
                    mask &= base["passed_low_support"]
                subsets[(gap_name, vol_lower, low_support)] = base.loc[mask].copy()
    print(f"子集完成：{len(subsets)} 个，{time.time() - t0:.1f}s")
    for key in sorted(subsets, key=lambda x: (x[0], x[1], x[2])):
        print(f"  {key}: {len(subsets[key]):,} 条")

    print("预取跌停顺延行情 ...")
    t0 = time.time()
    wanted = wanted_delay_pairs(base, calendar, DEFAULT_MAX_DELAY_DAYS)
    delay_cache = with_retry(
        lambda: preload_delay_cache(wanted), "预取顺延行情", attempts=3, wait=10
    )
    print(f"顺延缓存完成：{time.time() - t0:.1f}s")

    results: list[dict] = []
    period_rows_all: list[dict] = []
    t0 = time.time()
    done = 0
    for gap_name, gap_lo, gap_hi in GAP_INTERVALS:
        for vol_lower in VOL_LOWERS:
            for low_support in LOW_SUPPORTS:
                sub0 = subsets[(gap_name, vol_lower, low_support)]
                if len(sub0) < 200:
                    continue
                for sell_n in SELL_NS:
                    for tp in TAKE_PROFITS:
                        sub = sub0.copy()
                        ex = build_exit_plan(sub, tp, sell_n)
                        cash_input = cash.build_cash_input(ex)
                        trades = cash.calc_trades(
                            cash_input,
                            make_args(sell_n),
                            exit_tiers=None,
                            calendar=calendar,
                            price_cache=delay_cache,
                        )
                        results.append(
                            summarize(
                                trades,
                                gap_name,
                                gap_lo,
                                gap_hi,
                                tp,
                                low_support,
                                sell_n,
                                vol_lower,
                            )
                        )
                        period_rows_all.extend(
                            period_rows(
                                trades,
                                gap_name,
                                tp,
                                low_support,
                                sell_n,
                                vol_lower,
                            )
                        )
                        done += 1
            if done % 200 < 7:
                print(f"  已完成 {done:,}/{total_combos:,} 组，{time.time() - t0:.1f}s")

    print(f"网格完成：{done:,} 组，{time.time() - t0:.1f}s")

    df = pd.DataFrame(results)
    df["target_signal"] = df["n_per_year"].between(
        TARGET_PER_YEAR_MIN, TARGET_PER_YEAR_MAX
    )
    df["all_years_pos"] = (
        (df["n_years"] >= 8)
        & (df["pos_years"] == df["n_years"])
        & (df["min_year_mean_pct"] > 0)
    )
    df["half_robust"] = (
        (df["n_halves"] >= 16)
        & (df["pos_halves"] >= df["n_halves"] - 1)
        & (df["min_half_mean_pct"] > -0.2)
    )
    df["quarter_robust"] = (
        (df["n_quarters"] >= 30) & (df["quarter_positive_ratio"] >= 0.75)
    )
    df["robust"] = (
        df["target_signal"]
        & df["all_years_pos"]
        & df["half_robust"]
        & df["quarter_robust"]
    )

    # 稳健得分：排名百分位加权，避免不同量纲互相压制。
    candidates = df[df["target_signal"]].copy()
    if not candidates.empty:
        candidates["robust_score"] = (
            0.35 * candidates["min_year_mean_pct"].rank(pct=True)
            + 0.25 * candidates["min_half_mean_pct"].rank(pct=True)
            + 0.20 * candidates["mean_pct"].rank(pct=True)
            + 0.10 * candidates["quarter_positive_ratio"].rank(pct=True)
            + 0.10 * candidates["total_net_pnl_wan"].rank(pct=True)
        )
        df = df.merge(
            candidates[["gap_name", "tp", "low_support", "sell_n", "vol_lower", "robust_score"]],
            on=["gap_name", "tp", "low_support", "sell_n", "vol_lower"],
            how="left",
        )

    df = df.sort_values(
        ["robust", "min_year_mean_pct", "min_half_mean_pct", "mean_pct"],
        ascending=[False, False, False, False],
    )
    df.to_csv(out_dir / "grid_results.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(period_rows_all).to_csv(
        out_dir / "grid_periods.csv", index=False, encoding="utf-8-sig"
    )

    yearly = pd.DataFrame(period_rows_all)
    if not yearly.empty:
        yearly = yearly[yearly["period_type"] == "year"]
    yearly.to_csv(out_dir / "grid_yearly.csv", index=False, encoding="utf-8-sig")

    meta = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "start": start,
        "end": end,
        "hit_samples": int(len(base)),
        "total_combos": int(done),
        "gap_intervals": GAP_INTERVALS,
        "take_profits": TAKE_PROFITS,
        "low_supports": LOW_SUPPORTS,
        "sell_ns": SELL_NS,
        "vol_lowers": VOL_LOWERS,
        "position": DEFAULT_POSITION,
        "lot_mode": DEFAULT_LOT_MODE,
        "max_delay_days": DEFAULT_MAX_DELAY_DAYS,
        "commission": DEFAULT_COMMISSION,
        "min_commission": DEFAULT_MIN_COMMISSION,
        "stamp": DEFAULT_STAMP,
        "transfer": DEFAULT_TRANSFER,
        "slippage": DEFAULT_SLIPPAGE,
        "year_min_n": YEAR_MIN_N,
        "half_min_n": HALF_MIN_N,
        "quarter_min_n": QUARTER_MIN_N,
        "target_per_year_min": TARGET_PER_YEAR_MIN,
        "target_per_year_max": TARGET_PER_YEAR_MAX,
        "delay_cache_pairs": len(wanted),
    }
    (out_dir / "grid_run_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )

    print(f"结果已写入：{out_dir}")
    print(f"  组合数：{len(df):,}；满足目标信号数：{int(df['target_signal'].sum()):,}；"
          f"稳健组合：{int(df['robust'].sum()):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
