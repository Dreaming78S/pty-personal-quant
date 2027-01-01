from decimal import Decimal

import pandas as pd
import pytest

from quant.engine import notify, shakeout_live, shakeout_market


DATES = pd.bdate_range("2026-11-26", periods=24).strftime("%Y%m%d").tolist()
TARGET = DATES[-2]
FUTURE = DATES[-1]
SHANGHAI = "000001.SH"
CSI1000 = "000852.SH"
CSI2000 = "932000.CSI"


def _index(code, date, pct):
    return code, date, Decimal("100") + Decimal(str(pct)), Decimal("100")


def _indexes(rows):
    return pd.DataFrame(rows, columns=["ts_code", "trade_date", "close", "pre_close"])


def _stocks(rows):
    return pd.DataFrame(rows, columns=["ts_code", "trade_date", "vol", "pct_chg"])


def test_market_uses_target_returns_in_20_day_sample_and_target_board_breadth():
    indexes = _indexes([
        _index(SHANGHAI, TARGET, 1.23),
        _index(CSI2000, TARGET, -2.34),
        _index(CSI1000, TARGET, 4),
        _index(CSI1000, FUTURE, 99),
        _index(CSI1000, DATES[2], -90),
        *(_index(CSI1000, day, 0) for day in reversed(DATES[3:-2])),
    ])
    stocks = _stocks([
        ("000001.SZ", TARGET, 1, 0.5),
        ("600000.SH", TARGET, 1, 0),
        ("600001.SH", TARGET, 1, -1),
        ("300001.SZ", TARGET, 1, 2),
        ("688001.SH", TARGET, 1, 2),
        ("000002.SZ", TARGET, 0, 2),
        ("600002.SH", TARGET, -1, 2),
        ("600003.SH", TARGET, 1, None),
        ("600004.SH", TARGET, 1, float("inf")),
        ("600005.SH", FUTURE, 1, 2),
        ("600006.SH", DATES[-3], 1, 2),
    ])

    section = shakeout_market.format_market(TARGET, DATES, indexes, stocks)

    assert "大盘环境" in section
    assert "上证" in section and "+1.23%" in section
    assert "中证1000" in section and "+4.00%" in section
    assert "中证2000" in section and "-2.34%" in section
    # 19 个零收益和 T 的 4% 收益，样本标准差为 4% / sqrt(20)。
    assert "0.89%" in section
    assert "33.33%" in section
    assert all(label not in section for label in ("跌幅 ≥1%", "上涨不足三成", "高波动", "组合风险"))


@pytest.mark.parametrize(
    ("target_pct", "up", "extreme", "index_drop", "narrow", "high_vol", "combined"),
    [
        (-1.0001, 2, 5.9999, True, True, False, True),
        (-1, 2, 5.9999, True, True, False, True),
        (-0.9999, 2, 5.9999, False, True, False, False),
        (-1, 3, 5.9999, True, False, False, False),
        (-1, 2, 6, True, True, True, False),
        (-1, 2, 6.0001, True, True, True, False),
    ],
)
def test_market_risk_label_boundaries(target_pct, up, extreme, index_drop, narrow, high_vol,
                                      combined):
    # 当极值为 ±6 且 T 为 -1 时，20 个收益均值为 0、平方和为 76，样本标准差正好为 2%。
    returns = [extreme, -extreme, 1, -1, 1, *([0] * 14), target_pct]
    indexes = _indexes([
        _index(CSI1000, day, pct) for day, pct in zip(DATES[-21:-1], returns, strict=True)
    ])
    stocks = _stocks([
        (f"{i:06d}.SZ", TARGET, 1, 1 if i < up else 0) for i in range(10)
    ])

    section = shakeout_market.format_market(TARGET, DATES, indexes, stocks)

    assert ("跌幅 ≥1%" in section) == index_drop
    assert ("上涨不足三成" in section) == narrow
    assert ("高波动" in section) == high_vol
    assert ("组合风险" in section) == combined


def test_market_missing_values_do_not_use_stale_or_future_quotes():
    indexes = _indexes([
        _index(SHANGHAI, DATES[-3], -9.12),
        _index(SHANGHAI, FUTURE, 9.99),
        (CSI2000, TARGET, Decimal("100"), Decimal("0")),
        _index(CSI1000, DATES[2], 10),
        *(_index(CSI1000, day, 0) for day in DATES[4:-2]),
        _index(CSI1000, TARGET, -1),
    ])
    stocks = _stocks([
        ("600001.SH", TARGET, 0, 1),
        ("600002.SH", DATES[-3], 1, 1),
        ("600003.SH", FUTURE, 1, 1),
    ])

    section = shakeout_market.format_market(TARGET, DATES, indexes, stocks)

    plain = section.replace("**", "")
    assert "上证 暂无" in plain
    assert "中证2000 暂无" in plain
    assert "主板上涨占比 暂无" in plain
    assert "中证1000 近 20 日波动率 暂无" in plain
    assert "-1.00%" in section and "跌幅 ≥1%" in section
    assert "9.12%" not in section and "9.99%" not in section
    assert all(label not in section for label in ("上涨不足三成", "高波动", "组合风险"))


@pytest.mark.parametrize("failed_source", ["index_daily", "daily"])
def test_market_queries_through_target_and_keeps_available_source(monkeypatch, failed_source):
    queries = []

    def read_df(sql, params):
        source = "index_daily" if "FROM index_daily" in sql else "daily"
        queries.append((source, params))
        if source == failed_source:
            raise RuntimeError("行情读取失败")
        if source == "index_daily":
            return _indexes([_index(SHANGHAI, TARGET, 1.23)])
        return _stocks([("600000.SH", TARGET, 1, 0)])

    monkeypatch.setattr(shakeout_market.db, "read_df", read_df)

    section = shakeout_market.market_section(TARGET, DATES).replace("**", "")

    assert queries == [
        ("index_daily", (SHANGHAI, CSI1000, CSI2000, DATES[-21], TARGET)),
        ("daily", (TARGET,)),
    ]
    if failed_source == "index_daily":
        assert "上证 暂无" in section
        assert "主板上涨占比 0.00%" in section
    else:
        assert "上证 +1.23%" in section
        assert "主板上涨占比 暂无" in section


def test_empty_plan_still_includes_market_section(monkeypatch):
    market = "**大盘环境**\n主板上涨占比 20.00%"

    def market_section(target, dates):
        assert target == TARGET
        assert TARGET in dates
        return market

    monkeypatch.setattr(notify.loader, "resolve_trade_date", lambda date: TARGET)
    monkeypatch.setattr(notify.loader, "open_trade_dates", lambda: DATES)
    monkeypatch.setattr(notify, "_check_watermark", lambda strategy, date: None)
    monkeypatch.setattr(shakeout_live, "load_rows", lambda target, previous: pd.DataFrame())
    monkeypatch.setattr(shakeout_market, "market_section", market_section)

    message = notify.build_live_message()

    assert market in message.lines
    assert any("无新开仓计划" in part for part in message.lines)
    assert not message.has_hits
    assert notify.feishu_payload(message)["card"]["header"]["template"] == "grey"
