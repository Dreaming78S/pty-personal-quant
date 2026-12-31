from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
from typer.testing import CliRunner

from quant.cli import app
from quant.engine import notify, shakeout_live as live

DATE = "20261225"


def stock(i, **changes):
    return dict(dict(ts_code=f"{i:06d}.SZ", name=f"股票{i}", hit_date=DATE,
                     t_open_raw=10.5, t_high_raw=10.6, t_low_raw=10., t_close_raw=10.2,
                     t_up_limit=11., volume=150, prev_volume=100, amount=100000,
                     turnover_rate=14.9, turnover_rate_f=19.5,
                     factor=1., prev_close=10., prev_factor=1.), **changes)


def test_live_a_first_and_b_not_capped_before_open():
    rows = pd.DataFrame([stock(i, volume=400) for i in range(6)] +
                        [stock(i, amount=500000, volume=500) for i in range(6, 11)])
    plan = live.classify(rows, DATE)
    assert plan.group.value_counts().to_dict() == {"A": 3, "超额": 3, "B": 5}
    assert plan[plan.group == "B"].index.tolist() == list(range(6, 11))
    assert live.classify(rows.iloc[::-1], DATE).equals(plan)


def test_price_bounds_and_adjusted_support():
    assert live.opening_range(13.29) == (Decimal("12.70"), Decimal("13.18"))
    assert live.opening_range(20) == (Decimal("19.10"), Decimal("19.84"))
    rows = pd.DataFrame([
        stock(0, t_low_raw=9), stock(1, turnover_rate_f=23),
        stock(2, t_low_raw=9, factor=2, prev_factor=2, amount=500000),
        stock(3, t_low_raw=9, factor=2, prev_factor=1, amount=500000),
        stock(4, t_up_limit=None), stock(5, volume=501),
    ])
    assert live.classify(rows, DATE).group.tolist() == ["A", "B", "排除", "B", "待核验", "排除"]


def test_live_free_turnover_card_and_missing_data():
    rows = pd.DataFrame([
        stock(1, turnover_rate=18, turnover_rate_f=22.9999),
        stock(2, turnover_rate_f=23, t_low_raw=9),
        stock(3, turnover_rate_f=None),
    ])
    sections, active, incomplete = live.sections(DATE, [], rows)
    assert active and incomplete
    card = "\n".join(sections)
    assert "自由流通换手率 22.9999%" in card
    assert "自由流通换手率 23%，刺破前收" in card
    assert "自由流通换手率缺失或无效" in card
    assert "自由流通换手率 < 23%" in live.RULES
    assert live.classify(rows.drop(columns="turnover_rate_f"), DATE).group.eq("待核验").all()


def test_intraday_failure_uses_only_verified_data(monkeypatch, tmp_path):
    monkeypatch.setenv("QUANT_CACHE_DIR", str(tmp_path))
    real = live.board_break_flags
    def failed(work, eligible, cache_only):
        if not cache_only:
            raise RuntimeError("连接失败")
        return real(work, eligible=eligible, cache_only=True)
    monkeypatch.setattr(live, "board_break_flags", failed)
    rows = pd.DataFrame([stock(0), stock(1, t_high_raw=11)])
    assert live.classify(rows, DATE).group.tolist() == ["A", "待核验"]


def test_only_live_cli_and_card(monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date", lambda date: DATE)
    monkeypatch.setattr(notify.loader, "open_trade_dates",
                        lambda: ["20261224", DATE, "20261228", "20261229", "20261230", "20261231"])
    monkeypatch.setattr(notify, "_check_watermark", lambda name, day: None)
    def data(target, previous):
        assert (target, previous) == (DATE, "20261224")
        return pd.DataFrame([stock(0), stock(1, amount=500000)])
    monkeypatch.setattr(live, "load_rows", data)
    monkeypatch.setattr(notify, "get_settings", lambda: SimpleNamespace(
        feishu_webhook_url="test", feishu_webhook_secret=None))
    sent = []
    monkeypatch.setattr(notify, "send_message", lambda url, msg, secret: sent.append(msg))
    preview = CliRunner().invoke(app, ["notify", "--live", "--dry-run"])
    assert preview.exit_code == 0 and "2026-12-28" in preview.output and not sent
    assert "参考限价 10.30 元" in preview.output and "信号日收盘价上浮 1%" in preview.output
    assert "申请撤销未成交部分" in preview.output and "09:30 起确认撤单结果" in preview.output
    assert "9.75～10.11" in preview.output and "2026-12-31" in preview.output
    assert CliRunner().invoke(app, ["notify", "--live"]).exit_code == 0
    assert len(sent) == 1 and notify.LIVE_MESSAGE_KEY in sent[0].title
    card = notify.feishu_payload(sent[0])["card"]
    assert card["header"]["template"] == "indigo"
    assert any(el["tag"] == "hr" for el in card["elements"])
    assert CliRunner().invoke(app, ["notify", "--live", "-s", "all"]).exit_code != 0
    assert len(sent) == 1


def test_no_hits():
    sections, active, incomplete = live.sections(DATE, [], pd.DataFrame())
    assert not active and not incomplete and "无新开仓计划" in sections[0]
    assert "信号日收盘价 × 1.01" in live.RULES
