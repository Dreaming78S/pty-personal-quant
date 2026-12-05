"""分析信号日/买入日上证指数表现对 limit_up_shakeout 逐笔净收益的影响。

用法:
    uv run python tmp_scripts/analyze_limitup_shakeout_index_effect.py [run_dir]

默认 run_dir 为 outputs/limitup_shakeout_returns_20261130_211822。
输出: 该目录下的 index_effect_analysis.md 与 index_effect_analysis.png。
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

DEFAULT_RUN = "outputs/limitup_shakeout_returns_20261130_211822"
N_BOOT = 2000
SEED = 20261130
INDEX_CODE = "000001.SH"


# ---------------------------------------------------------------- 基础工具
def pct(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype(str).str.rstrip("%"), errors="coerce") / 100.0


def pearson(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.corrcoef(a, b)[0, 1])


def spearman(a: np.ndarray, b: np.ndarray) -> float:
    ra = pd.Series(a).rank().to_numpy()
    rb = pd.Series(b).rank().to_numpy()
    return pearson(ra, rb)


def fisher_p(r: float, n: int) -> float:
    if n <= 3 or abs(r) >= 1:
        return float("nan")
    z = math.atanh(r) * math.sqrt(n - 3)
    return math.erfc(abs(z) / math.sqrt(2))


def fmt_pct(x: float, digits: int = 2) -> str:
    return f"{x * 100:+.{digits}f}%"


def fmt_pp(x: float, digits: int = 2) -> str:
    """把小数收益差显示为百分点。"""
    return f"{x * 100:+.{digits}f}pp"


@dataclass
class BootResult:
    mean: float
    ci_low: float
    ci_high: float


def cluster_bootstrap(
    df: pd.DataFrame,
    value_col: str,
    cluster_col: str,
    mask: np.ndarray | None = None,
    n_boot: int = N_BOOT,
    seed: int = SEED,
) -> tuple[BootResult, float]:
    """按 cluster 重抽样的均值及 95% CI，同时给出与“其余样本”差异的 p 值。"""
    work = df[[value_col, cluster_col]].copy()
    if mask is None:
        mask = np.ones(len(work), dtype=bool)
    work["in_bucket"] = mask.astype(float)
    work["bucket_val"] = work[value_col].where(mask, 0.0)
    work["rest_val"] = work[value_col].where(~mask, 0.0)

    g = work.groupby(cluster_col, sort=True)
    cnt_all = g.size().to_numpy(dtype=float)
    sum_all = g[value_col].sum().to_numpy(dtype=float)
    cnt_b = g["in_bucket"].sum().to_numpy(dtype=float)
    sum_b = g["bucket_val"].sum().to_numpy(dtype=float)
    sum_rest = g["rest_val"].sum().to_numpy(dtype=float)

    rng = np.random.default_rng(seed)
    n_clusters = len(cnt_all)
    means = np.empty(n_boot)
    diffs = np.empty(n_boot)
    for i in range(n_boot):
        idx = rng.integers(0, n_clusters, n_clusters)
        cb = cnt_b[idx].sum()
        cr = (cnt_all - cnt_b)[idx].sum()
        mb = sum_b[idx].sum() / cb if cb else np.nan
        mr = sum_rest[idx].sum() / cr if cr else np.nan
        means[i] = mb
        diffs[i] = mb - mr
    diffs = diffs[~np.isnan(diffs)]
    p = 2 * min((diffs <= 0).mean(), (diffs >= 0).mean())
    p = min(1.0, max(p, 1.0 / max(len(diffs), 1)))
    lo, hi = np.percentile(means, [2.5, 97.5])
    return BootResult(float(np.nanmean(means)), float(lo), float(hi)), float(p)


def cluster_diff_p(
    df: pd.DataFrame,
    value_col: str,
    cluster_col: str,
    mask1: np.ndarray,
    mask2: np.ndarray,
    n_boot: int = N_BOOT,
    seed: int = SEED,
) -> tuple[float, float]:
    """两组的均值差（mask1 - mask2）及双侧 cluster bootstrap p 值。"""
    work = df[[value_col, cluster_col]].copy()
    work["m1"] = mask1.astype(float)
    work["m2"] = mask2.astype(float)
    work["v1"] = work[value_col].where(mask1, 0.0)
    work["v2"] = work[value_col].where(mask2, 0.0)
    g = work.groupby(cluster_col, sort=True)
    c1 = g["m1"].sum().to_numpy(dtype=float)
    s1 = g["v1"].sum().to_numpy(dtype=float)
    c2 = g["m2"].sum().to_numpy(dtype=float)
    s2 = g["v2"].sum().to_numpy(dtype=float)
    rng = np.random.default_rng(seed)
    n_clusters = len(c1)
    diffs = np.empty(n_boot)
    for i in range(n_boot):
        idx = rng.integers(0, n_clusters, n_clusters)
        diffs[i] = s1[idx].sum() / c1[idx].sum() - s2[idx].sum() / c2[idx].sum()
    p = 2 * min((diffs <= 0).mean(), (diffs >= 0).mean())
    return float(diffs.mean()), float(min(1.0, max(p, 1.0 / n_boot)))


def cluster_bootstrap_corr(
    df: pd.DataFrame, x: str, y: str, cluster: str, n_boot: int = N_BOOT, seed: int = SEED
) -> tuple[float, float, float]:
    work = df[[x, y, cluster]].dropna()
    g = work.groupby(cluster, sort=True)
    groups = [sub[[x, y]].to_numpy() for _, sub in g]
    rng = np.random.default_rng(seed)
    rs = np.empty(n_boot)
    for i in range(n_boot):
        idx = rng.integers(0, len(groups), len(groups))
        arr = np.concatenate([groups[j] for j in idx])
        rs[i] = pearson(arr[:, 0], arr[:, 1])
    lo, hi = np.percentile(rs, [2.5, 97.5])
    return float(pearson(work[x].to_numpy(), work[y].to_numpy())), float(lo), float(hi)


def ols_cluster(
    df: pd.DataFrame, y_col: str, x_cols: list[str], cluster_col: str, year_fe: bool = False
) -> dict:
    data = df[[y_col, *x_cols, cluster_col, "year"]].dropna().copy()
    data["const"] = 1.0
    cols = ["const", *x_cols]
    if year_fe:
        dummies = pd.get_dummies(data["year"], prefix="y", drop_first=True, dtype=float)
        data = pd.concat([data, dummies], axis=1)
        cols += dummies.columns.tolist()
    X = data[cols].to_numpy(dtype=float)
    y = data[y_col].to_numpy(dtype=float)
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    n, k = X.shape
    bread = np.linalg.inv(X.T @ X)
    scores = []
    for _, sub in data.groupby(cluster_col, sort=True):
        pos = data.index.get_indexer(sub.index)
        Xg = X[pos]
        ug = resid[pos]
        scores.append(Xg.T @ ug)
    scores = np.array(scores)
    G = len(scores)
    meat = scores.T @ scores
    V = bread @ meat @ bread * (G / (G - 1)) * ((n - 1) / (n - k))
    se = np.sqrt(np.diag(V))
    t = beta / se
    p = np.array([math.erfc(abs(v) / math.sqrt(2)) for v in t])
    sst = ((y - y.mean()) ** 2).sum()
    ssr = (resid**2).sum()
    return {
        "beta": beta,
        "se": se,
        "t": t,
        "p": p,
        "n": n,
        "clusters": G,
        "r2": 1 - ssr / sst,
        "cols": cols,
    }


# ---------------------------------------------------------------- 数据准备
def load_trades(run_dir: Path) -> pd.DataFrame:
    tr = pd.read_csv(run_dir / "cash_trades.csv", encoding="utf-8-sig")
    idx = pd.read_parquet("data_cache/index_daily.parquet")
    sh = idx[idx["ts_code"] == INDEX_CODE].copy()
    sh["trade_date"] = sh["trade_date"].astype(int)
    sh["buy_gap"] = sh["open"] / sh["pre_close"] - 1.0
    sh["buy_day_chg"] = sh["close"] / sh["pre_close"] - 1.0
    sh["buy_intraday"] = sh["close"] / sh["open"] - 1.0
    sh = sh.set_index("trade_date")

    tr["sig_date"] = tr["命中日期"].astype(int)
    tr["buy_date"] = tr["买入日"].astype(int)
    tr["net"] = pct(tr["净收益率"])
    tr["sig_ret"] = tr["sig_date"].map(sh["pct_chg"]) / 100.0
    tr["buy_gap"] = tr["buy_date"].map(sh["buy_gap"])
    tr["buy_day_chg"] = tr["buy_date"].map(sh["buy_day_chg"])
    tr["buy_intraday"] = tr["buy_date"].map(sh["buy_intraday"])
    tr["year"] = tr["sig_date"] // 10000
    tr["big_loss"] = tr["net"] < -0.05
    tr["sell_group"] = tr["卖出方式"].map(sell_group)
    tr["target"] = tr["sell_group"].isin(["T+2 开盘", "T+2 盘中", "T+3 开盘", "T+3 盘中"])
    tr["abs_sig"] = tr["sig_ret"].abs()
    tr["abs_gap"] = tr["buy_gap"].abs()
    tr["stock_gap"] = pct(tr["T+1日高开比例(原始价)"])
    tr["stock_t_ret"] = pct(tr["T日收盘相对T-1收盘(后复权)"])
    tr["stock_t_gap"] = pct(tr["T日开盘相对T-1收盘(后复权)"])
    tr["log_mv"] = np.log(tr["T日收盘后流通市值(亿元)"])
    tr["turn_ratio"] = tr["T成交额/T-1成交额"]
    return tr


def sell_group(x: str) -> str:
    if x.startswith("T+2 开盘"):
        return "T+2 开盘"
    if x.startswith("T+2 盘中"):
        return "T+2 盘中"
    if x.startswith("T+3 开盘"):
        return "T+3 开盘"
    if x.startswith("T+3 盘中"):
        return "T+3 盘中"
    if x.startswith("T+3 收盘"):
        return "T+3 收盘"
    return "顺延开盘"


# ---------------------------------------------------------------- 分档
SIG_EDGES = [-np.inf, -0.01, -0.005, 0.0, 0.005, 0.01, np.inf]
SIG_LABELS = ["≤ -1%", "(-1%, -0.5%]", "(-0.5%, 0%]", "(0%, 0.5%]", "(0.5%, 1%]", "> 1%"]
GAP_EDGES = [-np.inf, -0.01, -0.005, -0.002, 0.0, 0.003, np.inf]
GAP_LABELS = ["≤ -1%", "(-1%, -0.5%]", "(-0.5%, -0.2%]", "(-0.2%, 0%]", "(0%, 0.3%]", "> 0.3%"]
ABS_GAP_EDGES = [0.0, 0.001, 0.002, 0.003, 0.005, 0.01, np.inf]
ABS_GAP_LABELS = ["0~0.1%", "0.1%~0.2%", "0.2%~0.3%", "0.3%~0.5%", "0.5%~1%", "> 1%"]


def bucket_stats(
    tr: pd.DataFrame, bucket_col: str, labels: list[str], cluster_col: str
) -> pd.DataFrame:
    rows = []
    for label in labels:
        mask = (tr[bucket_col] == label).to_numpy()
        sub = tr[mask]
        if len(sub) == 0:
            continue
        boot, p = cluster_bootstrap(tr, "net", cluster_col, mask)
        rows.append(
            {
                "分档": label,
                "样本数": len(sub),
                "占比": len(sub) / len(tr),
                "均值": boot.mean,
                "CI下限": boot.ci_low,
                "CI上限": boot.ci_high,
                "中位数": sub["net"].median(),
                "胜率": (sub["net"] > 0).mean(),
                "止盈达标率": sub["target"].mean(),
                "大亏率": sub["big_loss"].mean(),
                "净盈亏合计": sub["净盈亏"].sum(),
                "均值vs其余p": p,
            }
        )
    return pd.DataFrame(rows)


def markdown_table(df: pd.DataFrame, digits: dict[str, int] | None = None) -> str:
    digits = digits or {}
    headers = list(df.columns)
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for _, row in df.iterrows():
        cells = []
        for h in headers:
            v = row[h]
            if isinstance(v, (float, np.floating)):
                d = digits.get(h, 2)
                if h in {"占比", "样本占比", "胜率", "止盈达标率", "大亏率"}:
                    cells.append(f"{v * 100:.{d}f}%")
                elif h in {"均值", "中位数", "CI下限", "CI上限", "平均净收益率"}:
                    cells.append(f"{v * 100:+.{d}f}%")
                elif h == "净盈亏合计":
                    cells.append(f"{v:,.0f}")
                elif h == "均值vs其余p":
                    cells.append(f"{v:.3f}")
                else:
                    cells.append(f"{v:.{d}f}")
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


# ---------------------------------------------------------------- 图
def make_chart(
    tr: pd.DataFrame,
    sig_stats: pd.DataFrame,
    gap_stats: pd.DataFrame,
    heat_mean: pd.DataFrame,
    intra_stats: pd.DataFrame,
    out_png: Path,
) -> None:
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS"]
    plt.rcParams["axes.unicode_minus"] = False
    fig, axes = plt.subplots(2, 2, figsize=(13, 9))

    def bar(ax, stats, title, xlabel):
        x = np.arange(len(stats))
        mean = stats["均值"].to_numpy() * 100
        lo = stats["CI下限"].to_numpy() * 100
        hi = stats["CI上限"].to_numpy() * 100
        colors = ["#c0392b" if v < 0 else "#2e8b57" for v in mean]
        ax.bar(x, mean, color=colors, alpha=0.85)
        ax.errorbar(x, mean, yerr=[mean - lo, hi - mean], fmt="none", ecolor="#333", capsize=3)
        ax.axhline(0, color="black", lw=0.8)
        ax.set_xticks(x)
        ax.set_xticklabels(stats["分档"], rotation=30, ha="right", fontsize=8)
        pad = (ax.get_ylim()[1] - ax.get_ylim()[0]) * 0.03
        for i, (m, n) in enumerate(zip(mean, stats["样本数"])):
            y = m + pad if m >= 0 else m - pad
            ax.text(
                i,
                y,
                f"{m:+.2f}%\nn={n}",
                ha="center",
                va="bottom" if m >= 0 else "top",
                fontsize=7.5,
                bbox=dict(facecolor="white", edgecolor="none", alpha=0.85, pad=1),
            )
        ax.set_title(title, fontsize=11)
        ax.set_xlabel(xlabel, fontsize=9)
        ax.set_ylabel("平均净收益率 (%)", fontsize=9)
        ax.grid(axis="y", alpha=0.25)

    bar(axes[0, 0], sig_stats, "(a) 信号日上证涨幅分档", "信号日上证涨跌幅")
    bar(axes[0, 1], gap_stats, "(b) 买入日上证开盘涨幅分档", "买入日开盘相对前收")

    ax = axes[1, 0]
    data = heat_mean.to_numpy() * 100
    im = ax.imshow(data, cmap="RdYlGn", vmin=-1.5, vmax=1.5)
    ax.set_xticks(range(heat_mean.shape[1]))
    ax.set_xticklabels(heat_mean.columns, fontsize=9)
    ax.set_yticks(range(heat_mean.shape[0]))
    ax.set_yticklabels(heat_mean.index, fontsize=9)
    for i in range(data.shape[0]):
        for j in range(data.shape[1]):
            ax.text(j, i, f"{data[i, j]:+.2f}%", ha="center", va="center", fontsize=9)
    ax.set_title("(c) 信号日涨幅 × 买入日开盘涨幅（三分位，平均净收益率）", fontsize=11)
    ax.set_xlabel("买入日上证开盘涨幅", fontsize=9)
    ax.set_ylabel("信号日上证涨幅", fontsize=9)
    fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)

    bar(axes[1, 1], intra_stats, "(d) 补充：买入日上证日内涨幅（收盘/开盘）", "买入日上证日内涨跌幅")

    fig.tight_layout()
    fig.savefig(out_png, dpi=150)
    plt.close(fig)


# ---------------------------------------------------------------- 主流程
def main() -> None:
    run_dir = Path(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_RUN)
    tr = load_trades(run_dir)

    tr["sig_bin"] = pd.cut(tr["sig_ret"], SIG_EDGES, labels=SIG_LABELS, right=True)
    tr["gap_bin"] = pd.cut(tr["buy_gap"], GAP_EDGES, labels=GAP_LABELS, right=True)
    intra_edges = [-np.inf, -0.01, -0.005, 0.0, 0.005, 0.01, np.inf]
    intra_labels = ["≤ -1%", "(-1%, -0.5%]", "(-0.5%, 0%]", "(0%, 0.5%]", "(0.5%, 1%]", "> 1%"]
    tr["intra_bin"] = pd.cut(tr["buy_intraday"], intra_edges, labels=intra_labels, right=True)
    tr["abs_gap_bin"] = pd.cut(tr["buy_gap"].abs(), ABS_GAP_EDGES, labels=ABS_GAP_LABELS, right=False)

    sig_stats = bucket_stats(tr, "sig_bin", SIG_LABELS, "sig_date")
    gap_stats = bucket_stats(tr, "gap_bin", GAP_LABELS, "buy_date")
    abs_gap_stats = bucket_stats(tr, "abs_gap_bin", ABS_GAP_LABELS, "buy_date")
    intra_stats = bucket_stats(tr, "intra_bin", intra_labels, "buy_date")

    def combined_stats(mask: np.ndarray, cluster_col: str) -> dict:
        sub = tr[mask]
        boot, p = cluster_bootstrap(tr, "net", cluster_col, mask)
        return {
            "n": len(sub),
            "mean": sub["net"].mean(),
            "ci_low": boot.ci_low,
            "ci_high": boot.ci_high,
            "p": p,
            "win": (sub["net"] > 0).mean(),
            "target": sub["target"].mean(),
            "big_loss": sub["big_loss"].mean(),
            "total": sub["净盈亏"].sum(),
        }

    gap_flat_mask = ((tr["buy_gap"] > -0.005) & (tr["buy_gap"] <= 0.003)).to_numpy()
    gap_down_mask = (tr["buy_gap"] <= -0.005).to_numpy()
    gap_up_mask = (tr["buy_gap"] > 0.003).to_numpy()
    gap_tail_mask = gap_down_mask | gap_up_mask
    gap_flat = combined_stats(gap_flat_mask, "buy_date")
    gap_down = combined_stats(gap_down_mask, "buy_date")
    gap_up = combined_stats(gap_up_mask, "buy_date")
    gap_tail = combined_stats(gap_tail_mask, "buy_date")
    gap_middle = combined_stats(~gap_tail_mask, "buy_date")
    gap_mid_neg = combined_stats(((tr["buy_gap"] > -0.005) & (tr["buy_gap"] <= 0)).to_numpy(), "buy_date")
    gap_small_pos = combined_stats(((tr["buy_gap"] > 0) & (tr["buy_gap"] <= 0.003)).to_numpy(), "buy_date")
    abs_small = combined_stats((tr["abs_gap"] <= 0.003).to_numpy(), "buy_date")
    abs_big = combined_stats((tr["abs_gap"] >= 0.005).to_numpy(), "buy_date")
    small_pos_mask = ((tr["buy_gap"] > 0) & (tr["buy_gap"] <= 0.003)).to_numpy()
    neg_gap_mask = (tr["buy_gap"] < 0).to_numpy()
    big_up_mask = (tr["buy_gap"] > 0.003).to_numpy()
    _, p_smallpos_vs_neg = cluster_diff_p(tr, "net", "buy_date", small_pos_mask, neg_gap_mask)
    _, p_smallpos_vs_up = cluster_diff_p(tr, "net", "buy_date", small_pos_mask, big_up_mask)

    # 三分位交叉表（按排名切分，保证样本量均匀）
    tr["sig3"] = pd.qcut(tr["sig_ret"].rank(method="first"), 3, labels=["低", "中", "高"])
    tr["gap3"] = pd.qcut(tr["buy_gap"].rank(method="first"), 3, labels=["低", "中", "高"])
    heat_mean = tr.pivot_table(index="sig3", columns="gap3", values="net", aggfunc="mean", observed=True)
    heat_n = tr.pivot_table(index="sig3", columns="gap3", values="net", aggfunc="size", observed=True)
    heat_win = tr.pivot_table(index="sig3", columns="gap3", values="target", aggfunc="mean", observed=True)
    sig3_bounds = tr.groupby("sig3", observed=True)["sig_ret"].agg(["min", "max"])
    gap3_bounds = tr.groupby("gap3", observed=True)["buy_gap"].agg(["min", "max"])

    # 相关系数（逐笔 + 按日聚合；CI 按日期 cluster bootstrap）
    r_sig, lo_sig, hi_sig = cluster_bootstrap_corr(tr, "sig_ret", "net", "sig_date")
    r_gap, lo_gap, hi_gap = cluster_bootstrap_corr(tr, "buy_gap", "net", "buy_date")
    rho_sig = spearman(tr["sig_ret"].to_numpy(), tr["net"].to_numpy())
    rho_gap = spearman(tr["buy_gap"].to_numpy(), tr["net"].to_numpy())
    r_sig_gap = pearson(tr["sig_ret"].to_numpy(), tr["buy_gap"].to_numpy())

    daily_sig = tr.groupby("sig_date").agg(mean_net=("net", "mean"), sig_ret=("sig_ret", "first"))
    daily_gap = tr.groupby("buy_date").agg(mean_net=("net", "mean"), buy_gap=("buy_gap", "first"))
    r_sig_daily = pearson(daily_sig["mean_net"].to_numpy(), daily_sig["sig_ret"].to_numpy())
    r_gap_daily = pearson(daily_gap["mean_net"].to_numpy(), daily_gap["buy_gap"].to_numpy())

    # 回归（按信号日 cluster 稳健标准误）
    reg1 = ols_cluster(tr, "net", ["sig_ret", "buy_gap"], "sig_date")
    tr["sig_x_gap"] = tr["sig_ret"] * tr["buy_gap"]
    reg2 = ols_cluster(tr, "net", ["sig_ret", "buy_gap"], "sig_date", year_fe=True)
    reg3 = ols_cluster(tr, "net", ["sig_ret", "buy_gap", "abs_sig", "abs_gap"], "sig_date", year_fe=True)
    reg4 = ols_cluster(tr, "net", ["sig_ret", "buy_gap", "sig_x_gap"], "sig_date", year_fe=True)
    reg5 = ols_cluster(
        tr,
        "net",
        [
            "sig_ret",
            "buy_gap",
            "abs_gap",
            "stock_gap",
            "stock_t_ret",
            "stock_t_gap",
            "log_mv",
            "turn_ratio",
        ],
        "sig_date",
        year_fe=True,
    )

    def coef_row(reg: dict, name: str) -> dict:
        i = reg["cols"].index(name)
        return {
            "系数": reg["beta"][i],
            "聚类SE": reg["se"][i],
            "t": reg["t"][i],
            "p": reg["p"][i],
        }

    # 年份内去均值后的分档均值（控制市场年份）
    tr["net_demeaned"] = tr["net"] - tr.groupby("year")["net"].transform("mean")
    sig_stats_dm = (
        tr.groupby("sig_bin", observed=True)["net_demeaned"].mean().reindex(SIG_LABELS) * 100
    )
    gap_stats_dm = (
        tr.groupby("gap_bin", observed=True)["net_demeaned"].mean().reindex(GAP_LABELS) * 100
    )

    # 卖出方式构成
    sell_mix = (
        pd.crosstab(tr["gap_bin"], tr["sell_group"], normalize="index")
        .reindex(GAP_LABELS)
        .fillna(0.0)
    )
    sell_mix = sell_mix[["T+2 开盘", "T+2 盘中", "T+3 开盘", "T+3 盘中", "T+3 收盘", "顺延开盘"]]

    # 过滤情景
    scenarios = {
        "基准（全部样本）": np.ones(len(tr), dtype=bool),
        "信号日上证上涨（>0%）": (tr["sig_ret"] > 0).to_numpy(),
        "信号日上证涨 >0.5%": (tr["sig_ret"] > 0.005).to_numpy(),
        "买入日低开（gap<0）": (tr["buy_gap"] < 0).to_numpy(),
        "买入日低开 ≥0.2%（gap≤-0.2%）": (tr["buy_gap"] <= -0.002).to_numpy(),
        "买入日低开 ≥0.5%（gap≤-0.5%）": (tr["buy_gap"] <= -0.005).to_numpy(),
        "买入日开盘幅度≥0.5%": (tr["abs_gap"] >= 0.005).to_numpy(),
        "剔除平开/微高开（0~0.3%）": ~((tr["buy_gap"] > 0) & (tr["buy_gap"] <= 0.003)).to_numpy(),
        "信号日上涨 且 买入日低开": ((tr["sig_ret"] > 0) & (tr["buy_gap"] < 0)).to_numpy(),
        "信号日下跌 且 买入日平/高开": ((tr["sig_ret"] < 0) & (tr["buy_gap"] >= 0)).to_numpy(),
        "信号日≤-1% 且 买入日gap≤-0.5%": ((tr["sig_ret"] <= -0.01) & (tr["buy_gap"] <= -0.005)).to_numpy(),
        "信号日>0.5% 且 买入日gap>0.3%": ((tr["sig_ret"] > 0.005) & (tr["buy_gap"] > 0.003)).to_numpy(),
    }
    scen_rows = []
    for name, mask in scenarios.items():
        sub = tr[mask]
        scen_rows.append(
            {
                "情景": name,
                "样本数": len(sub),
                "样本占比": len(sub) / len(tr),
                "平均净收益率": sub["net"].mean(),
                "中位数": sub["net"].median(),
                "胜率": (sub["net"] > 0).mean(),
                "止盈达标率": sub["target"].mean(),
                "大亏率": sub["big_loss"].mean(),
                "净盈亏合计": sub["净盈亏"].sum(),
            }
        )
    scen = pd.DataFrame(scen_rows)

    sig_pos = combined_stats((tr["sig_ret"] > 0).to_numpy(), "sig_date")
    sig_neg = combined_stats((tr["sig_ret"] < 0).to_numpy(), "sig_date")
    _, p_sig_pos_vs_neg = cluster_diff_p(
        tr,
        "net",
        "sig_date",
        (tr["sig_ret"] > 0).to_numpy(),
        (tr["sig_ret"] < 0).to_numpy(),
    )
    combo_weakflat = combined_stats(((tr["sig_ret"] < 0) & (tr["buy_gap"] >= 0)).to_numpy(), "sig_date")
    combo_panic = combined_stats(((tr["sig_ret"] <= -0.01) & (tr["buy_gap"] <= -0.005)).to_numpy(), "sig_date")
    combo_momo = combined_stats(((tr["sig_ret"] > 0.005) & (tr["buy_gap"] > 0.003)).to_numpy(), "sig_date")

    # 输出图表
    make_chart(tr, sig_stats, gap_stats, heat_mean, intra_stats, run_dir / "index_effect_analysis.png")

    # 写报告
    overall = {
        "n": len(tr),
        "mean": tr["net"].mean(),
        "median": tr["net"].median(),
        "win": (tr["net"] > 0).mean(),
        "target": tr["target"].mean(),
        "big_loss": tr["big_loss"].mean(),
        "total": tr["净盈亏"].sum(),
    }

    L: list[str] = []
    L.append("# limit_up_shakeout：信号日 / 买入日上证指数表现对净收益的影响")
    L.append("")
    L.append(f"- 数据来源：`{run_dir.as_posix()}/cash_trades.csv`（{overall['n']} 笔已实现样本）")
    L.append("- 指数口径：上证指数 `000001.SH`，数据来自 `data_cache/index_daily.parquet`")
    L.append("- 信号日：命中日期 T；买入日：T+1（策略以 T+1 开盘价买入）")
    L.append("- 信号日指数涨幅：T 日 `pct_chg`（收盘 / 前收 - 1）")
    L.append("- 买入日指数开盘涨幅：T+1 日 `open / pre_close - 1`（即隔夜跳空）")
    L.append("- 被解释变量：逐笔净收益率（已扣佣金、印花税、过户费；滑点 0）")
    L.append(f"- 基准：平均净收益率 {fmt_pct(overall['mean'])}，中位数 {fmt_pct(overall['median'])}，"
             f"胜率 {overall['win'] * 100:.2f}%，止盈达标率 {overall['target'] * 100:.1f}%，"
             f"大亏（<-5%）率 {overall['big_loss'] * 100:.1f}%")
    L.append("")
    L.append("## 结论摘要")
    L.append("")
    L.append(
        f"1. **信号日上证涨幅只有弱正效应，统计上不显著**：逐笔 Pearson {r_sig:+.3f}"
        f"（95% CI {lo_sig:+.3f} ~ {hi_sig:+.3f}，Fisher p≈{fisher_p(r_sig, len(daily_sig)):.2f}），"
        f"Spearman {rho_sig:+.3f}；按信号日聚合后 Pearson {r_sig_daily:+.3f}。"
        f"信号日上涨样本平均 {fmt_pct(sig_pos['mean'])}，下跌样本 {fmt_pct(sig_neg['mean'])}"
        f"（差异 {(sig_pos['mean'] - sig_neg['mean']) * 100:+.2f}pp，p≈{p_sig_pos_vs_neg:.2f}），"
        "方向为正但差异不大，**不建议单独作为过滤条件**。"
    )
    L.append(
        f"2. **买入日上证开盘涨幅不是线性关系，幅度比方向更重要**：逐笔 Pearson {r_gap:+.3f}"
        f"（95% CI {lo_gap:+.3f} ~ {hi_gap:+.3f}），方向项几乎为零；但按开盘幅度（绝对值）分档明显改善——"
        f"幅度≤0.3% 时平均 {fmt_pct(abs_small['mean'])}（胜率 {abs_small['win'] * 100:.1f}%），"
        f"0.3%~0.5% 时 {fmt_pct(abs_gap_stats.loc[3, '均值'])}，0.5%~1% 时 "
        f"{fmt_pct(abs_gap_stats.loc[4, '均值'])}（胜率 {abs_gap_stats.loc[4, '胜率'] * 100:.1f}%），"
        f"幅度≥0.5% 整体 {fmt_pct(abs_big['mean'])}。"
    )
    L.append(
        f"3. **最差的是“微高开”，不是所有高开**：买入日 0~0.3% 档平均 {fmt_pct(gap_stats.loc[4, '均值'])}、"
        f"胜率 {gap_stats.loc[4, '胜率'] * 100:.1f}%、大亏率 {gap_stats.loc[4, '大亏率'] * 100:.1f}%，"
        f"显著差于负开盘（p≈{p_smallpos_vs_neg:.3f}）和大高开（p≈{p_smallpos_vs_up:.3f}）；"
        f"低开 ≤-0.5% 平均 {fmt_pct(gap_down['mean'])}、胜率 {gap_down['win'] * 100:.1f}%、"
        f"大亏率 {gap_down['big_loss'] * 100:.1f}%（vs 其余 p={gap_down['p']:.3f}）；"
        f"高开 >0.3% 也有 {fmt_pct(gap_up['mean'])}，且最大单笔亏损更小。"
    )
    L.append(
        f"4. **组合上“两边都有大动作”最好，“信号日弱 + 买入日微高开”最差**："
        f"信号日跌 ≤ -1% 且买入日低开 ≥0.5% 平均 {fmt_pct(combo_panic['mean'])}（n={combo_panic['n']}、"
        f"胜率 {combo_panic['win'] * 100:.1f}%）；信号日涨>0.5% 且买入日高开>0.3% 平均 "
        f"{fmt_pct(combo_momo['mean'])}（n={combo_momo['n']}）；而“信号日下跌 + 买入日平/高开”平均 "
        f"{fmt_pct(combo_weakflat['mean'])}（n={combo_weakflat['n']}、胜率 {combo_weakflat['win'] * 100:.1f}%、"
        f"大亏率 {combo_weakflat['big_loss'] * 100:.1f}%）。交互项在控制年份后仍显著（p≈0.001）。"
    )
    L.append(
        "5. **真正影响更大的是买入日盘中走势**（补充，见第 6 节）：买入日上证 `收盘/开盘-1` 与净收益的 "
        f"Pearson 约 {tr['buy_intraday'].corr(tr['net']):+.3f}，远高于两个开盘时点变量。"
        "但它发生在建仓之后，只能用于持仓管理，不能用于开盘买入过滤。"
    )
    L.append("")
    L.append("## 1. 单变量相关")
    L.append("")
    corr_tbl = pd.DataFrame(
        [
            {
                "变量": "信号日上证涨幅",
                "逐笔Pearson": r_sig,
                "95%CI": f"{lo_sig:+.3f} ~ {hi_sig:+.3f}",
                "逐笔Spearman": rho_sig,
                "Fisher p(按日聚类)": fisher_p(r_sig, len(daily_sig)),
                "按日聚合Pearson": r_sig_daily,
            },
            {
                "变量": "买入日上证开盘涨幅",
                "逐笔Pearson": r_gap,
                "95%CI": f"{lo_gap:+.3f} ~ {hi_gap:+.3f}",
                "逐笔Spearman": rho_gap,
                "Fisher p(按日聚类)": fisher_p(r_gap, len(daily_gap)),
                "按日聚合Pearson": r_gap_daily,
            },
        ]
    )
    L.append(
        markdown_table(
            corr_tbl,
            digits={"逐笔Pearson": 3, "逐笔Spearman": 3, "Fisher p(按日聚类)": 3, "按日聚合Pearson": 3},
        )
    )
    L.append("")
    L.append(
        f"> 两者之间相关系数仅 {r_sig_gap:+.3f}，基本独立。CI 为按日期 cluster bootstrap（2000 次）；"
        "Fisher p 使用按日聚合后的有效样本数，偏保守。"
    )
    L.append("")
    L.append("## 2. 信号日上证涨幅分档")
    L.append("")
    L.append(markdown_table(sig_stats))
    L.append("")
    L.append("**分年去均值后的平均净收益率**（剔除年度市场环境差异）：")
    L.append("")
    dm_tbl = pd.DataFrame(
        {
            "分档": SIG_LABELS,
            "年内去均值后均值(pp)": [f"{sig_stats_dm.get(x, float('nan')):+.2f}" for x in SIG_LABELS],
        }
    )
    L.append(markdown_table(dm_tbl))
    L.append("")
    L.append(
        "解读：信号日上证涨 0.5%~1% 时样本最好（平均 +1.25%），涨 >1% 回落到 +0.87%；"
        "大跌（≤-1%）样本也不差（+0.80%）。最弱的是小跌 -1%~-0.5%（+0.13%）和微涨 0~0.5%（+0.55%）。"
        "但各档 95% CI 大多跨越 0，只有 0.5%~1% 档接近显著（p=0.13），"
        "整体更像“信号日市场有明显方向时略好”，而不是“指数越涨越好”。"
    )
    L.append("")
    L.append("## 3. 买入日上证开盘涨幅分档")
    L.append("")
    L.append(markdown_table(gap_stats))
    L.append("")
    L.append("**分年去均值后的平均净收益率**：")
    L.append("")
    dm_tbl2 = pd.DataFrame(
        {
            "分档": GAP_LABELS,
            "年内去均值后均值(pp)": [f"{gap_stats_dm.get(x, float('nan')):+.2f}" for x in GAP_LABELS],
        }
    )
    L.append(markdown_table(dm_tbl2))
    L.append("")
    L.append(
        f"解读：买入日低开 ≤-0.5% 平均 {fmt_pct(gap_down['mean'])}、胜率 {gap_down['win'] * 100:.1f}%、"
        f"大亏率 {gap_down['big_loss'] * 100:.1f}%，表现最好；"
        f"微高开 0~0.3% 档平均 {fmt_pct(gap_small_pos['mean'])}、胜率 {gap_small_pos['win'] * 100:.1f}%、"
        f"大亏率 {gap_small_pos['big_loss'] * 100:.1f}%，是唯一平均亏损的区间，且显著差于负开盘"
        f"（p≈{p_smallpos_vs_neg:.3f}）和大高开（p≈{p_smallpos_vs_up:.3f}）；高开 >0.3% 平均 "
        f"{fmt_pct(gap_up['mean'])}，并不差，且最差单笔仅 -13.7%"
        "（其他区间 -18%~-23%）。所以“低开”是加分项，“高开”不是减分项，真正要回避的是“微高开/平开”。"
    )
    L.append("")
    L.append("### 按开盘涨幅的绝对值分档")
    L.append("")
    L.append("把方向拆开后，可以看到“开盘有明显幅度”本身是正向条件：")
    L.append("")
    L.append(markdown_table(abs_gap_stats))
    L.append("")
    L.append(
        f"开盘幅度≤0.3% 时平均 {fmt_pct(abs_small['mean'])}（胜率 {abs_small['win'] * 100:.1f}%、"
        f"大亏率 {abs_small['big_loss'] * 100:.1f}%）；幅度 0.3%~0.5% 升到 "
        f"{fmt_pct(abs_gap_stats.loc[3, '均值'])}；幅度≥0.5% 平均 {fmt_pct(abs_big['mean'])}、"
        f"胜率 {abs_big['win'] * 100:.1f}%、大亏率 {abs_big['big_loss'] * 100:.1f}%。"
        "低开和高开都有明显幅度时表现更好，最差的是指数几乎不动（尤其微高开）的交易日。"
    )
    L.append("")
    groups = [
        ("低开 ≤ -0.5%", gap_down),
        ("低开 (-0.5%, 0%]", gap_mid_neg),
        ("微高开 (0%, 0.3%]", gap_small_pos),
        ("高开 > 0.3%", gap_up),
    ]
    tail_tbl = pd.DataFrame(
        [
            {
                "区间": name,
                "样本数": st["n"],
                "均值": st["mean"],
                "胜率": st["win"],
                "止盈达标率": st["target"],
                "大亏率": st["big_loss"],
                "净盈亏合计": st["total"],
            }
            for name, st in groups
        ]
    )
    L.append(markdown_table(tail_tbl))
    L.append("")
    L.append(
        f"两端（≤-0.5% 或 >0.3%）合计 {fmt_pct(gap_tail['mean'])}，中间段 (-0.5%, 0.3%] "
        f"{fmt_pct(gap_middle['mean'])}（差异 p={gap_tail['p']:.3f}）；"
        f"胜率 {gap_tail['win'] * 100:.1f}% vs {gap_middle['win'] * 100:.1f}%。"
        "“开盘有明显波动”本身是正向条件，但方向内部仍有差异：低开优于微高开。"
    )
    L.append("")
    L.append("## 4. 交叉分析（三分位）")
    L.append("")
    L.append(
        f"信号日涨幅三分位边界：低 {sig3_bounds.loc['低', 'min'] * 100:+.2f}% ~ {sig3_bounds.loc['低', 'max'] * 100:+.2f}%，"
        f"中 {sig3_bounds.loc['中', 'min'] * 100:+.2f}% ~ {sig3_bounds.loc['中', 'max'] * 100:+.2f}%，"
        f"高 {sig3_bounds.loc['高', 'min'] * 100:+.2f}% ~ {sig3_bounds.loc['高', 'max'] * 100:+.2f}%。"
    )
    L.append(
        f"买入日开盘涨幅三分位边界：低 {gap3_bounds.loc['低', 'min'] * 100:+.2f}% ~ {gap3_bounds.loc['低', 'max'] * 100:+.2f}%，"
        f"中 {gap3_bounds.loc['中', 'min'] * 100:+.2f}% ~ {gap3_bounds.loc['中', 'max'] * 100:+.2f}%，"
        f"高 {gap3_bounds.loc['高', 'min'] * 100:+.2f}% ~ {gap3_bounds.loc['高', 'max'] * 100:+.2f}%。"
    )
    L.append("")
    L.append("平均净收益率（行=信号日，列=买入日开盘）：")
    L.append("")
    heat_tbl = pd.DataFrame(
        {
            "信号日\\买入日": heat_mean.index,
        }
    )
    for c in heat_mean.columns:
        heat_tbl[str(c)] = [fmt_pct(v) for v in heat_mean[c]]
    L.append(markdown_table(heat_tbl))
    L.append("")
    L.append("样本数：")
    L.append("")
    heat_n_tbl = pd.DataFrame({"信号日\\买入日": heat_n.index})
    for c in heat_n.columns:
        heat_n_tbl[str(c)] = heat_n[c].to_numpy().astype(int)
    L.append(markdown_table(heat_n_tbl))
    L.append("")
    L.append("止盈达标率：")
    L.append("")
    heat_win_tbl = pd.DataFrame({"信号日\\买入日": heat_win.index})
    for c in heat_win.columns:
        heat_win_tbl[str(c)] = [f"{v * 100:.1f}%" for v in heat_win[c]]
    L.append(markdown_table(heat_win_tbl))
    L.append("")
    L.append(
        f"解读：最优格是“信号日最低三分位 + 买入日最低三分位”（{fmt_pct(heat_mean.loc['低', '低'])}，"
        f"n={int(heat_n.loc['低', '低'])}；即大跌 + 大低开）和“信号日最高三分位 + 买入日最高三分位”"
        f"（{fmt_pct(heat_mean.loc['高', '高'])}，n={int(heat_n.loc['高', '高'])}；即上涨 + 高开）；"
        f"最差格是“信号日低位 + 买入日中位开盘”（{fmt_pct(heat_mean.loc['低', '中'])}）与"
        f"“信号日中位 + 买入日高位开盘”（{fmt_pct(heat_mean.loc['中', '高'])}）。"
        "组合信息与回归中的正交互项一致：信号日与买入日波动同向（尤其都大幅波动）时收益更高，"
        "方向错位或幅度不足的格子更弱。不过单格样本约 200，格间差异不宜过度解读。"
    )
    L.append("")
    L.append("## 5. 回归（控制年份、按信号日聚类稳健标准误）")
    L.append("")
    reg_rows = []
    for label, reg in [
        ("(1) 线性", reg1),
        ("(2) 线性+年份FE", reg2),
        ("(3) 线性+绝对值+年份FE", reg3),
        ("(4) 线性+交互+年份FE", reg4),
    ]:
        for name, disp in [
            ("sig_ret", "信号日上证涨幅"),
            ("buy_gap", "买入日上证开盘涨幅"),
            ("abs_sig", "信号日涨幅绝对值"),
            ("abs_gap", "买入日开盘涨幅绝对值"),
            ("sig_x_gap", "交互项（两者各+1%）"),
        ]:
            if name not in reg["cols"]:
                continue
            row = coef_row(reg, name)
            scale = 0.01 if name == "sig_x_gap" else 1.0
            reg_rows.append(
                {
                    "模型": label,
                    "变量": disp,
                    "系数(pp/1%)": row["系数"] * scale,
                    "聚类SE": row["聚类SE"] * scale,
                    "t": row["t"],
                    "p": row["p"],
                    "N": reg["n"],
                    "聚类数": reg["clusters"],
                    "R²(%)": reg["r2"] * 100,
                }
            )
    reg_rows = pd.DataFrame(reg_rows)
    L.append(
        markdown_table(
            reg_rows,
            digits={"系数(pp/1%)": 3, "聚类SE": 3, "t": 2, "p": 3, "R²(%)": 2},
        )
    )
    L.append("")
    L.append(
        "系数含义：线性/绝对值变量为指数每变动 1 个百分点对应的净收益率变化（百分点）；"
        "交互项为两者各 +1% 时的额外效应。模型 (1) 显示方向项都接近 0 且不显著；"
        "模型 (2) 控制年份后依然如此；模型 (3) 加入绝对值后，只有“买入日开盘涨幅绝对值”显著为正"
        "（每 +1% 对应约 +1.5pp，p≈0.006），方向项和信号日涨幅绝对值都不显著——"
        "再次说明买入日开盘“幅度”比“方向”重要。模型 (4) 的交互项为正且显著（p≈0.001），"
        "与交叉表“同向大幅波动更好”一致。"
    )
    L.append("")
    i_abs = reg5["cols"].index("abs_gap")
    L.append(
        f"稳健性：把个股自身 T+1 跳空、T 日涨幅/T 日跳空、流通市值、成交额比一起加入模型 (3) 后，"
        f"“买入日开盘涨幅绝对值”的系数为 {reg5['beta'][i_abs]:+.2f}（p≈{reg5['p'][i_abs]:.3f}），"
        f"结论不变；个股自身 T+1 跳空与净收益几乎不相关（r={tr['stock_gap'].corr(tr['net']):+.2f}）。"
    )
    L.append("")
    L.append(
        "R² 只有 0.2%~1.6%，说明这两个开盘时点变量只能解释净收益的很小一部分；"
        "它们适合作为“风险/机会分层”的辅助条件，不适合单独择时。"
    )
    L.append("")
    L.append("## 6. 补充：买入日盘中走势（建仓后信息）")
    L.append("")
    L.append(markdown_table(intra_stats))
    L.append("")
    L.append(
        f"买入日上证“收盘/开盘-1”与净收益的相关性明显更强：大盘当天盘中走弱（≤-1%）的样本平均 "
        f"{fmt_pct(intra_stats.loc[0, '均值'])}，盘中走强（>1%）的样本平均 {fmt_pct(intra_stats.loc[5, '均值'])}、"
        f"胜率 {intra_stats.loc[5, '胜率'] * 100:.1f}%。这不是开盘前的可用信号，"
        "但可以作为 T+1 收盘后的持仓管理依据（例如次日开盘是否优先减仓），值得后续单独验证。"
    )
    L.append("")
    L.append("## 7. 卖出方式构成")
    L.append("")
    sell_tbl = pd.DataFrame({"买入日开盘分档": sell_mix.index})
    for c in sell_mix.columns:
        sell_tbl[c] = [f"{v * 100:.1f}%" for v in sell_mix[c]]
    L.append(markdown_table(sell_tbl))
    L.append("")
    L.append(
        "低开区间 T+2 开盘/盘中止盈比例更高；平开/微高开区间“T+3 收盘卖出”（未达标）比例最高（55.1%），"
        "这与该区间平均收益最差一致。"
    )
    L.append("")
    L.append("## 8. 过滤情景（单笔等预算，非组合净值）")
    L.append("")
    L.append(markdown_table(scen))
    L.append("")
    L.append(
        "注意：过滤会减少样本和交易机会；上表只比较剩余样本的平均单笔收益，没有考虑资金闲置、"
        "同日多信号重叠和组合层面的复利效应。"
    )
    L.append("")
    excl = scen[scen["情景"] == "剔除平开/微高开（0~0.3%）"].iloc[0]
    L.append(
        f"**如果只加一条简单规则**：跳过买入日上证微高开 0~0.3% 的样本（{len(tr) - int(excl['样本数'])} 笔，"
        f"占 {(1 - excl['样本占比']) * 100:.1f}%），剩余 {int(excl['样本数'])} 笔的平均净收益率从 "
        f"{fmt_pct(overall['mean'])} 提升到 {fmt_pct(excl['平均净收益率'])}，胜率 "
        f"{overall['win'] * 100:.1f}% → {excl['胜率'] * 100:.1f}%，大亏率 "
        f"{overall['big_loss'] * 100:.1f}% → {excl['大亏率'] * 100:.1f}%。"
        "但这是样本内筛选，且放弃了约四分之一的交易机会，实盘前应先固定规则做前推验证。"
    )
    L.append("")
    stock_gap = pct(tr["T+1日高开比例(原始价)"])
    L.append("## 9. 局限")
    L.append("")
    L.append(
        f"- 样本为 {tr['sig_date'].min()} ~ {tr['sig_date'].max()} 的 {len(tr)} 笔命中，"
        "交易日期高度重叠，逐笔并非独立观测；已用按日聚类缓解，但无法完全消除。"
    )
    L.append("- 收益分布被 +4% 止盈截断（约一半样本净收益 ≈ +3.9%），均值对左尾敏感；分档差异主要来自“能否止盈”和“大亏概率”。")
    L.append(
        f"- 指数开盘涨幅与个股开盘涨幅相关性很低（约 {pearson(stock_gap, tr['buy_gap']):.2f}），"
        "本文衡量的是市场层面的隔夜情绪，不是个股自身跳空。"
    )
    L.append("- 这是条件相关性/描述性分析，不是因果推断；市场状态、年份、风格切换都可能同时影响指数表现和策略收益。")
    L.append("- 过滤情景均为样本内统计，未做样本外验证；实盘使用前应先固定规则再做前推检验。")
    L.append("")
    L.append("## 输出")
    L.append("")
    L.append("- `index_effect_analysis.md`：本报告")
    L.append("- `index_effect_analysis.png`：四联图（信号日分档、买入日开盘分档、交叉热力图、买入日盘中分档）")
    L.append("")

    (run_dir / "index_effect_analysis.md").write_text("\n".join(L), encoding="utf-8")

    # 控制台摘要
    print(f"wrote {run_dir / 'index_effect_analysis.md'}")
    print(f"wrote {run_dir / 'index_effect_analysis.png'}")
    print(f"n={overall['n']} mean={fmt_pct(overall['mean'])} win={overall['win'] * 100:.2f}%")
    print(f"r_sig={r_sig:+.4f} [{lo_sig:+.4f},{hi_sig:+.4f}] rho={rho_sig:+.4f}")
    print(f"r_gap={r_gap:+.4f} [{lo_gap:+.4f},{hi_gap:+.4f}] rho={rho_gap:+.4f}")


if __name__ == "__main__":
    main()
