"""limit_up_shakeout 现金回测（returns.py）的可视化图表。"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from quant.research.shakeout.charts import _save, _setup_matplotlib

# 图表文件名 => report.md 中的说明
CAPTIONS: dict[str, str] = {
    "01_return_distribution.png": "净收益率分布与累计盈亏贡献",
    "02_cumulative_pnl.png": "累计已实现净盈亏与回撤（按实际卖出日）",
    "03_yearly_performance.png": "分年样本数、平均净收益率与胜率",
    "04_exit_mode_performance.png": "各卖出方式样本数与平均净收益率",
    "05_monthly_heatmap.png": "月度平均净收益率热力图（按命中月）",
    "06_t1_vs_final_return.png": "T+1 收盘涨幅与最终净收益率",
}


def _realized(trades: pd.DataFrame) -> pd.DataFrame:
    if trades is None or trades.empty:
        return pd.DataFrame()
    work = trades.copy()
    for col in ("net_return", "net_pnl"):
        work[col] = pd.to_numeric(work[col], errors="coerce")
    work["exit_status"] = work["exit_status"].astype(str)
    work = work[
        (work["exit_status"] == "已卖出")
        & work["net_return"].notna()
        & work["net_pnl"].notna()
    ]
    return work


def _dates(values: pd.Series) -> pd.DatetimeIndex:
    text = (values.astype(str).str.strip().str.replace(r"\.0$", "", regex=True))
    return pd.DatetimeIndex(pd.to_datetime(text, format="%Y%m%d", errors="coerce"))


def write_cash_charts(trades: pd.DataFrame, out_dir) -> list[Path]:
    """生成现金回测图表到 ``out_dir/figures``，返回生成的文件路径。"""
    realized = _realized(trades)
    if realized.empty:
        return []
    plt, MaxNLocator = _setup_matplotlib()
    out = Path(out_dir)
    fig_dir = out / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)

    ret = realized["net_return"].astype(float) * 100.0
    pnl = realized["net_pnl"].astype(float)
    paths: list[Path] = []

    # 1. 净收益率分布 + 按单笔净盈亏排序的累计贡献
    fig, axes = plt.subplots(1, 2, figsize=(12.8, 4.6))
    ax = axes[0]
    lower, upper = -20.0, 25.0
    values = ret.clip(lower, upper)
    bins = np.arange(lower, upper + 0.5, 0.5)
    ax.hist(values, bins=bins, color="#2F5D8A", alpha=0.82,
            edgecolor="white", linewidth=0.3)
    mean, median = float(ret.mean()), float(ret.median())
    ax.axvline(mean, color="#C0392B", linestyle="--", linewidth=1.3,
               label=f"均值 {mean:+.2f}%")
    ax.axvline(median, color="#2E8B57", linestyle="--", linewidth=1.3,
               label=f"中位数 {median:+.2f}%")
    ax.axvline(0, color="#333333", linewidth=0.8)
    ax.set_xlim(lower, upper)
    ax.set_xlabel("净收益率（%）")
    ax.set_ylabel("样本数")
    ax.set_title("净收益率分布", fontsize=11)
    ax.legend(fontsize=8, frameon=False)

    ax = axes[1]
    ordered = np.sort(pnl.to_numpy())[::-1] / 10000.0
    cumulative = np.cumsum(ordered)
    pct = np.arange(1, len(ordered) + 1) / len(ordered) * 100.0
    ax.plot(pct, cumulative, color="#2F5D8A", linewidth=1.7)
    ax.axhline(cumulative[-1], color="#7F8C8D", linestyle=":", linewidth=1.1,
               label=f"合计 {cumulative[-1]:+.0f} 万")
    top_n = max(1, int(len(ordered) * 0.1))
    top_idx = min(top_n, len(ordered)) - 1
    bottom_idx = max(len(ordered) - top_n - 1, 0)
    ax.scatter([10], [cumulative[top_idx]], color="#2E8B57", s=28, zorder=5)
    ax.scatter([90], [cumulative[bottom_idx]], color="#C0392B", s=28, zorder=5)
    ax.annotate(f"前10%合计 {cumulative[top_idx]:+.0f} 万", xy=(10, cumulative[top_idx]),
                xytext=(10, 18), textcoords="offset points",
                fontsize=8, color="#2E8B57")
    ax.annotate(f"最后10%合计 {ordered[-top_n:].sum():+.0f} 万",
                xy=(90, cumulative[bottom_idx]),
                xytext=(-10, -22), textcoords="offset points",
                ha="right", fontsize=8, color="#C0392B")
    ax.set_xlabel("交易百分位（按单笔净盈亏从高到低）")
    ax.set_ylabel("累计净盈亏（万元）")
    ax.set_title("按单笔净盈亏排序的累计贡献", fontsize=11)
    ax.legend(fontsize=8, frameon=False)
    paths.append(_save(fig, fig_dir / "01_return_distribution.png", plt))

    # 2. 按实际卖出日累计已实现净盈亏与回撤
    dated = realized.assign(_sell_date=_dates(realized["sell_date"])).dropna(
        subset=["_sell_date"])
    if not dated.empty:
        grouped = dated.groupby("_sell_date")["net_pnl"].sum().sort_index() / 10000.0
        cumulative = grouped.cumsum()
        peak = cumulative.cummax().clip(lower=0.0)
        drawdown = cumulative - peak
        fig, axes = plt.subplots(2, 1, figsize=(12.5, 6.8), sharex=True,
                                 gridspec_kw={"height_ratios": [2.3, 1]})
        ax = axes[0]
        ax.plot(grouped.index, cumulative, color="#2F5D8A", linewidth=1.7)
        ax.fill_between(grouped.index, cumulative, 0, color="#2F5D8A", alpha=0.10)
        ax.axhline(0, color="#7F8C8D", linewidth=0.8)
        ax.set_ylabel("累计已实现净盈亏（万元）")
        ax.set_title(f"累计已实现净盈亏（{grouped.index[0]:%Y-%m-%d} ~ "
                     f"{grouped.index[-1]:%Y-%m-%d}）", fontsize=12)
        ax.annotate(f"期末 {cumulative.iloc[-1]:+.0f} 万",
                    xy=(grouped.index[-1], cumulative.iloc[-1]),
                    xytext=(-12, -30), textcoords="offset points",
                    ha="right", fontsize=9,
                    bbox=dict(boxstyle="round,pad=0.3", fc="white",
                              ec="#B0BEC5", alpha=0.9))
        ax = axes[1]
        ax.plot(drawdown.index, drawdown, color="#C0392B", linewidth=1.2)
        ax.fill_between(drawdown.index, drawdown, 0, color="#C0392B", alpha=0.15)
        ax.set_ylabel("回撤（万元）")
        ax.set_title("累计盈亏回撤", fontsize=11)
        worst = int(np.nanargmin(drawdown.to_numpy()))
        ax.annotate(f"最大回撤 {drawdown.iloc[worst]:,.0f} 万（{drawdown.index[worst]:%Y-%m-%d}）",
                    xy=(drawdown.index[worst], drawdown.iloc[worst]),
                    xytext=(12, 10), textcoords="offset points",
                    fontsize=9, color="#C0392B")
        paths.append(_save(fig, fig_dir / "02_cumulative_pnl.png", plt))

    # 3. 分年表现
    years = realized["hit_date"].astype(str).str[:4]
    yearly = (
        realized.assign(_year=years, _win=(pnl > 0).astype(float))
        .groupby("_year")
        .agg(n=("net_pnl", "size"), avg=("net_return", "mean"),
             win=("_win", "mean"))
        .sort_index()
    )
    if not yearly.empty:
        x = np.arange(len(yearly))
        fig, axes = plt.subplots(2, 1, figsize=(12.0, 6.8), sharex=True)
        ax = axes[0]
        colors = ["#2E8B57" if v >= 0 else "#C0392B" for v in yearly["avg"]]
        bars = ax.bar(x, yearly["avg"] * 100.0, color=colors, alpha=0.85,
                      edgecolor="white")
        ax.axhline(0, color="#333333", linewidth=0.8)
        for bar, n in zip(bars, yearly["n"]):
            ax.text(bar.get_x() + bar.get_width() / 2,
                    bar.get_height() + (0.08 if bar.get_height() >= 0 else -0.08),
                    f"n={int(n)}", ha="center",
                    va="bottom" if bar.get_height() >= 0 else "top", fontsize=7.5)
        ax.set_ylabel("平均净收益率（%）")
        ax.set_title("分年平均净收益率（按命中日归属）", fontsize=11)
        ax.yaxis.set_major_locator(MaxNLocator(nbins=6))
        ax = axes[1]
        ax.plot(x, yearly["win"] * 100.0, marker="o", color="#2F5D8A",
                linewidth=1.6)
        ax.axhline(50, color="#7F8C8D", linestyle=":", linewidth=1.0,
                   label="50%")
        for xi, value in zip(x, yearly["win"] * 100.0):
            ax.annotate(f"{value:.1f}%", xy=(xi, value), xytext=(0, 8),
                        textcoords="offset points", ha="center", fontsize=7.5)
        ax.set_xticks(x)
        ax.set_xticklabels(yearly.index)
        ax.set_ylabel("胜率（%）")
        ax.set_ylim(0, 100)
        ax.set_title("分年胜率", fontsize=11)
        ax.legend(fontsize=8, frameon=False)
        paths.append(_save(fig, fig_dir / "03_yearly_performance.png", plt))

    # 4. 卖出方式表现
    modes = realized[realized["exit_mode"].astype(str).ne("")].copy()
    if not modes.empty:
        mode_table = (
            modes.assign(_win=(modes["net_pnl"] > 0).astype(float))
            .groupby("exit_mode")
            .agg(n=("net_pnl", "size"), avg=("net_return", "mean"),
                 win=("_win", "mean"))
            .sort_values("n", ascending=False)
        )
        fig, ax = plt.subplots(figsize=(11.0, 4.8))
        x = np.arange(len(mode_table))
        colors = ["#2E8B57" if v >= 0 else "#C0392B" for v in mode_table["avg"]]
        bars = ax.bar(x, mode_table["avg"] * 100.0, color=colors, alpha=0.85,
                      edgecolor="white")
        ax.axhline(0, color="#333333", linewidth=0.8)
        for bar, n, win in zip(bars, mode_table["n"], mode_table["win"]):
            value = bar.get_height()
            ax.text(bar.get_x() + bar.get_width() / 2,
                    value + (0.25 if value >= 0 else -0.25),
                    f"{value:+.2f}%\nn={int(n)}, 胜率{win:.0%}",
                    ha="center", va="bottom" if value >= 0 else "top",
                    fontsize=7.5)
        ax.set_xticks(x)
        ax.set_xticklabels(mode_table.index.astype(str), rotation=25,
                           ha="right", fontsize=8)
        ax.set_ylabel("平均净收益率（%）")
        ax.set_title("各卖出方式表现（按样本数排序）", fontsize=11)
        paths.append(_save(fig, fig_dir / "04_exit_mode_performance.png", plt))

    # 5. 月度平均净收益率热力图（按命中月）
    hit_dates = _dates(realized["hit_date"])
    valid = np.asarray(hit_dates.notna())
    if valid.any():
        monthly = pd.DataFrame({
            "year": hit_dates[valid].year,
            "month": hit_dates[valid].month,
            "ret": ret.to_numpy()[valid],
        })
        pivot = monthly.pivot_table(index="year", columns="month", values="ret",
                                    aggfunc="mean").reindex(columns=range(1, 13))
        if not pivot.empty:
            from matplotlib.colors import TwoSlopeNorm

            data = pivot.to_numpy(dtype=float)
            masked = np.ma.masked_invalid(data)
            cmap = plt.get_cmap("RdYlGn").with_extremes(bad="#ECEFF1")
            fig, ax = plt.subplots(figsize=(12.8, 0.55 * len(pivot) + 2.4))
            norm = TwoSlopeNorm(vmin=-8, vcenter=0, vmax=8)
            image = ax.imshow(masked, aspect="auto", cmap=cmap, norm=norm)
            ax.set_xticks(range(12))
            ax.set_xticklabels([f"{m}月" for m in range(1, 13)], fontsize=8)
            ax.set_yticks(range(len(pivot)))
            ax.set_yticklabels([str(y) for y in pivot.index], fontsize=8)
            for i in range(data.shape[0]):
                for j in range(data.shape[1]):
                    if np.isfinite(data[i, j]):
                        ax.text(j, i, f"{data[i, j]:+.1f}%", ha="center",
                                va="center", fontsize=7.5,
                                color="white" if abs(data[i, j]) > 5 else "#263238")
            ax.set_title("月度平均净收益率热力图（按命中月）", fontsize=11)
            colorbar = fig.colorbar(image, ax=ax, shrink=0.85,
                                    label="平均净收益率（%）")
            colorbar.ax.tick_params(labelsize=8)
            paths.append(_save(fig, fig_dir / "05_monthly_heatmap.png", plt))

    # 6. T+1 收盘对买入价涨幅 vs 最终净收益率
    if "t1_intraday_ret" in realized.columns:
        x = pd.to_numeric(realized["t1_intraday_ret"], errors="coerce") * 100.0
        valid = x.notna() & ret.notna()
        if valid.any():
            xv = x[valid].clip(-15, 15)
            yv = ret[valid].clip(-20, 25)
            fig, ax = plt.subplots(figsize=(8.4, 5.2))
            ax.scatter(xv, yv, s=12, alpha=0.35, color="#2F5D8A",
                       edgecolors="none")
            lo = min(-15.0, float(xv.min())) if len(xv) else -15.0
            hi = max(15.0, float(xv.max())) if len(xv) else 15.0
            grid = np.linspace(lo, hi, 100)
            ax.plot(grid, grid, color="#7F8C8D", linestyle="--",
                    linewidth=1.0, label="y = x")
            ax.axhline(0, color="#333333", linewidth=0.7)
            ax.axvline(0, color="#333333", linewidth=0.7)
            corr = (
                float(np.corrcoef(xv, yv)[0, 1])
                if len(xv) > 1 and float(xv.std()) > 0 and float(yv.std()) > 0
                else np.nan
            )
            ax.set_xlabel("T+1 收盘对买入价涨幅（%）")
            ax.set_ylabel("最终净收益率（%）")
            ax.set_title("T+1 收盘涨幅与最终净收益率"
                         + (f"（相关系数 {corr:.2f}）" if np.isfinite(corr) else ""),
                         fontsize=11)
            ax.legend(fontsize=8, frameon=False)
            paths.append(_save(fig, fig_dir / "06_t1_vs_final_return.png", plt))

    return paths
