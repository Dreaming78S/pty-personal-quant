"""limit_up_pullback（涨停回马枪）收益参数网格搜索。

搜索参数：
- 入场 T+1 开盘区间（ENTRY_GAPS）
- 最长持有 T+N（SELL_NS）
- 信号日涨幅区间（RISE_RANGES）
- 动态止盈分档（EXIT_PROFILES）

评估口径：
- 逐笔现金口径，复用 limit_up_pullback_returns.py 的 build_samples/calc_trades；
- 默认统计 2018-01-01 至今；
- 2024-09-20 ~ 2024-10-10 视为特殊行情窗口，默认从稳健性统计中剔除，
  但仍单独输出该窗口的表现；
- 按年、按季度统计平均净收益率/胜率，优先选择多年、多季度都为正的参数，
  而不是只看全区间总收益；
- 网格保持粗粒度，避免过拟合。

用法：
    uv run python tmp_scripts/limit_up_pullback_grid_search.py
    uv run python tmp_scripts/limit_up_pullback_grid_search.py --start 2018-01-01 --end latest
    uv run python tmp_scripts/limit_up_pullback_grid_search.py --max-combos 20  # 调试用
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
TMP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(TMP_DIR))

import limit_up_pullback_returns as base  # noqa: E402

DEFAULT_START = "20180101"
DEFAULT_END = "latest"
DEFAULT_EVENT_START = "20240920"
DEFAULT_EVENT_END = "20241010"
DEFAULT_MAX_DELAY_DAYS = 10
DEFAULT_POSITION = 100_000.0
DEFAULT_MIN_YEAR_TRADES = 30
DEFAULT_MIN_QUARTER_TRADES = 15
DEFAULT_MIN_CLEAN_TRADES = 300


# ==============================================================================
# 粗粒度网格（避免过拟合）
# 每个 tuple 都是闭区间；entry gap 为原始价，相对 T 日收盘。
ENTRY_GAPS: tuple[tuple[float, float], ...] = (
    (-0.05, 0.00),   # 低开
    (-0.02, 0.02),   # 平开附近
    (0.00, 0.03),    # 小幅高开
    (0.00, 0.05),    # 高开
    (-0.03, 0.03),   # 平开附近放宽
)

SELL_NS: tuple[int, ...] = (2, 3, 4, 5)

# 信号日涨幅（%）；策略本身要求 >2%，所以下限从 2 开始。
RISE_RANGES: tuple[tuple[float, float], ...] = (
    (2.0, 5.0),
    (2.0, 7.0),
    (2.0, 10.0),
    (3.0, 7.0),
    (3.0, 10.0),
    (5.0, 10.0),
    (5.0, 15.0),
)


def _tiers(rates: tuple[float, float, float, float]) -> tuple:
    """按 T+1 收盘对买入价涨幅分档，构造四段止盈/止损阈值。"""
    a, b, c, d = rates
    return (
        (None, -0.05, a),
        (-0.05, 0.00, b),
        (0.00, 0.05, c),
        (0.05, None, d),
    )


# 固定阈值 + 少量分档组合；不细分成 0.5% 步长。
EXIT_PROFILES: dict[str, tuple] = {
    "fixed_1": _tiers((0.01, 0.01, 0.01, 0.01)),
    "fixed_2": _tiers((0.02, 0.02, 0.02, 0.02)),
    "fixed_3": _tiers((0.03, 0.03, 0.03, 0.03)),
    "fixed_4": _tiers((0.04, 0.04, 0.04, 0.04)),
    "fixed_5": _tiers((0.05, 0.05, 0.05, 0.05)),
    "fixed_6": _tiers((0.06, 0.06, 0.06, 0.06)),
    "defensive_2346": _tiers((0.02, 0.03, 0.04, 0.06)),
    "tiered_1235": _tiers((0.01, 0.02, 0.03, 0.05)),
    "tiered_2358": _tiers((0.02, 0.03, 0.05, 0.08)),
    "momentum_3458": _tiers((0.03, 0.04, 0.05, 0.08)),
}


def compact_date(value: str) -> str:
    return pd.Timestamp(value).strftime("%Y%m%d")


def resolve_end_date(value: str) -> str:
    if value is None or str(value).strip().lower() in ("", "latest", "none"):
        max_hit = base.db.scalar(f"SELECT MAX(trade_date) FROM {base.HIT_TABLE}")
        if not max_hit:
            raise SystemExit(f"{base.HIT_TABLE} 为空，请先执行 hits update")
        return str(max_hit)
    return compact_date(value)


def preload_prices(
    hits: pd.DataFrame,
    calendar: list[str],
    max_sell_n: int,
    max_delay_days: int,
) -> pd.DataFrame:
    """预取每个命中样本 T-2 .. T+max_sell_n+max_delay 的行情。"""
    date_pos = {d: i for i, d in enumerate(calendar)}
    keys: set[tuple[str, str]] = set()
    horizon = max_sell_n + max_delay_days
    for code, hit_date in zip(hits["ts_code"], hits["hit_date"]):
        pos = date_pos.get(str(hit_date))
        if pos is None:
            continue
        for offset in range(-2, horizon + 1):
            idx = pos + offset
            if 0 <= idx < len(calendar):
                keys.add((str(code), calendar[idx]))
    return base.load_prices_by_keys(keys)


def _metrics(df: pd.DataFrame) -> dict:
    if df.empty:
        return {
            "n": 0,
            "total_pnl": np.nan,
            "mean_pnl": np.nan,
            "mean_ret": np.nan,
            "median_ret": np.nan,
            "win_rate": np.nan,
            "std_ret": np.nan,
        }
    ret = pd.to_numeric(df["net_return"], errors="coerce")
    pnl = pd.to_numeric(df["net_pnl"], errors="coerce")
    valid = ret.notna() & pnl.notna() & np.isfinite(ret) & np.isfinite(pnl)
    ret = ret[valid]
    pnl = pnl[valid]
    if ret.empty:
        return {
            "n": 0,
            "total_pnl": np.nan,
            "mean_pnl": np.nan,
            "mean_ret": np.nan,
            "median_ret": np.nan,
            "win_rate": np.nan,
            "std_ret": np.nan,
        }
    return {
        "n": len(ret),
        "total_pnl": float(pnl.sum()),
        "mean_pnl": float(pnl.mean()),
        "mean_ret": float(ret.mean()),
        "median_ret": float(ret.median()),
        "win_rate": float((pnl > 0).mean()),
        "std_ret": float(ret.std(ddof=1)) if len(ret) > 1 else np.nan,
    }


def _group_metrics(df: pd.DataFrame, by: str) -> pd.DataFrame:
    rows = []
    for key, group in df.groupby(by, sort=True):
        metrics = _metrics(group)
        metrics[by] = key
        rows.append(metrics)
    return pd.DataFrame(rows)


def _minimum_mean(group: pd.DataFrame, min_n: int) -> float:
    if group.empty:
        return np.nan
    valid = group[group["n"] >= min_n]
    if valid.empty:
        return np.nan
    return float(valid["mean_ret"].min())


def _median_mean(group: pd.DataFrame, min_n: int) -> float:
    if group.empty:
        return np.nan
    valid = group[group["n"] >= min_n]
    if valid.empty:
        return np.nan
    return float(valid["mean_ret"].median())


def evaluate_combo(
    hits_raw: pd.DataFrame,
    prices: pd.DataFrame,
    calendar: list[str],
    price_cache: dict,
    entry_gap: tuple[float, float],
    sell_n: int,
    rise_range: tuple[float, float],
    exit_name: str,
    exit_tiers: tuple,
    min_year_trades: int,
    min_quarter_trades: int,
    event_start: str,
    event_end: str,
    over_ma5: bool | None = None,
) -> tuple[dict, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """返回 (汇总指标, 逐笔交易, 分年统计, 分季度统计)。"""
    if over_ma5 is None:
        over_ma5 = base.DEFAULT_ENABLE_OVER_MA5
    hits = base.attach_dates(hits_raw, calendar, "unlimited", sell_n)
    filters = base.StrategyFilters(
        selection_day_rise=rise_range,
        enable_over_ma5=over_ma5,
    )
    samples = base.build_samples(
        hits,
        prices,
        "unlimited",
        exit_tiers,
        (entry_gap,),
        filters,
        delta_pct=0.0,
        compute_reasons=False,
        sell_n=sell_n,
    )
    included = samples[samples["included"]].copy()
    if included.empty:
        return (
            {"n_clean": 0, "n_full": 0, "n_event": 0},
            pd.DataFrame(),
            pd.DataFrame(),
            pd.DataFrame(),
        )

    cash_input = base.build_cash_input(included)
    calc_args = SimpleNamespace(
        delta=0.0,
        position=DEFAULT_POSITION,
        lot_mode="floor",
        max_delay_days=DEFAULT_MAX_DELAY_DAYS,
        slippage=0.0,
        commission=base.DEFAULT_COMMISSION,
        min_commission=base.DEFAULT_MIN_COMMISSION,
        stamp=base.DEFAULT_STAMP,
        transfer=base.DEFAULT_TRANSFER,
        sell_n=sell_n,
    )
    trades = base.calc_trades(
        cash_input, calc_args, calendar=calendar, price_cache=price_cache
    )
    trades = trades[trades["exit_status"] == "已卖出"].copy()
    trades["hit_date"] = trades["hit_date"].astype(str)
    trades["net_pnl"] = pd.to_numeric(trades["net_pnl"], errors="coerce")
    trades["net_return"] = pd.to_numeric(trades["net_return"], errors="coerce")
    trades = trades[trades["net_pnl"].notna() & trades["net_return"].notna()].copy()
    if trades.empty:
        return (
            {"n_clean": 0, "n_full": 0, "n_event": 0},
            trades,
            pd.DataFrame(),
            pd.DataFrame(),
        )

    trades["year"] = trades["hit_date"].str[:4]
    month = trades["hit_date"].str[4:6].astype(int)
    trades["quarter"] = (
        trades["year"] + "Q" + ((month - 1) // 3 + 1).astype(str)
    )
    trades["is_event"] = trades["hit_date"].between(event_start, event_end)

    full = _metrics(trades)
    event = _metrics(trades[trades["is_event"]])
    clean = trades[~trades["is_event"]].copy()
    clean_metrics = _metrics(clean)
    yearly = _group_metrics(clean, "year")
    quarterly = _group_metrics(clean, "quarter")

    first_half = _metrics(clean[clean["year"] <= "2022"])
    second_half = _metrics(clean[clean["year"] >= "2023"])
    recent = _metrics(clean[clean["year"] >= "2025"])

    years_cover = int((yearly["n"] >= min_year_trades).sum()) if not yearly.empty else 0
    quarters_cover = (
        int((quarterly["n"] >= min_quarter_trades).sum())
        if not quarterly.empty
        else 0
    )
    years_positive = (
        int(
            (
                (yearly["n"] >= min_year_trades)
                & (yearly["mean_ret"] > 0)
            ).sum()
        )
        if not yearly.empty
        else 0
    )
    quarters_positive = (
        int(
            (
                (quarterly["n"] >= min_quarter_trades)
                & (quarterly["mean_ret"] > 0)
            ).sum()
        )
        if not quarterly.empty
        else 0
    )

    result = {
        "exit_profile": exit_name,
        "entry_gap_lo": entry_gap[0],
        "entry_gap_hi": entry_gap[1],
        "sell_n": sell_n,
        "rise_lo": rise_range[0],
        "rise_hi": rise_range[1],
        "n_full": full["n"],
        "total_pnl_full": full["total_pnl"],
        "mean_ret_full": full["mean_ret"],
        "median_ret_full": full["median_ret"],
        "win_rate_full": full["win_rate"],
        "n_event": event["n"],
        "total_pnl_event": event["total_pnl"],
        "mean_ret_event": event["mean_ret"],
        "n_clean": clean_metrics["n"],
        "total_pnl_clean": clean_metrics["total_pnl"],
        "mean_pnl_clean": clean_metrics["mean_pnl"],
        "mean_ret_clean": clean_metrics["mean_ret"],
        "median_ret_clean": clean_metrics["median_ret"],
        "win_rate_clean": clean_metrics["win_rate"],
        "std_ret_clean": clean_metrics["std_ret"],
        "mean_ret_2018_2022": first_half["mean_ret"],
        "mean_ret_2023_2026": second_half["mean_ret"],
        "mean_ret_2025_2026": recent["mean_ret"],
        "min_half_mean": min(
            x for x in (first_half["mean_ret"], second_half["mean_ret"])
            if pd.notna(x)
        )
        if pd.notna(first_half["mean_ret"]) and pd.notna(second_half["mean_ret"])
        else np.nan,
        "years_cover": years_cover,
        "years_positive": years_positive,
        "quarters_cover": quarters_cover,
        "quarters_positive": quarters_positive,
        "min_year_mean": _minimum_mean(yearly, min_year_trades),
        "median_year_mean": _median_mean(yearly, min_year_trades),
        "min_quarter_mean": _minimum_mean(quarterly, min_quarter_trades),
        "median_quarter_mean": _median_mean(quarterly, min_quarter_trades),
    }
    return result, trades, yearly, quarterly


def build_report(
    results: pd.DataFrame,
    top_yearly: pd.DataFrame,
    top_quarterly: pd.DataFrame,
    args: argparse.Namespace,
    start: str,
    end: str,
    generated_at: str,
) -> str:
    robust_mask = (
        (results["n_clean"] >= args.min_clean_trades)
        & (results["min_year_mean"] >= args.max_worst_year)
        & (results["min_quarter_mean"] >= args.max_worst_quarter)
    )
    passed = results[robust_mask].copy()
    if passed.empty:
        passed = results[results["n_clean"] >= args.min_clean_trades].copy()
    passed = passed.sort_values(
        by=[
            "years_positive",
            "quarters_positive",
            "mean_ret_clean",
            "min_half_mean",
            "min_year_mean",
            "min_quarter_mean",
        ],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True)
    top = passed.head(args.top_n)

    def fmt_pct(value) -> str:
        if value is None or pd.isna(value):
            return "-"
        return f"{value * 100:+.2f}%"

    def fmt_money(value) -> str:
        if value is None or pd.isna(value):
            return "-"
        return f"{value:,.0f}"

    def combo_label(row) -> str:
        return (
            f"gap[{row.entry_gap_lo:+.2f},{row.entry_gap_hi:+.2f}] "
            f"N={int(row.sell_n)} rise[{row.rise_lo:g},{row.rise_hi:g}] "
            f"{row.exit_profile}"
        )

    top_rows = []
    for row in top.itertuples(index=False):
        top_rows.append(
            {
                "参数": combo_label(row),
                "稳健分": int(row.stability_score),
                "clean样本": int(row.n_clean),
                "clean平均收益率": fmt_pct(row.mean_ret_clean),
                "clean中位收益率": fmt_pct(row.median_ret_clean),
                "clean胜率": fmt_pct(row.win_rate_clean),
                "正收益年数": f"{int(row.years_positive)}/{int(row.years_cover)}",
                "最差年": fmt_pct(row.min_year_mean),
                "年收益中位数": fmt_pct(row.median_year_mean),
                "正收益季度": f"{int(row.quarters_positive)}/{int(row.quarters_cover)}",
                "最差季度": fmt_pct(row.min_quarter_mean),
                "2018-2022": fmt_pct(row.mean_ret_2018_2022),
                "2023-2026": fmt_pct(row.mean_ret_2023_2026),
                "2025-2026": fmt_pct(row.mean_ret_2025_2026),
                "特殊窗口样本": int(row.n_event),
                "特殊窗口平均": fmt_pct(row.mean_ret_event),
                "全区间平均": fmt_pct(row.mean_ret_full),
            }
        )

    lines = [
        "# limit_up_pullback 参数网格搜索",
        "",
        f"- 生成时间：{generated_at}",
        f"- 统计区间：`{start}` ~ `{end}`",
        f"- 特殊行情窗口（从稳健性统计剔除）：`{args.event_start}` ~ `{args.event_end}`",
        f"- 网格组合数：{len(results)}（有效组合 {len(passed)}）",
        f"- 固定条件：信号日站上 MA5 = {'要求' if args.over_ma5 else '不要求'}",
        f"- 每年最少样本：{args.min_year_trades}；每季度最少样本：{args.min_quarter_trades}",
        f"- 全区间最少样本：{args.min_clean_trades}",
        f"- 稳健候选约束：最差年 >= {args.max_worst_year * 100:+.2f}%，"
        f"最差季度 >= {args.max_worst_quarter * 100:+.2f}%",
        "",
        "## 参数网格",
        "",
        f"- 入场区间：{', '.join(f'[{a:+.2f}, {b:+.2f}]' for a, b in ENTRY_GAPS)}",
        f"- 持有到 T+N：{', '.join(map(str, SELL_NS))}",
        f"- 信号日涨幅：{', '.join(f'[{a:g}, {b:g}]' for a, b in RISE_RANGES)}",
        f"- 止盈分档：{', '.join(EXIT_PROFILES)}",
        "",
        "## 排名前 %d 的参数" % args.top_n,
        "",
        "排序优先：正收益年数 → 正收益季度数 → clean 平均收益率 → 两段半区最差均值 → 最差年 → 最差季度；"
        "并先过滤掉最差年/最差季度超过阈值的组合。",
        "",
        "| " + " | ".join(top_rows[0].keys()) + " |" if top_rows else "_无_",
        "|" + "|".join(["---"] * len(top_rows[0])) + "|" if top_rows else "",
    ]
    if top_rows:
        for row in top_rows:
            lines.append("| " + " | ".join(str(row[k]) for k in top_rows[0]) + " |")

    best_label = combo_label(top.iloc[0]) if not top.empty else "-"
    lines.extend(
        [
            "",
            "## 推荐参数",
            "",
            f"按稳健性排序的第一组：`{best_label}`",
            "",
            "优先看 2025-2026 和两段半区是否仍为正；如果只是 2018-2022 好、近期转负，",
            "不建议直接采用。2024-09 特殊窗口的表现单独列示，不参与排名。",
            "",
            "## 推荐参数分年（clean）",
            "",
        ]
    )
    if not top.empty:
        label = combo_label(top.iloc[0])
        yearly = top_yearly[top_yearly["combo"] == label]
        rows = []
        for row in yearly.itertuples(index=False):
            rows.append(
                {
                    "年份": row.year,
                    "样本数": int(row.n),
                    "平均收益率": fmt_pct(row.mean_ret),
                    "中位收益率": fmt_pct(row.median_ret),
                    "胜率": fmt_pct(row.win_rate),
                    "净盈亏": fmt_money(row.total_pnl),
                }
            )
        lines.append(
            "| " + " | ".join(rows[0].keys()) + " |" if rows else "_无_"
        )
        if rows:
            lines.append("|" + "|".join(["---"] * len(rows[0])) + "|")
            for row in rows:
                lines.append("| " + " | ".join(str(row[k]) for k in rows[0]) + " |")

    lines.extend(["", "## 推荐参数分季度（clean）", ""])
    if not top.empty:
        label = combo_label(top.iloc[0])
        quarterly = top_quarterly[top_quarterly["combo"] == label]
        rows = []
        for row in quarterly.itertuples(index=False):
            rows.append(
                {
                    "季度": row.quarter,
                    "样本数": int(row.n),
                    "平均收益率": fmt_pct(row.mean_ret),
                    "中位收益率": fmt_pct(row.median_ret),
                    "胜率": fmt_pct(row.win_rate),
                    "净盈亏": fmt_money(row.total_pnl),
                }
            )
        lines.append(
            "| " + " | ".join(rows[0].keys()) + " |" if rows else "_无_"
        )
        if rows:
            lines.append("|" + "|".join(["---"] * len(rows[0])) + "|")
            for row in rows:
                lines.append("| " + " | ".join(str(row[k]) for k in rows[0]) + " |")

    lines.extend(
        [
            "",
            "## 口径说明",
            "",
            "- 每笔 10 万预算、整手、佣金/印花税/过户费、跌停顺延，和 `limit_up_pullback_returns.py` 一致。",
            "- 同一交易日多个信号会同时占用资金；这里仍是逐笔独立口径，不是组合净值。",
            "- 分年/分季度统计使用 clean 样本（剔除特殊窗口），特殊窗口仅单独展示。",
            "- 网格为粗粒度组合；排名只用于筛选稳健候选，不代表样本外保证。",
            "",
            "## 输出文件",
            "",
            "- `grid_results.csv`：全部组合指标",
            "- `grid_yearly_all.csv`：全部组合的分年统计",
            "- `grid_quarterly_all.csv`：全部组合的分季度统计",
            "- `grid_yearly_top.csv`：前 N 组的分年统计",
            "- `grid_quarterly_top.csv`：前 N 组的分季度统计",
            "- `run_meta.json`：运行参数",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="limit_up_pullback 参数网格搜索")
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument("--event-start", default=DEFAULT_EVENT_START)
    parser.add_argument("--event-end", default=DEFAULT_EVENT_END)
    parser.add_argument(
        "--over-ma5",
        "--enable-over-ma5",
        dest="over_ma5",
        action=argparse.BooleanOptionalAction,
        default=base.DEFAULT_ENABLE_OVER_MA5,
        help=(
            "固定是否要求信号日站上 MA5；默认沿用 "
            f"limit_up_pullback_returns.py 的 DEFAULT_ENABLE_OVER_MA5="
            f"{base.DEFAULT_ENABLE_OVER_MA5}"
        ),
    )
    parser.add_argument("--min-year-trades", type=int, default=DEFAULT_MIN_YEAR_TRADES)
    parser.add_argument(
        "--min-quarter-trades", type=int, default=DEFAULT_MIN_QUARTER_TRADES
    )
    parser.add_argument(
        "--min-clean-trades", type=int, default=DEFAULT_MIN_CLEAN_TRADES
    )
    parser.add_argument(
        "--max-worst-year",
        type=float,
        default=-0.003,
        help="稳健候选允许的最差年度平均收益率，默认 -0.003（-0.3%%）",
    )
    parser.add_argument(
        "--max-worst-quarter",
        type=float,
        default=-0.015,
        help="稳健候选允许的最差季度平均收益率，默认 -0.015（-1.5%%）",
    )
    parser.add_argument("--top-n", type=int, default=20)
    parser.add_argument(
        "--max-combos",
        type=int,
        default=0,
        help="只跑前 N 个组合（调试用）；0 表示全部",
    )
    parser.add_argument("--output-dir", default="outputs/limit_up_pullback_grid_search")
    args = parser.parse_args(argv)

    start = compact_date(args.start)
    end = resolve_end_date(args.end)
    if start > end:
        raise SystemExit(f"起始日期 {start} 晚于结束日期 {end}")

    hits_raw = base.load_hits(start, end)
    if hits_raw.empty:
        raise SystemExit("指定区间没有命中样本")
    calendar = base.load_calendar()
    max_sell_n = max(SELL_NS)
    print(
        f"命中样本 {len(hits_raw):,} 条，"
        f"预取行情 T-2..T+{max_sell_n + DEFAULT_MAX_DELAY_DAYS} ..."
    )
    prices = preload_prices(
        hits_raw, calendar, max_sell_n, DEFAULT_MAX_DELAY_DAYS
    )
    if prices.empty:
        raise SystemExit("没有读取到行情数据")
    price_cache = base.build_price_cache(prices)
    print(f"行情行数：{len(prices):,}")

    combos = [
        (entry_gap, sell_n, rise_range, exit_name, exit_tiers)
        for entry_gap in ENTRY_GAPS
        for sell_n in SELL_NS
        for rise_range in RISE_RANGES
        for exit_name, exit_tiers in EXIT_PROFILES.items()
    ]
    if args.max_combos > 0:
        combos = combos[: args.max_combos]
    print(f"开始网格搜索：{len(combos)} 组 ...")

    started = time.perf_counter()
    results: list[dict] = []
    yearly_rows: list[dict] = []
    quarterly_rows: list[dict] = []
    for i, (entry_gap, sell_n, rise_range, exit_name, exit_tiers) in enumerate(
        combos, start=1
    ):
        result, trades, yearly, quarterly = evaluate_combo(
            hits_raw,
            prices,
            calendar,
            price_cache,
            entry_gap,
            sell_n,
            rise_range,
            exit_name,
            exit_tiers,
            args.min_year_trades,
            args.min_quarter_trades,
            args.event_start,
            args.event_end,
            over_ma5=args.over_ma5,
        )
        label = (
            f"gap[{entry_gap[0]:+.2f},{entry_gap[1]:+.2f}] "
            f"N={sell_n} rise[{rise_range[0]:g},{rise_range[1]:g}] "
            f"{exit_name}"
        )
        result["combo"] = label
        results.append(result)
        for group_name, group_df, target in (
            ("year", yearly, yearly_rows),
            ("quarter", quarterly, quarterly_rows),
        ):
            for row in group_df.itertuples(index=False):
                target.append(
                    {
                        "combo": label,
                        group_name: getattr(row, group_name),
                        "n": row.n,
                        "total_pnl": row.total_pnl,
                        "mean_pnl": row.mean_pnl,
                        "mean_ret": row.mean_ret,
                        "median_ret": row.median_ret,
                        "win_rate": row.win_rate,
                    }
                )
        if i % 10 == 0 or i == len(combos):
            elapsed = time.perf_counter() - started
            print(f"  {i}/{len(combos)}，已用 {elapsed:.1f}s")

    results_df = pd.DataFrame(results)
    results_df["stability_score"] = (
        results_df["years_positive"] * 4 + results_df["quarters_positive"]
    )
    # 稳健候选先过滤掉深回撤组合，再按年度/季度正收益数量排序。
    # 这样不会让“季度多但某年/某季巨亏”的组合仅凭平均值排到前面。
    robust_mask = (
        (results_df["n_clean"] >= args.min_clean_trades)
        & (results_df["min_year_mean"] >= args.max_worst_year)
        & (results_df["min_quarter_mean"] >= args.max_worst_quarter)
    )
    passed = results_df[robust_mask].copy()
    if passed.empty:
        print(
            "警告：没有组合通过最差年/最差季度限制，退回到仅按样本数过滤。"
        )
        passed = results_df[results_df["n_clean"] >= args.min_clean_trades].copy()
    passed = passed.sort_values(
        by=[
            "years_positive",
            "quarters_positive",
            "mean_ret_clean",
            "min_half_mean",
            "min_year_mean",
            "min_quarter_mean",
        ],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True)
    results_df = results_df.sort_values(
        by=[
            "years_positive",
            "quarters_positive",
            "mean_ret_clean",
            "min_half_mean",
            "min_year_mean",
            "min_quarter_mean",
        ],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True)
    top_labels = passed.head(args.top_n)["combo"].tolist()
    all_yearly = pd.DataFrame(yearly_rows)
    all_quarterly = pd.DataFrame(quarterly_rows)
    top_yearly = all_yearly[all_yearly["combo"].isin(top_labels)].copy()
    top_quarterly = all_quarterly[all_quarterly["combo"].isin(top_labels)].copy()

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    run_dir = Path(args.output_dir) / (
        f"grid_{datetime.now():%Y%m%d_%H%M%S_%f}"
    )
    run_dir.mkdir(parents=True, exist_ok=True)
    results_df.to_csv(run_dir / "grid_results.csv", index=False, encoding="utf-8-sig")
    all_yearly.to_csv(
        run_dir / "grid_yearly_all.csv", index=False, encoding="utf-8-sig"
    )
    all_quarterly.to_csv(
        run_dir / "grid_quarterly_all.csv", index=False, encoding="utf-8-sig"
    )
    top_yearly.to_csv(
        run_dir / "grid_yearly_top.csv", index=False, encoding="utf-8-sig"
    )
    top_quarterly.to_csv(
        run_dir / "grid_quarterly_top.csv", index=False, encoding="utf-8-sig"
    )
    meta = {
        "generated_at": generated_at,
        "start": start,
        "end": end,
        "event_window": [args.event_start, args.event_end],
        "grid_size": len(combos),
        "entry_gaps": [list(x) for x in ENTRY_GAPS],
        "sell_ns": list(SELL_NS),
        "rise_ranges": [list(x) for x in RISE_RANGES],
        "exit_profiles": {
            name: base.tiers_to_jsonable(tiers)
            for name, tiers in EXIT_PROFILES.items()
        },
        "over_ma5": args.over_ma5,
        "min_year_trades": args.min_year_trades,
        "min_quarter_trades": args.min_quarter_trades,
        "min_clean_trades": args.min_clean_trades,
        "max_worst_year": args.max_worst_year,
        "max_worst_quarter": args.max_worst_quarter,
        "top_n": args.top_n,
        "prices_rows": len(prices),
    }
    (run_dir / "run_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    report = build_report(
        results_df,
        top_yearly,
        top_quarterly,
        args,
        start,
        end,
        generated_at,
    )
    (run_dir / "report.md").write_text(report, encoding="utf-8")

    print("")
    print("Top 10（按稳健性排序）:")
    cols = [
        "combo",
        "n_clean",
        "mean_ret_clean",
        "median_ret_clean",
        "win_rate_clean",
        "years_positive",
        "quarters_positive",
        "min_year_mean",
        "min_quarter_mean",
        "mean_ret_2025_2026",
    ]
    show = passed.head(10)[cols].copy()
    for col in ("mean_ret_clean", "median_ret_clean", "win_rate_clean",
                "min_year_mean", "min_quarter_mean", "mean_ret_2025_2026"):
        show[col] = show[col].map(lambda x: f"{x * 100:+.2f}%" if pd.notna(x) else "-")
    print(show.to_string(index=False))
    print("")
    print(f"结果目录：{run_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
