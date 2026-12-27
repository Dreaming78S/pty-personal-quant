"""涨停洗盘复利账户，离线构造逐日行情。"""
import pandas as pd
import pytest

from quant.research.shakeout_compound import Account, simulate, yearly_summary


DAYS = ["20251230", "20251231", "20260105", "20260106"]


def order(code, i=0, exit_day=None, **kwargs):
    return dict(dict(ts_code=code, name=code, hit_date="20251229", t1_date=DAYS[i],
                     buy_price_raw=10., buy_filled=True, exit_threshold=.1,
                     exit_date=exit_day, sell_limit_down=False, exit_type="止盈",
                     exit_price_raw=11.), **kwargs)


def run(orders, closes=(10., 11., 10., 10.), account=None, **kwargs):
    bars = pd.DataFrame([
        dict(ts_code=code, trade_date=d, close=p, open=p, up_limit=330., down_limit=9.)
        for code in {o["ts_code"] for o in orders} for d, p in zip(DAYS, closes)
    ])
    return simulate(DAYS[:len(closes)], pd.DataFrame(orders), bars, account or Account(),
                    sell_n=2, **kwargs)


def free(**kwargs):
    return Account(commission=0., min_commission=0., transfer=0., stamp=0., **kwargs)


def test_lots_fee_and_unrealized():
    daily, trades, skipped = run([order("A"), order("B", buy_price_raw=300.)], (10.5,))
    assert trades.股数.tolist() == [2900]
    assert trades.买入总成本.iloc[0] == pytest.approx(29005.29)
    assert daily.净资产.iloc[0] == pytest.approx(200000 + 1450 - 5.29)
    assert skipped.原因.tolist() == ["预算不足一手"]


def test_compounding_daily_mark_and_sale():
    orders = [order("A", exit_day=DAYS[1]), order("B", 1), order("C", 2)]
    daily, trades, _ = run(orders, (9., 11., 10.), free())
    assert trades.每笔预算.tolist() == [30000., 29550., 30885.]
    assert daily.净资产.tolist() == [197000., 205900., 203000.]
    yearly = yearly_summary(daily, 200000.)
    assert yearly.期初资产.tolist() == [200000., 205900.]
    assert yearly.年内最大回撤.iloc[0] == pytest.approx(-.015)


def test_no_borrowing_or_same_day_reuse():
    orders = [order("A", exit_day=DAYS[1]), order("B", 1), order("C", 1), order("D", 2)]
    daily, trades, skips = run(orders, account=free(capital=10000, ratio=.7))
    assert trades.股数.tolist() == [700, 300, 700]
    assert skips.股票代码.tolist() == ["C"]
    assert daily.现金.min() >= 0
    assert daily.现金.iloc[1] == 7700


def test_deferred_sale_and_unfilled_order():
    orders = [order("A", exit_day=DAYS[1], sell_limit_down=True), order("B", buy_filled=False)]
    daily, trades, skipped = run(orders, (10., 9., 9., 10.), free())
    assert daily.持仓数.tolist() == [1, 1, 1, 0]
    assert trades.卖出日.tolist() == [DAYS[-1]]
    assert skipped.原因.tolist() == ["限价未成交"]
    daily, trades, _ = run(orders, (10., 9., 9., 10.), free(), max_delay_days=1)
    assert trades.卖出方式.tolist() == ["超期持仓"]
    assert daily.现金.iloc[-1] == 170000.


def test_round_trip_costs():
    _, trades, _ = run([order("A", exit_day=DAYS[1])], account=Account(slippage=.001))
    paid, received = 2900 * 10.01, 2900 * 11 * .999
    expected = received * (1 - .00051) - 5 - paid * 1.00001 - 5
    assert trades.净盈亏.iloc[0] == pytest.approx(expected)


@pytest.mark.parametrize("ratio", [0, -1, 1.1, float("nan")])
def test_invalid_ratio(ratio):
    with pytest.raises(ValueError):
        Account(ratio=ratio)


def test_no_entries_preserves_capital_and_report_columns():
    daily, trades, skipped = run([])
    assert daily.净资产.eq(200000.).all()
    assert trades.empty and "卖出日" in trades and "净盈亏" in trades
    assert skipped.empty


def test_same_budget_no_duplicate_position():
    daily, trades, skips = run([order("B"), order("A"), order("A", 1)], (11., 11.))
    assert trades.每笔预算.tolist() == [30000., 30000.]
    assert skips.原因.tolist() == ["已持有"]
    assert daily.持仓数.tolist() == [2, 2]


def test_unfilled_limit_order_reserves_cash_until_close():
    _, trades, skipped = run([order("A", buy_filled=False), order("B")],
                             (10.,), free(capital=10000, ratio=.7))
    assert trades.股数.tolist() == [300]
    assert skipped.原因.tolist() == ["限价未成交"]
