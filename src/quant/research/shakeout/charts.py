"""涨停洗盘实盘复利回测的可视化图表。"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd


def _setup_matplotlib():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator

    plt.rcParams.update({
        "font.sans-serif": ["Microsoft YaHei", "SimHei", "DejaVu Sans"],
        "axes.unicode_minus": False,
        "figure.dpi": 130,
        "savefig.dpi": 220,
        "axes.grid": True,
        "grid.alpha": 0.22,
        "grid.linestyle": "--",
        "axes.spines.top": False,
        "axes.spines.right": False,
    })
    return plt, MaxNLocator


def _daily_dates(daily: pd.DataFrame) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(pd.to_datetime(daily["交易日"].astype(str), format="%Y%m%d"))


def _save(fig, path: Path, plt) -> Path:
    fig.tight_layout()
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def monthly_returns(daily: pd.DataFrame, initial_capital: float | None = None) -> pd.Series:
    """按自然月计算月度收益率，首月从初始资金起算。"""
    if daily.empty:
        return pd.Series(dtype=float)
    equity = pd.Series(
        pd.to_numeric(daily["净资产"], errors="coerce").to_numpy(),
        index=_daily_dates(daily),
    ).dropna()
    if equity.empty:
        return pd.Series(dtype=float)
    monthly = equity.resample("ME").last().dropna()
    capital = float(initial_capital) if initial_capital is not None else float(equity.iloc[0])
    previous = monthly.shift(1)
    previous.iloc[0] = capital
    return monthly / previous - 1.0


def write_charts(
    daily: pd.DataFrame,
    trades: pd.DataFrame,
    yearly: pd.DataFrame,
    groups: pd.DataFrame,
    out_dir,
    initial_capital: float | None = None,
    big_loss_threshold: float = -0.05,
) -> list[Path]:
    """生成回测图表到 ``out_dir/figures``，返回生成的文件路径。"""
    if daily is None or daily.empty:
        return []
    plt, MaxNLocator = _setup_matplotlib()
    out = Path(out_dir)
    fig_dir = out / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)
    dates = _daily_dates(daily)
    equity = pd.to_numeric(daily["净资产"], errors="coerce").astype(float)
    cash = pd.to_numeric(daily["现金"], errors="coerce").astype(float)
    holdings = pd.to_numeric(daily["持仓市值"], errors="coerce").astype(float)
    positions = pd.to_numeric(daily["持仓数"], errors="coerce").astype(float)
    capital = float(initial_capital) if initial_capital is not None else float(equity.iloc[0])
    peak = equity.cummax().clip(lower=capital)
    drawdown = (equity / peak - 1.0) * 100.0
    paths: list[Path] = []

    # 1. 总资产与回撤
    fig, axes = plt.subplots(2, 1, figsize=(12.5, 7.6), sharex=True,
                             gridspec_kw={"height_ratios": [2.5, 1]})
    ax = axes[0]
    eq_wan = equity / 10000.0
    ax.plot(dates, eq_wan, color="#2F5D8A", linewidth=1.8, label="总资产")
    ax.fill_between(dates, eq_wan, capital / 10000.0, color="#2F5D8A", alpha=0.08)
    ax.axhline(capital / 10000.0, color="#7F8C8D", linestyle="--", linewidth=1,
               label=f"初始资金 {capital / 10000:.1f} 万")
    ax.set_ylabel("总资产（万元）")
    ax.set_title(f"总资产曲线（{dates[0]:%Y-%m-%d} ~ {dates[-1]:%Y-%m-%d}）", fontsize=12)
    ax.annotate(
        f"期末 {equity.iloc[-1]:,.0f} 元\n累计 {equity.iloc[-1] / capital - 1:+.1%}",
        xy=(dates[-1], eq_wan.iloc[-1]), xytext=(-12, -46),
        textcoords="offset points", ha="right", fontsize=9,
        bbox=dict(boxstyle="round,pad=0.35", fc="white", ec="#B0BEC5", alpha=0.9),
    )
    ax.legend(loc="upper left", fontsize=9)
    ax = axes[1]
    ax.plot(dates, drawdown, color="#C0392B", linewidth=1.2)
    ax.fill_between(dates, drawdown, 0, color="#C0392B", alpha=0.15)
    ax.set_ylabel("回撤（%）")
    ax.set_title("账户回撤", fontsize=11)
    worst = int(np.nanargmin(drawdown.to_numpy()))
    ax.annotate(
        f"最大回撤 {drawdown.iloc[worst]:.2f}%（{dates[worst]:%Y-%m-%d}）",
        xy=(dates[worst], drawdown.iloc[worst]), xytext=(12, 12),
        textcoords="offset points", fontsize=9, color="#C0392B",
    )
    paths.append(_save(fig, fig_dir / "01_equity_drawdown.png", plt))

    # 2. 现金 / 持仓市值构成与持仓数量
    fig, axes = plt.subplots(2, 1, figsize=(12.5, 7.0), sharex=True,
                             gridspec_kw={"height_ratios": [2.2, 1]})
    ax = axes[0]
    ax.stackplot(dates, cash / 10000.0, holdings / 10000.0,
                 labels=["现金", "持仓市值"], colors=["#B0BEC5", "#4C78A8"], alpha=0.85)
    ax.plot(dates, eq_wan, color="#1B2A3A", linewidth=1.2, label="总资产")
    ax.set_ylabel("金额（万元）")
    ax.set_title("资产构成：现金 / 持仓市值", fontsize=12)
    ax.legend(loc="upper left", fontsize=9)
    ax = axes[1]
    ax.fill_between(dates, positions, 0, step="post", color="#D68910", alpha=0.22)
    ax.step(dates, positions, where="post", color="#D68910", linewidth=1.2)
    ax.set_ylabel("持仓只数")
    ax.set_title(f"持仓数量（最多 {int(positions.max())} 只）", fontsize=11)
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))
    paths.append(_save(fig, fig_dir / "02_cash_holdings_positions.png", plt))

    # 3. 年度收益率与年内最大回撤
    if yearly is not None and not yearly.empty:
        fig, axes = plt.subplots(2, 1, figsize=(12.5, 7.0), sharex=True,
                                 gridspec_kw={"height_ratios": [1.8, 1]})
        labels = yearly["年份"].astype(str).tolist()
        rets = pd.to_numeric(yearly["年度收益率"], errors="coerce").to_numpy() * 100.0
        dds = pd.to_numeric(yearly["年内最大回撤"], errors="coerce").to_numpy() * 100.0
        x = np.arange(len(labels))
        ax = axes[0]
        colors = ["#2E8B57" if v >= 0 else "#C0392B" for v in rets]
        bars = ax.bar(x, rets, color=colors, width=0.62, alpha=0.88)
        ax.axhline(0, color="#455A64", linewidth=0.9)
        ax.set_ylabel("年度收益率（%）")
        ax.set_title("年度收益率", fontsize=12)
        ax.set_xticks(x)
        ax.set_xticklabels(labels)
        for bar, v in zip(bars, rets):
            ax.annotate(f"{v:+.1f}%", (bar.get_x() + bar.get_width() / 2, v),
                        xytext=(0, 4 if v >= 0 else -12), textcoords="offset points",
                        ha="center", fontsize=8)
        ax = axes[1]
        bars = ax.bar(x, dds, color="#C0392B", width=0.62, alpha=0.72)
        ax.axhline(0, color="#455A64", linewidth=0.9)
        ax.set_ylabel("年内最大回撤（%）")
        ax.set_title("年内最大回撤", fontsize=11)
        ax.set_xticks(x)
        ax.set_xticklabels(labels)
        for bar, v in zip(bars, dds):
            ax.annotate(f"{v:.1f}%", (bar.get_x() + bar.get_width() / 2, v),
                        xytext=(0, -12), textcoords="offset points",
                        ha="center", fontsize=8)
        paths.append(_save(fig, fig_dir / "03_yearly_returns_drawdown.png", plt))

    # 4. 月度收益率热力图
    mret = monthly_returns(daily, capital)
    if not mret.empty:
        frame = pd.DataFrame({"year": mret.index.year, "month": mret.index.month,
                              "ret": mret.to_numpy()})
        pivot = frame.pivot(index="year", columns="month", values="ret").reindex(columns=range(1, 13))
        data = pivot.to_numpy() * 100.0
        finite = np.isfinite(data)
        vmax = max(1.0, float(np.nanmax(np.abs(data)))) if finite.any() else 10.0
        fig, ax = plt.subplots(figsize=(12.5, max(3.2, 0.62 * len(pivot) + 1.5)))
        im = ax.imshow(np.ma.masked_invalid(data), cmap="RdYlGn", aspect="auto",
                       vmin=-vmax, vmax=vmax)
        ax.set_xticks(np.arange(12))
        ax.set_xticklabels([f"{m}月" for m in range(1, 13)])
        ax.set_yticks(np.arange(len(pivot)))
        ax.set_yticklabels([str(y) for y in pivot.index])
        ax.grid(False)
        for i in range(len(pivot)):
            for j in range(12):
                v = data[i, j]
                if np.isfinite(v):
                    ax.text(j, i, f"{v:+.1f}%", ha="center", va="center", fontsize=7.5,
                            color="white" if abs(v) / vmax > 0.55 else "#1B2A3A")
        ax.set_title("月度收益率热力图（%）", fontsize=12)
        cbar = fig.colorbar(im, ax=ax, fraction=0.025, pad=0.02)
        cbar.set_label("月度收益率（%）")
        paths.append(_save(fig, fig_dir / "04_monthly_returns_heatmap.png", plt))

    # 5. 滚动收益率
    eq_series = pd.Series(equity.to_numpy(), index=dates)
    fig, ax = plt.subplots(figsize=(12.5, 5.2))
    rolling_lines = []
    for window, color in ((60, "#8E44AD"), (120, "#D68910"), (252, "#2F5D8A")):
        rolling = (eq_series / eq_series.shift(window) - 1.0) * 100.0
        if rolling.notna().any():
            line, = ax.plot(dates, rolling, linewidth=1.25, color=color,
                            label=f"滚动 {window} 个交易日")
            rolling_lines.append(line)
    ax.axhline(0, color="#455A64", linewidth=0.9)
    ax.set_ylabel("滚动收益率（%）")
    ax.set_title("滚动持有收益率（60 / 120 / 252 个交易日）", fontsize=12)
    if rolling_lines:
        ax.legend(handles=rolling_lines, loc="upper left", fontsize=9, ncol=3)
    paths.append(_save(fig, fig_dir / "05_rolling_returns.png", plt))

    # 6. 单笔净收益率分布
    if trades is not None and not trades.empty and "净收益率" in trades:
        rets = pd.to_numeric(trades["净收益率"], errors="coerce").dropna().to_numpy() * 100.0
        if len(rets):
            fig, ax = plt.subplots(figsize=(12.5, 5.4))
            bins = min(80, max(20, int(np.sqrt(len(rets)) * 2)))
            ax.hist(np.clip(rets, -35, 25), bins=bins, color="#4C78A8", alpha=0.78,
                    edgecolor="white", linewidth=0.4)
            ax.axvline(0, color="#263238", linestyle="--", linewidth=1, label="盈亏平衡 0%")
            ax.axvline(4.1, color="#2E8B57", linestyle="--", linewidth=1.1,
                       label="止盈目标 +4.1%")
            threshold_pct = float(big_loss_threshold) * 100.0
            ax.axvline(threshold_pct, color="#C0392B", linestyle="--", linewidth=1.1,
                       label=f"大亏阈值 {threshold_pct:g}%")
            mean = float(np.mean(rets))
            ax.axvline(mean, color="#D68910", linestyle="-", linewidth=1.2,
                       label=f"均值 {mean:+.2f}%")
            ax.set_xlabel("单笔净收益率（%，极端值截断到 [-35, 25]）")
            ax.set_ylabel("交易笔数")
            ax.set_title(
                f"单笔净收益率分布（N={len(rets)}，胜率={np.mean(rets > 0):.1%}，"
                f"中位数={np.median(rets):+.2f}%）",
                fontsize=12,
            )
            ax.legend(loc="upper left", fontsize=9)
            paths.append(_save(fig, fig_dir / "06_trade_return_distribution.png", plt))

    # 7. A/B 组累计已实现盈亏与整体表现
    if trades is not None and not trades.empty and "组别" in trades:
        closed = trades.dropna(subset=["卖出日"]).copy()
        if not closed.empty:
            closed["dt"] = pd.to_datetime(closed["卖出日"].astype(str), format="%Y%m%d")
            closed["pnl"] = pd.to_numeric(closed["净盈亏"], errors="coerce")
            fig, axes = plt.subplots(1, 2, figsize=(13.5, 5.4),
                                     gridspec_kw={"width_ratios": [1.6, 1]})
            ax = axes[0]
            for grp, color in (("A", "#2F5D8A"), ("B", "#2E8B57")):
                part = closed[closed["组别"] == grp]
                if part.empty:
                    continue
                cum = part.groupby("dt")["pnl"].sum().sort_index().cumsum() / 10000.0
                ax.plot(cum.index, cum.to_numpy(), linewidth=1.4, color=color,
                        label=f"{grp} 组累计")
                ax.annotate(f"{grp} {cum.iloc[-1]:+.1f} 万",
                            xy=(cum.index[-1], cum.iloc[-1]), xytext=(4, 0),
                            textcoords="offset points", fontsize=8, color=color)
            total = closed.groupby("dt")["pnl"].sum().sort_index().cumsum() / 10000.0
            ax.plot(total.index, total.to_numpy(), linewidth=1.5, color="#263238",
                    linestyle="--", label="合计")
            ax.set_ylabel("累计已实现净盈亏（万元）")
            ax.set_title("A/B 组累计已实现净盈亏", fontsize=12)
            ax.legend(loc="upper left", fontsize=8)
            ax = axes[1]
            if groups is not None and not groups.empty:
                labels = groups["组别"].astype(str).tolist()
                x = np.arange(len(labels))
                win = pd.to_numeric(groups["胜率"], errors="coerce").to_numpy() * 100.0
                avg = pd.to_numeric(groups["平均净收益率"], errors="coerce").to_numpy() * 100.0
                bars = ax.bar(x - 0.18, win, width=0.34, color="#2F5D8A", alpha=0.85,
                              label="胜率（%）")
                ax.set_ylim(0, 105)
                ax.set_ylabel("胜率（%）")
                ax.set_xticks(x)
                ax.set_xticklabels(labels)
                for bar, v in zip(bars, win):
                    ax.annotate(f"{v:.1f}%", (bar.get_x() + bar.get_width() / 2, v),
                                xytext=(0, 3), textcoords="offset points",
                                ha="center", fontsize=8)
                ax2 = ax.twinx()
                bars2 = ax2.bar(x + 0.18, avg, width=0.34, color="#D68910", alpha=0.85,
                                label="平均净收益率（%）")
                ax2.spines["right"].set_visible(True)
                ax2.set_ylabel("平均净收益率（%）")
                top_avg = float(np.nanmax(avg)) if len(avg) and np.isfinite(avg).any() else 1.0
                ax2.set_ylim(0, max(1.0, top_avg * 1.7))
                for bar, v in zip(bars2, avg):
                    ax2.annotate(f"{v:+.2f}%", (bar.get_x() + bar.get_width() / 2, v),
                                 xytext=(0, 3 if v >= 0 else -11), textcoords="offset points",
                                 ha="center", fontsize=8)
                lines = [ax.patches[0], bars2[0]]
                ax.legend(lines, ["胜率（%）", "平均净收益率（%）"], loc="upper center",
                          bbox_to_anchor=(0.5, -0.14), ncol=2, fontsize=8, frameon=False)
                ax.set_title("A/B 组胜率与单笔均值", fontsize=12)
            paths.append(_save(fig, fig_dir / "07_group_performance.png", plt))

    return paths
