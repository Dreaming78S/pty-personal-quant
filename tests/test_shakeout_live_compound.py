"""涨停洗盘实盘 A+B 共享资金复利回测的离线测试。"""
import pandas as pd
import pytest

from quant.engine import shakeout_live as live
from quant.research.shakeout import live as lc
from quant.research.shakeout import live_compound
from quant.research.shakeout.account import Account

DATE = "20261225"
DAYS = ["20261230", "20261231", "20260105", "20260106", "20260107", "20260108"]


def no_break_flags(work, eligible=None, cache_only=True, hf_fallback=True):
    high = pd.to_numeric(work["t_high_raw"], errors="coerce")
    limit = pd.to_numeric(work["t_up_limit"], errors="coerce")
    close = pd.to_numeric(work["t_close_raw"], errors="coerce")
    known = high.gt(0) & limit.gt(0)
    touched = known & high.ge(limit - 1e-6)
    sealed = touched & close.ge(limit - 1e-6)
    result = pd.DataFrame(index=work.index)
    result["t_board_touch"] = touched.astype("boolean").where(known)
    result["t_full_bars"] = 0
    result["t_board_status"] = "未触板"
    result["passed_board_break"] = False
    result["passed_board_intact"] = ~touched | sealed
    return result


def stock(i, **changes):
    return dict(dict(
        hit_date=DATE, buy_date="20261228", ts_code=f"{i:06d}.SZ", name=f"股票{i}",
        t_open_raw=10.5, t_high_raw=10.6, t_low_raw=10.0, t_close_raw=10.2,
        t_up_limit=11.0, volume=150.0, prev_volume=100.0, amount=100000.0,
        turnover_rate=14.9, turnover_rate_f=19.5, factor=1.0, prev_close=10.0, prev_factor=1.0,
        t1_open_raw=10.10, t1_up_limit=11.0,
    ), **changes)


def test_classify_matches_live_card(monkeypatch):
    rows = pd.DataFrame(
        [stock(i, volume=100, amount=50_000) for i in range(4)]
        + [stock(i, volume=400) for i in range(4, 6)]
        + [stock(i, amount=500_000, volume=500) for i in range(6, 11)]
    )
    monkeypatch.setattr(live, "board_break_flags", no_break_flags)
    expected = live.classify(rows, DATE)
    actual = lc.classify_rows(rows, DATE, flags_fn=no_break_flags)
    assert actual.group.tolist() == expected.group.tolist()
    assert actual.group.value_counts().to_dict() == {"A": 3, "超额": 3, "B": 5}
    assert actual[actual.group == "B"].ts_code.tolist() == rows.ts_code[6:].tolist()
    selected = sorted(lc.select_capped(range(6), DATE))
    assert actual.index[actual.group.eq("A")].tolist() == selected
    assert live.classify(rows.iloc[::-1], DATE).equals(expected)
    orders, stats = lc.prepare_live_orders(rows.iloc[::-1], flags_fn=no_break_flags)
    assert stats["a_pool"] == 6 and stats["a_selected"] == 3
    assert orders.loc[orders.group.eq("A"), "ts_code"].tolist() == (
        expected.loc[expected.group.eq("A"), "ts_code"].tolist()
    )
    assert orders.loc[orders.group.eq("A"), "buy_limit_raw"].tolist() == [10.30] * 3
    parts, active, pending = live.sections(DATE, [], rows)
    assert active and not pending
    assert "A 隔夜 3 只" in parts[0] and "B 观察 5 只" in parts[0]
    assert "从 6 只中抽取 3 只" in parts[1]
    for item in expected.loc[expected.group.eq("A")].itertuples():
        assert f"**{item.name}**" in parts[1]


@pytest.mark.parametrize(("changes", "group"), [
    ({"volume": 0, "amount": 50_000}, "排除"),
    ({"volume": 0.01, "amount": 0.01}, "A"),
    ({"volume": 149.99, "amount": 0}, "排除"),
    ({"volume": 149.99, "amount": 199_999.99}, "A"),
    ({"volume": 149.99, "amount": 200_000}, "排除"),
    ({"volume": 150, "amount": 99_999.99}, "B"),
    ({"volume": 150, "amount": 100_000}, "A"),
    ({"volume": 150, "amount": 200_000}, "A"),
    ({"volume": 400, "amount": 499_999.99}, "A"),
    ({"volume": 400, "amount": 500_000}, "B"),
    ({"volume": 400.01}, "B"),
    ({"volume": 500}, "B"),
    ({"volume": 500.01}, "排除"),
    ({"volume": 100, "amount": 50_000, "turnover_rate_f": 22.9999}, "A"),
    ({"volume": 100, "amount": 50_000, "turnover_rate_f": 23}, "排除"),
    ({"volume": 100, "amount": 50_000, "t_low_raw": 9}, "A"),
    ({"volume": 100, "amount": 50_000, "t_high_raw": 11, "t_close_raw": 11}, "排除"),
    ({"volume": 100, "amount": 50_000, "t_up_limit": None}, "待核验"),
    ({"volume": 100, "amount": None}, "待核验"),
    ({"volume": 100, "amount": 50_000, "turnover_rate_f": None}, "待核验"),
    ({"volume": 100, "amount": 200_000, "turnover_rate_f": None}, "排除"),
    ({"volume": 100, "amount": None, "turnover_rate_f": 23}, "排除"),
    ({"volume": 100, "amount": 50_000, "prev_volume": 0}, "待核验"),
])
def test_live_a_volume_and_amount_boundaries(changes, group):
    rows = pd.DataFrame([stock(0, **changes)])
    assert live.classify(rows, DATE).group.tolist() == [group]
    assert lc.classify_rows(rows, DATE).group.tolist() == [group]


def test_free_turnover_replaces_ordinary_rate_and_preserves_b_eligibility():
    rows = pd.DataFrame([
        stock(1, turnover_rate=18, turnover_rate_f="22.9999"),
        stock(2, turnover_rate=5, turnover_rate_f=23),
        stock(3, turnover_rate_f=23.01, t_low_raw=9),
        stock(4, turnover_rate_f=None),
        stock(5, turnover_rate_f=None, amount=500000),
        stock(6, turnover_rate_f=-1),
        stock(7, turnover_rate=None, turnover_rate_f=20),
    ])
    expected = ["A", "B", "排除", "待核验", "B", "待核验", "A"]
    assert live.classify(rows, DATE).group.tolist() == expected
    assert lc.classify_rows(rows, DATE).group.tolist() == expected
    orders, stats = lc.prepare_live_orders(rows)
    assert stats["pending"] == 2
    assert orders.set_index("ts_code").group.to_dict() == {
        "000001.SZ": "A", "000002.SZ": "B", "000005.SZ": "B", "000007.SZ": "A",
    }
    assert orders.set_index("ts_code").loc["000001.SZ", "turnover_rate_f"] == 22.9999


def test_b_combined_exclusion_precedes_board_check_and_draw():
    rows = pd.DataFrame([
        stock(1, volume=400, turnover_rate_f=30),
        stock(2, volume=400.01, turnover_rate_f=30, turnover_rate=2, t_high_raw=11),
        stock(3, volume=500, turnover_rate_f="29.9999", turnover_rate=40),
        stock(4, volume=500, turnover_rate_f=30),
        stock(5, volume=450, turnover_rate_f=None),
        stock(6, volume=450, turnover_rate_f=-1),
        stock(7, volume=450, turnover_rate_f=float("inf")),
        stock(8, volume=450, turnover_rate_f=None, t_low_raw=9),
        stock(9, volume=400, turnover_rate_f=None, amount=500000),
        stock(10, volume=400, turnover_rate_f=22),
    ])
    expected = ["B", "排除", "B", "排除", "待核验", "待核验", "待核验", "排除", "B", "A"]
    assert live.classify(rows, DATE).group.tolist() == expected
    assert lc.classify_rows(rows, DATE).group.tolist() == expected

    def flags(work, eligible, **kwargs):
        assert work.loc[eligible, "ts_code"].tolist() == [
            "000001.SZ", "000003.SZ", "000009.SZ", "000010.SZ"]
        return no_break_flags(work, eligible, **kwargs)

    orders, stats = lc.prepare_live_orders(rows, flags_fn=flags)
    assert stats["pending"] == 3
    assert stats["b_pool"] == stats["b_gap_passed"] == stats["b_selected"] == 3
    assert orders.loc[orders.group.eq("B"), "ts_code"].tolist() == [
        "000001.SZ", "000003.SZ", "000009.SZ"]


def test_b_gap_inclusive_and_capped_by_seed():
    rows = []
    for i, open_raw in enumerate([9.55, 9.92, 9.50, 10.0, 9.80, 9.70, 9.90]):
        rows.append(stock(i, amount=500000, t_close_raw=10.0, prev_close=10.0,
                          t1_open_raw=open_raw))
    orders, stats = lc.prepare_live_orders(
        pd.DataFrame(rows), flags_fn=no_break_flags, cache_only=True)
    assert stats["b_pool"] == 7 and stats["b_gap_passed"] == 5
    assert stats["b_selected"] == 3
    assert orders.group.tolist() == ["B", "B", "B"]
    assert orders.ts_code.is_unique


def test_order_limits_for_a_and_b_rounding():
    a = stock(1, t1_open_raw=10.05, t1_up_limit=11.0)
    b1 = stock(2, amount=500000, t_close_raw=13.5, prev_close=13.2, t_low_raw=13.3,
               t1_open_raw=13.29, t1_up_limit=13.35)
    b2 = stock(3, amount=500000, t_close_raw=13.5, prev_close=13.2, t_low_raw=13.3,
               t1_open_raw=13.29, t1_up_limit=20.0)
    orders, stats = lc.prepare_live_orders(
        pd.DataFrame([a, b1, b2]), flags_fn=no_break_flags, cache_only=True)
    by_code = orders.set_index("ts_code")
    assert by_code.loc["000001.SZ", "group"] == "A"
    assert by_code.loc["000001.SZ", "buy_limit_raw"] == pytest.approx(10.30)
    assert lc.a_limit_price(13.29) == 13.42
    assert lc.a_limit_price(13.29, 13.40) == 13.40
    assert pd.isna(lc.a_limit_price(13.29, float("nan")))
    assert by_code.loc["000002.SZ", "buy_limit_raw"] == pytest.approx(13.35)
    assert by_code.loc["000003.SZ", "buy_limit_raw"] == pytest.approx(13.42)
    assert lc.b_limit_price(13.29, 13.35) == pytest.approx(13.35)
    assert lc.round_target(10.01) == pytest.approx(10.43)
    assert lc.round_target(10.00) == pytest.approx(10.41)


def prices_for(codes, days, open_prices=None, close_prices=None, highs=None,
               lows=None, down_limits=None, ups=None, suspended=None, factors=None):
    rows = []
    for code in codes:
        for i, day in enumerate(days):
            op = (open_prices or {}).get((code, day), 10.0)
            cl = (close_prices or {}).get((code, day), op)
            hi = (highs or {}).get((code, day), max(op, cl))
            lo = (lows or {}).get((code, day), min(op, cl))
            dl = (down_limits or {}).get((code, day), 9.0)
            ul = (ups or {}).get((code, day), 11.0)
            af = (factors or {}).get((code, day), 1.0)
            rows.append(dict(ts_code=code, trade_date=day, open=op, high=hi, low=lo,
                             close=cl, up_limit=ul, down_limit=dl, adj_factor=af,
                             suspended=bool((suspended or {}).get((code, day), False))))
    return pd.DataFrame(rows)


def order(code, group="A", buy_day=0, limit=11.0, **changes):
    return dict(dict(
        hit_date="20261229", buy_date=DAYS[buy_day], ts_code=code, name=code,
        group=group, buy_limit_raw=limit, entry_gap=-0.02, volume_ratio=2.0,
        amount_yi=2.0, turnover_rate=5.0, t_board_status="未触板"), **changes)


def free(**kwargs):
    return Account(commission=0.0, min_commission=0.0, transfer=0.0, stamp=0.0, **kwargs)


def test_limit_order_reserves_at_limit_but_fills_at_open():
    prices = prices_for(["000001.SZ"], DAYS[:2], open_prices={("000001.SZ", DAYS[0]): 10.0},
                        close_prices={("000001.SZ", DAYS[0]): 10.0})
    daily, trades, skipped = lc.simulate_live(
        DAYS[:2], pd.DataFrame([order("000001.SZ", limit=11.0)]), prices,
        free(capital=200_000.0, ratio=0.15))
    assert trades.股数.tolist() == [2700]  # 30000 / (11*100) 向下取整
    assert trades.成交价.tolist() == [10.0]
    assert trades.委托限价.tolist() == [11.0]
    assert daily.现金.iloc[0] == pytest.approx(173000.0)
    assert skipped.empty


def test_a_uses_cash_before_b_even_if_b_sorts_first():
    prices = prices_for(["000001.SZ", "000002.SZ"], DAYS[:1])
    prices.loc[prices.ts_code == "000002.SZ", ["open", "high", "low", "close"]] = 20.0
    orders = pd.DataFrame([
        order("000002.SZ", group="B", limit=21.0),
        order("000001.SZ", group="A", limit=11.0),
    ])
    daily, trades, skipped = lc.simulate_live(
        DAYS[:1], orders, prices, free(capital=40000.0, ratio=0.75))
    assert trades["组别"].tolist() == ["A", "B"]
    assert trades.股数.tolist() == [2700, 600]
    assert daily.现金.iloc[0] == pytest.approx(1000.0)
    assert skipped.empty


def test_a_overnight_limit_uses_signal_close_and_does_not_wait_for_pullback():
    rows = pd.DataFrame([
        stock(1, buy_date=DAYS[0], t1_open_raw=10.30, volume=100, amount=50_000),
        stock(2, buy_date=DAYS[0], t1_open_raw=10.31, volume=100, amount=50_000),
    ])
    orders, stats = lc.prepare_live_orders(rows, flags_fn=no_break_flags)
    assert stats["a_selected"] == 2 and stats["b_selected"] == 0
    assert orders.buy_limit_raw.tolist() == [10.30, 10.30]
    prices = prices_for(orders.ts_code, DAYS[:1],
                        open_prices={(v.ts_code, DAYS[0]): v.t1_open_raw
                                     for v in rows.itertuples()},
                        lows={("000002.SZ", DAYS[0]): 10.20})
    _, trades, skipped = lc.simulate_live(
        DAYS[:1], orders, prices, free(slippage=0.001))
    assert trades.成交价.tolist() == [10.30]
    assert trades["T日自由流通换手率"].tolist() == [19.5]
    assert trades["T日换手率"].tolist() == [14.9]
    assert skipped.原因.tolist() == ["开盘价高于委托限价"]


def test_open_at_limit_is_allowed_for_a():
    prices = prices_for(["000001.SZ"], DAYS[:1],
                        open_prices={("000001.SZ", DAYS[0]): 11.0},
                        close_prices={("000001.SZ", DAYS[0]): 11.0})
    daily, trades, skipped = lc.simulate_live(
        DAYS[:1], pd.DataFrame([order("000001.SZ", limit=11.0)]), prices, free())
    assert trades.成交价.tolist() == [11.0]
    assert skipped.empty


def test_held_stock_is_not_added_again():
    prices = prices_for(["000001.SZ"], DAYS[:3])
    orders = pd.DataFrame([
        order("000001.SZ", group="A", buy_day=0),
        order("000001.SZ", group="B", buy_day=1, limit=10.5),
    ])
    _, trades, skipped = lc.simulate_live(DAYS[:3], orders, prices, free())
    assert len(trades) == 1
    assert skipped.原因.tolist() == ["已持有"]


def test_target_rounded_up_and_intraday_touch():
    prices = prices_for(["000001.SZ"], DAYS[:4], open_prices={
        ("000001.SZ", DAYS[0]): 10.01, ("000001.SZ", DAYS[1]): 10.42,
        ("000001.SZ", DAYS[2]): 10.42, ("000001.SZ", DAYS[3]): 10.42,
    }, close_prices={
        ("000001.SZ", DAYS[0]): 10.0, ("000001.SZ", DAYS[1]): 10.2,
        ("000001.SZ", DAYS[2]): 10.3, ("000001.SZ", DAYS[3]): 10.2,
    }, highs={
        ("000001.SZ", DAYS[1]): 10.42, ("000001.SZ", DAYS[2]): 10.43,
        ("000001.SZ", DAYS[3]): 10.5,
    })
    _, trades, _ = lc.simulate_live(
        DAYS[:4], pd.DataFrame([order("000001.SZ")]), prices, free())
    assert trades.止盈目标价.tolist() == pytest.approx([10.43])
    assert trades.卖出日.tolist() == [DAYS[2]]
    assert trades.卖出方式.tolist() == ["T+3 盘中"]
    assert trades.卖出价.tolist() == pytest.approx([10.43])


def test_corporate_action_adjusts_target_and_execution_price():
    code = "000001.SZ"
    factors = {(code, DAYS[0]): 1.0, (code, DAYS[1]): 2.0, (code, DAYS[2]): 2.0}
    prices = prices_for([code], DAYS[:3],
                        open_prices={(code, DAYS[0]): 10.0, (code, DAYS[1]): 5.0,
                                     (code, DAYS[2]): 5.0},
                        close_prices={(code, DAYS[0]): 10.0, (code, DAYS[1]): 5.0,
                                      (code, DAYS[2]): 5.21},
                        highs={(code, DAYS[0]): 10.0, (code, DAYS[1]): 5.0,
                               (code, DAYS[2]): 5.21},
                        lows={(code, DAYS[0]): 10.0, (code, DAYS[1]): 5.0,
                              (code, DAYS[2]): 5.0},
                        down_limits={(code, d): 4.5 for d in DAYS[:3]},
                        factors=factors)
    _, trades, _ = lc.simulate_live(
        DAYS[:3], pd.DataFrame([order(code)]), prices, free())
    assert lc.target_price_for_day(10.41, 2.0) == pytest.approx(5.21)
    assert trades.止盈目标价.tolist() == pytest.approx([10.41])
    assert trades.买入复权因子.tolist() == pytest.approx([1.0])
    assert trades.卖出复权因子.tolist() == pytest.approx([2.0])
    assert trades.卖出价.tolist() == pytest.approx([5.21])
    assert trades.复权卖出价.tolist() == pytest.approx([10.42])
    assert trades.卖出方式.tolist() == ["T+3 盘中"]
    assert trades.净收益率.tolist() == pytest.approx([0.042])


def test_corporate_action_avoids_false_big_loss_on_mark_and_close():
    code = "000001.SZ"
    prices = prices_for(
        [code], DAYS[:4],
        open_prices={(code, DAYS[0]): 10.0, (code, DAYS[1]): 5.0,
                     (code, DAYS[2]): 5.0, (code, DAYS[3]): 5.05},
        close_prices={(code, DAYS[0]): 10.0, (code, DAYS[1]): 5.0,
                      (code, DAYS[2]): 5.0, (code, DAYS[3]): 5.05},
        highs={(code, DAYS[0]): 10.0, (code, DAYS[1]): 5.0,
               (code, DAYS[2]): 5.0, (code, DAYS[3]): 5.05},
        lows={(code, DAYS[0]): 10.0, (code, DAYS[1]): 5.0,
              (code, DAYS[2]): 5.0, (code, DAYS[3]): 5.0},
        down_limits={(code, d): 4.5 for d in DAYS[:4]},
        factors={(code, DAYS[0]): 1.0, (code, DAYS[1]): 2.0,
                 (code, DAYS[2]): 2.0, (code, DAYS[3]): 2.0})
    daily, trades, _ = lc.simulate_live(
        DAYS[:4], pd.DataFrame([order(code)]), prices, free(capital=200_000.0, ratio=0.15))
    assert daily.净资产.iloc[1] == pytest.approx(200000.0)
    assert daily.净资产.iloc[2] == pytest.approx(200000.0)
    assert trades.卖出方式.tolist() == ["T+4 收盘"]
    assert trades.卖出价.tolist() == pytest.approx([5.05])
    assert trades.复权卖出价.tolist() == pytest.approx([10.10])
    assert trades.净收益率.tolist() == pytest.approx([0.01])


def test_open_above_target_sells_at_open_and_t4_close():
    # T+2 开盘超过目标价，按开盘价卖出。
    prices = prices_for(["000001.SZ"], DAYS[:3], open_prices={
        ("000001.SZ", DAYS[0]): 10.0, ("000001.SZ", DAYS[1]): 10.5},
        close_prices={("000001.SZ", DAYS[0]): 10.0, ("000001.SZ", DAYS[1]): 10.5})
    _, trades, _ = lc.simulate_live(
        DAYS[:3], pd.DataFrame([order("000001.SZ")]), prices, free())
    assert trades.卖出方式.tolist() == ["T+2 开盘"]
    assert trades.卖出价.tolist() == pytest.approx([10.5])
    # 未触及目标，T+4 收盘卖出。
    prices = prices_for(["000001.SZ"], DAYS[:5], open_prices={
        ("000001.SZ", DAYS[0]): 10.0, ("000001.SZ", DAYS[4]): 9.5},
        close_prices={
            ("000001.SZ", DAYS[0]): 10.0, ("000001.SZ", DAYS[1]): 9.8,
            ("000001.SZ", DAYS[2]): 9.7, ("000001.SZ", DAYS[3]): 9.6,
            ("000001.SZ", DAYS[4]): 9.5},
        highs={
            ("000001.SZ", DAYS[0]): 10.0, ("000001.SZ", DAYS[1]): 9.9,
            ("000001.SZ", DAYS[2]): 9.8, ("000001.SZ", DAYS[3]): 9.7,
            ("000001.SZ", DAYS[4]): 9.6})
    _, trades, _ = lc.simulate_live(
        DAYS[:5], pd.DataFrame([order("000001.SZ")]), prices, free())
    assert trades.卖出日.tolist() == [DAYS[3]]
    assert trades.卖出方式.tolist() == ["T+4 收盘"]
    assert trades.卖出价.tolist() == pytest.approx([9.6])


def test_limit_down_and_suspension_defer_to_sellable_open():
    code = "000001.SZ"
    prices = prices_for([code], DAYS[:6], open_prices={
        (code, DAYS[0]): 10.0, (code, DAYS[1]): 9.8, (code, DAYS[2]): 9.5,
        (code, DAYS[3]): 9.1, (code, DAYS[4]): 9.0, (code, DAYS[5]): 9.2},
        close_prices={
            (code, DAYS[0]): 10.0, (code, DAYS[1]): 9.8, (code, DAYS[2]): 9.5,
            (code, DAYS[3]): 9.0, (code, DAYS[4]): 9.0, (code, DAYS[5]): 9.2},
        highs={
            (code, DAYS[0]): 10.0, (code, DAYS[1]): 9.9, (code, DAYS[2]): 9.6,
            (code, DAYS[3]): 9.3, (code, DAYS[4]): 9.1, (code, DAYS[5]): 9.3},
        down_limits={(code, d): 9.0 for d in DAYS[:6]})
    _, trades, _ = lc.simulate_live(
        DAYS[:6], pd.DataFrame([order(code)]), prices, free())
    assert trades.卖出日.tolist() == [DAYS[5]]
    assert trades.卖出方式.tolist() == ["顺延2日开盘"]
    assert trades.卖出价.tolist() == pytest.approx([9.2])

    # 停牌日不可交易，下一可卖日开盘继续尝试卖出。
    suspended = prices_for([code], DAYS[:5],
        open_prices={(code, DAYS[0]): 10.0, (code, DAYS[4]): 9.6},
        close_prices={(code, DAYS[0]): 10.0, (code, DAYS[1]): 9.9,
                      (code, DAYS[2]): 9.8, (code, DAYS[4]): 9.6},
        highs={(code, DAYS[0]): 10.0, (code, DAYS[1]): 9.95,
               (code, DAYS[2]): 9.85, (code, DAYS[4]): 9.7},
        lows={(code, DAYS[0]): 10.0, (code, DAYS[1]): 9.85,
              (code, DAYS[2]): 9.75, (code, DAYS[4]): 9.5},
        suspended={(code, DAYS[1]): True, (code, DAYS[2]): True,
                   (code, DAYS[3]): True})
    _, trades, skipped = lc.simulate_live(
        DAYS[:5], pd.DataFrame([order(code)]), suspended, free())
    assert trades.卖出日.tolist() == [DAYS[4]]
    assert trades.卖出方式.tolist() == ["顺延1日开盘"]
    assert skipped.empty


def test_empty_orders_preserves_capital_and_columns():
    daily, trades, skipped = lc.simulate_live(
        DAYS[:3], pd.DataFrame(), pd.DataFrame(), Account(capital=200_000.0))
    assert daily.净资产.eq(200000.0).all()
    assert trades.empty and "净盈亏" in trades.columns
    assert skipped.empty and "原因" in skipped.columns


def test_report_describes_both_a_volume_bands(capsys):
    dates = DAYS[:1]
    account = free()
    daily, trades, skipped = lc.simulate_live(dates, pd.DataFrame(), pd.DataFrame(), account)
    live_compound.render_report(live_compound.parse_args(["--no-report"]), account, dates, {},
                                daily, trades, skipped, pd.DataFrame(), pd.DataFrame())
    report = capsys.readouterr().out
    assert "0 < 量比 < 1.5" in report and "含不足 1 亿" in report
    assert "1.5 ≤ 量比 ≤ 4" in report and "[1,5) 亿" in report
    assert "两档共用名额" in report and "每组每日最多 3 只" in report


def test_write_charts_creates_all_figures(tmp_path):
    from quant.research.shakeout.account import yearly_summary
    from quant.research.shakeout.charts import write_charts

    prices = prices_for(["000001.SZ"], DAYS[:4])
    daily, trades, _ = lc.simulate_live(
        DAYS[:4], pd.DataFrame([order("000001.SZ")]), prices, free())
    yearly = yearly_summary(daily, 200000.0)
    groups = lc.group_summary(trades)
    paths = write_charts(daily, trades, yearly, groups, tmp_path, 200000.0)
    assert len(paths) == 7
    assert all(path.exists() and path.stat().st_size > 0 for path in paths)


def test_period_summary_win_rate_and_big_loss():
    trades = pd.DataFrame([
        {"买入日": "20240102", "卖出日": "20240105", "净盈亏": 100.0, "净收益率": 0.041},
        {"买入日": "20240115", "卖出日": "20240118", "净盈亏": -600.0, "净收益率": -0.05},
        {"买入日": "20240328", "卖出日": "20240329", "净盈亏": -100.0, "净收益率": -0.03},
        {"买入日": "20240401", "卖出日": "20240403", "净盈亏": 200.0, "净收益率": 0.04},
        {"买入日": "20240402", "卖出日": None, "净盈亏": 50.0, "净收益率": 0.01},
        {"买入日": "20241231", "卖出日": "20250102", "净盈亏": 80.0, "净收益率": 0.03},
    ])
    yearly = lc.period_summary(trades, "year").set_index("期间")
    row = yearly.loc["2024"]
    assert row["买入笔数"] == 6 and row["平仓笔数"] == 5
    assert row["胜率"] == pytest.approx(3 / 5)
    assert row["大亏笔数"] == 1 and row["大亏率"] == pytest.approx(1 / 5)
    assert row["最大单笔亏损"] == pytest.approx(-0.05)
    assert row["最大亏损额"] == pytest.approx(-600.0)
    assert row["已实现盈亏"] == pytest.approx(-320.0)
    assert row["平均净收益率"] == pytest.approx((0.041 - 0.05 - 0.03 + 0.04 + 0.03) / 5)

    quarterly = lc.period_summary(trades, "quarter").set_index("期间")
    assert list(quarterly.index) == ["2024Q1", "2024Q2", "2024Q4"]
    q1 = quarterly.loc["2024Q1"]
    assert q1["买入笔数"] == 3 and q1["平仓笔数"] == 3
    assert q1["胜率"] == pytest.approx(1 / 3)
    assert q1["大亏笔数"] == 1 and q1["大亏率"] == pytest.approx(1 / 3)
    q2 = quarterly.loc["2024Q2"]
    assert q2["买入笔数"] == 2 and q2["平仓笔数"] == 1
    assert q2["最大单笔亏损"] == 0.0 and q2["最大亏损额"] == 0.0

    monthly = lc.period_summary(trades, "month").set_index("期间")
    jan = monthly.loc["2024-01"]
    assert jan["买入笔数"] == 2 and jan["平仓笔数"] == 2
    assert jan["胜率"] == pytest.approx(0.5)
    assert jan["大亏笔数"] == 1 and jan["大亏率"] == pytest.approx(0.5)
    assert monthly.loc["2024-04", "买入笔数"] == 2

    strict = lc.period_summary(trades, "year", big_loss_threshold=-0.10).set_index("期间")
    assert strict.loc["2024", "大亏笔数"] == 0

    md = lc.period_markdown(yearly.reset_index(), "年份")
    assert ("| 年份 | 买入笔数 | 平仓笔数 | 胜率 | 大亏笔数 | 大亏率 | "
            "最大单笔亏损 | 最大亏损额 | 已实现盈亏 | 平均净收益率 |") in md
    assert "| 2024 | 6 | 5 | 60.00% | 1 | 20.00% | -5.00% | -600.00 | -320.00 | +0.62% |" in md


def test_period_summary_empty_only_open_and_invalid_freq():
    empty = lc.period_summary(pd.DataFrame(), "year")
    assert empty.empty and list(empty.columns) == lc.PERIOD_COLUMNS
    only_open = lc.period_summary(pd.DataFrame([
        {"买入日": "20240402", "卖出日": None, "净盈亏": 50.0, "净收益率": 0.01},
    ]), "year").set_index("期间")
    row = only_open.loc["2024"]
    assert row["买入笔数"] == 1 and row["平仓笔数"] == 0
    assert pd.isna(row["胜率"]) and row["大亏笔数"] == 0 and pd.isna(row["大亏率"])
    with pytest.raises(ValueError):
        lc.period_summary(pd.DataFrame([
            {"买入日": "20240102", "卖出日": "20240103", "净盈亏": 1.0, "净收益率": 0.01},
        ]), "week")


def test_script_defaults():
    args = live_compound.parse_args([])
    assert args.start == "20180101"
    assert args.capital == 200000.0
    assert args.ratio == 0.15
    assert args.big_loss == -0.05
    assert live_compound.parse_args(["--big-loss=-0.1"]).big_loss == -0.1
