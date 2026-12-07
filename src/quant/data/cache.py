from __future__ import annotations

import json
import logging
import os
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from quant.data import db, ingest, schemas

logger = logging.getLogger(__name__)


def cache_dir() -> Path:
    return Path(os.environ.get("QUANT_CACHE_DIR", "data_cache"))


def cache_path(table: str) -> Path:
    return cache_dir() / f"{table}.parquet"


def _meta_path(table: str) -> Path:
    return cache_dir() / f"{table}.meta.json"


def _read_meta(table: str) -> dict:
    path = _meta_path(table)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_meta(table: str, meta: dict) -> None:
    _meta_path(table).write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def _first_value(series: pd.Series):
    for value in series.head(100):
        if value is None or (isinstance(value, float) and pd.isna(value)):
            continue
        return value
    return None


def _coerce_decimals(df: pd.DataFrame) -> pd.DataFrame:
    """把 MySQL DECIMAL 读出的 object Decimal 列统一成 float64。

    本地镜像的数值列约定是 float64（见 loader.build_market）；不转换的话，
    既有 float64 镜像与 Decimal 增量拼接会得到 float64+Decimal 混合的
    object 列，pyarrow 写 parquet 时按 double 推断而报 ArrowInvalid。
    """
    if df.empty:
        return df
    for column in list(df.columns):
        if df[column].dtype != object:
            continue
        if isinstance(_first_value(df[column]), Decimal):
            df[column] = pd.to_numeric(df[column], errors="coerce")
    return df


def _write_cache(table: str, df: pd.DataFrame, watermark: str | None) -> Path:
    path = cache_path(table)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)
    _write_meta(table, {"watermark": watermark, "rows": len(df)})
    return path


def _merged_schema(existing: pa.Schema, delta: pa.Schema) -> pa.Schema:
    """既有镜像列在前，增量新增列（表加列/加宽）追加到末尾。"""
    fields = list(existing)
    fields.extend(f for f in delta if f.name not in existing.names)
    return pa.schema(fields)


def _align_table(source: pa.Table, schema: pa.Schema) -> pa.Table:
    """按目标 schema 重排列、补 null 列，并把每列 cast 成目标类型。"""
    columns = []
    for field in schema:
        if field.name in source.column_names:
            columns.append(source.column(field.name).cast(field.type))
        else:
            columns.append(pa.nulls(source.num_rows, type=field.type))
    return pa.Table.from_arrays(columns, schema=schema)


def _merge_write_arrow(table: str, path: Path, delta: pd.DataFrame,
                       watermark: str | None) -> Path:
    """在 Arrow 层完成增量合并并重写镜像，全程不做 pandas 整表物化。

    daily/daily_basic 等千万行大表此前走 pandas：读镜像成 DataFrame、
    concat 复制再整表写回，峰值内存要数 GB，内存紧张的定时任务直接
    ArrowMemoryError（2026-12-07 盘后即因此未推送）。Arrow 直读直写 +
    零拷贝 concat 后峰值约为单张镜像的解压大小。
    """
    existing = pq.read_table(path)
    delta_table = pa.Table.from_pandas(delta, preserve_index=False)
    schema = _merged_schema(existing.schema, delta_table.schema)
    merged = pa.concat_tables([_align_table(existing, schema),
                               _align_table(delta_table, schema)])
    tmp = path.with_name(path.name + ".tmp")
    pq.write_table(merged, tmp)
    os.replace(tmp, path)
    _write_meta(table, {"watermark": watermark, "rows": merged.num_rows})
    # 合并完立即把 Arrow 内存池的空闲块还给操作系统；否则 ensure_all
    # 连刷 daily、daily_basic 等大表时工作集累积，后面的表更容易 OOM。
    del existing, delta_table, merged
    pa.default_memory_pool().release_unused()
    return path


def ensure_cache(table: str) -> Path:
    """比对 MySQL 水位线，必要时拉取增量并重写本地镜像。

    缓存水位线比数据库新（例如切换到较旧快照或回滚数据库）、缓存水位线
    缺失或数据库水位线缺失时整表重读，丢弃本地不可信数据；否则增量查询
    为空会把数据库中不存在的日期一直留在镜像里，且水位线回写后将永远
    命中 no-op 分支。

    增量合并优先在 Arrow 层完成（见 _merge_write_arrow）；类型对齐失败时
    退回 pandas 合并，语义与 DataFrame 直拼一致。
    """
    watermark = ingest.get_watermark(table)
    path = cache_path(table)
    meta = _read_meta(table)
    cached = meta.get("watermark")
    if path.exists() and watermark is not None and cached == watermark:
        return path

    date_col = schemas.date_column(table)
    # 缓存水位线缺失、数据库水位线缺失或缓存比数据库新时，增量都不可信，
    # 必须整表重读；否则会保留数据库里已不存在的日期，或把旧快照重复拼接。
    reload_all = path.exists() and (
        cached is None or watermark is None or cached > watermark)
    incremental = path.exists() and date_col and cached and not reload_all

    if incremental:
        delta = _coerce_decimals(db.read_df(
            f"SELECT * FROM `{table}` WHERE `{date_col}` > %s ORDER BY `{date_col}`",
            (cached,)))
        if delta.empty:
            # 无增量（非交易日、当日无数据等）：内容不变，只推进缓存水位线，
            # 跳过整表重读重写，省掉大表数 GB 的峰值内存与数分钟 IO。
            meta["watermark"] = watermark
            _write_meta(table, meta)
            return path
        try:
            return _merge_write_arrow(table, path, delta, watermark)
        except (pa.ArrowInvalid, pa.ArrowTypeError) as exc:
            logger.warning("缓存 %s 的 Arrow 合并失败，退回 pandas 合并：%s",
                           table, exc)
            existing = _coerce_decimals(pd.read_parquet(path))
    else:
        delta = _coerce_decimals(db.read_df(f"SELECT * FROM `{table}`"))
        existing = pd.DataFrame()

    if delta.empty:
        delta = pd.DataFrame(columns=schemas.columns_of(table))
    # 非日期表 delta 就是整表快照，直接替换；拼接会把每次快照重复累积
    if date_col is None or existing.empty:
        df = delta
    elif delta.empty:
        df = existing
    else:
        df = pd.concat([existing, delta], ignore_index=True)
    if df.empty:
        df = pd.DataFrame(columns=schemas.columns_of(table))
    return _write_cache(table, df, watermark)


def ensure_all(tables: list[str] | None = None) -> None:
    names = tables or [n for n in schemas.TABLES if n != "ingest_log"]
    for name in names:
        ensure_cache(name)


def load_table(table: str, columns: list[str] | None = None,
               start: str | None = None, end: str | None = None,
               ts_codes: list[str] | None = None) -> pd.DataFrame:
    path = cache_path(table)
    if not path.exists():
        raise FileNotFoundError(f"缓存缺失：{path}，请先运行 quant data update")

    # 日期与代码都下推到 pyarrow（ts_codes 用 in 谓词，与列投影相互独立），
    # 单股票查询免读全文件
    has_ts_code = "ts_code" in schemas.columns_of(table)
    filters = []
    if date_col_exists := schemas.date_column(table):
        if start:
            filters.append((date_col_exists, ">=", start))
        if end:
            filters.append((date_col_exists, "<=", end))
    if ts_codes is not None and has_ts_code:
        filters.append(("ts_code", "in", list(ts_codes)))

    df = pd.read_parquet(path, columns=columns, filters=filters or None)
    if df.empty:
        df = pd.DataFrame(
            columns=columns if columns is not None else schemas.columns_of(table)
        )
    if ts_codes is not None and "ts_code" in df.columns:
        df = df[df["ts_code"].isin(ts_codes)].reset_index(drop=True)
    return df
