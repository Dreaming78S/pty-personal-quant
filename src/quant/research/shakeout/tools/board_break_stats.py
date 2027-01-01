#!/usr/bin/env python
"""研究 limit_up_shakeout 信号日是否炸板对净收益的影响（全面版）。

新版逐笔表按导出时选择的滚动或固定五分钟窗口判断炸板。
旧文件只支持日线触板统计，报告单独标记旧口径。未知值不归入未炸板组。
比较两组请用 --board-break-mode any --report 生成逐笔表。

注意：cash_trades 的净收益率有较大止盈质量点（动态止盈 ~4.1% 截断，
净得 ~4.01%），会压制中位数/秩检验的判别力；因此除净收益率外，同时报告
“止盈达成率 / 大亏率 / 胜率”结构差异、非止盈单的条件对比，以及未受
截断的 T+2收盘对T+1开盘涨幅（后复权）作为无纪律口径的对照。

用法（在仓库根目录执行）：
    uv run python -m quant.research.shakeout board-break-stats \
        outputs/limitup_shakeout_returns_20261214_230748/cash_trades.csv

输出（CSV 同目录）：
    board_break_prices.csv   信号日 high/up_limit 查询缓存（复跑加速）
    board_break_stats.csv
    board_break_report.md
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

COL_NET = "净收益率"
COL_GROSS = "毛收益率"
COL_DATE = "命中日期"
COL_CODE = "股票代码"
COL_FLAG = "信号日是否炸板"
COL_T2 = "T+2收盘对T+1开盘涨幅(后复权)"
COL_GAP = "T+1日高开比例(原始价)"
COL_T1_AMT = "T+1成交额/T成交额"
COL_MV = "T日收盘后流通市值(亿元)"
COL_VR = "volume_ratio"
COL_EXIT = "卖出方式"

EPS = 1e-6
BOOT_REPS = 3000
SEED = 42
STOP_LO, STOP_HI = 3.9, 4.15   # 动态止盈质量点区间（净≈4.01%）
BIG_LOSS = -5.0                # 大亏阈值（%）
MIN_YEAR_CELL = 5              # 分年表每组最小样本

PCT_COLS = (COL_NET, COL_GROSS, COL_T2, COL_GAP, COL_T1_AMT)


def _pct(series: pd.Series) -> pd.Series:
    return pd.to_numeric(
        series.astype(str).str.replace("%", "", regex=False)
        .str.replace("+", "", regex=False),
        errors="coerce")


# ---------------------------------------------------------------------------
# 数据加载
# ---------------------------------------------------------------------------


def load_trades(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8-sig")
    for col in PCT_COLS:
        if col in df.columns:
            df[col] = _pct(df[col])
    df[COL_DATE] = df[COL_DATE].astype(str)
    df[COL_CODE] = df[COL_CODE].astype(str)
    df["year"] = df[COL_DATE].str[:4]
    df["is_win"] = (df[COL_NET] > 0).astype(int)
    df["is_stop"] = df[COL_NET].between(STOP_LO, STOP_HI).astype(int)
    df["is_big_loss"] = (df[COL_NET] < BIG_LOSS).astype(int)
    df["is_delayed"] = df["是否延期卖出"].astype(int)
    return df


def fetch_signal_day_prices(pairs: pd.DataFrame, cache_path: Path
                            ) -> pd.DataFrame | None:
    """按命中日期批量查询信号日不复权最高价与交易所涨停价（带文件缓存）。

    返回 None 表示数据库不可用（离线运行时跳过核验与接近度统计）。
    """
    if cache_path.exists():
        out = pd.read_csv(cache_path, dtype={"ts_code": str, "trade_date": str})
        for col in ("high", "up_limit"):
            out[col] = pd.to_numeric(out[col], errors="coerce")
        return out
    frames = []
    try:
        for date, group in pairs.groupby(COL_DATE):
            codes = tuple(sorted(group[COL_CODE].unique()))
            placeholders = ", ".join(["%s"] * len(codes))
            frames.append(_query_prices(date, codes, placeholders))
    except Exception as exc:  # noqa: BLE001 - 数据库不可用时降级运行
        print(f"（数据库不可用，跳过交叉核验与接近度统计：{exc}）")
        return None
    out = (pd.concat(frames, ignore_index=True) if frames
           else pd.DataFrame(columns=["ts_code", "trade_date", "high",
                                      "up_limit"]))
    for col in ("high", "up_limit"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out.to_csv(cache_path, index=False)
    return out


def _query_prices(date: str, codes: tuple[str, ...], placeholders: str
                 ) -> pd.DataFrame:
    from quant.data import db

    return db.read_df(
        "SELECT d.ts_code, d.trade_date, d.high, l.up_limit "
        "FROM daily d "
        "LEFT JOIN stk_limit l ON l.ts_code = d.ts_code "
        "AND l.trade_date = d.trade_date "
        f"WHERE d.trade_date = %s AND d.ts_code IN ({placeholders})",
        (date, *codes),
    )


def enrich_board_break(trades: pd.DataFrame, cache_path: Path
                       ) -> pd.DataFrame:
    """新版直接读五分钟判定，日线只能核验触板。"""
    df = trades.copy()
    current = "信号日炸板核验" in df
    if current and COL_FLAG not in df:
        raise ValueError("缺少信号日是否炸板列，请重新导出逐笔报告")
    df.attrs["definition"] = (
        "有成交的固定五分钟线开高低收全为涨停价且当日收盘未封"
        if current else "旧版日线触板统计，仅判断最高价触板，未核验五分钟封板"
    )
    if current and "信号日炸板判定口径" in df and df["信号日炸板判定口径"].eq("rolling").any():
        df.attrs["definition"] = "有成交的滚动五分钟窗口开高低收全为涨停价且当日收盘未封（步长一分钟，不跨午休）"
    if COL_FLAG in df:
        flags = df[COL_FLAG].astype("string").str.lower().map(
            {"true": "是", "false": "否", "1": "是", "0": "否", "1.0": "是", "0.0": "否"}
        )
        df["judge"] = flags.fillna("无法判定")
        source = "CSV 五分钟核验" if current else "旧 CSV 触板列"
    else:
        source = "日线数据库"
        df["judge"] = "无法判定"
    cross_mismatch = None
    if current:
        if {"信号日涨停价", "信号日最高价(不复权)"}.issubset(df.columns):
            cap = df["信号日涨停价"].where(df["信号日涨停价"] > 0)
            df["gap_to_limit_pct"] = (1 - df["信号日最高价(不复权)"] / cap) * 100
    else:
        prices = fetch_signal_day_prices(df[[COL_CODE, COL_DATE]].drop_duplicates(), cache_path)
        if prices is not None:
            merged = df[[COL_CODE, COL_DATE]].merge(
                prices, left_on=[COL_CODE, COL_DATE],
                right_on=["ts_code", "trade_date"], how="left")
            cap = merged["up_limit"].where(merged["up_limit"] > 0)
            known = cap.notna() & merged["high"].notna()
            db_judge = pd.Series(np.where(merged["high"] >= cap - EPS, "是", "否")).where(
                known, "无法判定")
            df["gap_to_limit_pct"] = ((1 - merged["high"] / cap) * 100).to_numpy()
            if COL_FLAG in df:
                cross_mismatch = int((known.to_numpy() & df["judge"].isin(["是", "否"])
                                      & df["judge"].ne(db_judge.to_numpy())).sum())
            else:
                df["judge"] = db_judge.to_numpy()
    df.attrs["judge_source"] = source
    df.attrs["cross_mismatch"] = cross_mismatch
    return df


# ---------------------------------------------------------------------------
# 统计检验（手写，不依赖 scipy；与 analyze_limitup_shakeout_cash_trades.py 同风格）
# ---------------------------------------------------------------------------


def norm_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def welch_t(a: np.ndarray, b: np.ndarray) -> dict:
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    na, nb = len(a), len(b)
    va, vb = a.var(ddof=1), b.var(ddof=1)
    se = math.sqrt(va / na + vb / nb)
    t = (a.mean() - b.mean()) / se if se > 0 else float("nan")
    denom = (va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1)
    dof = (va / na + vb / nb) ** 2 / denom if denom > 0 else float("nan")
    p = 2 * norm_sf(abs(t)) if math.isfinite(t) else float("nan")
    return {"t": t, "dof": dof, "p": p, "diff": a.mean() - b.mean()}


def mann_whitney(a: np.ndarray, b: np.ndarray) -> dict:
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    n1, n2 = len(a), len(b)
    allv = np.concatenate([a, b])
    ranks = pd.Series(allv).rank(method="average").to_numpy()
    u1 = ranks[:n1].sum() - n1 * (n1 + 1) / 2.0
    ties = pd.Series(allv).value_counts()
    tie_term = float((ties ** 3 - ties).sum())
    mu = n1 * n2 / 2.0
    sd = math.sqrt(n1 * n2 * (n1 + n2 + 1) / 12.0
                   - n1 * n2 * tie_term / (12.0 * (n1 + n2) * (n1 + n2 - 1)))
    z = (u1 - mu) / sd if sd > 0 else float("nan")
    p = 2 * norm_sf(abs(z)) if math.isfinite(z) else float("nan")
    rbc = 2 * u1 / (n1 * n2) - 1.0
    return {"u1": u1, "z": z, "p": p, "rank_biserial": rbc}


def boot_diff(a: np.ndarray, b: np.ndarray, reps: int = BOOT_REPS,
              seed: int = SEED) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    diffs = np.empty(reps)
    for i in range(reps):
        sa = rng.choice(a, size=len(a), replace=True)
        sb = rng.choice(b, size=len(b), replace=True)
        diffs[i] = sa.mean() - sb.mean()
    return float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5))


def two_prop_z(p1: float, n1: int, p0: float, n0: int) -> dict:
    pool = (p1 * n1 + p0 * n0) / (n1 + n0)
    se = math.sqrt(pool * (1 - pool) * (1 / n1 + 1 / n0))
    z = (p1 - p0) / se if se > 0 else float("nan")
    p = 2 * norm_sf(abs(z)) if math.isfinite(z) else float("nan")
    return {"z": z, "p": p, "diff": p1 - p0}


def sign_test_p(negative: int, total: int) -> float:
    """方向一致性的双侧二项精确 p 值（原假设正负各半）。"""
    if total <= 0:
        return float("nan")
    k = max(negative, total - negative)
    tail = sum(math.comb(total, i) for i in range(k, total + 1))
    return min(1.0, 2.0 * tail / 2 ** total)


def ols_cluster(y: np.ndarray, x: np.ndarray, cluster: np.ndarray) -> dict:
    y = np.asarray(y, dtype=float)
    x = np.asarray(x, dtype=float)
    n, k = x.shape
    xtx_inv = np.linalg.pinv(x.T @ x)
    beta = xtx_inv @ (x.T @ y)
    resid = y - x @ beta
    meat = np.zeros((k, k))
    codes, groups = pd.factorize(np.asarray(cluster))
    for g in range(len(groups)):
        idx = codes == g
        score = x[idx].T @ resid[idx]
        meat += np.outer(score, score)
    gcount = len(groups)
    cov = (xtx_inv @ meat @ xtx_inv
           * gcount / (gcount - 1) * (n - 1) / (n - k))
    se = np.sqrt(np.maximum(np.diag(cov), 0))
    t = beta / np.where(se > 0, se, np.nan)
    p = np.array([2 * norm_sf(abs(z)) if np.isfinite(z) else np.nan
                  for z in t])
    return {"beta": beta, "se": se, "t": t, "p": p, "n": n}


def _ols_rows(fits: list[tuple[str, dict, int]]) -> pd.DataFrame:
    return pd.DataFrame(
        [(name, fit["beta"][idx], fit["se"][idx], fit["t"][idx],
          fit["p"][idx])
         for name, fit, idx in fits],
        columns=["模型", "系数(pp)", "聚类稳健SE", "t", "p"])


# ---------------------------------------------------------------------------
# 汇总表
# ---------------------------------------------------------------------------


def summarize(group: pd.DataFrame, value: str) -> dict:
    r = group[value].dropna()
    return {
        "样本数": int(len(r)),
        "均值(%)": r.mean() if len(r) else float("nan"),
        "中位数(%)": r.median() if len(r) else float("nan"),
        "标准差(%)": r.std(ddof=1) if len(r) > 1 else float("nan"),
        "胜率(%)": (r > 0).mean() * 100.0 if len(r) else float("nan"),
        "P25(%)": r.quantile(0.25) if len(r) else float("nan"),
        "P75(%)": r.quantile(0.75) if len(r) else float("nan"),
    }


def group_table(df: pd.DataFrame, value: str) -> pd.DataFrame:
    rows = {}
    for label in ("是", "否", "无法判定"):
        sub = df[df["judge"] == label]
        if sub.empty:
            continue
        rows[f"炸板={label}"] = summarize(sub, value)
    return pd.DataFrame(rows).T.reset_index().rename(columns={"index": "分组"})


def structure_table(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    yes = df[df["judge"] == "是"]
    no = df[df["judge"] == "否"]
    for label, col in (
        ("止盈达成率(净≈4.01%)", "is_stop"),
        ("大亏率(净<-5%)", "is_big_loss"),
        ("胜率(净>0)", "is_win"),
        ("延期卖出率", "is_delayed"),
    ):
        p1, n1 = yes[col].mean(), len(yes)
        p0, n0 = no[col].mean(), len(no)
        z = two_prop_z(p1, n1, p0, n0)
        rows.append({
            "指标": label,
            "炸板=是": f"{p1 * 100:.2f}% (n={n1})",
            "炸板=否": f"{p0 * 100:.2f}% (n={n0})",
            "差(是-否)": f"{z['diff'] * 100:+.2f}pp",
            "z": round(z["z"], 3) if math.isfinite(z["z"]) else "",
            "p": round(z["p"], 4) if math.isfinite(z["p"]) else "",
        })
    for label, col in (("T+1平均高开(%)", COL_GAP),
                       ("T+1成交额/T成交额(均值)", COL_T1_AMT),
                       ("平均流通市值(亿元)", COL_MV)):
        rows.append({
            "指标": label,
            "炸板=是": f"{yes[col].mean():.2f}",
            "炸板=否": f"{no[col].mean():.2f}",
            "差(是-否)": f"{yes[col].mean() - no[col].mean():+.2f}",
            "z": "",
            "p": "",
        })
    return pd.DataFrame(rows)


def yearly_diff_table(df: pd.DataFrame, value: str) -> pd.DataFrame:
    rows = []
    for year, sub in df.groupby("year"):
        yes = sub.loc[sub["judge"] == "是", value].dropna()
        no = sub.loc[sub["judge"] == "否", value].dropna()
        if len(yes) < MIN_YEAR_CELL or len(no) < MIN_YEAR_CELL:
            continue
        rows.append({
            "年份": year,
            "炸板n": len(yes), "未炸n": len(no),
            "炸板均值(%)": yes.mean(), "未炸均值(%)": no.mean(),
            "差(是-否,%)": yes.mean() - no.mean(),
        })
    return pd.DataFrame(rows)


def bucket_table(df: pd.DataFrame, value: str) -> pd.DataFrame:
    edges = [-np.inf, -5, 0, 2, 5, np.inf]
    labels = ["<-5", "-5~0", "0~2", "2~5", ">5"]
    work = df[df["judge"].isin(["是", "否"])].copy()
    work["bucket"] = pd.cut(work[value], bins=edges, labels=labels)
    counts = (work.groupby(["bucket", "judge"], observed=False)[value]
              .count().unstack("judge").reindex(labels))
    counts.columns = [f"炸板={c}笔数" for c in counts.columns]
    share = counts / counts.sum() * 100.0
    share.columns = [c.replace("笔数", "占比%") for c in counts.columns]
    out = counts.join(share).reset_index()
    for col in counts.columns:
        out[col] = out[col].astype(int)
    return out


def interaction_table(df: pd.DataFrame, col: str, edges: list[float],
                      labels: list[str], name: str) -> pd.DataFrame:
    """炸板 × 分档交互：各档内两组均值与差（描述性，不做逐格检验）。"""
    work = df[df["judge"].isin(["是", "否"]) & df[col].notna()].copy()
    work["档位"] = pd.cut(work[col], bins=edges, labels=labels)
    rows = []
    for tier in labels:
        sub = work[work["档位"] == tier]
        yes = sub.loc[sub["judge"] == "是", COL_NET].dropna()
        no = sub.loc[sub["judge"] == "否", COL_NET].dropna()
        if len(yes) < 10 or len(no) < 10:
            continue
        rows.append({
            name: str(tier),
            "炸板n": len(yes), "炸板均值(%)": yes.mean(),
            "未炸n": len(no), "未炸均值(%)": no.mean(),
            "差(是-否,%)": yes.mean() - no.mean(),
        })
    return pd.DataFrame(rows)


def exit_mode_table(df: pd.DataFrame) -> pd.DataFrame:
    """非止盈单（未被质量点截断）内的条件对比 + 止盈/开盘卖出构成。"""
    rows = []
    for label, subset in (
        ("全部", df),
        ("非止盈单(净不在[3.9,4.15])", df[~df["is_stop"].astype(bool)]),
        ("止盈单(净在[3.9,4.15])", df[df["is_stop"].astype(bool)]),
    ):
        yes = subset.loc[subset["judge"] == "是", COL_NET].dropna()
        no = subset.loc[subset["judge"] == "否", COL_NET].dropna()
        if not len(yes) or not len(no):
            continue
        rows.append({
            "样本": label,
            "炸板n": len(yes), "炸板均值(%)": yes.mean(),
            "未炸n": len(no), "未炸均值(%)": no.mean(),
            "差(是-否,%)": yes.mean() - no.mean(),
        })
    return pd.DataFrame(rows)


def _fmt_cell(value) -> str:
    if isinstance(value, float):
        if math.isnan(value):
            return "-"
        text = f"{value:.4g}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text
    return str(value)


def _df_to_md(table: pd.DataFrame) -> str:
    header = [str(c) for c in table.columns]
    lines = ["| " + " | ".join(header) + " |",
             "|" + "---|" * len(header)]
    for _, row in table.iterrows():
        lines.append("| " + " | ".join(_fmt_cell(v) for v in row) + " |")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            pass

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, help="cash_trades.csv 路径")
    args = parser.parse_args()

    trades = load_trades(args.csv)
    out_dir = args.csv.parent
    df = enrich_board_break(trades, out_dir / "board_break_prices.csv")

    stats_frames: dict[str, pd.DataFrame] = {}
    n = len(df)
    year_span = f"{df[COL_DATE].min()}~{df[COL_DATE].max()}"

    # ---- 数据概览 ----
    overview = pd.DataFrame([
        ("现金交易笔数", n),
        ("命中日范围", year_span),
        ("判定来源", df.attrs["judge_source"]),
        ("判定口径", df.attrs["definition"]),
        ("与数据库判定不一致行数",
         df.attrs["cross_mismatch"] if df.attrs["cross_mismatch"] is not None
         else "未核验（无DB或无内置列）"),
        ("炸板=是", int((df["judge"] == "是").sum())),
        ("炸板=否", int((df["judge"] == "否").sum())),
        ("无法判定", int((df["judge"] == "无法判定").sum())),
        ("止盈质量点(净在[3.9,4.15])", int(df["is_stop"].sum())),
        ("止盈质量点占比",
         f"{df['is_stop'].mean() * 100:.1f}%"),
    ], columns=["项目", "数值"])
    stats_frames["概览"] = overview

    yes = df.loc[df["judge"] == "是", COL_NET].dropna().to_numpy()
    no = df.loc[df["judge"] == "否", COL_NET].dropna().to_numpy()

    if min(len(yes), len(no)) < 2:
        raise SystemExit("两组有效样本各需至少两笔，请用 --board-break-mode any --report 重新生成逐笔表。")
    # ---- 主表：净收益率（模拟纪律后） ----
    stats_frames["净收益率分组"] = group_table(df, COL_NET)

    # ---- 显著性检验（净收益率） ----
    w = welch_t(yes, no)
    mw = mann_whitney(yes, no)
    lo, hi = boot_diff(yes, no)
    pooled_sd = math.sqrt(
        (yes.var(ddof=1) * (len(yes) - 1) + no.var(ddof=1) * (len(no) - 1))
        / (len(yes) + len(no) - 2))
    stats_frames["显著性检验(净)"] = pd.DataFrame([
        ("Welch t（净收益, 是-否）",
         f"差={w['diff']:+.3f}pp, t={w['t']:+.3f}, dof={w['dof']:.0f}, "
         f"p={w['p']:.4f}"),
        ("Mann-Whitney U（净收益；止盈质量点削弱判别力）",
         f"z={mw['z']:+.3f}, p={mw['p']:.4f}, "
         f"rank-biserial={mw['rank_biserial']:+.3f}"),
        ("均值差 bootstrap 95% CI", f"[{lo:+.3f}, {hi:+.3f}]pp"),
        ("Cohen's d", f"{(yes.mean() - no.mean()) / pooled_sd:+.3f}"),
    ], columns=["检验", "结果"])

    # ---- 结构差异：止盈/大亏/胜率/延期 + 机制参考 ----
    stats_frames["结构差异"] = structure_table(df)

    # ---- OLS（净收益率）：无控制 / 年份FE / +T+1高开（中介检验） ----
    work = df[df["judge"].isin(["是", "否"]) & df[COL_NET].notna()].copy()
    x_break = (work["judge"] == "是").astype(float).to_numpy()[:, None]
    fit_plain = ols_cluster(
        work[COL_NET].to_numpy(),
        np.column_stack([np.ones(len(work)), x_break]), work[COL_DATE])
    year_dummies = pd.get_dummies(work["year"], drop_first=True,
                                  dtype=float).to_numpy()
    fit_yearfe = ols_cluster(
        work[COL_NET].to_numpy(),
        np.column_stack([np.ones(len(work)), x_break, year_dummies]),
        work[COL_DATE])
    gap_ctrl = pd.to_numeric(work[COL_GAP], errors="coerce")
    gap_ctrl = ((gap_ctrl - gap_ctrl.mean()) / (gap_ctrl.std() + 1e-12)
                ).to_numpy()[:, None]
    fit_gap = ols_cluster(
        work[COL_NET].to_numpy(),
        np.column_stack([np.ones(len(work)), x_break, gap_ctrl, year_dummies]),
        work[COL_DATE])
    stats_frames["OLS(净,按日聚类)"] = _ols_rows([
        ("炸板系数(无控制)", fit_plain, 1),
        ("炸板系数(年份固定效应)", fit_yearfe, 1),
        ("炸板系数(年份FE + 标准化T+1高开)", fit_gap, 1),
    ])

    # ---- 未截断口径：T+2 收盘对 T+1 开盘 ----
    t2 = df[df["judge"].isin(["是", "否"]) & df[COL_T2].notna()]
    stats_frames["T+2收盘对T+1开盘(未截断)"] = group_table(t2, COL_T2)
    t2_yes = t2.loc[t2["judge"] == "是", COL_T2].to_numpy()
    t2_no = t2.loc[t2["judge"] == "否", COL_T2].to_numpy()
    w2 = welch_t(t2_yes, t2_no)
    t2_break = (t2["judge"] == "是").astype(float).to_numpy()[:, None]
    t2_years = pd.get_dummies(t2["year"], drop_first=True,
                              dtype=float).to_numpy()
    fit3 = ols_cluster(
        t2[COL_T2].to_numpy(),
        np.column_stack([np.ones(len(t2)), t2_break]), t2[COL_DATE])
    fit4 = ols_cluster(
        t2[COL_T2].to_numpy(),
        np.column_stack([np.ones(len(t2)), t2_break, t2_years]),
        t2[COL_DATE])
    stats_frames["OLS(T+2未截断,按日聚类)"] = _ols_rows([
        ("炸板系数(无控制)", fit3, 1),
        ("炸板系数(年份固定效应)", fit4, 1),
    ])
    stats_frames["Welch(T+2未截断)"] = pd.DataFrame(
        [("是-否", f"差={w2['diff']:+.3f}pp, t={w2['t']:+.3f}, "
                   f"p={w2['p']:.4f}")], columns=["检验", "结果"])

    # ---- 止盈截断的条件分析 ----
    stats_frames["按止盈状态分解(净)"] = exit_mode_table(df)

    # ---- 交互切分（描述性） ----
    stats_frames["炸板×T+1高开档(净)"] = interaction_table(
        df, COL_GAP, [-np.inf, -3, -2, np.inf],
        ["<-3%", "-3%~-2%", "-2%~-1%"], "T+1高开档")
    stats_frames["炸板×流通市值档(净)"] = interaction_table(
        df, COL_MV, [0, 20, 40, 80, 150, np.inf],
        ["<20亿", "20-40亿", "40-80亿", "80-150亿", "150亿+"], "市值档")
    stats_frames["炸板×量比档(净)"] = interaction_table(
        df, COL_VR, [1.5, 2, 3, 5, np.inf],
        ["1.5-2", "2-3", "3-5", "5+"], "量比档")

    # ---- 稳健性：毛收益率、分年、分布 ----
    stats_frames["毛收益率分组"] = group_table(df, COL_GROSS)
    yearly_net = yearly_diff_table(df, COL_NET)
    stats_frames["分年差异(净)"] = yearly_net
    if not yearly_net.empty:
        neg = int((yearly_net["差(是-否,%)"] < 0).sum())
        total = int(yearly_net["差(是-否,%)"].notna().sum())
        stats_frames["分年方向一致性(净)"] = pd.DataFrame(
            [("负差年份数", f"{neg}/{total}"),
             ("双侧二项精确p", f"{sign_test_p(neg, total):.4f}")],
            columns=["项目", "数值"])
    stats_frames["分年差异(T+2未截断)"] = yearly_diff_table(t2, COL_T2)
    stats_frames["净收益分布"] = bucket_table(df, COL_NET)

    # ---- 未炸板接近度（数据库可用时） ----
    no_group = df[df["judge"] == "否"]
    if "gap_to_limit_pct" in df.columns and not no_group.empty:
        near = (no_group["gap_to_limit_pct"] < 0.5).mean() * 100.0
        stats_frames["未炸板接近度"] = pd.DataFrame(
            [("未炸板中距涨停价<0.5%的占比(%)", round(near, 1))],
            columns=["项目", "数值"])

    # ---- 输出 ----
    for name, table in stats_frames.items():
        print(f"\n===== {name} =====")
        print(table.to_string(index=False))

    stats_path = out_dir / "board_break_stats.csv"
    with open(stats_path, "w", encoding="utf-8-sig") as f:
        for name, table in stats_frames.items():
            f.write(f"# {name}\n")
            table.to_csv(f, index=False)
            f.write("\n")
    print(f"\n已保存：{stats_path}")

    md = ["# 涨停洗盘：信号日炸板对净收益的影响（全面版）", "",
          f"样本：`{args.csv.name}` 现金模拟成交 {n} 笔"
          f"（命中日 {year_span}）。", ""]
    md += [f"> 判定口径为{df.attrs['definition']}。"
           f"判定来源：{df.attrs['judge_source']}。", ""]
    if df.attrs["cross_mismatch"] is not None:
        md.append(f"> 与数据库判定交叉核验：不一致 "
                   f"{df.attrs['cross_mismatch']} 行。")
        md.append("")
    md += ["> 注意净收益率含止盈质量点（动态止盈截断在 ~4.01%），"
           "中位数/秩检验判别力被削弱；未截断口径与条件分析见各表。", ""]
    for name, table in stats_frames.items():
        md += [f"## {name}", "", _df_to_md(table), ""]
    report_path = out_dir / "board_break_report.md"
    report_path.write_text("\n".join(md), encoding="utf-8")
    print(f"已保存：{report_path}")


if __name__ == "__main__":
    main()
