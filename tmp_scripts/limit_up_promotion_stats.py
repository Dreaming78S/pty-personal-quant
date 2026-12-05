"""统计 limit_up_daily 中“当日 N 板”样本的次日表现。

默认统计首板（N=1）：
- 次日开盘涨幅：T+1 开盘 / T+1 pre_close - 1
- 次日收盘涨幅：T+1 收盘 / T+1 pre_close - 1
- 次日盘中最高相对前收涨幅：T+1 最高 / T+1 pre_close - 1
- 次日晋级 N+1 板比例：T+1 仍在 limit_up_daily 且 streak == N+1
- 次日盘中最高相对前收达到 overratio 阈值的比例：默认一次性统计
  DEFAULT_OVERRATIO_set 中的每个阈值

价格口径：daily.open/high/close/pre_close 乘 adj_factor 得到连续复权价。
次日三项涨幅都以 T+1 的 pre_close（交易所除权后昨收）为分母，等价于行情
软件显示的“次日开盘/收盘/最高涨幅”；正常交易日 T+1 pre_close 就是 T 日
收盘，除权日则会按除权价调整，不会把分红当成额外涨幅。

筛选条件（都支持 unlimited / None 表示不限）：
- circ_mv_yi：流通市值范围（亿元），(下限, 上限)，None 表示该侧不限
- one_word："unlimited" / "exclude"（排除一字板）/ "only"（只保留一字板）；
  也接受 True（等价 exclude）/ False（等价 unlimited）
- ma_relation：收盘价与均线关系，字典写法：
      {"ma5": "above", "ma10": "above", "ma20": "unlimited"}
  above = 收盘 >= 均线；below = 收盘 <= 均线；unlimited = 不限制
- n_days_rise：近 N 个交易日涨幅，(days, 下限, 上限)，小数表示：
      (10, 0.2, None) 表示近 10 日涨幅 >= 20%
      (10, -0.1, 0.1) 表示近 10 日涨幅在 [-10%, +10%]
  None 表示该侧不限；行情不足时该样本不通过。

用法：
    uv run python tmp_scripts/limit_up_promotion_stats.py
    uv run python tmp_scripts/limit_up_promotion_stats.py --start 2024-01-01 --end latest
    uv run python tmp_scripts/limit_up_promotion_stats.py --streak 2
    uv run python tmp_scripts/limit_up_promotion_stats.py \
        --circ-mv 20 100 --one-word exclude \
        --ma5 above --ma10 above --n-days-rise 10 0.2 none \
        --overratio 0.01 0.05 0.10 --report

也可以直接修改下面的 DEFAULT_FILTERS / DEFAULT_GENERATE_REPORT，再运行脚本。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from bisect import bisect_left
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(ROOT)

from quant.data import cache, db  # noqa: E402

# ==============================================================================
# 默认参数：直接改这里即可
# ==============================================================================

DEFAULT_START = "20180101"
DEFAULT_END = "latest"
DEFAULT_STREAK = 4  # 当日板数 N，1=首板
# 次日盘中最高相对前收的溢价阈值集合；脚本一次性统计每个阈值。
# 按你的要求保留 0.08 的缺口；需要时直接加入 0.08。
DEFAULT_OVERRATIO_set = {0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.09, 0.10}
DEFAULT_GENERATE_REPORT = True  # True=默认生成报告目录（report.md + CSV）

# 收益分布的分箱边界（小数）。可自行增删。
DEFAULT_BUCKET_EDGES: tuple[float, ...] = (
    -np.inf,
    -0.10,
    -0.05,
    -0.02,
    0.0,
    0.02,
    0.05,
    0.10,
    np.inf,
)

# 均线关系：一个变量囊括 ma5 / ma10 / ma20。
# above=收盘>=均线，below=收盘<=均线，unlimited=不限制。
DEFAULT_MA_RELATION: dict[str, str] = {
    "ma5": "unlimited",
    "ma10": "unlimited",
    "ma20": "above",
}


@dataclass(frozen=True)
class SampleFilters:
    """当日 N 板样本的筛选条件。"""

    circ_mv_yi: tuple[float | None, float | None] | str = "unlimited"
    one_word: str = "unlimited"
    ma_relation: dict[str, str] | str = "unlimited"
    n_days_rise: tuple[int, float | None, float | None] | str = "unlimited"


# 默认筛选（当前配置）；示例：
# DEFAULT_FILTERS = SampleFilters(
#     circ_mv_yi=(20, 100),
#     one_word="exclude",
#     ma_relation={"ma5": "above", "ma10": "above", "ma20": "unlimited"},
#     n_days_rise=(10, 0.2, None),
# )
DEFAULT_FILTERS = SampleFilters(
    circ_mv_yi=(50, 300),
    one_word="exclude",
    ma_relation=DEFAULT_MA_RELATION,
    n_days_rise="unlimited",
)

EPS = 1e-12
MA_WINDOWS = (5, 10, 20)


# ==============================================================================
# 参数解析与筛选条件规整
# ==============================================================================


def _is_unlimited(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"", "unlimited", "none", "all"}
    return False


def _parse_optional_float(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, str) and value.strip().lower() in {"", "none", "unlimited"}:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{name} 必须是数字或 none/unlimited（当前：{value!r}）"
        ) from exc
    if not math.isfinite(out):
        raise ValueError(f"{name} 必须是有限数字（当前：{value!r}）")
    return out


def normalize_range(
    value: tuple[float | None, float | None] | str | None,
    name: str,
) -> tuple[float | None, float | None] | None:
    """把 (下限, 上限) 规整为 tuple；不限时返回 None。"""
    if _is_unlimited(value):
        return None
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError(f"{name} 必须写成 (下限, 上限) 或 unlimited")
    lo = _parse_optional_float(value[0], f"{name} 下限")
    hi = _parse_optional_float(value[1], f"{name} 上限")
    if lo is not None and hi is not None and lo > hi:
        raise ValueError(f"{name} 下限不能大于上限：({lo}, {hi})")
    if lo is None and hi is None:
        return None
    return lo, hi


def normalize_one_word(value: Any) -> str:
    """返回 all / exclude / only。"""
    if value is None:
        return "all"
    if isinstance(value, bool):
        return "exclude" if value else "all"
    text = str(value).strip().lower()
    mapping = {
        "": "all",
        "unlimited": "all",
        "none": "all",
        "all": "all",
        "exclude": "exclude",
        "only": "only",
        "include": "only",
    }
    if text not in mapping:
        raise ValueError(
            f"one_word 只支持 unlimited / exclude / only（当前：{value!r}）"
        )
    return mapping[text]


def normalize_ma_relation(
    value: dict[str, str] | str | None,
) -> dict[str, str]:
    """把均线关系规整为 {ma5: above/below, ...}；不限时返回空字典。"""
    if _is_unlimited(value):
        return {}
    if not isinstance(value, dict):
        raise ValueError(
            "ma_relation 必须是字典，例如 "
            '{"ma5": "above", "ma10": "above", "ma20": "unlimited"}'
        )
    out: dict[str, str] = {}
    for raw_key, raw_rel in value.items():
        key = str(raw_key).strip().lower()
        if key not in {"ma5", "ma10", "ma20"}:
            raise ValueError(f"ma_relation 不支持 {raw_key!r}，只支持 ma5/ma10/ma20")
        rel = str(raw_rel).strip().lower()
        if rel in {"", "unlimited", "none", "all"}:
            continue
        if rel not in {"above", "below"}:
            raise ValueError(
                f"ma_relation[{raw_key!r}] 只支持 above / below / unlimited"
                f"（当前：{raw_rel!r}）"
            )
        out[key] = rel
    return out


def normalize_n_days_rise(
    value: tuple[int, float | None, float | None] | str | None,
) -> tuple[int, float | None, float | None] | None:
    """把近 N 日涨幅条件规整为 (days, lo, hi)；不限时返回 None。"""
    if _is_unlimited(value):
        return None
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise ValueError("n_days_rise 必须写成 (days, 下限, 上限) 或 unlimited")
    try:
        days = int(value[0])
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"n_days_rise 的 days 必须是整数（当前：{value[0]!r}）"
        ) from exc
    if days <= 0:
        raise ValueError(f"n_days_rise 的 days 必须大于 0（当前：{days}）")
    lo = _parse_optional_float(value[1], "n_days_rise 下限")
    hi = _parse_optional_float(value[2], "n_days_rise 上限")
    if lo is not None and hi is not None and lo > hi:
        raise ValueError(f"n_days_rise 下限不能大于上限：({lo}, {hi})")
    if lo is None and hi is None:
        return None
    return days, lo, hi


def normalize_overratios(value: Any) -> list[float]:
    """把 overratio 单值/集合规整为升序、去重的列表。"""
    if value is None:
        value = DEFAULT_OVERRATIO_set
    if isinstance(value, (int, float)):
        values = [value]
    elif isinstance(value, (set, tuple, list)):
        values = list(value)
    else:
        raise ValueError(f"overratio 必须是数字或数字集合（当前：{value!r}）")
    out: list[float] = []
    for item in values:
        try:
            threshold = float(item)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"overratio 阈值必须是数字（当前：{item!r}）") from exc
        if not math.isfinite(threshold):
            raise ValueError(f"overratio 阈值必须是有限数字（当前：{item!r}）")
        out.append(threshold)
    out = sorted(set(out))
    if not out:
        raise ValueError("overratio 阈值集合不能为空")
    return out


def compact_date(value: str, name: str) -> str:
    try:
        return pd.Timestamp(value).strftime("%Y%m%d")
    except Exception as exc:  # noqa: BLE001 - 统一给出中文错误
        raise ValueError(f"{name} 不是有效日期：{value!r}") from exc


def resolve_end_date(value: str | None) -> str:
    if value is None or str(value).strip().lower() in {"", "latest", "none"}:
        max_date = db.scalar("SELECT MAX(trade_date) FROM limit_up_daily")
        if not max_date:
            raise SystemExit("limit_up_daily 为空，请先执行 quant limit update")
        return str(max_date)
    return compact_date(str(value), "--end")


# ==============================================================================
# 数据加载
# ==============================================================================


def load_calendar() -> list[str]:
    df = db.read_df(
        """
        SELECT cal_date
        FROM trade_cal
        WHERE exchange = 'SSE' AND is_open = 1
        ORDER BY cal_date
        """
    )
    if df.empty:
        raise SystemExit("trade_cal 为空，请先执行 quant data update -t trade_cal")
    return df["cal_date"].astype(str).tolist()


def load_events(start: str, end: str) -> pd.DataFrame:
    df = db.read_df(
        """
        SELECT trade_date, ts_code, name, industry, streak, is_one_word,
               raw_close, limit_price, circ_mv
        FROM limit_up_daily
        WHERE trade_date BETWEEN %s AND %s
        ORDER BY trade_date, ts_code
        """,
        (start, end),
    )
    if df.empty:
        return df
    df["trade_date"] = df["trade_date"].astype(str)
    df["ts_code"] = df["ts_code"].astype(str)
    df["name"] = df["name"].fillna("").astype(str)
    df["industry"] = df["industry"].fillna("").astype(str)
    for col in ("streak", "is_one_word"):
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0).astype(int)
    for col in ("raw_close", "limit_price", "circ_mv"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def load_wide_prices(
    codes: list[str],
    start: str,
    end: str,
    calendar: list[str],
    lookback: int,
) -> dict[str, pd.DataFrame]:
    """加载后复权行情，转成日期 × 股票的宽表。

    lookback 是 T 日之前需要额外加载的交易日数，用于均线和近 N 日涨幅。
    """
    pos = bisect_left(calendar, start)
    warmup_start = calendar[max(0, pos - lookback)] if calendar else start

    print(f"同步/读取行情缓存：{warmup_start} ~ {end}，{len(codes)} 只股票 ...")
    cache.ensure_all(["trade_cal", "daily", "adj_factor"])
    daily = cache.load_table(
        "daily",
        columns=["ts_code", "trade_date", "open", "high", "close", "pre_close"],
        start=warmup_start,
        end=end,
        ts_codes=codes,
    )
    if daily.empty:
        raise SystemExit("daily 缓存为空或所选区间没有行情")
    adj = cache.load_table(
        "adj_factor",
        columns=["ts_code", "trade_date", "adj_factor"],
        start=warmup_start,
        end=end,
        ts_codes=codes,
    )

    daily["trade_date"] = daily["trade_date"].astype(str)
    daily["ts_code"] = daily["ts_code"].astype(str)
    for col in ("open", "high", "close", "pre_close"):
        daily[col] = pd.to_numeric(daily[col], errors="coerce")
    if adj.empty:
        daily["adj_factor"] = 1.0
    else:
        adj["trade_date"] = adj["trade_date"].astype(str)
        adj["ts_code"] = adj["ts_code"].astype(str)
        adj["adj_factor"] = pd.to_numeric(adj["adj_factor"], errors="coerce").fillna(
            1.0
        )
        daily = daily.merge(
            adj[["ts_code", "trade_date", "adj_factor"]],
            on=["ts_code", "trade_date"],
            how="left",
        )
        daily["adj_factor"] = daily["adj_factor"].fillna(1.0)

    daily = daily.drop_duplicates(["ts_code", "trade_date"], keep="last")
    for col in ("open", "high", "close", "pre_close"):
        daily[f"adj_{col}"] = daily[col] * daily["adj_factor"]

    window = [d for d in calendar if warmup_start <= d <= end]
    wide: dict[str, pd.DataFrame] = {}
    for col in ("open", "high", "close", "pre_close"):
        matrix = daily.pivot(
            index="trade_date",
            columns="ts_code",
            values=f"adj_{col}",
        ).reindex(window)
        matrix.index.name = "trade_date"
        wide[col] = matrix.sort_index()
    return wide


def take_matrix(
    matrix: pd.DataFrame,
    dates: pd.Series | np.ndarray,
    codes: pd.Series | np.ndarray,
) -> np.ndarray:
    """按 (日期, 代码) 从宽表取数；缺失返回 NaN。"""
    date_values = pd.Series(dates, dtype="object").astype(str).to_numpy()
    code_values = pd.Series(codes, dtype="object").astype(str).to_numpy()
    date_idx = matrix.index.get_indexer(date_values)
    code_idx = matrix.columns.get_indexer(code_values)
    out = np.full(len(date_values), np.nan, dtype="float64")
    valid = (date_idx >= 0) & (code_idx >= 0)
    if valid.any():
        values = matrix.to_numpy(dtype="float64", copy=False)
        out[valid] = values[date_idx[valid], code_idx[valid]]
    return out


# ==============================================================================
# 样本构造与筛选
# ==============================================================================


def attach_t_features(
    samples: pd.DataFrame,
    wide: dict[str, pd.DataFrame],
    calendar: list[str],
    rise_cfg: tuple[int, float | None, float | None] | None,
) -> pd.DataFrame:
    """给当日样本附加 T 日收盘、均线、近 N 日涨幅。"""
    out = samples.copy()
    dates = out["trade_date"].astype(str).to_numpy()
    codes = out["ts_code"].astype(str).to_numpy()
    close = wide["close"]

    out["close_t"] = take_matrix(close, dates, codes)
    ma_matrices = {n: close.rolling(n, min_periods=n).mean() for n in MA_WINDOWS}
    for n, matrix in ma_matrices.items():
        out[f"ma{n}"] = take_matrix(matrix, dates, codes)

    if rise_cfg is not None:
        days, _, _ = rise_cfg
        pos = {d: i for i, d in enumerate(calendar)}
        ref_dates: list[str | None] = []
        for date in dates:
            idx = pos.get(str(date))
            ref_dates.append(
                calendar[idx - days] if idx is not None and idx >= days else None
            )
        out["rise_ref_date"] = ref_dates
        out["rise_ret"] = (
            out["close_t"] / take_matrix(close, [d or "" for d in ref_dates], codes)
            - 1.0
        )
    return out


def apply_filters(
    samples: pd.DataFrame,
    filters: SampleFilters,
) -> tuple[pd.DataFrame, list[tuple[str, int]]]:
    """按当日筛选条件过滤样本，返回过滤结果和漏斗计数。"""
    out = samples.copy()
    funnel: list[tuple[str, int]] = [("当日 N 板", len(out))]

    circ_cfg = normalize_range(filters.circ_mv_yi, "circ_mv_yi")
    if circ_cfg is not None:
        lo, hi = circ_cfg
        mask = pd.Series(True, index=out.index)
        if lo is not None:
            mask &= out["circ_mv_yi"].ge(lo - EPS)
        if hi is not None:
            mask &= out["circ_mv_yi"].le(hi + EPS)
        out = out.loc[mask].copy()
        funnel.append(("流通市值范围", len(out)))

    one_word = normalize_one_word(filters.one_word)
    if one_word == "exclude":
        out = out.loc[out["is_one_word"].eq(0)].copy()
        funnel.append(("排除一字板", len(out)))
    elif one_word == "only":
        out = out.loc[out["is_one_word"].eq(1)].copy()
        funnel.append(("仅一字板", len(out)))

    ma_relation = normalize_ma_relation(filters.ma_relation)
    if ma_relation:
        mask = pd.Series(True, index=out.index)
        for key, relation in ma_relation.items():
            ma_col = key
            if relation == "above":
                mask &= out["close_t"].ge(out[ma_col] - EPS)
            else:  # below
                mask &= out["close_t"].le(out[ma_col] + EPS)
        out = out.loc[mask].copy()
        funnel.append(("均线关系", len(out)))

    rise_cfg = normalize_n_days_rise(filters.n_days_rise)
    if rise_cfg is not None:
        _, lo, hi = rise_cfg
        mask = pd.Series(True, index=out.index)
        if lo is not None:
            mask &= out["rise_ret"].ge(lo - EPS)
        if hi is not None:
            mask &= out["rise_ret"].le(hi + EPS)
        out = out.loc[mask].copy()
        funnel.append(("近 N 日涨幅", len(out)))

    return out, funnel


def attach_next_features(
    samples: pd.DataFrame,
    events: pd.DataFrame,
    calendar: list[str],
    wide: dict[str, pd.DataFrame],
    streak: int,
    end: str,
) -> pd.DataFrame:
    """附加 T+1 行情和晋级标记。"""
    out = samples.copy()
    pos = {d: i for i, d in enumerate(calendar)}
    out["cal_pos"] = out["trade_date"].map(pos)
    out = out.loc[out["cal_pos"].notna()].copy()
    out["cal_pos"] = out["cal_pos"].astype(int)
    out = out.loc[out["cal_pos"] + 1 < len(calendar)].copy()
    out["next_date"] = out["cal_pos"].map(lambda idx: calendar[idx + 1])
    out = out.loc[out["next_date"].le(end)].copy()
    if out.empty:
        return out

    next_dates = out["next_date"].to_numpy()
    codes = out["ts_code"].to_numpy()
    out["next_open"] = take_matrix(wide["open"], next_dates, codes)
    out["next_high"] = take_matrix(wide["high"], next_dates, codes)
    out["next_close"] = take_matrix(wide["close"], next_dates, codes)
    out["next_pre_close"] = take_matrix(wide["pre_close"], next_dates, codes)

    denom = out["next_pre_close"].where(out["next_pre_close"] > 0)
    out["next_open_gap"] = out["next_open"] / denom - 1.0
    out["next_close_ret"] = out["next_close"] / denom - 1.0
    out["next_high_premium"] = out["next_high"] / denom - 1.0
    out["has_next_bar"] = out[
        ["next_open", "next_high", "next_close", "next_pre_close"]
    ].notna().all(axis=1) & out["next_pre_close"].gt(0)

    next_events = events.loc[
        events["streak"].eq(streak + 1),
        ["ts_code", "trade_date", "streak"],
    ].copy()
    next_events = next_events.rename(
        columns={"trade_date": "next_date", "streak": "next_streak"}
    )
    out = out.merge(next_events, on=["ts_code", "next_date"], how="left")
    out["next_streak"] = pd.to_numeric(out["next_streak"], errors="coerce").astype(
        "Int64"
    )
    out["promoted"] = (
        (out["next_streak"].eq(streak + 1) & out["has_next_bar"])
        .fillna(False)
        .astype(bool)
    )
    return out


def build_samples(
    events: pd.DataFrame,
    filters: SampleFilters,
    streak: int,
    calendar: list[str],
    wide: dict[str, pd.DataFrame],
    end: str,
) -> tuple[pd.DataFrame, list[tuple[str, int]], int]:
    """返回样本、筛选漏斗、进入次日观察前的样本数。"""
    base = events.loc[events["streak"].eq(streak)].copy()
    base["circ_mv_yi"] = pd.to_numeric(base["circ_mv"], errors="coerce") / 10000.0

    rise_cfg = normalize_n_days_rise(filters.n_days_rise)
    base = attach_t_features(base, wide, calendar, rise_cfg)
    filtered, funnel = apply_filters(base, filters)
    before_next = len(filtered)
    samples = attach_next_features(filtered, events, calendar, wide, streak, end)
    return samples, funnel, before_next


# ==============================================================================
# 统计与报告
# ==============================================================================


def distribution_stats(series: pd.Series) -> dict[str, float | int | None]:
    values = pd.to_numeric(series, errors="coerce").dropna()
    n = len(values)
    if n == 0:
        return {
            "n": 0,
            "mean": None,
            "std": None,
            "min": None,
            "p5": None,
            "p10": None,
            "p25": None,
            "p50": None,
            "p75": None,
            "p90": None,
            "p95": None,
            "max": None,
            "positive_rate": None,
        }
    return {
        "n": n,
        "mean": float(values.mean()),
        "std": float(values.std(ddof=1)) if n > 1 else None,
        "min": float(values.min()),
        "p5": float(values.quantile(0.05)),
        "p10": float(values.quantile(0.10)),
        "p25": float(values.quantile(0.25)),
        "p50": float(values.quantile(0.50)),
        "p75": float(values.quantile(0.75)),
        "p90": float(values.quantile(0.90)),
        "p95": float(values.quantile(0.95)),
        "max": float(values.max()),
        "positive_rate": float((values > 0).mean()),
    }


def fmt_pct(value: float | None, signed: bool = True) -> str:
    if value is None or pd.isna(value):
        return "-"
    return f"{value * 100:+.2f}%" if signed else f"{value * 100:.2f}%"


def fmt_rate(value: float | None) -> str:
    if value is None or pd.isna(value):
        return "-"
    return f"{value * 100:.2f}%"


def df_to_markdown(df: pd.DataFrame) -> str:
    """把 DataFrame 转成标准 Markdown 表格。"""
    if df is None or df.empty:
        return "_无数据_"
    columns = [str(column) for column in df.columns]
    lines = [
        "| " + " | ".join(columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    for _, row in df.iterrows():
        cells = []
        for value in row:
            text = "" if pd.isna(value) else str(value)
            text = text.replace("|", "\\|").replace("\n", " ")
            cells.append(text)
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def wilson_ci(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """二项比例的 Wilson 95% 置信区间。"""
    if total <= 0:
        return (float("nan"), float("nan"))
    p = successes / total
    denom = 1.0 + z * z / total
    center = (p + z * z / (2.0 * total)) / denom
    half = z * math.sqrt(p * (1.0 - p) / total + z * z / (4.0 * total * total)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def build_distribution_table(samples: pd.DataFrame) -> pd.DataFrame:
    specs = (
        ("next_open_gap", "次日开盘涨幅"),
        ("next_close_ret", "次日收盘涨幅"),
        ("next_high_premium", "次日盘中最高相对前收涨幅"),
    )
    rows = []
    for column, label in specs:
        stats = distribution_stats(samples[column])
        rows.append(
            {
                "指标": label,
                "样本数": stats["n"],
                "均值": fmt_pct(stats["mean"]),
                "标准差": fmt_pct(stats["std"], signed=False),
                "最小": fmt_pct(stats["min"]),
                "P5": fmt_pct(stats["p5"]),
                "P10": fmt_pct(stats["p10"]),
                "P25": fmt_pct(stats["p25"]),
                "P50": fmt_pct(stats["p50"]),
                "P75": fmt_pct(stats["p75"]),
                "P90": fmt_pct(stats["p90"]),
                "P95": fmt_pct(stats["p95"]),
                "最大": fmt_pct(stats["max"]),
                ">0占比": fmt_rate(stats["positive_rate"]),
            }
        )
    return pd.DataFrame(rows)


def bucket_label(left: float, right: float) -> str:
    if np.isneginf(left):
        return f"<= {right * 100:.0f}%"
    if np.isposinf(right):
        return f"> {left * 100:.0f}%"
    return f"({left * 100:.0f}%, {right * 100:.0f}%]"


def build_bucket_table(samples: pd.DataFrame) -> pd.DataFrame:
    specs = (
        ("next_open_gap", "次日开盘涨幅"),
        ("next_close_ret", "次日收盘涨幅"),
        ("next_high_premium", "次日最高涨幅"),
    )
    categories = pd.IntervalIndex.from_breaks(
        list(DEFAULT_BUCKET_EDGES), closed="right"
    )
    labels = [bucket_label(iv.left, iv.right) for iv in categories]
    counts: dict[str, pd.Series] = {}
    for column, label in specs:
        series = pd.to_numeric(samples[column], errors="coerce").dropna()
        if series.empty:
            counts[label] = pd.Series(0, index=categories, dtype="int64")
            continue
        binned = pd.cut(
            series,
            bins=list(DEFAULT_BUCKET_EDGES),
            right=True,
            include_lowest=True,
        )
        counts[label] = (
            binned.value_counts(sort=False)
            .reindex(categories, fill_value=0)
            .astype("int64")
        )

    rows = []
    for i, label in enumerate(labels):
        row: dict[str, Any] = {"区间": label}
        for _, display in specs:
            series = counts[display]
            value = int(series.iloc[i])
            valid = int(series.sum())
            pct = value / valid if valid else 0.0
            row[display] = f"{value} ({pct * 100:.1f}%)"
        rows.append(row)
    return pd.DataFrame(rows)


def build_overratio_table(
    samples: pd.DataFrame, overratios: list[float]
) -> pd.DataFrame:
    if samples.empty or "next_high_premium" not in samples.columns:
        series = pd.Series(dtype="float64")
    else:
        series = pd.to_numeric(samples["next_high_premium"], errors="coerce")
    valid_n = int(series.notna().sum())
    rows = []
    for threshold in overratios:
        hits = int(series.ge(threshold - EPS).fillna(False).sum())
        rows.append(
            {
                "overratio": f"{threshold:.2%}",
                "命中数": hits,
                "有效样本": valid_n,
                "占比": fmt_rate(hits / valid_n if valid_n else None),
            }
        )
    return pd.DataFrame(rows)


def build_yearly_table(samples: pd.DataFrame) -> pd.DataFrame:
    if samples.empty:
        return pd.DataFrame()
    work = samples.copy()
    work["year"] = work["trade_date"].astype(str).str[:4]
    rows = []
    for year, group in work.groupby("year", sort=True):
        valid = group["next_high_premium"].notna()
        observable = len(group)
        promoted = int(group["promoted"].sum())
        rows.append(
            {
                "年份": year,
                "样本数": observable,
                "次日有行情": int(valid.sum()),
                "晋级率": fmt_rate(promoted / observable if observable else None),
                "开盘均值": fmt_pct(
                    group["next_open_gap"].mean() if valid.any() else None
                ),
                "收盘均值": fmt_pct(
                    group["next_close_ret"].mean() if valid.any() else None
                ),
                "最高均值": fmt_pct(
                    group["next_high_premium"].mean() if valid.any() else None
                ),
            }
        )
    return pd.DataFrame(rows)


def build_yearly_overratio_table(
    samples: pd.DataFrame, overratios: list[float]
) -> pd.DataFrame:
    if samples.empty:
        return pd.DataFrame()
    work = samples.copy()
    work["year"] = work["trade_date"].astype(str).str[:4]
    rows = []
    for year, group in work.groupby("year", sort=True):
        valid = group["next_high_premium"].notna()
        valid_n = int(valid.sum())
        row: dict[str, Any] = {"年份": year, "次日有行情": valid_n}
        for threshold in overratios:
            hits = int(
                group["next_high_premium"].ge(threshold - EPS).fillna(False).sum()
            )
            row[f"最高>={threshold:.2%}"] = fmt_rate(
                hits / valid_n if valid_n else None
            )
        rows.append(row)
    return pd.DataFrame(rows)


def format_filter_summary(filters: SampleFilters) -> list[str]:
    circ_cfg = normalize_range(filters.circ_mv_yi, "circ_mv_yi")
    if circ_cfg is None:
        circ_text = "unlimited"
    else:
        lo, hi = circ_cfg
        lo_text = "-" if lo is None else f"{lo:g} 亿"
        hi_text = "-" if hi is None else f"{hi:g} 亿"
        circ_text = f"[{lo_text}, {hi_text}]"

    one_word = normalize_one_word(filters.one_word)
    one_word_text = {
        "all": "unlimited",
        "exclude": "排除一字板",
        "only": "仅一字板",
    }[one_word]

    ma_relation = normalize_ma_relation(filters.ma_relation)
    if not ma_relation:
        ma_text = "unlimited"
    else:
        parts = []
        for key in ("ma5", "ma10", "ma20"):
            if key in ma_relation:
                symbol = ">=" if ma_relation[key] == "above" else "<="
                parts.append(f"收盘 {symbol} {key.upper()}")
        ma_text = "；".join(parts)

    rise_cfg = normalize_n_days_rise(filters.n_days_rise)
    if rise_cfg is None:
        rise_text = "unlimited"
    else:
        days, lo, hi = rise_cfg
        if lo is not None and hi is not None:
            rise_text = f"近 {days} 日涨幅 ∈ [{lo:.2%}, {hi:.2%}]"
        elif lo is not None:
            rise_text = f"近 {days} 日涨幅 >= {lo:.2%}"
        else:
            rise_text = f"近 {days} 日涨幅 <= {hi:.2%}"

    return [
        f"流通市值（亿）：{circ_text}",
        f"一字板：{one_word_text}",
        f"均线关系：{ma_text}",
        f"近 N 日涨幅：{rise_text}",
    ]


def build_report(
    samples: pd.DataFrame,
    filters: SampleFilters,
    streak: int,
    overratios: list[float],
    start: str,
    end: str,
    before_next: int,
    funnel: list[tuple[str, int]],
) -> tuple[str, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """返回报告文本、分布汇总表、分箱表、overratio 表、分年度表。"""
    lines: list[str] = []
    add = lines.append

    add("=" * 110)
    add("limit_up_daily 次日表现统计")
    add("=" * 110)
    add(f"区间：{start} ~ {end}（T 日）")
    add(f"当日板数 N：{streak}（次日目标：{streak + 1} 板）")
    add("overratio 阈值：" + "、".join(f"{threshold:.2%}" for threshold in overratios))
    add("筛选条件：")
    for line in format_filter_summary(filters):
        add(f"  - {line}")
    add("")

    add("筛选漏斗：")
    for label, count in funnel:
        add(f"  {label:<20} {count:>8,}")
    observable = len(samples)
    if observable:
        valid_next = int(samples["has_next_bar"].sum())
        missing_next = observable - valid_next
    else:
        valid_next = 0
        missing_next = 0
    add(f"  {'有次日交易日':<20} {observable:>8,}")
    add(f"  {'次日有行情':<20} {valid_next:>8,}")
    add(f"  {'次日无行情':<20} {missing_next:>8,}")
    if before_next != observable:
        add(f"  {'无次日交易日剔除':<20} {before_next - observable:>8,}")
    add("")

    if samples.empty:
        add("没有符合条件的样本。")
        empty = pd.DataFrame()
        return "\n".join(lines), empty, empty, empty, empty, empty

    promoted = int(samples["promoted"].sum())
    promotion_rate = promoted / observable if observable else None
    ci_low, ci_high = wilson_ci(promoted, observable)
    add("次日晋级：")
    add(
        f"  晋级 {streak + 1} 板：{promoted:,} / {observable:,} = "
        f"{fmt_rate(promotion_rate)}"
    )
    if observable:
        add(f"  95% 置信区间（Wilson）：{fmt_rate(ci_low)} ~ {fmt_rate(ci_high)}")
    add(f"  次日无行情按未晋级计：{missing_next:,} 条")
    if missing_next and valid_next:
        add(
            f"  仅按次日有行情样本：{promoted:,} / {valid_next:,} = "
            f"{fmt_rate(promoted / valid_next)}"
        )
    add("")

    dist_table = build_distribution_table(samples)
    add("次日收益分布：")
    add(dist_table.to_string(index=False))
    add("")

    overratio_table = build_overratio_table(samples, overratios)
    add("次日盘中最高相对前收达到各 overratio 阈值的占比：")
    add(overratio_table.to_string(index=False))
    add("（分母为次日有行情的样本）")
    add("")

    bucket_table = build_bucket_table(samples)
    add("收益分箱（括号内为占该指标有效样本比例）：")
    add(bucket_table.to_string(index=False))
    add("")

    yearly_table = build_yearly_table(samples)
    if not yearly_table.empty:
        add("分年度：")
        add(yearly_table.to_string(index=False))
        add("")

    yearly_overratio_table = build_yearly_overratio_table(samples, overratios)
    if not yearly_overratio_table.empty:
        add("分年度 overratio 命中率：")
        add(yearly_overratio_table.to_string(index=False))
        add("")

    return (
        "\n".join(lines),
        dist_table,
        bucket_table,
        overratio_table,
        yearly_table,
        yearly_overratio_table,
    )


def build_markdown_report(
    samples: pd.DataFrame,
    filters: SampleFilters,
    streak: int,
    overratios: list[float],
    start: str,
    end: str,
    before_next: int,
    funnel: list[tuple[str, int]],
    dist_table: pd.DataFrame,
    bucket_table: pd.DataFrame,
    overratio_table: pd.DataFrame,
    yearly_table: pd.DataFrame,
    yearly_overratio_table: pd.DataFrame,
) -> str:
    """生成标准 Markdown 报告（report.md）。"""
    lines: list[str] = []
    add = lines.append

    add("# limit_up_daily 次日表现统计")
    add("")
    add(f"- 区间：`{start}` ~ `{end}`（T 日）")
    add(f"- 当日板数：N = {streak}（次日目标 {streak + 1} 板）")
    add(
        "- overratio 阈值："
        + "、".join(f"`{threshold:.2%}`" for threshold in overratios)
    )
    add(f"- 生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}")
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
    observable = len(samples)
    if observable:
        valid_next = int(samples["has_next_bar"].sum())
        missing_next = observable - valid_next
    else:
        valid_next = 0
        missing_next = 0
    add(f"| 有次日交易日 | {observable:,} |")
    add(f"| 次日有行情 | {valid_next:,} |")
    add(f"| 次日无行情 | {missing_next:,} |")
    if before_next != observable:
        add(f"| 无次日交易日剔除 | {before_next - observable:,} |")
    add("")

    if samples.empty:
        add("没有符合条件的样本。")
        add("")
        return "\n".join(lines)

    promoted = int(samples["promoted"].sum())
    promotion_rate = promoted / observable if observable else None
    ci_low, ci_high = wilson_ci(promoted, observable)
    add("## 次日晋级")
    add("")
    add("| 指标 | 数值 |")
    add("| --- | --- |")
    add(
        f"| 晋级 {streak + 1} 板 | {promoted:,} / {observable:,} = "
        f"{fmt_rate(promotion_rate)} |"
    )
    add(f"| Wilson 95% 置信区间 | {fmt_rate(ci_low)} ~ {fmt_rate(ci_high)} |")
    add(f"| 次日无行情（按未晋级计） | {missing_next:,} 条 |")
    if missing_next and valid_next:
        add(
            f"| 仅按次日有行情样本 | {promoted:,} / {valid_next:,} = "
            f"{fmt_rate(promoted / valid_next)} |"
        )
    add("")

    add("## 次日收益分布")
    add("")
    add(df_to_markdown(dist_table))
    add("")

    add("## overratio 阈值命中率")
    add("")
    add(df_to_markdown(overratio_table))
    add("")
    add("> 分母为次日有行情的样本。")
    add("")

    add("## 收益分箱")
    add("")
    add(df_to_markdown(bucket_table))
    add("")
    add("> 括号内为占该指标有效样本的比例。")
    add("")

    if not yearly_table.empty:
        add("## 分年度")
        add("")
        add(df_to_markdown(yearly_table))
        add("")

    if not yearly_overratio_table.empty:
        add("## 分年度 overratio 命中率")
        add("")
        add(df_to_markdown(yearly_overratio_table))
        add("")

    add("## 口径说明")
    add("")
    add(
        "- 次日开盘/收盘/最高涨幅均以 T+1 的 `pre_close` 为分母；"
        "正常交易日等于 T 日收盘，除权日按除权价调整。"
    )
    add(f"- 晋级判定为 T+1 仍在 `limit_up_daily` 且 `streak == {streak + 1}`。")
    add(
        "- 次日停牌或无行情时，晋级率按未晋级计；"
        "收益分布与 overratio 命中率只统计次日有行情的样本。"
    )
    add("")
    return "\n".join(lines)


def sample_export_columns(samples: pd.DataFrame) -> list[str]:
    export_columns = [
        "trade_date",
        "next_date",
        "ts_code",
        "name",
        "industry",
        "streak",
        "next_streak",
        "is_one_word",
        "circ_mv_yi",
        "raw_close",
        "limit_price",
        "close_t",
        "ma5",
        "ma10",
        "ma20",
        "rise_ref_date",
        "rise_ret",
        "next_open",
        "next_high",
        "next_close",
        "next_pre_close",
        "next_open_gap",
        "next_close_ret",
        "next_high_premium",
        "promoted",
        "has_next_bar",
    ]
    return [c for c in export_columns if c in samples.columns]


def write_report(
    samples: pd.DataFrame,
    filters: SampleFilters,
    args: argparse.Namespace,
    streak: int,
    overratios: list[float],
    start: str,
    end: str,
    report_markdown: str,
    dist_table: pd.DataFrame,
    bucket_table: pd.DataFrame,
    overratio_table: pd.DataFrame,
    yearly_table: pd.DataFrame,
    yearly_overratio_table: pd.DataFrame,
) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = Path(args.out_dir) / f"limit_up_promotion_N{streak}_{start}_{end}_{stamp}"
    run_dir.mkdir(parents=True, exist_ok=True)

    (run_dir / "report.md").write_text(report_markdown + "\n", encoding="utf-8")
    if not samples.empty:
        columns = sample_export_columns(samples)
        samples.loc[:, columns].to_csv(
            run_dir / "samples.csv", index=False, encoding="utf-8-sig"
        )
    dist_table.to_csv(
        run_dir / "distribution_summary.csv", index=False, encoding="utf-8-sig"
    )
    bucket_table.to_csv(run_dir / "buckets.csv", index=False, encoding="utf-8-sig")
    overratio_table.to_csv(
        run_dir / "overratio_summary.csv", index=False, encoding="utf-8-sig"
    )
    if not yearly_table.empty:
        yearly_table.to_csv(run_dir / "yearly.csv", index=False, encoding="utf-8-sig")
    if not yearly_overratio_table.empty:
        yearly_overratio_table.to_csv(
            run_dir / "yearly_overratio.csv",
            index=False,
            encoding="utf-8-sig",
        )

    config = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "start": start,
        "end": end,
        "streak": streak,
        "overratios": overratios,
        "filters": {
            "circ_mv_yi": normalize_range(filters.circ_mv_yi, "circ_mv_yi"),
            "one_word": normalize_one_word(filters.one_word),
            "ma_relation": normalize_ma_relation(filters.ma_relation),
            "n_days_rise": normalize_n_days_rise(filters.n_days_rise),
        },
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
        description="统计 limit_up_daily 当日 N 板样本的次日表现",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  uv run python tmp_scripts/limit_up_promotion_stats.py\n"
            "  uv run python tmp_scripts/limit_up_promotion_stats.py --streak 2\n"
            "  uv run python tmp_scripts/limit_up_promotion_stats.py "
            "--circ-mv 20 100 --one-word exclude\n"
            "  uv run python tmp_scripts/limit_up_promotion_stats.py "
            "--ma5 above --ma10 above --n-days-rise 10 0.2 none --report\n"
            "  uv run python tmp_scripts/limit_up_promotion_stats.py "
            "--overratio 0.01 0.05 0.10\n"
        ),
    )
    parser.add_argument("--start", default=DEFAULT_START, help="T 日起始日期")
    parser.add_argument(
        "--end", default=DEFAULT_END, help="T 日结束日期；latest=表内最新"
    )
    parser.add_argument(
        "--streak", type=int, default=DEFAULT_STREAK, help="当日板数 N，默认 1"
    )
    parser.add_argument(
        "--overratio",
        nargs="+",
        type=float,
        default=None,
        metavar="RATIO",
        help=(
            "盘中溢价阈值，小数；可一次传多个，如 0.01 0.05 0.10；"
            "缺省使用 DEFAULT_OVERRATIO_set"
        ),
    )
    parser.add_argument(
        "--circ-mv",
        nargs=2,
        metavar=("LO", "HI"),
        default=None,
        help="流通市值范围（亿元），单侧不限可写 none",
    )
    parser.add_argument(
        "--one-word",
        choices=["unlimited", "exclude", "only"],
        default=None,
        help="一字板筛选：unlimited / exclude / only",
    )
    for window in MA_WINDOWS:
        parser.add_argument(
            f"--ma{window}",
            choices=["unlimited", "above", "below"],
            default=None,
            help=f"收盘价与 MA{window} 的关系",
        )
    parser.add_argument(
        "--n-days-rise",
        nargs="+",
        default=None,
        metavar="DAY",
        help="近 N 日涨幅：'unlimited' 或 'DAYS LO HI'，LO/HI 可写 none",
    )
    parser.add_argument(
        "--report",
        "--export",
        dest="generate_report",
        action="store_true",
        help=(
            "生成报告目录（report.md + CSV）"
            f"（默认{'生成' if DEFAULT_GENERATE_REPORT else '不生成'}）"
        ),
    )
    parser.add_argument(
        "--no-report",
        dest="generate_report",
        action="store_false",
        help="只打印控制台，不写报告文件",
    )
    parser.set_defaults(generate_report=DEFAULT_GENERATE_REPORT)
    parser.add_argument(
        "--out-dir",
        default="outputs",
        help="报告输出根目录，默认 outputs",
    )
    return parser.parse_args()


def resolve_cli_filters(args: argparse.Namespace) -> SampleFilters:
    if args.circ_mv is None:
        circ_mv_yi = DEFAULT_FILTERS.circ_mv_yi
    else:
        circ_mv_yi = tuple(args.circ_mv)

    if args.one_word is None:
        one_word = DEFAULT_FILTERS.one_word
    else:
        one_word = args.one_word

    default_ma = normalize_ma_relation(DEFAULT_FILTERS.ma_relation)
    ma_relation = dict(default_ma)
    any_ma_override = False
    for window in MA_WINDOWS:
        value = getattr(args, f"ma{window}")
        if value is not None:
            any_ma_override = True
            if value == "unlimited":
                ma_relation.pop(f"ma{window}", None)
            else:
                ma_relation[f"ma{window}"] = value
    if not any_ma_override:
        ma_relation = DEFAULT_FILTERS.ma_relation  # type: ignore[assignment]

    if args.n_days_rise is None:
        n_days_rise = DEFAULT_FILTERS.n_days_rise
    elif len(args.n_days_rise) == 1 and _is_unlimited(args.n_days_rise[0]):
        n_days_rise = "unlimited"
    elif len(args.n_days_rise) == 3:
        n_days_rise = tuple(args.n_days_rise)
    else:
        raise SystemExit("--n-days-rise 需要 'unlimited' 或 'DAYS LO HI' 三个值")

    return replace(
        DEFAULT_FILTERS,
        circ_mv_yi=circ_mv_yi,
        one_word=one_word,
        ma_relation=ma_relation,
        n_days_rise=n_days_rise,
    )


def main() -> None:
    args = parse_args()
    if args.streak < 1:
        raise SystemExit("--streak 必须 >= 1")

    try:
        start = compact_date(args.start, "--start")
        end = resolve_end_date(args.end)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if start > end:
        raise SystemExit(f"--start ({start}) 不能晚于 --end ({end})")

    try:
        filters = resolve_cli_filters(args)
        overratios = normalize_overratios(args.overratio)
        # 提前规整一次，配置写错时在加载数据前报错。
        normalize_range(filters.circ_mv_yi, "circ_mv_yi")
        normalize_one_word(filters.one_word)
        normalize_ma_relation(filters.ma_relation)
        rise_cfg = normalize_n_days_rise(filters.n_days_rise)
    except ValueError as exc:
        raise SystemExit(f"筛选参数错误：{exc}") from exc

    calendar = load_calendar()
    events = load_events(start, end)
    if events.empty:
        raise SystemExit(f"{start} ~ {end} 没有 limit_up_daily 数据")
    max_event_date = str(events["trade_date"].max())
    if max_event_date < end:
        print(
            f"提示：limit_up_daily 最新只到 {max_event_date}，"
            f"早于 --end {end}；必要时先执行 quant limit update。"
        )

    base_events = events.loc[events["streak"].eq(args.streak)]
    codes = sorted(base_events["ts_code"].unique().tolist())
    if not codes:
        raise SystemExit(f"没有 streak == {args.streak} 的样本")
    print(
        f"当日 {args.streak} 板事件：{len(base_events):,} 条，涉及 {len(codes):,} 只股票"
    )

    lookback = max(MA_WINDOWS)
    if rise_cfg is not None:
        lookback = max(lookback, rise_cfg[0])
    wide = load_wide_prices(codes, start, end, calendar, lookback)

    samples, funnel, before_next = build_samples(
        events,
        filters,
        args.streak,
        calendar,
        wide,
        end,
    )

    (
        report_text,
        dist_table,
        bucket_table,
        overratio_table,
        yearly_table,
        yearly_overratio_table,
    ) = build_report(
        samples,
        filters,
        args.streak,
        overratios,
        start,
        end,
        before_next,
        funnel,
    )
    print(report_text)

    if args.generate_report:
        report_markdown = build_markdown_report(
            samples,
            filters,
            args.streak,
            overratios,
            start,
            end,
            before_next,
            funnel,
            dist_table,
            bucket_table,
            overratio_table,
            yearly_table,
            yearly_overratio_table,
        )
        run_dir = write_report(
            samples,
            filters,
            args,
            args.streak,
            overratios,
            start,
            end,
            report_markdown,
            dist_table,
            bucket_table,
            overratio_table,
            yearly_table,
            yearly_overratio_table,
        )
        print(f"报告目录：{run_dir.resolve()}")
    else:
        print("报告目录：未生成（加 --report 可生成）")


if __name__ == "__main__":
    main()
