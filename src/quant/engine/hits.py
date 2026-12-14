from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from quant.data import db, ingest, schemas
from quant.engine import loader, selection
from quant.engine.loader import UniverseFilters
from quant.strategies.base import get_strategy, list_strategies, load_strategy_config

DEFAULT_START = "20180101"
# 个别策略的默认起始日期（未列出的沿用 DEFAULT_START）。
# limit_up_pullback 默认回填 2024-01-01、limit_up_cluster 默认回填
# 2025-01-01 以来；如需全历史，显式传 --from-date 2018-01-01。
STRATEGY_START_DATES = {
    "limit_up_pullback": "20240101",
    "limit_up_cluster": "20250101",
}
_WINDOWS = (3, 5, 10)
DEFAULT_FILTERS = UniverseFilters(allowed_boards=("main",))
STRATEGY_CONFIG_DIR = Path("configs/strategies")

# 有界回看的额外缓冲：防止个别策略 warmup_days 声明偏小时
# 面板起点切入窗口内部（等效性要求 warmup >= 所有策略窗口）。
PANEL_WARMUP_MARGIN = 20


def hit_task_name(strategy: str) -> str:
    return f"hit_{strategy}"


def _strategy_params(name: str) -> dict:
    path = STRATEGY_CONFIG_DIR / f"{name}.yaml"
    if not path.exists():
        return {}
    _, params = load_strategy_config(path)
    return params


def _resolve_strategies(strategy: str) -> list[str]:
    if strategy.strip().lower() in ("", "all"):
        # 按 HIT_STRATEGIES 顺序执行，保证 -s all 的输出顺序与
        # data status / recommend 一致（README 已如此约定）。
        return list(schemas.HIT_STRATEGIES)
    names = [part.strip() for part in strategy.split(",") if part.strip()]
    known = list_strategies()
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ValueError(f"未注册的策略：{', '.join(unknown)}")
    return names


_HIT_BASE_COLUMNS = {
    "ts_code", "trade_date", "rank", "name", "industry", "close",
    "raw_close", "amount", "params",
}


def _hit_columns(table: str) -> list[str]:
    """命中表列；测试里的临时 hit_* 表不在 schemas 中，回落到通用列。"""
    if table in schemas.HIT_TABLES:
        return schemas.columns_of(table)
    return list(schemas.HIT_COLUMNS)


def _hit_detail(strategy_name: str, strategy, market: pd.DataFrame) -> pd.DataFrame:
    """面板内全部交易日的命中明细（未按写库区间截取）：主板/非ST/非次新/非停牌。"""
    table = schemas.hit_table_name(strategy_name)
    columns = _hit_columns(table)
    custom = tuple(columns) != schemas.HIT_COLUMNS

    signals = selection.compute_signals_with_details(strategy, market)
    candidates = signals[signals["signal"]]
    del signals  # 全量信号帧只用来筛命中，先释放再建 base，避免千万行双份共存
    eligible = loader.eligibility_mask(market, DEFAULT_FILTERS)
    # pandas 3 CoW 下行筛选已物化为独立帧，无需再 .copy()（旧写法会整表再拷一份）
    base = market.loc[eligible, ["ts_code", "trade_date", "close",
                                "raw_close", "amount"]]

    if custom:
        extra_cols = [c for c in columns if c not in _HIT_BASE_COLUMNS]
        merge_cols = ["ts_code", "trade_date"] + extra_cols
    else:
        merge_cols = ["ts_code", "trade_date", "score"]
    merged = base.merge(candidates[merge_cols],
                        on=["ts_code", "trade_date"], how="inner")
    if merged.empty:
        return merged

    merged["trade_date"] = merged["trade_date"].astype(str)
    if custom:
        rank_col = getattr(strategy, "hit_rank_column", None)
        if not rank_col or rank_col not in merged.columns:
            raise ValueError(
                f"{strategy_name} 缺少有效 hit_rank_column：{rank_col!r}")
        merged = merged.sort_values(
            ["trade_date", rank_col, "ts_code"],
            ascending=[True, False, True])
        merged["rank"] = merged.groupby("trade_date").cumcount() + 1
    else:
        merged = merged.sort_values(["trade_date", "score"],
                                    ascending=[True, False])
        merged["rank"] = merged.groupby("trade_date").cumcount() + 1

    merged = merged.merge(loader.load_stock_names(), on="ts_code", how="left")
    merged = merged.merge(loader.load_stock_industries(), on="ts_code", how="left")
    return merged


def _attach_history(latest: pd.DataFrame, keys: set[tuple[str, str]],
                    rank_of: dict[str, int]) -> pd.DataFrame:
    """按真实交易日历回看（停牌日占窗口位置，不含当日），注入历史命中列。

    统计口径是"表内已记录的命中"（keys = 数据库现有行 ∪ 本次写入行），
    因此每一行都能用表自身复核，且与计算面板的长短无关。
    """
    by_code: dict[str, set[int]] = {}
    for code, d in keys:
        by_code.setdefault(code, set()).add(rank_of[d])

    prev_hits, hit3, hit5, hit10, streaks = [], [], [], [], []
    for code, d in zip(latest["ts_code"], latest["trade_date"]):
        r = rank_of[d]
        ranks = by_code[code]
        prev_hits.append(1 if (r - 1) in ranks else 0)
        hit3.append(sum(1 for k in range(r - 3, r) if k in ranks))
        hit5.append(sum(1 for k in range(r - 5, r) if k in ranks))
        hit10.append(sum(1 for k in range(r - 10, r) if k in ranks))
        run = 0
        k = r
        while k in ranks:
            run += 1
            k -= 1
        streaks.append(run)

    latest = latest.copy()
    latest["prev_hit"] = prev_hits
    latest["hit_3d"] = hit3
    latest["hit_5d"] = hit5
    latest["hit_10d"] = hit10
    latest["streak"] = streaks
    return latest


def fill_hits(strategy: str = "all", from_date: str | None = None,
              to_date: str | None = None) -> dict[str, int]:
    """回填/增量写入 hit_<策略> 表，返回各策略写入行数。

    起始日期取 from_date、已有水位线、策略默认起始日
    （STRATEGY_START_DATES，缺省 DEFAULT_START）三者中最先可用的；
    水位线只增不减，窗口内即使零命中也会推进，避免重复扫描。
    显式指定 from_date 视为重算：先清空区间旧数据再写入。
    """
    strategies = [(name, get_strategy(name, **_strategy_params(name)))
                  for name in _resolve_strategies(strategy)]
    end_cap = to_date or loader.resolve_trade_date()

    plans = []
    for name, strat in strategies:
        watermark = ingest.get_watermark(hit_task_name(name))
        start = (from_date or watermark
                 or STRATEGY_START_DATES.get(name, DEFAULT_START))
        dates = (ingest.trade_dates_between(start, end_cap)
                 if start <= end_cap else [])
        plans.append((name, strat, watermark, dates))

    bounds = [d for _, _, _, dates in plans for d in (dates[:1] + dates[-1:])]
    market: pd.DataFrame | None = None
    if bounds:
        # 有界回看：各策略窗口都有界（当前最长 rps_breakout 121 日），面板
        # 从窗口起点向前加载 max(warmup_days)+缓冲 即可，结果与全历史加载
        # 完全一致；from-date 起点很早时会钳到数据起点，与旧行为等价。
        # 千万行全历史面板曾是 17:30 任务 OOM 的主因。
        # ensure=True 先从 MySQL 刷新本地缓存，避免当天行情未同步时静默漏记。
        warmup = max((strat.warmup_days for _, strat in strategies),
                     default=0) + PANEL_WARMUP_MARGIN
        market = loader.load_market_data(
            min(bounds), max(bounds), warmup_days=warmup, ensure=True)
        market["trade_date"] = market["trade_date"].astype(str)

    rank_of = {d: i for i, d in enumerate(loader.open_trade_dates())}

    results: dict[str, int] = {}
    for name, strat, watermark, dates in plans:
        if not dates:
            results[name] = 0
            continue
        table = schemas.hit_table_name(name)
        columns = _hit_columns(table)
        custom = tuple(columns) != schemas.HIT_COLUMNS
        detail = _hit_detail(name, strat, market)
        latest = (detail[detail["trade_date"].isin(dates)].copy()
                  if not detail.empty else detail)
        if not latest.empty:
            latest["params"] = json.dumps(strat.p.model_dump(),
                                          ensure_ascii=False, sort_keys=True,
                                          default=str)
            if custom:
                latest = latest[list(columns)]
            else:
                existing = db.read_df(
                    f"SELECT ts_code, trade_date FROM `{table}`")
                keys = set(zip(existing["ts_code"].astype(str),
                               existing["trade_date"].astype(str))) if not existing.empty else set()
                if from_date:
                    keys = {k for k in keys
                            if not (dates[0] <= k[1] <= dates[-1])}
                keys |= set(zip(latest["ts_code"], latest["trade_date"]))
                latest = _attach_history(latest, keys, rank_of)
                latest = latest[list(schemas.HIT_COLUMNS)]
        written = 0
        if from_date:
            # 显式指定起始日期视为重算：先清空区间内旧命中，避免语义变更后残留过期记录
            db.execute(f"DELETE FROM `{table}` "
                       "WHERE trade_date>=%s AND trade_date<=%s",
                       (dates[0], dates[-1]))
        if not latest.empty:
            written = db.upsert_df(table, latest, columns=list(columns))
        ingest.set_watermark(hit_task_name(name),
                             max(watermark or "", dates[-1]))
        results[name] = written
    return results
