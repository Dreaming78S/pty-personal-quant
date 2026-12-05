"""统计 A 股高开比例（系统默认股票池，2018 年起）。

口径：
- 股票池：与命中表默认口径一致（沪深主板、非 ST、上市满 60 个交易日、
  非停牌），并按 stock_basic 过滤旧代码别名；
- 高开：开盘价 > 交易所除权后昨收（pre_close），即
  raw_open / raw_pre_close - 1 > 0；平开、低开分别统计；
- 区间：默认 2018-01-01 起至本地缓存最新交易日；
- 样本：剔除无昨收、无成交的异常行；分母为当日股票池内有有效行情的股票数；
- 输出：只打印汇总数字，不写报告文件。

用法：
    uv run python tmp_scripts/gap_open_stats.py
    uv run python tmp_scripts/gap_open_stats.py --start 2020-01-01 --end 2024-12-31
    uv run python tmp_scripts/gap_open_stats.py --top 10 --min-days 500
    uv run python tmp_scripts/gap_open_stats.py --ensure   # 先从 MySQL 刷新缓存
"""

from __future__ import annotations

import argparse
import bisect
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(ROOT)

from quant.data import cache  # noqa: E402
# 复用 loader 的股票池口径（含 ST 区间、上市天数、停牌判定），避免与策略漂移。
from quant.engine.loader import (  # noqa: E402
    UniverseFilters,
    _date_ranks,
    _st_flags,
    eligibility_mask,
)
from quant.utils.codes import board_of  # noqa: E402

DEFAULT_START = "20180101"
DEFAULT_TOP = 5
DEFAULT_MIN_DAYS = 250


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="A股高开比例统计（只打印汇总）")
    parser.add_argument("--start", default=DEFAULT_START,
                        help=f"起始日期，默认 {DEFAULT_START}（支持 YYYY-MM-DD / YYYYMMDD）")
    parser.add_argument("--end", default="latest",
                        help="结束日期，默认 latest（缓存最新交易日）")
    parser.add_argument("--top", type=int, default=DEFAULT_TOP,
                        help=f"个股最高/最低展示数量，默认 {DEFAULT_TOP}")
    parser.add_argument("--min-days", type=int, default=DEFAULT_MIN_DAYS,
                        help=f"个股排名的最少有效交易日数，默认 {DEFAULT_MIN_DAYS}")
    parser.add_argument("--ensure", action="store_true",
                        help="先从 MySQL 刷新本地缓存（需要 .env 和数据库连接）")
    return parser.parse_args(argv)


def normalize_date(value: str, *, allow_latest: bool = False) -> str | None:
    text = value.strip()
    if allow_latest and text.lower() == "latest":
        return None
    compact = text.replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        raise SystemExit(f"日期格式无效：{value}（支持 YYYY-MM-DD / YYYYMMDD）")
    try:
        pd.Timestamp(compact)
    except ValueError:
        raise SystemExit(f"日期无效：{value}") from None
    return compact


def fmt_date(value: str) -> str:
    return f"{value[:4]}-{value[4:6]}-{value[6:]}"


def pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def build_universe(start: str, end: str | None,
                   extra_columns: tuple[str, ...] = ()) -> tuple[pd.DataFrame, UniverseFilters]:
    trade_cal = cache.load_table("trade_cal")
    basic = cache.load_table(
        "stock_basic", columns=["ts_code", "name", "industry", "list_date"])
    columns = list(dict.fromkeys(
        ["ts_code", "trade_date", "open", "pre_close", "vol", *extra_columns]))
    daily = cache.load_table(
        "daily",
        columns=columns,
        start=start,
        end=end,
    )
    if daily.empty:
        raise SystemExit("指定区间内没有日线数据，请检查 --start/--end 或先更新缓存")

    valid_codes = set(basic["ts_code"].astype(str))
    frame = daily[daily["ts_code"].isin(valid_codes)].copy()
    frame = frame[
        (frame["open"] > 0)
        & (frame["pre_close"] > 0)
        & (frame["vol"].fillna(0) > 0)
    ].copy()

    # board_of 目前会把 302（创业板新代码段）和 689（科创板 CDR）归为 main，
    # 这里按真实板块前缀收紧，避免把创业板/科创板样本算进“沪深主板”。
    frame["board"] = frame["ts_code"].map(board_of)
    frame = frame[
        (frame["board"] == "main")
        & frame["ts_code"].str.startswith(("60", "00"))
    ].copy()

    filters = UniverseFilters(allowed_boards=("main",))

    rank, open_dates = _date_ranks(trade_cal)
    first_rank: dict[str, int] = {}
    for code, list_date in zip(basic["ts_code"], basic["list_date"].astype(str)):
        pos = bisect.bisect_left(open_dates, list_date)
        first_rank[code] = pos if pos < len(open_dates) else len(open_dates)
    rank_series = frame["trade_date"].map(rank)
    first_series = frame["ts_code"].map(first_rank)
    frame["is_new"] = (
        (rank_series - first_series) < filters.min_list_days
    ).fillna(False)

    namechange = cache.load_table(
        "namechange", columns=["ts_code", "name", "start_date", "end_date"])
    frame["is_st"] = _st_flags(frame, namechange)

    suspend = cache.load_table(
        "suspend_d", columns=["ts_code", "trade_date", "suspend_type"])
    suspended = suspend[suspend["suspend_type"].astype(str) == "S"]
    suspended_keys = set(zip(
        suspended["ts_code"].astype(str), suspended["trade_date"].astype(str)))
    frame["suspended"] = pd.MultiIndex.from_arrays([
        frame["ts_code"].astype(str), frame["trade_date"].astype(str),
    ]).isin(suspended_keys)

    frame = frame[eligibility_mask(frame, filters)].copy()
    if frame.empty:
        raise SystemExit("按系统默认股票池过滤后没有样本")

    frame["gap"] = frame["open"] / frame["pre_close"] - 1.0
    frame["up"] = frame["gap"] > 0
    frame["year"] = frame["trade_date"].str[:4]
    return frame, filters


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.top < 0:
        raise SystemExit("--top 不能为负数")
    start = normalize_date(args.start) or DEFAULT_START
    end = normalize_date(args.end, allow_latest=True)

    t0 = time.time()
    if args.ensure:
        print("刷新本地缓存 ...")
        cache.ensure_all(
            ["trade_cal", "stock_basic", "namechange", "daily", "suspend_d"])

    frame, filters = build_universe(start, end)

    n_samples = len(frame)
    n_stocks = frame["ts_code"].nunique()
    n_days = frame["trade_date"].nunique()
    up = frame["up"]
    flat = frame["gap"] == 0
    down = frame["gap"] < 0
    p = float(up.mean())
    ci_pp = 1.96 * np.sqrt(p * (1 - p) / n_samples) * 100

    by_day = frame.groupby("trade_date").agg(
        samples=("up", "size"),
        n_up=("up", "sum"),
        ratio=("up", "mean"),
        mean_gap=("gap", "mean"),
    )
    daily_ratio = by_day["ratio"]
    best_date = daily_ratio.idxmax()
    worst_date = daily_ratio.idxmin()

    year = frame.groupby("year").agg(
        samples=("up", "size"),
        ratio=("up", "mean"),
    )
    year["daily_mean"] = (
        by_day.assign(year=by_day.index.str[:4])
        .groupby("year")["ratio"]
        .mean()
    )

    stock = frame.groupby("ts_code").agg(
        days=("up", "size"),
        up_days=("up", "sum"),
        ratio=("up", "mean"),
        mean_gap=("gap", "mean"),
    )
    quantiles = stock["ratio"].quantile([0.10, 0.25, 0.50, 0.75, 0.90])

    names = cache.load_table(
        "stock_basic", columns=["ts_code", "name"]).set_index("ts_code")["name"]
    ranked = stock[stock["days"] >= args.min_days]
    top = ranked.nlargest(args.top, "ratio") if args.top > 0 else ranked.iloc[0:0]
    bottom = ranked.nsmallest(args.top, "ratio") if args.top > 0 else ranked.iloc[0:0]

    print("=" * 92)
    print("A股高开比例统计（系统默认股票池）")
    print(
        f"  区间：{fmt_date(frame['trade_date'].min())} ~ "
        f"{fmt_date(frame['trade_date'].max())}（{n_days:,} 个交易日）"
    )
    print(
        f"  股票池：沪深主板 / 非ST / 上市满{filters.min_list_days}个交易日 / 非停牌"
    )
    print("  高开定义：开盘价 > 交易所除权后昨收（raw_open / raw_pre_close - 1 > 0）")
    print("-" * 92)
    print(f"样本：{n_samples:,} 个股日 | {n_stocks:,} 只股票 | {n_days:,} 个交易日")
    print(f"高开：{pct(p)}（95% CI ±{ci_pp:.2f}pp）")
    print(f"平开：{pct(flat.mean())} | 低开：{pct(down.mean())}")
    print(
        f"日均高开比例：{pct(daily_ratio.mean())}"
        f"（中位 {pct(daily_ratio.median())}，标准差 {daily_ratio.std() * 100:.2f}pp）"
    )
    print(
        f"单日最高：{fmt_date(best_date)} {pct(daily_ratio.max())} | "
        f"单日最低：{fmt_date(worst_date)} {pct(daily_ratio.min())}"
    )
    print(
        f"平均开盘涨幅：{frame['gap'].mean() * 100:+.2f}% | "
        f"中位：{frame['gap'].median() * 100:+.2f}%"
    )

    print("\n[分年]")
    print(f"{'年份':<8}{'样本数':>12}{'高开比例':>12}{'日均比例':>12}")
    for year_label, row in year.iterrows():
        print(
            f"{year_label:<8}{int(row['samples']):>12,}"
            f"{pct(row['ratio']):>12}{pct(row['daily_mean']):>12}"
        )

    print("\n[按个股]")
    print(
        f"高开比例分位：P10 {pct(quantiles.loc[0.10])} | "
        f"P25 {pct(quantiles.loc[0.25])} | 中位 {pct(quantiles.loc[0.50])} | "
        f"P75 {pct(quantiles.loc[0.75])} | P90 {pct(quantiles.loc[0.90])}"
    )
    print(
        f"高开比例 >50%：{int((stock['ratio'] > 0.5).sum()):,} / {len(stock):,} 只"
    )

    def print_rank(title: str, data: pd.DataFrame) -> None:
        print(title)
        if data.empty:
            print("  （无满足最少交易日门槛的股票）")
            return
        for code, row in data.iterrows():
            name = names.get(code, code)
            print(
                f"  {name}({code})  {pct(row['ratio']):>7}"
                f"  ({int(row['days']):,} 个交易日)"
            )

    print_rank(f"最高 {args.top} 只（有效交易日 ≥{args.min_days}）：", top)
    print_rank(f"最低 {args.top} 只（有效交易日 ≥{args.min_days}）：", bottom)

    print("\n[开盘涨幅阈值]")
    thresholds = (
        (0.0, ">0"),
        (0.01, "≥1%"),
        (0.02, "≥2%"),
        (0.03, "≥3%"),
        (0.05, "≥5%"),
        (0.099, "≥9.9%"),
    )
    for threshold, label in thresholds:
        hit = up if threshold == 0.0 else frame["gap"] >= threshold
        print(f"  {label:<8}{pct(hit.mean()):>10}")

    print("-" * 92)
    print("注：比例分母为当日股票池内有有效行情的股票数；平开计入非高开。")
    print("    个股名称为当前名称；已退市/*ST 股票仅统计其非 ST 期间。")
    print(f"耗时 {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
