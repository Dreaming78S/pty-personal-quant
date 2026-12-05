"""探索 T 日特征对 T+1 高开的影响。

研究因子：
- T 日涨幅（daily.pct_chg，%）；
- T 日换手率（daily_basic.turnover_rate，%）；
- T 日量比（daily_basic.volume_ratio）。

口径：
- 股票池与 hit 表默认口径一致：沪深主板、非 ST、上市满 60 个交易日、非停牌；
- T+1 = 下一个市场交易日；T+1 停牌/无有效行情则剔除；
- 次日高开 = T+1 开盘价 / T+1 交易所除权后昨收 - 1 > 0；
- 剔除 |T+1 开盘涨幅| > 12% 与 |T 日涨跌幅| > 12% 的异常行；
- 仅做描述性统计，不构成因果结论。

输出：
- 控制台摘要；
- outputs/gap_open_drivers_<时间戳>/ 下的 report.md、CSV 和图表；
- --no-report 时只打印控制台。

用法：
    uv run python tmp_scripts/gap_open_drivers.py
    uv run python tmp_scripts/gap_open_drivers.py --start 2020-01-01
    uv run python tmp_scripts/gap_open_drivers.py --no-report
    uv run python tmp_scripts/gap_open_drivers.py --ensure   # 先从 MySQL 刷新缓存
"""

from __future__ import annotations

import argparse
import math
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
TMP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(TMP_DIR))
os.chdir(ROOT)

from quant.data import cache  # noqa: E402
from quant.engine.loader import _date_ranks  # noqa: E402

import gap_open_stats as gap_stats  # noqa: E402

DEFAULT_START = "20180101"
GAP_LIMIT = 0.12
RET_LIMIT = 12.0

RETURN_ORDER = [
    "≤-7%", "(-7,-5]", "(-5,-3]", "(-3,-2]", "(-2,-1]", "(-1,0)",
    "=0", "(0,1]", "(1,2]", "(2,3]", "(3,5]", "(5,7]", "(7,9.5]", ">9.5%",
]
RETURN_BINS = [-np.inf, -7, -5, -3, -2, -1, 0, 1, 2, 3, 5, 7, 9.5, np.inf]
RETURN_LABELS = [
    "≤-7%", "(-7,-5]", "(-5,-3]", "(-3,-2]", "(-2,-1]", "(-1,0)",
    "(0,1]", "(1,2]", "(2,3]", "(3,5]", "(5,7]", "(7,9.5]", ">9.5%",
]

TURN_ORDER = ["≤0.5%", "(0.5,1]", "(1,2]", "(2,3]", "(3,5]", "(5,8]",
              "(8,12]", "(12,20]", ">20%"]
TURN_BINS = [-np.inf, 0.5, 1, 2, 3, 5, 8, 12, 20, np.inf]

VR_ORDER = ["≤0.5", "(0.5,0.7]", "(0.7,0.9]", "(0.9,1.1]", "(1.1,1.3]",
            "(1.3,1.6]", "(1.6,2]", "(2,3]", "(3,5]", ">5"]
VR_BINS = [-np.inf, 0.5, 0.7, 0.9, 1.1, 1.3, 1.6, 2, 3, 5, np.inf]

STATE_ORDER = ["一字涨停", "涨停(非一字)", "正常", "跌停(非一字)", "一字跌停"]
TERCILE_ORDER = ["低", "中", "高"]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="T日涨幅/换手率/量比对 T+1 高开的影响（描述性统计）")
    parser.add_argument("--start", default=DEFAULT_START,
                        help=f"起始日期，默认 {DEFAULT_START}（YYYY-MM-DD / YYYYMMDD）")
    parser.add_argument("--end", default="latest",
                        help="结束日期，默认 latest（缓存最新交易日）")
    parser.add_argument("--output-dir", default="outputs",
                        help="报告输出根目录，默认 outputs")
    parser.add_argument("--no-report", action="store_true",
                        help="只打印控制台，不写 report/CSV/图")
    parser.add_argument("--ensure", action="store_true",
                        help="先从 MySQL 刷新本地缓存（需要 .env 和数据库连接）")
    return parser.parse_args(argv)


def safe_qcut(series: pd.Series, q: int, labels: list[str]) -> pd.Series:
    try:
        return pd.qcut(series, q, labels=labels, duplicates="drop")
    except ValueError:
        # 极端情况下大量并列值导致分位点重复；按排序名次再切一次。
        return pd.qcut(series.rank(method="first"), q, labels=labels,
                       duplicates="drop")


def return_bucket(series: pd.Series) -> pd.Series:
    cut = pd.cut(series, bins=RETURN_BINS, right=True, labels=RETURN_LABELS)
    cut = cut.cat.add_categories(["=0"])
    cut[series.eq(0)] = "=0"
    return cut.cat.reorder_categories(RETURN_ORDER, ordered=True)


def prepare_data(start: str, end: str | None) -> tuple[pd.DataFrame, dict]:
    frame, _ = gap_stats.build_universe(
        start, end, extra_columns=("high", "low", "close", "pct_chg"))
    n_universe = len(frame)

    limits = cache.load_table(
        "stk_limit", columns=["ts_code", "trade_date", "up_limit", "down_limit"],
        start=start, end=end)
    frame = frame.merge(limits, on=["ts_code", "trade_date"], how="left")

    basic = cache.load_table(
        "daily_basic",
        columns=["ts_code", "trade_date", "turnover_rate", "volume_ratio"],
        start=start, end=end)
    frame = frame.merge(basic, on=["ts_code", "trade_date"], how="left")

    trade_cal = cache.load_table("trade_cal")
    _, dates = _date_ranks(trade_cal)
    next_map = dict(zip(dates[:-1], dates[1:]))
    frame["next_date"] = frame["trade_date"].map(next_map)
    nxt = frame[["ts_code", "trade_date", "open", "pre_close"]].rename(
        columns={"trade_date": "next_date",
                 "open": "next_open", "pre_close": "next_pre_close"})
    frame = frame.merge(
        nxt, on=["ts_code", "next_date"], how="left", sort=False,
        validate="m:1")
    frame["next_gap"] = frame["next_open"] / frame["next_pre_close"] - 1.0

    for col in ("pct_chg", "turnover_rate", "volume_ratio"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")

    info = {
        "universe_rows": n_universe,
        "no_next": int(frame["next_gap"].isna().sum()),
        "gap_outlier": int(
            (frame["next_gap"].notna()
             & (frame["next_gap"].abs() > GAP_LIMIT)).sum()),
        "ret_outlier": int(
            (frame["pct_chg"].notna()
             & (frame["pct_chg"].abs() > RET_LIMIT)).sum()),
        "limit_null": int(frame["up_limit"].isna().sum()),
    }

    frame = frame[frame["next_gap"].notna()].copy()
    frame = frame[frame["next_gap"].abs() <= GAP_LIMIT].copy()
    frame = frame[frame["pct_chg"].abs() <= RET_LIMIT].copy()
    frame["gap_up"] = frame["next_gap"] > 0
    frame["day_median_gap"] = (
        frame.groupby("next_date")["next_gap"].transform("median"))
    frame["excess_gap"] = frame["next_gap"] - frame["day_median_gap"]

    info["final_rows"] = len(frame)
    info["stocks"] = int(frame["ts_code"].nunique())
    info["days"] = int(frame["trade_date"].nunique())
    info["baseline"] = float(frame["gap_up"].mean())
    info["mean_gap"] = float(frame["next_gap"].mean())
    info["turn_null"] = int(frame["turnover_rate"].isna().sum())
    info["vr_null"] = int(frame["volume_ratio"].isna().sum())

    frame["limit_up"] = frame["close"] >= frame["up_limit"] - 1e-4
    frame["limit_down"] = frame["close"] <= frame["down_limit"] + 1e-4
    frame["one_word"] = (frame["high"] - frame["low"]).abs() < 1e-6
    frame["state"] = np.select(
        [
            frame["limit_up"] & frame["one_word"],
            frame["limit_up"] & ~frame["one_word"],
            frame["limit_down"] & frame["one_word"],
            frame["limit_down"] & ~frame["one_word"],
        ],
        ["一字涨停", "涨停(非一字)", "一字跌停", "跌停(非一字)"],
        default="正常",
    )

    frame["ret_bucket"] = return_bucket(frame["pct_chg"])
    frame["turn_bucket"] = pd.cut(
        frame["turnover_rate"], bins=TURN_BINS, right=True, labels=TURN_ORDER)
    frame["vr_bucket"] = pd.cut(
        frame["volume_ratio"], bins=VR_BINS, right=True, labels=VR_ORDER)
    frame["ret_tercile"] = safe_qcut(frame["pct_chg"], 3, TERCILE_ORDER)
    frame["turn_tercile"] = safe_qcut(
        frame["turnover_rate"], 3, TERCILE_ORDER)
    frame["vr_tercile"] = safe_qcut(frame["volume_ratio"], 3, TERCILE_ORDER)
    frame["year"] = frame["trade_date"].str[:4]
    return frame, info


def bucket_stats(frame: pd.DataFrame, column: str,
                 order: list[str]) -> pd.DataFrame:
    grouped = frame.groupby(column, observed=False)
    out = pd.DataFrame({
        "n": grouped.size(),
        "n_up": grouped["gap_up"].sum(),
        "gap_up": grouped["gap_up"].mean(),
        "mean_gap": grouped["next_gap"].mean(),
        "median_gap": grouped["next_gap"].median(),
    }).reindex(order)
    out = out[out["n"].fillna(0) > 0].reset_index()
    out = out.rename(columns={column: "bucket"})
    out["share"] = out["n"] / len(frame)
    out["ci_pp"] = (
        1.96 * np.sqrt(out["gap_up"] * (1 - out["gap_up"]) / out["n"]) * 100
    )
    return out


def decile_stats(frame: pd.DataFrame, column: str, label: str) -> pd.DataFrame:
    valid = frame[frame[column].notna()].copy()
    valid["decile"] = (
        pd.qcut(valid[column], 10, labels=False, duplicates="drop") + 1)
    grouped = valid.groupby("decile", observed=True)
    out = pd.DataFrame({
        "n": grouped.size(),
        "gap_up": grouped["gap_up"].mean(),
        "mean_gap": grouped["next_gap"].mean(),
        "min": grouped[column].min(),
        "max": grouped[column].max(),
    }).reset_index()
    out.insert(0, "factor", label)
    return out


def two_way(frame: pd.DataFrame, row_col: str, col_col: str,
            row_order: list[str], col_order: list[str]
            ) -> tuple[pd.DataFrame, pd.DataFrame]:
    ratio = frame.pivot_table(
        index=row_col, columns=col_col, values="gap_up",
        aggfunc="mean", observed=True)
    counts = frame.pivot_table(
        index=row_col, columns=col_col, values="gap_up",
        aggfunc="size", observed=True)
    ratio = ratio.reindex(index=row_order, columns=col_order)
    counts = counts.reindex(index=row_order, columns=col_order)
    return ratio, counts


def two_way_display(ratio: pd.DataFrame, counts: pd.DataFrame,
                    index_name: str) -> pd.DataFrame:
    out = pd.DataFrame(index=ratio.index)
    for col in ratio.columns:
        values = []
        for idx in ratio.index:
            value = ratio.loc[idx, col]
            n = counts.loc[idx, col]
            if pd.isna(value):
                values.append("-")
            else:
                values.append(f"{value * 100:.1f}% ({int(n):,})")
        out[col] = values
    out.index.name = index_name
    return out.reset_index()


def state_stats(frame: pd.DataFrame) -> pd.DataFrame:
    grouped = frame.groupby("state", observed=True)
    out = pd.DataFrame({
        "n": grouped.size(),
        "gap_up": grouped["gap_up"].mean(),
        "mean_gap": grouped["next_gap"].mean(),
        "median_turn": grouped["turnover_rate"].median(),
        "median_vr": grouped["volume_ratio"].median(),
    }).reindex(STATE_ORDER)
    out = out.dropna(subset=["n"]).reset_index()
    out["n"] = out["n"].astype(int)
    out["share"] = out["n"] / len(frame)
    out["ci_pp"] = (
        1.96 * np.sqrt(out["gap_up"] * (1 - out["gap_up"]) / out["n"]) * 100
    )
    return out


def normal_tercile_table(frame: pd.DataFrame) -> pd.DataFrame:
    normal = frame[frame["state"] == "正常"].copy()
    rows = []
    for label, source_col in (
            ("T日涨幅", "pct_chg"),
            ("T日换手率", "turnover_rate"),
            ("T日量比", "volume_ratio")):
        normal["_tercile"] = safe_qcut(normal[source_col], 3, TERCILE_ORDER)
        grouped = normal.groupby("_tercile", observed=True)
        row = {"因子": label}
        for level in TERCILE_ORDER:
            if level in grouped.groups:
                sub = grouped.get_group(level)
                row[level] = f"{sub['gap_up'].mean() * 100:.2f}% ({len(sub):,})"
            else:
                row[level] = "-"
        rows.append(row)
    return pd.DataFrame(rows)


def market_neutral_table(frame: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for label, column in (
            ("T日涨幅", "ret_tercile"),
            ("T日换手率", "turn_tercile"),
            ("T日量比", "vr_tercile")):
        grouped = frame.groupby(column, observed=True)
        row = {"因子": label}
        for level in TERCILE_ORDER:
            if level in grouped.groups:
                sub = grouped.get_group(level)
                row[level] = f"{sub['excess_gap'].mean() * 100:+.3f}pp"
            else:
                row[level] = "-"
        rows.append(row)
    return pd.DataFrame(rows)


def year_tercile(frame: pd.DataFrame, column: str
                 ) -> tuple[pd.DataFrame, pd.DataFrame]:
    ratio = frame.pivot_table(
        index="year", columns=column, values="gap_up",
        aggfunc="mean", observed=True).reindex(columns=TERCILE_ORDER)
    counts = frame.pivot_table(
        index="year", columns=column, values="gap_up",
        aggfunc="size", observed=True).reindex(columns=TERCILE_ORDER)
    return ratio, counts


def winsor_z(series: pd.Series) -> pd.Series:
    low, high = series.quantile([0.001, 0.999])
    clipped = series.clip(low, high)
    return (clipped - clipped.mean()) / clipped.std()


def fit_logit(X: np.ndarray, y: np.ndarray,
              max_iter: int = 40) -> tuple[np.ndarray, np.ndarray, float]:
    beta = np.zeros(X.shape[1])
    for _ in range(max_iter):
        eta = np.clip(X @ beta, -30, 30)
        prob = 1.0 / (1.0 + np.exp(-eta))
        weight = np.clip(prob * (1 - prob), 1e-9, None)
        hessian = X.T @ (X * weight[:, None])
        gradient = X.T @ (y - prob)
        try:
            delta = np.linalg.solve(hessian, gradient)
        except np.linalg.LinAlgError:
            delta = np.linalg.lstsq(hessian, gradient, rcond=None)[0]
        beta = beta + delta
        if np.max(np.abs(delta)) < 1e-9:
            break

    eta = np.clip(X @ beta, -30, 30)
    prob = 1.0 / (1.0 + np.exp(-eta))
    weight = np.clip(prob * (1 - prob), 1e-9, None)
    hessian = X.T @ (X * weight[:, None])
    covariance = np.linalg.pinv(hessian)
    se = np.sqrt(np.diag(covariance))
    log_likelihood = np.sum(
        y * np.log(np.clip(prob, 1e-12, None))
        + (1 - y) * np.log(np.clip(1 - prob, 1e-12, None)))
    p0 = float(np.mean(y))
    null_ll = np.sum(y * np.log(p0) + (1 - y) * np.log(1 - p0))
    return beta, se, float(1 - log_likelihood / null_ll)


def or_rows(names: list[str], beta: np.ndarray, se: np.ndarray,
            model: str, n: int, pseudo_r2: float) -> list[dict]:
    rows = []
    for name, coef, std in zip(names, beta, se):
        if name == "const":
            continue
        z_value = coef / std
        p_value = math.erfc(abs(z_value) / math.sqrt(2))
        rows.append({
            "模型": model,
            "变量": name,
            "OR": math.exp(coef),
            "CI低": math.exp(coef - 1.96 * std),
            "CI高": math.exp(coef + 1.96 * std),
            "p": p_value,
            "伪R2": pseudo_r2,
            "N": n,
        })
    return rows


def logistic_analysis(frame: pd.DataFrame
                      ) -> tuple[pd.DataFrame, pd.DataFrame]:
    data = frame.dropna(
        subset=["pct_chg", "turnover_rate", "volume_ratio", "next_gap"]).copy()
    data["ret_z"] = winsor_z(data["pct_chg"])
    data["turn_z"] = winsor_z(data["turnover_rate"])
    data["vr_z"] = winsor_z(data["volume_ratio"])
    y = data["gap_up"].to_numpy(float)
    ones = np.ones(len(data))
    rows: list[dict] = []

    for model, column in (
            ("单因子：T日涨幅", "ret_z"),
            ("单因子：T日换手率", "turn_z"),
            ("单因子：T日量比", "vr_z")):
        X = np.column_stack([ones, data[column].to_numpy(float)])
        beta, se, r2 = fit_logit(X, y)
        rows += or_rows(["const", column], beta, se, model, len(data), r2)

    X = np.column_stack([
        ones, data["ret_z"].to_numpy(float),
        data["turn_z"].to_numpy(float), data["vr_z"].to_numpy(float),
    ])
    beta, se, r2 = fit_logit(X, y)
    rows += or_rows(
        ["const", "T日涨幅(每+1SD)", "T日换手率(每+1SD)", "T日量比(每+1SD)"],
        beta, se, "三因子线性", len(data), r2)

    bucket_categories = [c for c in RETURN_ORDER if c != "=0"]
    X_bucket = np.column_stack([
        ones,
        *[(data["ret_bucket"] == c).to_numpy(float)
          for c in bucket_categories],
        data["turn_z"].to_numpy(float),
        data["vr_z"].to_numpy(float),
    ])
    bucket_names = [
        "const", *[f"涨幅 {c}" for c in bucket_categories],
        "T日换手率(每+1SD)", "T日量比(每+1SD)",
    ]
    beta_bucket, se_bucket, r2_bucket = fit_logit(X_bucket, y)
    rows += or_rows(
        bucket_names, beta_bucket, se_bucket,
        "涨幅分桶 + 换手率 + 量比", len(data), r2_bucket)

    X_pred = X_bucket.copy()
    X_pred[:, -2:] = 0.0
    adjusted = 1.0 / (1.0 + np.exp(-np.clip(X_pred @ beta_bucket, -30, 30)))
    adjusted_rows = []
    for category in RETURN_ORDER:
        mask = (data["ret_bucket"] == category).to_numpy()
        if not mask.any():
            continue
        adjusted_rows.append({
            "涨幅分桶": category,
            "样本数": int(mask.sum()),
            "原始高开比例": float(data.loc[mask, "gap_up"].mean()),
            "调整后高开比例": float(adjusted[mask].mean()),
            "OR(vs =0)": (
                math.exp(beta_bucket[bucket_categories.index(category) + 1])
                if category != "=0" else 1.0),
        })
    return pd.DataFrame(rows), pd.DataFrame(adjusted_rows)


def fmt_table(table: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({
        "分桶": table["bucket"],
        "样本数": table["n"].map(lambda x: f"{int(x):,}"),
        "占比": table["share"].map(lambda x: f"{x * 100:.2f}%"),
        "高开比例": table["gap_up"].map(lambda x: f"{x * 100:.2f}%"),
        "95%CI": table["ci_pp"].map(lambda x: f"±{x:.2f}pp"),
        "平均开盘涨幅": table["mean_gap"].map(lambda x: f"{x * 100:+.3f}%"),
        "中位开盘涨幅": table["median_gap"].map(lambda x: f"{x * 100:+.3f}%"),
    })


def state_display(table: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({
        "T日状态": table["state"],
        "样本数": table["n"].map(lambda x: f"{int(x):,}"),
        "占比": table["share"].map(lambda x: f"{x * 100:.2f}%"),
        "高开比例": table["gap_up"].map(lambda x: f"{x * 100:.2f}%"),
        "95%CI": table["ci_pp"].map(lambda x: f"±{x:.2f}pp"),
        "平均开盘涨幅": table["mean_gap"].map(lambda x: f"{x * 100:+.3f}%"),
        "中位换手率": table["median_turn"].map(lambda x: f"{x:.2f}%"),
        "中位量比": table["median_vr"].map(lambda x: f"{x:.2f}"),
    })


def md_table(frame: pd.DataFrame) -> str:
    columns = list(frame.columns)
    lines = [
        "| " + " | ".join(columns) + " |",
        "|" + "|".join(["---"] * len(columns)) + "|",
    ]
    for _, row in frame.iterrows():
        lines.append("| " + " | ".join(str(row[c]) for c in columns) + " |")
    return "\n".join(lines)


def logit_display(table: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({
        "模型": table["模型"],
        "变量": table["变量"],
        "OR": table["OR"].map(lambda x: f"{x:.3f}"),
        "95%CI": table.apply(
            lambda r: f"[{r['CI低']:.3f}, {r['CI高']:.3f}]", axis=1),
        "p": table["p"].map(lambda x: "<0.001" if x < 1e-3 else f"{x:.3f}"),
        "伪R2": table["伪R2"].map(lambda x: f"{x:.4f}"),
        "N": table["N"].map(lambda x: f"{int(x):,}"),
    })


def plot_bucket(plt, table: pd.DataFrame, title: str, path: Path,
                baseline: float) -> None:
    values = table["gap_up"].to_numpy(float) * 100
    fig, ax = plt.subplots(figsize=(12, 4.6))
    x = np.arange(len(table))
    bars = ax.bar(x, values, color="#4C78A8", width=0.7)
    ax.axhline(baseline * 100, color="#E45756", linestyle="--",
               linewidth=1.2, label=f"基准 {baseline * 100:.2f}%")
    ax.set_xticks(x)
    ax.set_xticklabels(table["bucket"], rotation=45, ha="right", fontsize=8)
    ax.set_ylabel("次日高开比例 (%)")
    ax.set_title(title)
    ax.set_ylim(0, max(60, values.max() + 6))
    ax.grid(axis="y", alpha=0.25)
    for bar, value in zip(bars, values):
        ax.text(bar.get_x() + bar.get_width() / 2, value + 0.5,
                f"{value:.1f}", ha="center", va="bottom", fontsize=8)
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)


def plot_heatmap(plt, ratio: pd.DataFrame, counts: pd.DataFrame,
                 title: str, path: Path, xlabel: str, ylabel: str,
                 vmin: float = 30, vmax: float = 55) -> None:
    values = ratio.to_numpy(float) * 100
    fig, ax = plt.subplots(figsize=(7.5, max(4.5, 0.42 * len(ratio) + 1.5)))
    image = ax.imshow(values, cmap="RdYlGn", aspect="auto",
                      vmin=vmin, vmax=vmax)
    ax.set_xticks(range(len(ratio.columns)))
    ax.set_xticklabels(ratio.columns, fontsize=9)
    ax.set_yticks(range(len(ratio.index)))
    ax.set_yticklabels(ratio.index, fontsize=8)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.set_title(title)
    for i in range(values.shape[0]):
        for j in range(values.shape[1]):
            value = values[i, j]
            n = counts.iloc[i, j]
            if np.isnan(value):
                text = "-"
            else:
                text = f"{value:.1f}%\n({int(n):,})"
            ax.text(j, i, text, ha="center", va="center", fontsize=7)
    fig.colorbar(image, ax=ax, label="次日高开比例 (%)")
    fig.tight_layout()
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)


def plot_state(plt, table: pd.DataFrame, path: Path,
               baseline: float) -> None:
    data = table.iloc[::-1].reset_index(drop=True)
    values = data["gap_up"].to_numpy(float) * 100
    colors = []
    for state in data["state"]:
        if "涨" in state:
            colors.append("#E45756" if "一字" in state else "#F58518")
        elif "跌" in state:
            colors.append("#54A24B" if "一字" in state else "#4C78A8")
        else:
            colors.append("#8C8C8C")
    fig, ax = plt.subplots(figsize=(8.5, 3.8))
    y = np.arange(len(data))
    bars = ax.barh(y, values, color=colors)
    ax.axvline(baseline * 100, color="black", linestyle="--", linewidth=1)
    ax.set_yticks(y)
    ax.set_yticklabels(data["state"])
    ax.set_xlabel("次日高开比例 (%)")
    ax.set_title("T日涨跌停/一字板状态与次日高开")
    ax.set_xlim(0, max(80, values.max() + 8))
    ax.grid(axis="x", alpha=0.25)
    for bar, value, n in zip(bars, values, data["n"]):
        ax.text(value + 0.8, bar.get_y() + bar.get_height() / 2,
                f"{value:.1f}% (n={int(n):,})", va="center", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)


def plot_year_vr(plt, year_vr: pd.DataFrame, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(8.5, 4.2))
    styles = {"低": ("#E45756", "o"), "中": ("#F58518", "s"), "高": ("#54A24B", "^")}
    for level in TERCILE_ORDER:
        if level not in year_vr.columns:
            continue
        color, marker = styles[level]
        ax.plot(year_vr.index, year_vr[level] * 100, marker=marker,
                color=color, label=f"{level}量比")
    ax.set_xlabel("年份")
    ax.set_ylabel("次日高开比例 (%)")
    ax.set_title("量比三分组的次日高开比例（分年）")
    ax.grid(alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)


def write_outputs(frame: pd.DataFrame, info: dict,
                  tables: dict, logit: pd.DataFrame,
                  adjusted: pd.DataFrame, normal: pd.DataFrame,
                  neutral: pd.DataFrame, state: pd.DataFrame,
                  year_vr: pd.DataFrame, year_spread: pd.DataFrame,
                  run_dir: Path) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    fig_dir = run_dir / "figures"
    fig_dir.mkdir(exist_ok=True)

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "font.sans-serif": ["Microsoft YaHei", "SimHei", "DejaVu Sans"],
        "axes.unicode_minus": False,
        "figure.dpi": 120,
        "savefig.dpi": 200,
    })

    plot_bucket(plt, tables["ret"], "T日涨幅与次日高开比例",
                fig_dir / "gap_up_by_return.png", info["baseline"])
    plot_bucket(plt, tables["turn"], "T日换手率与次日高开比例",
                fig_dir / "gap_up_by_turnover.png", info["baseline"])
    plot_bucket(plt, tables["vr"], "T日量比与次日高开比例",
                fig_dir / "gap_up_by_volume_ratio.png", info["baseline"])
    plot_heatmap(plt, tables["ret_vr_ratio"], tables["ret_vr_counts"],
                 "T日涨幅 × 量比三分组：次日高开比例",
                 fig_dir / "heatmap_return_vr.png",
                 "量比三分组", "T日涨幅", 30, 55)
    plot_heatmap(plt, tables["ret_turn_ratio"], tables["ret_turn_counts"],
                 "T日涨幅 × 换手率三分组：次日高开比例",
                 fig_dir / "heatmap_return_turnover.png",
                 "换手率三分组", "T日涨幅", 30, 55)
    plot_heatmap(plt, tables["vr_turn_ratio"], tables["vr_turn_counts"],
                 "T日量比 × 换手率三分组：次日高开比例",
                 fig_dir / "heatmap_vr_turnover.png",
                 "换手率三分组", "量比三分组", 30, 55)
    plot_state(plt, state, fig_dir / "state_gap_up.png", info["baseline"])
    plot_year_vr(plt, year_vr, fig_dir / "vr_by_year.png")

    # CSV
    summary = pd.DataFrame([
        ("区间", f"{frame['trade_date'].min()} ~ {frame['trade_date'].max()}"),
        ("股票数", f"{info['stocks']:,}"),
        ("交易日数", f"{info['days']:,}"),
        ("有效样本", f"{info['final_rows']:,}"),
        ("基准高开比例", f"{info['baseline'] * 100:.2f}%"),
        ("平均开盘涨幅", f"{info['mean_gap'] * 100:+.3f}%"),
        ("T+1无有效行情/未通过股票池", f"{info['no_next']:,}"),
        ("极端开盘涨幅剔除", f"{info['gap_outlier']:,}"),
        ("极端T日涨跌幅剔除", f"{info['ret_outlier']:,}"),
        ("换手率缺失", f"{info['turn_null']:,}"),
        ("量比缺失", f"{info['vr_null']:,}"),
    ], columns=["指标", "数值"])
    summary.to_csv(run_dir / "sample_summary.csv", index=False,
                   encoding="utf-8-sig")

    for key, name in (("ret", "univariate_return"),
                      ("turn", "univariate_turnover"),
                      ("vr", "univariate_volume_ratio")):
        tables[key].to_csv(run_dir / f"{name}.csv", index=False,
                           encoding="utf-8-sig")
    pd.concat([
        decile_stats(frame, "pct_chg", "T日涨幅"),
        decile_stats(frame, "turnover_rate", "T日换手率"),
        decile_stats(frame, "volume_ratio", "T日量比"),
    ], ignore_index=True).to_csv(
        run_dir / "univariate_deciles.csv", index=False, encoding="utf-8-sig")

    for key, name in (("ret_vr", "two_way_return_vr"),
                      ("ret_turn", "two_way_return_turnover"),
                      ("vr_turn", "two_way_vr_turnover")):
        tables[key].to_csv(run_dir / f"{name}.csv", index=False,
                           encoding="utf-8-sig")
    normal.to_csv(run_dir / "normal_only_terciles.csv", index=False,
                  encoding="utf-8-sig")
    neutral.to_csv(run_dir / "market_neutral_terciles.csv", index=False,
                   encoding="utf-8-sig")
    state.to_csv(run_dir / "state_summary.csv", index=False,
                 encoding="utf-8-sig")
    year_spread.to_csv(run_dir / "yearly_spread.csv", index=False,
                       encoding="utf-8-sig")
    logit.to_csv(run_dir / "logistic.csv", index=False,
                 encoding="utf-8-sig")
    adjusted.to_csv(run_dir / "adjusted_return.csv", index=False,
                    encoding="utf-8-sig")

    # Report
    lines: list[str] = []
    lines.append("# T日特征对次日高开的影响\n")
    lines.append(
        f"- 统计区间：{frame['trade_date'].min()} ~ {frame['trade_date'].max()}"
        f"（{info['days']:,} 个交易日）")
    lines.append(
        "- 股票池：沪深主板、非 ST、上市满 60 个交易日、非停牌；"
        "T+1 为下一市场交易日，T+1 停牌、ST 或无有效行情则剔除。")
    lines.append(
        "- 次日高开：T+1 开盘价 / T+1 交易所除权后昨收 - 1 > 0；"
        f"剔除 |开盘涨幅|>{GAP_LIMIT * 100:.0f}% 与 "
        f"|T日涨跌幅|>{RET_LIMIT:.0f}% 的异常行。")
    lines.append(
        f"- 有效样本：**{info['final_rows']:,}** 个股日；"
        f"基准高开比例 **{info['baseline'] * 100:.2f}%**；"
        f"平均开盘涨幅 **{info['mean_gap'] * 100:+.3f}%**。")
    lines.append(
        f"- 注：T 日区间止于 {frame['trade_date'].max()}，"
        "因为该日之后还需要一个交易日来观察 T+1 开盘。\n")
    lines.append("## 样本与清洗\n")
    lines.append(md_table(summary))
    lines.append("")

    sections = [
        ("T日涨幅", tables["ret"], "figures/gap_up_by_return.png",
         "涨幅与次日高开不是单调关系：中间区间约 36%~38%，"
         "≤-7% 降至 30.33%，-7%~-3% 反而升至 40%~41%，"
         "5%~9.5% 略低，>9.5%（多为涨停）跳升至 67.00%。"),
        ("T日换手率", tables["turn"], "figures/gap_up_by_turnover.png",
         "换手率与次日高开比例整体负相关：1%~3% 附近最高（约 38.5%），"
         "8% 以上快速下降，>20% 仅 25.57%。"
         "高换手更可能是短期过热/兑现，而非继续高开。"),
        ("T日量比", tables["vr"], "figures/gap_up_by_volume_ratio.png",
         "量比是三因子中最平滑、跨度最大的单因子："
         "低量比到高量比的高开比例接近单调下降（39.55% → 25.87%）。"
         "但极端跌停日低量比常对应一字跌停，需结合状态表解读。"),
    ]
    for title, table, image, takeaway in sections:
        lines.append(f"## 单因子：{title}\n")
        lines.append(md_table(fmt_table(table)))
        lines.append("")
        lines.append(f"![{title}]({image})")
        lines.append("")
        lines.append(takeaway)
        lines.append("")

    lines.append("## 交互：涨幅 × 量比 / 换手率\n")
    lines.append("表格单元格为「次日高开比例（样本数）」；三分组按全样本分位切分。\n")
    lines.append("### 涨幅 × 量比\n")
    lines.append(md_table(two_way_display(
        tables["ret_vr_ratio"], tables["ret_vr_counts"], "T日涨幅")))
    lines.append("")
    lines.append("![涨幅 × 量比](figures/heatmap_return_vr.png)")
    lines.append("")
    lines.append("### 涨幅 × 换手率\n")
    lines.append(md_table(two_way_display(
        tables["ret_turn_ratio"], tables["ret_turn_counts"], "T日涨幅")))
    lines.append("")
    lines.append("![涨幅 × 换手率](figures/heatmap_return_turnover.png)")
    lines.append("")
    lines.append("### 量比 × 换手率\n")
    lines.append(md_table(two_way_display(
        tables["vr_turn_ratio"], tables["vr_turn_counts"], "量比三分组")))
    lines.append("")
    lines.append("![量比 × 换手率](figures/heatmap_vr_turnover.png)")
    lines.append("")
    lines.append(
        "多数涨幅分桶内，低量比/低换手组的高开比例高于高量比/高换手组；"
        "例外是 ≤-7%（低量比/低换手多为一字跌停，反而最差）和 >9.5%"
        "（低量比/低换手多为一字涨停，反而最高）。")
    lines.append(
        "量比×换手率：低量比+低换手 39.1%，高量比+高换手 35.0%，"
        "差异不大且两者高度相关，量比是更主要的维度。")
    lines.append("")

    lines.append("## 剔除涨跌停/一字板后的正常交易日\n")
    lines.append(md_table(normal))
    lines.append("")
    lines.append(
        "正常交易日（剔除涨跌停/一字板）中，三个因子的原始分组都转为负向："
        "涨幅低组 39.39% > 高组 35.73%，换手率低组 38.04% > 高组 35.61%，"
        "量比低组 38.91% > 高组 35.16%。普通交易日里 T 日越强/越活跃，"
        "次日高开反而越少（短期反转）；全样本中涨幅的强正向效应主要来自涨停尾部。")
    lines.append("")

    lines.append("## 市场中性化（补充）\n")
    lines.append(
        "为剔除大盘隔夜共同波动，按 T+1 交易日取全样本开盘涨幅的中位数，"
        "excess_gap = next_gap - 当日中位数。下表为三分组平均 excess_gap：\n")
    lines.append(md_table(neutral))
    lines.append("")
    lines.append(
        "高换手/高量比的负向效应在截面超额口径下仍然存在，说明不只是大盘隔夜走势；"
        "涨幅的效应主要集中在涨停尾部，中间分组的超额差异很小。")
    lines.append("")

    lines.append("## T日涨跌停/一字板状态\n")
    lines.append(md_table(state_display(state)))
    lines.append("")
    lines.append("![状态](figures/state_gap_up.png)")
    lines.append("")
    lines.append(
        "一字涨停的次日高开比例最高（90.48%），一字跌停最低（0.98%）；"
        "普通涨停 66.00%，普通跌停 15.45%，都显著偏离基准 37.70%。"
        "低换手率/低量比在极端涨跌样本中往往代表一字板，"
        "不能简单解读为“需求弱”。")
    lines.append("")

    lines.append("## 分年稳定性\n")
    lines.append(md_table(year_spread.assign(
        **{c: year_spread[c].map(lambda x: f"{x * 100:+.1f}pp")
           for c in year_spread.columns if c != "年份"})))
    lines.append("")
    lines.append("![量比分年](figures/vr_by_year.png)")
    lines.append("")
    lines.append(
        "量比的高-低分组差在 9 个年份中有 8 年为负（仅 2024 年 +1.3pp），"
        "方向最稳定；换手率有 7 年为负、涨幅有 6 年为负，稳定性弱于量比。"
        "即“低量比组次日高开更多”在多数年份成立。")
    lines.append("")

    lines.append("## 多因子模型（补充）\n")
    lines.append(md_table(logit_display(logit)))
    lines.append("")
    lines.append("涨幅分桶模型以「=0」为基准、控制换手率与量比后的调整高开比例：\n")
    lines.append(md_table(pd.DataFrame({
        "涨幅分桶": adjusted["涨幅分桶"],
        "样本数": adjusted["样本数"].map(lambda x: f"{int(x):,}"),
        "原始高开比例": adjusted["原始高开比例"].map(lambda x: f"{x * 100:.2f}%"),
        "调整后高开比例": adjusted["调整后高开比例"].map(lambda x: f"{x * 100:.2f}%"),
    })))
    lines.append("")
    lines.append(
        "三因子线性模型的伪 R² 为 0.22%，加入涨幅分桶后为 0.99%，"
        "仍然很低：这些因子只能解释次日高开概率的很小一部分。"
        "调整后比例显示：-7%~-3% 与 5%~9.5% 的高开概率高于平盘；"
        ">9.5% 最高（76.02%），=0 最低（31.51%）。")
    lines.append("")

    lines.append("## 结论\n")
    lines.append(
        f"1. **T日涨幅：尾部驱动、非单调**：≤-7% 分桶 "
        f"{tables['ret'].iloc[0]['gap_up'] * 100:.2f}%，"
        f"-7%~-3% 约 40%~41%，中间区间约 36%~38%，"
        f">9.5%（多为涨停）跳升至 "
        f"{tables['ret'].iloc[-1]['gap_up'] * 100:.2f}%。"
        "控制换手率/量比后，-7%~-3% 与 5%~9.5% 的调整后高开比例仍高于平盘，"
        "说明中等下跌后的反转和强势上涨后的延续都存在，平盘最弱。")
    lines.append(
        f"2. **T日换手率：高换手是负向信号**：1%~3% 换手率附近最高（约 38.5%），"
        f"8% 以上快速下降，>20% 仅 "
        f"{tables['turn'].iloc[-1]['gap_up'] * 100:.2f}%；"
        "正常交易日内高换手组也更低。"
        "高换手更像短期过热/兑现，而不是继续高开的理由。")
    lines.append(
        f"3. **T日量比：最稳健的负向因子**：全样本从 "
        f"{tables['vr'].iloc[0]['gap_up'] * 100:.2f}% 降至 "
        f"{tables['vr'].iloc[-1]['gap_up'] * 100:.2f}%，"
        "且在多数涨幅分桶和 8/9 个年份中方向一致；控制涨幅/换手率后 OR 仍显著小于 1。"
        "低量比（缩量）的次日高开比例明显更高，高量比（放量）更容易低开。")
    lines.append(
        "4. **涨跌停/一字板是特殊状态**：一字涨停 90.48%、普通涨停 66.00%，"
        "远高于基准；普通跌停 15.45%、一字跌停 0.98%，远低于基准。"
        "低量比/低换手在涨停端代表一字涨停（高概率），在跌停端代表一字跌停（低概率），"
        "因此不能脱离状态谈量比/换手率。")
    lines.append(
        "5. **交互与解释力**：低量比+低换手组 39.1%，高量比+高换手组 35.0%；"
        "三因子线性模型伪 R² 仅 0.22%，加入涨幅分桶后 0.99%，"
        "只能作为辅助过滤条件，不宜单独作为交易信号。")
    lines.append("")

    lines.append("## 限制\n")
    lines.append(
        "- 仅沪深主板、非 ST、上市满 60 日；未覆盖创业板/科创板/北交所和 ST 股。")
    lines.append(
        "- 次日高开包含大盘隔夜波动的共同成分；正文附了按日 median 的简单中性化，"
        "但未做行业/风格中性化。")
    lines.append(
        "- 描述性统计，不代表因果；未考虑交易成本、滑点和可成交性。")
    lines.append(
        "- 逻辑回归的 p 值未按交易日/股票聚类，且样本量很大；显著性仅作参考。")
    lines.append(
        "- 低换手率/低量比在涨跌停样本中常对应一字板，解读时需结合状态列。")
    lines.append("")

    (run_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")


def print_console(info: dict, tables: dict, state: pd.DataFrame,
                  logit: pd.DataFrame, run_dir: Path | None) -> None:
    print("=" * 96)
    print("T日特征对 T+1 高开的影响")
    print(f"  区间：{info['start']} ~ {info['end']}（{info['days']:,} 个交易日）")
    print("  股票池：沪深主板 / 非ST / 上市满60个交易日 / 非停牌")
    print("  高开：T+1 开盘价 > T+1 除权后昨收；T+1 停牌、ST 或无行情剔除")
    print("-" * 96)
    print(
        f"样本：{info['final_rows']:,} 个股日 | {info['stocks']:,} 只股票 | "
        f"基准高开比例 {info['baseline'] * 100:.2f}% | "
        f"平均开盘涨幅 {info['mean_gap'] * 100:+.3f}%")
    print(
        f"剔除：T+1无有效行情/未通过股票池 {info['no_next']:,} | "
        f"极端开盘涨幅 {info['gap_outlier']:,} | "
        f"极端T日涨跌幅 {info['ret_outlier']:,}")

    for title, table in (("T日涨幅", tables["ret"]),
                         ("T日换手率", tables["turn"]),
                         ("T日量比", tables["vr"])):
        print(f"\n[{title}]")
        print(fmt_table(table)[
            ["分桶", "样本数", "高开比例", "平均开盘涨幅"]
        ].to_string(index=False))

    print("\n[T日涨跌停/一字板状态]")
    print(state_display(state)[
        ["T日状态", "样本数", "高开比例", "平均开盘涨幅", "中位换手率", "中位量比"]
    ].to_string(index=False))

    print("\n[多因子模型 OR]")
    print(logit_display(logit)[
        ["模型", "变量", "OR", "95%CI", "p", "伪R2"]
    ].to_string(index=False))

    if run_dir is not None:
        print(f"\n报告目录：{run_dir.resolve()}")
    print("=" * 96)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    start = gap_stats.normalize_date(args.start) or DEFAULT_START
    end = gap_stats.normalize_date(args.end, allow_latest=True)

    t0 = time.time()
    if args.ensure:
        print("刷新本地缓存 ...")
        cache.ensure_all([
            "trade_cal", "stock_basic", "namechange", "daily",
            "daily_basic", "suspend_d", "stk_limit",
        ])

    frame, info = prepare_data(start, end)
    info["start"] = frame["trade_date"].min()
    info["end"] = frame["trade_date"].max()

    tables = {
        "ret": bucket_stats(frame, "ret_bucket", RETURN_ORDER),
        "turn": bucket_stats(frame, "turn_bucket", TURN_ORDER),
        "vr": bucket_stats(frame, "vr_bucket", VR_ORDER),
    }
    ret_vr_ratio, ret_vr_counts = two_way(
        frame, "ret_bucket", "vr_tercile", RETURN_ORDER, TERCILE_ORDER)
    ret_turn_ratio, ret_turn_counts = two_way(
        frame, "ret_bucket", "turn_tercile", RETURN_ORDER, TERCILE_ORDER)
    vr_turn_ratio, vr_turn_counts = two_way(
        frame, "vr_tercile", "turn_tercile", TERCILE_ORDER, TERCILE_ORDER)

    tables.update({
        "ret_vr_ratio": ret_vr_ratio,
        "ret_vr_counts": ret_vr_counts,
        "ret_turn_ratio": ret_turn_ratio,
        "ret_turn_counts": ret_turn_counts,
        "vr_turn_ratio": vr_turn_ratio,
        "vr_turn_counts": vr_turn_counts,
        "ret_vr": frame.groupby(
            ["ret_bucket", "vr_tercile"], observed=True, dropna=False
        ).agg(n=("gap_up", "size"), gap_up=("gap_up", "mean")).reset_index(),
        "ret_turn": frame.groupby(
            ["ret_bucket", "turn_tercile"], observed=True, dropna=False
        ).agg(n=("gap_up", "size"), gap_up=("gap_up", "mean")).reset_index(),
        "vr_turn": frame.groupby(
            ["vr_tercile", "turn_tercile"], observed=True, dropna=False
        ).agg(n=("gap_up", "size"), gap_up=("gap_up", "mean")).reset_index(),
    })

    state = state_stats(frame)
    normal = normal_tercile_table(frame)
    neutral = market_neutral_table(frame)
    year_vr, _ = year_tercile(frame, "vr_tercile")
    year_turn, _ = year_tercile(frame, "turn_tercile")
    year_ret, _ = year_tercile(frame, "ret_tercile")
    year_spread = pd.DataFrame({
        "年份": year_vr.index,
        "量比(高-低)": (year_vr["高"] - year_vr["低"]).to_numpy(),
        "换手率(高-低)": (year_turn["高"] - year_turn["低"]).to_numpy(),
        "涨幅(高-低)": (year_ret["高"] - year_ret["低"]).to_numpy(),
    })

    logit, adjusted = logistic_analysis(frame)

    run_dir = None
    if not args.no_report:
        run_dir = Path(args.output_dir) / (
            f"gap_open_drivers_{datetime.now():%Y%m%d_%H%M%S}")
        write_outputs(frame, info, tables, logit, adjusted, normal,
                      neutral, state, year_vr, year_spread, run_dir)

    print_console(info, tables, state, logit, run_dir)
    print(f"耗时 {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
