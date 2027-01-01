from threading import Event

import pandas as pd
import pytest

from quant.research.shakeout import returns


def test_price_batches_keep_key_order_and_unique(monkeypatch):
    second = Event()

    def read(sql, params):
        code, date = params
        if code == "000001.SZ":
            assert second.wait(5)
        else:
            second.set()
        return pd.DataFrame([dict(ts_code=code, trade_date=date)])

    monkeypatch.setattr(returns, "PRICE_QUERY_WORKERS", 2)
    monkeypatch.setattr(returns.db, "read_df", read)
    monkeypatch.setattr(returns, "_finalize_prices", lambda x: x)
    keys = [("000002.SZ", "20261230"), ("000001.SZ", "20261230")]
    out = returns.load_prices_by_keys(keys * 2, chunk_size=1)
    assert list(out.itertuples(index=False, name=None)) == sorted(keys)


def test_failed_price_batch_stops_backtest(monkeypatch):
    def read(sql, params):
        if params[0] == "000002.SZ":
            raise TimeoutError("查询超时")
        return pd.DataFrame()

    monkeypatch.setattr(returns.db, "read_df", read)
    with pytest.raises(TimeoutError, match="查询超时"):
        returns.load_prices_by_keys(
            [("000001.SZ", "20261230"), ("000002.SZ", "20261230")], chunk_size=1
        )
