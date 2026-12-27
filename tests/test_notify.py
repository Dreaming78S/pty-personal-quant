import base64
import hashlib
import hmac
import json
from types import SimpleNamespace

import pandas as pd
import pytest

from quant.data import schemas
from quant.engine import notify, recommend

_CFG = recommend.RecommendConfig()


def _pick(ts_code, name, tier, co_count, hits, raw_close=21.34,
          amount=1068000.0, industry="元器件"):
    return recommend.Pick(ts_code=ts_code, name=name, industry=industry,
                          raw_close=raw_close, amount=amount, tier=tier,
                          co_count=co_count, hits=hits)


def _result(primary=(), secondary=(), gate_open=True, close=11.0, ma=10.05,
            index_statuses=None):
    if index_statuses is None:
        index_statuses = (
            recommend.IndexStatus(ts_code="000300.SH", name="沪深300",
                                  close=close, ma=ma, above=gate_open),
        )
    return recommend.RecommendResult(date="20260918", gate_open=gate_open,
                                     index_close=close, index_ma=ma,
                                     primary=tuple(primary),
                                     secondary=tuple(secondary),
                                     index_statuses=index_statuses)



def _hits_frame():
    return pd.DataFrame({
        "rank": [1, 2],
        "name": ["豪美新材", "博敏电子"],
        "industry": ["有色金属", "电子"],
        "raw_close": [25.31, 12.08],
    })


def _co_hits_frame():
    return pd.DataFrame({
        "strategy": ["ma_volume", "rps_breakout", "turtle_trade",
                     "high_tight_flag", "rps_breakout"],
        "ts_code": ["603936.SH", "603936.SH", "603285.SH",
                    "603285.SH", "600000.SH"],
        "name": ["博敏电子", "博敏电子", "键邦股份", "键邦股份", "浦发银行"],
        "industry": ["元器件", "元器件", "化工原料", "化工原料", "银行"],
        "raw_close": [21.34, 21.34, 37.86, 37.86, 10.25],
        "amount": [1068000.0, 1068000.0, 205000.0, 205000.0, 9999999.0],
    })


def _pair_hits_frame():
    return pd.DataFrame({
        "strategy": ["uptrend_limit_down", "limit_up_shakeout",
                     "uptrend_limit_down", "limit_up_shakeout"],
        "ts_code": ["603936.SH", "603936.SH", "603285.SH", "600000.SH"],
        "name": ["博敏电子", "博敏电子", "键邦股份", "浦发银行"],
        "industry": ["元器件", "元器件", "化工原料", "银行"],
        "raw_close": [21.34, 21.34, 37.86, 10.25],
        "amount": [1068000.0, 1068000.0, 205000.0, 9999999.0],
    })


def _shakeout_rows():
    return pd.DataFrame({
        "rank": [1, 2, 3, 4],
        "ts_code": ["600001.SH", "600002.SH", "600003.SH", "600004.SH"],
        "name": ["高量比", "低量比", "中量比", "缺失"],
        "industry": ["行业A", "行业B", "行业C", "行业D"],
        "raw_close": [10.5, 20.25, 30.0, 40.0],
        "volume_ratio": [3.2, 1.1, 2.0, None],
        "turnover_rate": [5.2, 3.45, 8.0, None],
        "low_break_pre_close_pct": [0.0, 1.23, 0.0, None],
    })


def _rise_rows():
    return pd.DataFrame({
        "ts_code": ["603936.SH", "603285.SH", "600000.SH"],
        "name": ["博敏电子", "键邦股份", "浦发银行"],
        "industry": ["元器件", "化工原料", "银行"],
        "raw_close": [21.34, 37.86, 10.25],
        "amount": [1068000.0, 205000.0, 9999999.0],
    })


def _other_hits():
    return pd.DataFrame({
        "strategy": ["rps_breakout", "rps_breakout", "turtle_trade",
                     "turtle_trade", "ma_volume", "turtle_trade"],
        "ts_code": ["603936.SH", "603936.SH", "603285.SH",
                    "603285.SH", "603936.SH", "603936.SH"],
        "trade_date": ["20260915", "20260916", "20260915",
                       "20260918", "20260918", "20260918"],
    })


def _patch_empty_sources(monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date",
                        lambda date=None: "20260918")
    monkeypatch.setattr(notify, "resolve_strategies",
                        lambda strategy: ["ma_volume"])
    monkeypatch.setattr(notify.ingest, "get_watermark",
                        lambda table: "20260918")
    monkeypatch.setattr(notify.db, "read_df",
                        lambda sql, params=None: pd.DataFrame(
                            columns=["name", "industry", "raw_close", "rank"]))


def test_format_message_lists_hits():
    message = notify.format_message("rise_shrink_pullback", "20260918",
                                    _hits_frame())

    assert message.title == "【rise_shrink_pullback】2026-09-18 命中 2 只"
    assert message.lines == (
        "1. **豪美新材** 25.31 [有色金属]",
        "2. **博敏电子** 12.08 [电子]",
    )
    assert message.has_hits is True


def test_format_message_without_hits():
    empty = _hits_frame().iloc[0:0]

    message = notify.format_message("ma_volume", "20260918", empty)

    assert message.title == "【ma_volume】2026-09-18"
    assert message.lines == ("今日无命中",)
    assert message.has_hits is False


def test_format_message_missing_fields_use_placeholder():
    rows = pd.DataFrame({
        "rank": [1],
        "name": [None],
        "industry": [None],
        "raw_close": [float("nan")],
    })

    message = notify.format_message("ma_volume", "20260918", rows)

    assert message.lines == ("1. - - [-]",)


def test_format_message_handles_decimal_values():
    from decimal import Decimal

    rows = pd.DataFrame({
        "rank": [1],
        "name": ["浦发银行"],
        "industry": ["银行"],
        "raw_close": [Decimal("10.25")],
    })

    message = notify.format_message("ma_volume", "20260918", rows)

    assert message.lines == ("1. **浦发银行** 10.25 [银行]",)


def test_render_text_strips_markdown():
    message = notify.format_message("ma_volume", "20260918", _hits_frame())

    assert notify.render_text(message) == (
        "【ma_volume】2026-09-18 命中 2 只\n\n"
        "1. 豪美新材 25.31 [有色金属]\n"
        "2. 博敏电子 12.08 [电子]")


def test_format_message_truncates_long_lists(monkeypatch):
    monkeypatch.setattr(notify, "MAX_TEXT_CHARS", 160)
    rows = pd.DataFrame({
        "rank": list(range(1, 201)),
        "name": ["测试股"] * 200,
        "industry": ["行业"] * 200,
        "raw_close": [10.0] * 200,
    })

    message = notify.format_message("ma_volume", "20260918", rows)
    body = "\n".join(message.lines)

    assert len(message.title) + len(body) <= 160
    assert "1. **测试股** 10.00 [行业]" in body
    assert "…（清单过长，仅显示前" in body
    assert "共 200 只）" in body


def test_format_co_message_lists_multi_strategy_hits():
    message = notify.format_co_message("20260918", _co_hits_frame())

    assert message.title == "【多策略共振】2026-09-18 共 2 只"
    assert message.lines == (
        "1. **博敏电子** 21.34 [元器件] — ma_volume、rps_breakout",
        "2. **键邦股份** 37.86 [化工原料] — high_tight_flag、turtle_trade",
    )
    assert message.has_hits is True
    assert message.template == "orange"


def test_format_co_message_without_co_hits():
    single = _co_hits_frame().iloc[[4]]

    message = notify.format_co_message("20260918", single)

    assert message.title == "【多策略共振】2026-09-18"
    assert message.lines == ("今日无共振",)
    assert message.has_hits is False


def test_format_pair_message_lists_both_strategies():
    message = notify.format_pair_message("20260918", _pair_hits_frame())

    assert message.title == "【趋势跌停+涨停洗盘】2026-09-18 共 3 只"
    assert message.lines == (
        "1. **博敏电子** 21.34 [元器件] — 上涨趋势跌停、涨停洗盘",
        "2. **浦发银行** 10.25 [银行] — 涨停洗盘",
        "3. **键邦股份** 37.86 [化工原料] — 上涨趋势跌停",
    )
    assert message.has_hits is True
    assert message.template == "green"


def test_format_pair_message_without_hits():
    message = notify.format_pair_message("20260918", _pair_hits_frame().iloc[0:0])

    assert message.title == "【趋势跌停+涨停洗盘】2026-09-18"
    assert message.lines == ("今日无命中",)
    assert message.has_hits is False


def test_build_pair_message_checks_watermarks_and_queries_both(monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date",
                        lambda date=None: "20260918")
    monkeypatch.setattr(notify.ingest, "get_watermark",
                        lambda table: "20260918")
    seen = []

    def fake_read(sql, params=None):
        seen.append(sql)
        if "hit_uptrend_limit_down" in sql:
            return _pair_hits_frame().query(
                "strategy == 'uptrend_limit_down'").drop(columns=["strategy"])
        return _pair_hits_frame().query(
            "strategy == 'limit_up_shakeout'").drop(columns=["strategy"])

    monkeypatch.setattr(notify.db, "read_df", fake_read)

    message = notify.build_pair_message("20260918")

    assert message.title == "【趋势跌停+涨停洗盘】2026-09-18 共 3 只"
    assert len(seen) == 2
    assert any("hit_uptrend_limit_down" in sql for sql in seen)
    assert any("hit_limit_up_shakeout" in sql for sql in seen)


def test_format_limit_up_shakeout_message_sorts_by_volume_ratio():
    message = notify.format_limit_up_shakeout_message(
        "20260918", _shakeout_rows())

    assert message.title == (
        "【涨停洗盘明细】2026-09-18 命中 4 只（按量比升序）")
    assert message.lines == (
        "1. **低量比** 收盘 20.25 [行业B] 量比 1.10 换手率 3.45% ⚠刺破昨收 1.23%",
        "2. **中量比** 收盘 30.00 [行业C] 量比 2.00 换手率 8.00%",
        "3. **高量比** 收盘 10.50 [行业A] 量比 3.20 换手率 5.20%",
        "4. **缺失** 收盘 40.00 [行业D] 量比 - 换手率 -",
    )
    assert message.has_hits is True
    assert message.template == "turquoise"


def test_format_limit_up_shakeout_message_ties_break_by_rank():
    rows = pd.DataFrame({
        "rank": [2, 1],
        "ts_code": ["600002.SH", "600001.SH"],
        "name": ["股B", "股A"],
        "industry": ["行业B", "行业A"],
        "raw_close": [20.0, 10.0],
        "volume_ratio": [1.5, 1.5],
        "turnover_rate": [4.0, 2.0],
    })

    message = notify.format_limit_up_shakeout_message("20260918", rows)

    assert message.lines == (
        "1. **股A** 收盘 10.00 [行业A] 量比 1.50 换手率 2.00%",
        "2. **股B** 收盘 20.00 [行业B] 量比 1.50 换手率 4.00%",
    )


def test_format_limit_up_shakeout_message_without_hits():
    message = notify.format_limit_up_shakeout_message(
        "20260918", _shakeout_rows().iloc[0:0])

    assert message.title == "【涨停洗盘明细】2026-09-18"
    assert message.lines == ("今日无命中",)
    assert message.has_hits is False


def test_build_limit_up_shakeout_message_checks_watermark_and_queries(
        monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date",
                        lambda date=None: "20260918")
    monkeypatch.setattr(notify.ingest, "get_watermark",
                        lambda table: "20260918")
    seen = []

    def fake_read(sql, params=None):
        seen.append((sql, params))
        return _shakeout_rows()

    monkeypatch.setattr(notify.db, "read_df", fake_read)

    message = notify.build_limit_up_shakeout_message("20260918")

    assert message.title == (
        "【涨停洗盘明细】2026-09-18 命中 4 只（按量比升序）")
    assert len(seen) == 1
    sql, params = seen[0]
    assert "hit_limit_up_shakeout" in sql
    assert "volume_ratio" in sql
    assert "turnover_rate" in sql
    assert "low_break_pre_close_pct" in sql
    assert "ORDER BY" in sql
    assert params == ("20260918",)


def test_build_limit_up_shakeout_message_rejects_stale_watermark(monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date",
                        lambda date=None: "20260918")
    monkeypatch.setattr(notify.ingest, "get_watermark",
                        lambda table: "20260917")

    with pytest.raises(ValueError, match="hits update"):
        notify.build_limit_up_shakeout_message("20260918")


def test_feishu_payload_builds_card():
    message = notify.format_message("ma_volume", "20260918", _hits_frame())

    payload = notify.feishu_payload(message)

    assert payload["msg_type"] == "interactive"
    card = payload["card"]
    assert card["header"]["title"] == {
        "tag": "plain_text", "content": "【ma_volume】2026-09-18 命中 2 只"}
    assert card["header"]["template"] == "blue"
    assert card["elements"] == [{
        "tag": "div",
        "text": {"tag": "lark_md",
                 "content": "1. **豪美新材** 25.31 [有色金属]\n"
                            "2. **博敏电子** 12.08 [电子]"},
    }]


def test_feishu_payload_no_hits_uses_grey_header():
    message = notify.format_message("ma_volume", "20260918",
                                    _hits_frame().iloc[0:0])

    payload = notify.feishu_payload(message)

    assert payload["card"]["header"]["template"] == "grey"


def test_feishu_payload_co_message_uses_orange_header():
    message = notify.format_co_message("20260918", _co_hits_frame())

    payload = notify.feishu_payload(message)

    assert payload["card"]["header"]["template"] == "orange"


def test_feishu_payload_signs_with_secret():
    message = notify.format_message("ma_volume", "20260918",
                                    _hits_frame().iloc[0:0])
    payload = notify.feishu_payload(message, secret="s3cret",
                                    timestamp="1700000000")
    string_to_sign = "1700000000\ns3cret"
    expected = base64.b64encode(
        hmac.new(string_to_sign.encode("utf-8"),
                 digestmod=hashlib.sha256).digest()).decode("utf-8")

    assert payload["timestamp"] == "1700000000"
    assert payload["sign"] == expected
    assert payload["msg_type"] == "interactive"


class _FakeResponse:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_send_message_posts_card_json(monkeypatch):
    calls = {}

    def fake_urlopen(request, timeout=None):
        calls["request"] = request
        calls["timeout"] = timeout
        return _FakeResponse(b'{"code":0,"msg":"success"}')

    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    message = notify.format_message("ma_volume", "20260918", _hits_frame())

    notify.send_message("https://example.com/hook", message, secret="s3cret")

    request = calls["request"]
    assert request.full_url == "https://example.com/hook"
    assert calls["timeout"] == 10
    assert "json" in request.get_header("Content-type")
    body = json.loads(request.data.decode("utf-8"))
    assert body["msg_type"] == "interactive"
    assert body["card"]["header"]["title"]["content"] == (
        "【ma_volume】2026-09-18 命中 2 只")
    assert body["sign"]


def test_send_message_raises_on_feishu_error(monkeypatch):
    monkeypatch.setattr(
        notify.urllib.request, "urlopen",
        lambda request, timeout=None: _FakeResponse(
            b'{"code":19021,"msg":"sign match fail"}'))
    message = notify.format_message("ma_volume", "20260918",
                                    _hits_frame().iloc[0:0])

    with pytest.raises(RuntimeError, match="19021"):
        notify.send_message("https://example.com/hook", message)


def test_send_message_retries_transient_network_errors(monkeypatch):
    from urllib.error import URLError

    attempts = []
    sleeps = []

    def fake_urlopen(request, timeout=None):
        attempts.append(1)
        if len(attempts) < 3:
            raise URLError(TimeoutError(
                "_ssl.c:983: The handshake operation timed out"))
        return _FakeResponse(b'{"code":0,"msg":"success"}')

    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(notify.time, "sleep", lambda seconds: sleeps.append(seconds))
    message = notify.format_message("ma_volume", "20260918",
                                    _hits_frame().iloc[0:0])

    notify.send_message("https://example.com/hook", message)

    assert len(attempts) == 3
    assert sleeps == [1.0, 1.0]


def test_send_message_raises_after_retries_exhausted(monkeypatch):
    from urllib.error import URLError

    attempts = []

    def fake_urlopen(request, timeout=None):
        attempts.append(1)
        raise URLError("handshake failed")

    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(notify.time, "sleep", lambda seconds: None)
    message = notify.format_message("ma_volume", "20260918",
                                    _hits_frame().iloc[0:0])

    with pytest.raises(URLError):
        notify.send_message("https://example.com/hook", message)

    assert len(attempts) == 3


def test_send_message_does_not_retry_business_errors(monkeypatch):
    attempts = []
    sleeps = []

    def fake_urlopen(request, timeout=None):
        attempts.append(1)
        return _FakeResponse(b'{"code":19021,"msg":"sign match fail"}')

    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(notify.time, "sleep", lambda seconds: sleeps.append(seconds))
    message = notify.format_message("ma_volume", "20260918",
                                    _hits_frame().iloc[0:0])

    with pytest.raises(RuntimeError, match="19021"):
        notify.send_message("https://example.com/hook", message)

    assert len(attempts) == 1
    assert sleeps == []


def test_resolve_strategies_rejects_unknown():
    with pytest.raises(ValueError, match="未注册的策略"):
        notify.resolve_strategies("no_such_strategy")


def test_build_messages_includes_empty_strategies(monkeypatch):
    _patch_empty_sources(monkeypatch)
    monkeypatch.setattr(notify, "build_co_message",
                        lambda date: notify.FeishuMessage(
                            "【多策略共振】2026-09-18", ("今日无共振",), False))
    monkeypatch.setattr(notify, "build_combined_message",
                        lambda date: notify.FeishuMessage(
                            "【5日复合共振（当日含rise_shrink_pullback）】"
                            "2026-09-18", ("今日无符合股票",), False))

    messages = notify.build_messages("all", "20260918")

    assert list(messages) == ["ma_volume", "多策略共振", "5日复合共振"]
    assert notify.render_text(messages["ma_volume"]) == (
        "【ma_volume】2026-09-18\n\n今日无命中")
    assert notify.render_text(messages["多策略共振"]) == (
        "【多策略共振】2026-09-18\n\n今日无共振")
    assert notify.render_text(messages["5日复合共振"]) == (
        "【5日复合共振（当日含rise_shrink_pullback）】"
        "2026-09-18\n\n今日无符合股票")


def test_build_messages_can_skip_co_message(monkeypatch):
    _patch_empty_sources(monkeypatch)
    monkeypatch.setattr(notify, "build_co_message",
                        lambda date: pytest.fail("不应组装共振卡片"))
    monkeypatch.setattr(notify, "build_combined_message",
                        lambda date: pytest.fail("不应组装复合共振卡片"))

    messages = notify.build_messages("all", "20260918", include_co=False)

    assert set(messages) == {"ma_volume"}


def test_build_messages_single_strategy_skips_combined_card(monkeypatch):
    _patch_empty_sources(monkeypatch)
    monkeypatch.setattr(notify, "build_co_message",
                        lambda date: notify.FeishuMessage(
                            "【多策略共振】2026-09-18", ("今日无共振",), False))
    monkeypatch.setattr(notify, "build_combined_message",
                        lambda date: pytest.fail("单策略模式不应组装复合共振卡片"))

    messages = notify.build_messages("ma_volume", "20260918")

    assert list(messages) == ["ma_volume", "多策略共振"]


def test_resolve_strategies_all_uses_hit_strategy_order():
    assert notify.resolve_strategies("all") == list(schemas.HIT_STRATEGIES)


def test_build_messages_rejects_stale_watermark(monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date",
                        lambda date=None: "20260918")
    monkeypatch.setattr(notify, "resolve_strategies",
                        lambda strategy: ["ma_volume"])
    monkeypatch.setattr(notify.ingest, "get_watermark",
                        lambda table: "20260917")

    with pytest.raises(ValueError, match="hits update"):
        notify.build_messages("ma_volume", "20260918")


def test_build_co_message_checks_all_strategy_watermarks(monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date",
                        lambda date=None: "20260918")
    monkeypatch.setattr(notify, "list_strategies",
                        lambda: {"ma_volume": object,
                                 "rps_breakout": object})
    monkeypatch.setattr(notify.ingest, "get_watermark",
                        lambda table: ("20260918" if table == "hit_ma_volume"
                                       else "20260917"))
    monkeypatch.setattr(notify.db, "read_df",
                        lambda sql, params=None: pd.DataFrame())

    with pytest.raises(ValueError, match="hits update"):
        notify.build_co_message("20260918")


def test_build_co_message_collects_all_strategy_hits(monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date",
                        lambda date=None: "20260918")
    monkeypatch.setattr(notify, "list_strategies",
                        lambda: {"ma_volume": object,
                                 "rps_breakout": object})
    monkeypatch.setattr(notify.ingest, "get_watermark",
                        lambda table: "20260918")

    def fake_read(sql, params=None):
        if "hit_ma_volume" in sql:
            return pd.DataFrame({
                "ts_code": ["603936.SH"],
                "name": ["博敏电子"],
                "industry": ["元器件"],
                "raw_close": [21.34],
                "amount": [1068000.0],
            })
        return pd.DataFrame({
            "ts_code": ["603936.SH"],
            "name": ["博敏电子"],
            "industry": ["元器件"],
            "raw_close": [21.34],
            "amount": [1068000.0],
        })

    monkeypatch.setattr(notify.db, "read_df", fake_read)

    message = notify.build_co_message("20260918")

    assert message.title == "【多策略共振】2026-09-18 共 1 只"
    assert message.lines == (
        "1. **博敏电子** 21.34 [元器件] — ma_volume、rps_breakout",)


def test_format_combined_message_lists_window_hits():
    message = notify.format_combined_message(
        "20260918",
        ["20260914", "20260915", "20260916", "20260917", "20260918"],
        _rise_rows(), _other_hits())

    assert message.title == ("【5日复合共振（当日含rise_shrink_pullback）】"
                             "2026-09-18 共 2 只")
    assert message.lines == (
        "窗口：09-14 ~ 09-18（含当日）",
        "1. **博敏电子** 21.34 [元器件] — rps_breakout(09-15、09-16)、"
        "ma_volume(09-18)、turtle_trade(09-18)",
        "2. **键邦股份** 37.86 [化工原料] — turtle_trade(09-15、09-18)",
    )
    assert message.has_hits is True
    assert message.template == "purple"


def test_format_combined_message_without_qualifying_stocks():
    message = notify.format_combined_message(
        "20260918", ["20260914", "20260918"], _rise_rows(),
        _other_hits().iloc[0:0])

    assert message.title == ("【5日复合共振（当日含rise_shrink_pullback）】"
                             "2026-09-18")
    assert message.lines == ("今日无符合股票",)
    assert message.has_hits is False


def test_format_combined_message_without_rise_hits():
    message = notify.format_combined_message(
        "20260918", ["20260914", "20260918"], _rise_rows().iloc[0:0],
        _other_hits())

    assert message.lines == ("今日无符合股票",)


def test_build_combined_message_checks_all_watermarks(monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date",
                        lambda date=None: "20260918")
    monkeypatch.setattr(notify, "list_strategies",
                        lambda: {"ma_volume": object,
                                 "rise_shrink_pullback": object})
    monkeypatch.setattr(
        notify.ingest, "get_watermark",
        lambda table: ("20260918" if table == "hit_rise_shrink_pullback"
                       else "20260917"))

    with pytest.raises(ValueError, match="hits update"):
        notify.build_combined_message("20260918")


def test_build_combined_message_aggregates_other_strategies(monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date",
                        lambda date=None: "20260918")
    monkeypatch.setattr(notify.loader, "open_trade_dates",
                        lambda: ["20260914", "20260915", "20260916",
                                 "20260917", "20260918"])
    monkeypatch.setattr(notify, "list_strategies",
                        lambda: {"ma_volume": object,
                                 "rise_shrink_pullback": object})
    monkeypatch.setattr(notify.ingest, "get_watermark",
                        lambda table: "20260918")

    def fake_read(sql, params=None):
        if "hit_rise_shrink_pullback" in sql:
            return _rise_rows()
        if "hit_ma_volume" in sql:
            return pd.DataFrame({"ts_code": ["603936.SH", "603936.SH"],
                                 "trade_date": ["20260915", "20260918"]})
        return pd.DataFrame(columns=["ts_code", "trade_date"])

    monkeypatch.setattr(notify.db, "read_df", fake_read)

    message = notify.build_combined_message("20260918")

    assert message.title == ("【5日复合共振（当日含rise_shrink_pullback）】"
                             "2026-09-18 共 1 只")
    assert message.lines == (
        "窗口：09-14 ~ 09-18（含当日）",
        "1. **博敏电子** 21.34 [元器件] — ma_volume(09-15、09-18)",
    )


def test_notify_hits_requires_webhook(monkeypatch):
    monkeypatch.setattr(notify, "get_settings",
                        lambda: SimpleNamespace(feishu_webhook_url=None,
                                                feishu_webhook_secret=None))

    with pytest.raises(ValueError, match="FEISHU_WEBHOOK_URL"):
        notify.notify_hits("ma_volume", "20260918")


def test_notify_hits_sends_each_strategy_and_isolates_failures(monkeypatch):
    monkeypatch.setattr(notify, "get_settings",
                        lambda: SimpleNamespace(
                            feishu_webhook_url="https://hook",
                            feishu_webhook_secret="s3cret"))
    message_a = notify.FeishuMessage("标题A", ("行A",), True)
    message_b = notify.FeishuMessage("标题B", ("行B",), True)
    monkeypatch.setattr(notify, "build_messages",
                        lambda strategy, date, include_co=True: {
                            "ma_volume": message_a,
                            "rps_breakout": message_b})
    sent = []

    def fake_send(url, message, secret=None):
        sent.append((url, message, secret))
        if message is message_b:
            raise RuntimeError("boom")

    monkeypatch.setattr(notify, "send_message", fake_send)

    results = notify.notify_hits("all", "20260918")

    assert sent == [("https://hook", message_a, "s3cret"),
                    ("https://hook", message_b, "s3cret")]
    assert results == {"ma_volume": "已发送", "rps_breakout": "失败：boom"}


def test_notify_hits_passes_include_co(monkeypatch):
    captured = {}
    monkeypatch.setattr(notify, "get_settings",
                        lambda: SimpleNamespace(
                            feishu_webhook_url="https://hook",
                            feishu_webhook_secret=None))

    def fake_build(strategy, date, include_co=True):
        captured["include_co"] = include_co
        return {}

    monkeypatch.setattr(notify, "build_messages", fake_build)

    assert notify.notify_hits("all", "20260918", include_co=False) == {}
    assert captured == {"include_co": False}


def test_notify_hits_retries_build_failures(monkeypatch):
    monkeypatch.setattr(notify, "get_settings",
                        lambda: SimpleNamespace(
                            feishu_webhook_url="https://hook",
                            feishu_webhook_secret=None))
    message = notify.FeishuMessage("【今日最终推荐】2026-09-18",
                                   ("今日不出手",), False)
    calls = {"count": 0}

    def flaky_build(date):
        calls["count"] += 1
        if calls["count"] < notify.BUILD_ATTEMPTS:
            raise TimeoutError("db timeout")
        return {"今日最终推荐": message}

    monkeypatch.setattr(notify, "build_default_messages", flaky_build)
    monkeypatch.setattr(notify.time, "sleep", lambda seconds: None)
    sent = []
    monkeypatch.setattr(notify, "send_message",
                        lambda url, m, secret=None: sent.append(m))

    results = notify.notify_hits(date="20260918")

    assert calls["count"] == notify.BUILD_ATTEMPTS
    assert sent == [message]
    assert results == {"今日最终推荐": "已发送"}


def test_notify_hits_raises_after_build_retries_exhausted(monkeypatch):
    monkeypatch.setattr(notify, "get_settings",
                        lambda: SimpleNamespace(
                            feishu_webhook_url="https://hook",
                            feishu_webhook_secret=None))
    calls = {"count": 0}

    def failing_build(strategy, date, include_co=True):
        calls["count"] += 1
        raise TimeoutError("db timeout")

    monkeypatch.setattr(notify, "build_messages", failing_build)
    monkeypatch.setattr(notify.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(notify, "send_message",
                        lambda *args, **kwargs: pytest.fail("不应发送"))

    with pytest.raises(TimeoutError, match="db timeout"):
        notify.notify_hits("ma_volume", "20260918")

    assert calls["count"] == notify.BUILD_ATTEMPTS


def test_build_recommend_message_lists_tiered_picks(monkeypatch):
    primary = (
        _pick("000002.SZ", "股B", "重点", 3,
              (("RPS突破", 1), ("海龟交易", 3), ("均线放量", 5))),
        _pick("000001.SZ", "股A", "重点", 1, (("涨停洗盘", 2),),
              raw_close=10.5, amount=100000.0, industry="行业A"),
    )
    secondary = (
        _pick("000003.SZ", "股C", "备选", 2,
              (("RPS突破", 4), ("海龟交易", 9)),
              raw_close=37.86, amount=200000.0, industry="行业C"),
    )
    monkeypatch.setattr(
        notify.recommend, "build_recommendations",
        lambda date, config=None, ignore_gate=True: _result(primary, secondary))

    message = notify.build_recommend_message("20260918", config=_CFG)

    assert message.title == "【今日最终推荐】2026-09-18 重点 2 · 备选 1"
    assert message.lines == (
        "环境闸门：1/1 个指数站上 20 日均线",
        "• 沪深300 11.00 / MA20 10.05 ↑",
        "【重点】1. **股B** 21.34 [元器件] — RPS突破(1)、海龟交易(3)、均线放量(5)",
        "【重点】2. **股A** 10.50 [行业A] — 涨停洗盘(2)",
        "【备选】3. **股C** 37.86 [行业C] — RPS突破(4)、海龟交易(9)",
        "纪律：T+1 开盘买入，T+2 收盘卖出（最多持有到 T+3）",
    )
    assert message.has_hits is True
    assert message.template == "blue"



def test_build_recommend_message_gate_closed(monkeypatch):
    monkeypatch.setattr(
        notify.recommend, "build_recommendations",
        lambda date, config=None, ignore_gate=True: _result(
            gate_open=False, close=9.9, ma=9.995))

    message = notify.build_recommend_message("20260918", config=_CFG)

    assert message.title == "【今日最终推荐】2026-09-18"
    assert message.lines == (
        "环境闸门：0/1 个指数站上 20 日均线",
        "• 沪深300 9.90 / MA20 9.99 ↓",
        "今日无符合推荐条件的股票",
    )
    assert message.has_hits is False
    assert message.template == "grey"



def test_build_recommend_message_without_picks(monkeypatch):
    monkeypatch.setattr(
        notify.recommend, "build_recommendations",
        lambda date, config=None, ignore_gate=True: _result())

    message = notify.build_recommend_message("20260918", config=_CFG)

    assert message.title == "【今日最终推荐】2026-09-18"
    assert message.lines == (
        "环境闸门：1/1 个指数站上 20 日均线",
        "• 沪深300 11.00 / MA20 10.05 ↑",
        "今日无符合推荐条件的股票",
    )
    assert message.has_hits is False
    assert message.template == "grey"



def test_build_default_messages_includes_separate_live_plan(
        monkeypatch):
    monkeypatch.setattr(notify.loader, "resolve_trade_date",
                        lambda date=None: "20260918")
    recommend_message = notify.FeishuMessage("【今日最终推荐】2026-09-18",
                                             ("今日无符合推荐条件的股票",), False)
    pair_message = notify.FeishuMessage("【趋势跌停+涨停洗盘】2026-09-18",
                                        ("今日无命中",), False)
    shakeout_message = notify.FeishuMessage("【涨停洗盘明细】2026-09-18",
                                            ("今日无命中",), False)
    co_message = notify.FeishuMessage("【多策略共振】2026-09-18",
                                      ("今日无共振",), False)
    monkeypatch.setattr(notify, "build_recommend_message",
                        lambda date, config=None: recommend_message)
    monkeypatch.setattr(notify, "build_pair_message",
                        lambda date: pair_message)
    monkeypatch.setattr(notify, "build_limit_up_shakeout_message",
                        lambda date: shakeout_message)
    live = notify.FeishuMessage("实盘计划", ("无新开仓计划",), False)
    monkeypatch.setattr(notify, "build_live_message", lambda date: live)
    monkeypatch.setattr(notify, "build_co_message",
                        lambda date: co_message)

    messages = notify.build_default_messages("20260918")

    assert list(messages) == [
        "今日最终推荐", "趋势跌停+涨停洗盘", "涨停洗盘明细", "多策略共振", "实盘计划·涨停洗盘"]
    assert messages["实盘计划·涨停洗盘"] is live
    assert messages["今日最终推荐"] is recommend_message
    assert messages["趋势跌停+涨停洗盘"] is pair_message
    assert messages["涨停洗盘明细"] is shakeout_message
    assert messages["多策略共振"] is co_message


def test_notify_hits_default_uses_recommend_and_co(monkeypatch):
    monkeypatch.setattr(notify, "get_settings",
                        lambda: SimpleNamespace(
                            feishu_webhook_url="https://hook",
                            feishu_webhook_secret=None))
    message = notify.FeishuMessage("【今日最终推荐】2026-09-18",
                                   ("今日不出手",), False)
    monkeypatch.setattr(notify, "build_default_messages",
                        lambda date: {"今日最终推荐": message})
    monkeypatch.setattr(
        notify, "build_messages",
        lambda *args, **kwargs: pytest.fail("默认推送不应组装策略卡"))
    sent = []
    monkeypatch.setattr(notify, "send_message",
                        lambda url, m, secret=None: sent.append(m))

    results = notify.notify_hits(date="20260918")


    assert sent == [message]
    assert results == {"今日最终推荐": "已发送"}


def test_format_alert_message_uses_red_header():
    message = notify.format_alert_message("第 1 步 / 5：行情更新失败",
                                          "MySQL 建连超时", "重跑即可")

    payload = notify.feishu_payload(message)

    assert message.title == "【量化任务异常】第 1 步 / 5：行情更新失败"
    assert message.has_hits is False
    assert payload["card"]["header"]["template"] == "red"
    assert "MySQL 建连超时" in "\n".join(message.lines)
    assert "重跑即可" in "\n".join(message.lines)


def test_send_alert_skips_without_webhook(monkeypatch):
    monkeypatch.setattr(notify, "get_settings",
                        lambda: SimpleNamespace(feishu_webhook_url=None,
                                                feishu_webhook_secret=None))
    monkeypatch.setattr(notify, "send_message",
                        lambda *args, **kwargs: pytest.fail("未配置 webhook 时不应发送"))

    assert notify.send_alert("阶段", "原因") is False


def test_send_alert_posts_to_webhook(monkeypatch):
    monkeypatch.setattr(notify, "get_settings",
                        lambda: SimpleNamespace(
                            feishu_webhook_url="https://hook",
                            feishu_webhook_secret="s3cret"))
    sent = []
    monkeypatch.setattr(notify, "send_message",
                        lambda url, message, secret=None: sent.append(
                            (url, message, secret)))

    assert notify.send_alert("阶段", "原因", "处理建议") is True

    assert len(sent) == 1
    url, message, secret = sent[0]
    assert url == "https://hook"
    assert secret == "s3cret"
    assert message.title == "【量化任务异常】阶段"
