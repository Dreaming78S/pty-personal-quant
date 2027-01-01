from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
from typer.testing import CliRunner

from quant.cli import app
from quant.engine import notify, shakeout_live as live, shakeout_market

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
        stock(1, volume=100, amount=50_000, turnover_rate=18, turnover_rate_f=22.9999),
        stock(2, turnover_rate_f=23, t_low_raw=9),
        stock(3, volume=100, amount=50_000, turnover_rate_f=None),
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
    def failed(work, eligible, cache_only, hf_fallback):
        assert hf_fallback is False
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
        return pd.DataFrame([stock(0, volume=100, amount=50_000), stock(1, amount=500000)])
    monkeypatch.setattr(live, "load_rows", data)
    monkeypatch.setattr(shakeout_market, "market_section",
                        lambda target, dates: "**大盘环境**\n主板上涨占比 20.00%")
    monkeypatch.setattr(notify, "get_settings", lambda: SimpleNamespace(
        feishu_webhook_url="test", feishu_webhook_secret=None))
    sent = []
    monkeypatch.setattr(notify, "send_message", lambda url, msg, secret: sent.append(msg))
    preview = CliRunner().invoke(app, ["notify", "--live", "--dry-run"])
    assert preview.exit_code == 0 and "2026-12-28" in preview.output and not sent
    assert "主板上涨占比 20.00%" in preview.output
    assert "参考限价 10.30 元" in preview.output and "信号日收盘价上浮 1%" in preview.output
    assert "量比 1.00 · 成交 0.50 亿" in preview.output
    assert "申请撤销未成交部分" in preview.output and "09:30 起确认撤单结果" in preview.output
    assert "9.75～10.11" in preview.output and "2026-12-31" in preview.output
    assert CliRunner().invoke(app, ["notify", "--live"]).exit_code == 0
    assert len(sent) == 1 and notify.LIVE_MESSAGE_KEY in sent[0].title
    card = notify.feishu_payload(sent[0])["card"]
    assert card["header"]["template"] == "indigo"
    assert any(el["tag"] == "hr" for el in card["elements"])
    assert any("主板上涨占比 20.00%" in el["text"]["content"]
               for el in card["elements"] if el["tag"] == "div")
    assert CliRunner().invoke(app, ["notify", "--live", "-s", "all"]).exit_code != 0
    assert len(sent) == 1


def test_no_hits():
    sections, active, incomplete = live.sections(DATE, [], pd.DataFrame())
    assert not active and not incomplete and "无新开仓计划" in sections[0]
    assert "0 < 量比 < 1.5" in sections[1] and "含不足 1 亿" in sections[1]
    assert "1.5 ≤ 量比 ≤ 4" in sections[1] and "1 亿 ≤ 成交额 < 5 亿" in sections[1]
    assert "两档合计最多 3 只" in sections[1]
    assert "信号日收盘价 × 1.01" in sections[1]


def test_live_card_keeps_low_volume_and_amount_below_boundaries():
    rows = pd.DataFrame([
        stock(1, volume=149.99, amount=199_999.99),
        stock(2, volume=149.99, amount=200_000),
    ])
    parts, active, pending = live.sections(DATE, [], rows)
    assert active and not pending
    assert "量比 <1.5 · 成交 <2 亿" in parts[1]
    assert "成交额 2.00 亿" in parts[2]


def test_b_turnover_rule_on_card():
    rows = pd.DataFrame([
        stock(1, volume=500, turnover_rate_f=29.9999),
        stock(2, volume=400.01, turnover_rate_f=30),
        stock(3, volume=450, turnover_rate_f=None),
    ])
    parts, active, pending = live.sections(DATE, [], rows)
    assert active and pending
    rule = "量比 > 4 且自由流通换手率 ≥ 30% 时排除"
    assert rule in live.RULES and rule in parts[1]
    assert "自由流通换手率 29.9999%" in parts[1] and "股票2" not in parts[1]
    assert "股票3" in parts[2] and "自由流通换手率缺失或无效" in parts[2]
    assert "股票2" in parts[3] and "B 组排除，量比 >4，自由流通换手率 30%" in parts[3]
