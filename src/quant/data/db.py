from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Sequence

import pandas as pd
import pymysql

from quant.config import get_settings

# 网络异常时不让连接/读写无限阻塞（曾因读包阻塞两小时才报错）。
CONNECT_TIMEOUT_SECONDS = 10
READ_TIMEOUT_SECONDS = 300
WRITE_TIMEOUT_SECONDS = 300

# 建连瞬断（RDS 抖动、握手超时）自动重试；只重试建连，不重试已执行的语句。
CONNECT_ATTEMPTS = 3
CONNECT_RETRY_DELAYS = (2.0, 5.0)
RETRYABLE_CONNECT_CODES = (2003, 2013)

logger = logging.getLogger(__name__)


def get_connection() -> pymysql.connections.Connection:
    s = get_settings()
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        try:
            return pymysql.connect(
                host=s.aliyun_rds_host,
                port=s.aliyun_rds_port,
                user=s.aliyun_rds_user,
                password=s.aliyun_rds_passport,
                database=s.aliyun_rds_database,
                charset="utf8mb4",
                autocommit=False,
                connect_timeout=CONNECT_TIMEOUT_SECONDS,
                read_timeout=READ_TIMEOUT_SECONDS,
                write_timeout=WRITE_TIMEOUT_SECONDS,
            )
        except pymysql.err.OperationalError as exc:
            code = exc.args[0] if exc.args else None
            if code not in RETRYABLE_CONNECT_CODES or attempt == CONNECT_ATTEMPTS:
                raise
            delay = CONNECT_RETRY_DELAYS[
                min(attempt - 1, len(CONNECT_RETRY_DELAYS) - 1)]
            logger.warning("MySQL 建连失败（第 %d/%d 次）：%s，%.0f 秒后重试",
                           attempt, CONNECT_ATTEMPTS, exc, delay)
            time.sleep(delay)
    raise RuntimeError("unreachable")  # pragma: no cover


def build_upsert_sql(table: str, columns: list[str]) -> str:
    cols = ", ".join(f"`{c}`" for c in columns)
    placeholders = ", ".join(["%s"] * len(columns))
    updates = ", ".join(f"`{c}`=VALUES(`{c}`)" for c in columns)
    return (
        f"INSERT INTO `{table}` ({cols}) VALUES ({placeholders}) "
        f"ON DUPLICATE KEY UPDATE {updates}"
    )


def upsert_rows(table: str, columns: list[str], rows: Iterable[Sequence],
                chunk_size: int = 2000) -> int:
    sql = build_upsert_sql(table, columns)
    total = 0
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            batch: list[tuple] = []
            for row in rows:
                batch.append(tuple(row))
                if len(batch) >= chunk_size:
                    total += cur.executemany(sql, batch)
                    batch = []
            if batch:
                total += cur.executemany(sql, batch)
        conn.commit()
        return total
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def upsert_df(table: str, df: pd.DataFrame, columns: list[str] | None = None) -> int:
    cols = list(columns) if columns is not None else list(df.columns)
    data = df[cols].astype(object).where(pd.notna(df[cols]), None)
    rows = data.itertuples(index=False, name=None)
    return upsert_rows(table, cols, rows)


def read_df(sql: str, params: Sequence | None = None) -> pd.DataFrame:
    conn = get_connection()
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    finally:
        conn.close()
    return pd.DataFrame(rows)


def scalar(sql: str, params: Sequence | None = None):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
    finally:
        conn.close()
    return None if row is None else row[0]


def execute(sql: str, params: Sequence | None = None) -> int:
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            n = cur.execute(sql, params)
        conn.commit()
        return n
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
