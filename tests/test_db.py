from types import SimpleNamespace

import pandas as pd
import pymysql
import pytest

from quant.data import db


def test_get_connection_sets_timeouts(monkeypatch):
    captured = {}

    def fake_connect(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(db.pymysql, "connect", fake_connect)
    monkeypatch.setattr(db, "get_settings",
                        lambda: SimpleNamespace(aliyun_rds_host="db.example.com",
                                                aliyun_rds_port=3306,
                                                aliyun_rds_user="user",
                                                aliyun_rds_passport="pw",
                                                aliyun_rds_database="quant"))

    db.get_connection()

    assert captured["connect_timeout"] == db.CONNECT_TIMEOUT_SECONDS
    assert captured["read_timeout"] == db.READ_TIMEOUT_SECONDS
    assert captured["write_timeout"] == db.WRITE_TIMEOUT_SECONDS
    assert captured["host"] == "db.example.com"


def test_get_connection_retries_transient_handshake_timeouts(monkeypatch):
    attempts = []
    sleeps = []

    def fake_connect(**kwargs):
        attempts.append(1)
        if len(attempts) < db.CONNECT_ATTEMPTS:
            raise pymysql.err.OperationalError(
                2013, "Lost connection to MySQL server during query (timed out)")
        return object()

    monkeypatch.setattr(db.pymysql, "connect", fake_connect)
    monkeypatch.setattr(db.time, "sleep", lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr(db, "get_settings",
                        lambda: SimpleNamespace(aliyun_rds_host="db.example.com",
                                                aliyun_rds_port=3306,
                                                aliyun_rds_user="user",
                                                aliyun_rds_passport="pw",
                                                aliyun_rds_database="quant"))

    db.get_connection()

    assert len(attempts) == db.CONNECT_ATTEMPTS
    assert sleeps == list(db.CONNECT_RETRY_DELAYS)


def test_get_connection_raises_after_retries_exhausted(monkeypatch):
    attempts = []

    def fake_connect(**kwargs):
        attempts.append(1)
        raise pymysql.err.OperationalError(2003, "Can't connect to MySQL server")

    monkeypatch.setattr(db.pymysql, "connect", fake_connect)
    monkeypatch.setattr(db.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(db, "get_settings",
                        lambda: SimpleNamespace(aliyun_rds_host="db.example.com",
                                                aliyun_rds_port=3306,
                                                aliyun_rds_user="user",
                                                aliyun_rds_passport="pw",
                                                aliyun_rds_database="quant"))

    with pytest.raises(pymysql.err.OperationalError, match="2003"):
        db.get_connection()

    assert len(attempts) == db.CONNECT_ATTEMPTS


def test_get_connection_does_not_retry_auth_errors(monkeypatch):
    attempts = []

    def fake_connect(**kwargs):
        attempts.append(1)
        raise pymysql.err.OperationalError(1045, "Access denied")

    monkeypatch.setattr(db.pymysql, "connect", fake_connect)
    monkeypatch.setattr(db.time, "sleep", lambda seconds: pytest.fail("不应重试"))
    monkeypatch.setattr(db, "get_settings",
                        lambda: SimpleNamespace(aliyun_rds_host="db.example.com",
                                                aliyun_rds_port=3306,
                                                aliyun_rds_user="user",
                                                aliyun_rds_passport="pw",
                                                aliyun_rds_database="quant"))

    with pytest.raises(pymysql.err.OperationalError, match="1045"):
        db.get_connection()

    assert len(attempts) == 1


def test_build_upsert_sql():
    sql = db.build_upsert_sql("daily", ["ts_code", "trade_date", "close"])
    assert sql == (
        "INSERT INTO `daily` (`ts_code`, `trade_date`, `close`) "
        "VALUES (%s, %s, %s) "
        "ON DUPLICATE KEY UPDATE `ts_code`=VALUES(`ts_code`), "
        "`trade_date`=VALUES(`trade_date`), `close`=VALUES(`close`)"
    )


def test_upsert_df_converts_nan_to_none(monkeypatch):
    captured = {}

    def fake_upsert_rows(table, columns, rows):
        captured["table"] = table
        captured["columns"] = columns
        captured["rows"] = list(rows)
        return len(captured["rows"])

    monkeypatch.setattr(db, "upsert_rows", fake_upsert_rows)
    df = pd.DataFrame({"ts_code": ["000001.SZ", "600000.SH"],
                       "trade_date": ["20240102", "20240102"],
                       "close": [10.5, float("nan")]})

    n = db.upsert_df("daily", df)

    assert n == 2
    assert captured["columns"] == ["ts_code", "trade_date", "close"]
    assert captured["rows"][1][2] is None


def test_upsert_df_respects_column_order(monkeypatch):
    captured = {}
    monkeypatch.setattr(db, "upsert_rows",
                        lambda table, columns, rows: captured.update(columns=columns) or 1)
    df = pd.DataFrame({"b": [1], "a": [2]})
    db.upsert_df("t", df, columns=["a", "b"])
    assert captured["columns"] == ["a", "b"]
