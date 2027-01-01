import json

import pandas as pd
import pytest

from quant.research.shakeout import returns as cash


@pytest.mark.parametrize("flag", ["--amount-range", "--turnover-range"])
@pytest.mark.parametrize("values", [["5", "1"], ["2", "2"], ["nan"], ["-1"], ["1", "2", "3"]])
def test_invalid_signal_range(flag, values):
    with pytest.raises(SystemExit):
        cash.parse_args([flag, *values])


def test_unlimited_and_one_sided_ranges():
    args = cash.parse_args(["--amount-range", "1", "--turnover-range", "0", "15"])
    assert args.amount_range == (1, None)
    assert args.turnover_range == (None, 15)
    values = pd.Series([None, .99, 1, 14.999, 15])
    assert cash.signal_in_range(values, args.amount_range).tolist() == [False, False, True, True, True]
    assert cash.signal_in_range(values, args.turnover_range).tolist() == [False, True, True, True, False]
    assert cash.signal_in_range(values, (None, None)).all()
    assert cash.volume_ratio_in_range(pd.Series([4.]), (1.5, 4.)).all()


def test_signal_filters_and_report(monkeypatch, tmp_path):
    # 固定本测试的参数，允许个人回测随时修改脚本顶部默认值。
    monkeypatch.setattr(cash, "DEFAULT_AMOUNT_RANGE", (None, None))
    monkeypatch.setattr(cash, "DEFAULT_TURNOVER_RANGE", (None, None))
    monkeypatch.setattr(cash, "DEFAULT_EXCLUDE_SIGNAL_DAYS", {"daily_single_max_limit": 0})
    dates = pd.bdate_range("2026-11-02", periods=7).strftime("%Y%m%d").tolist()
    inputs = [(100000, "22.9999"), (500000, "10"), (200000, "23"),
              (None, "8"), (120000, None), (99999, "1"), (200000, "-1")]
    codes = [f"{i:06d}.SZ" for i in range(1, len(inputs) + 1)]
    hits = pd.DataFrame(dict(ts_code=codes, trade_date=dates[2], name="样本", industry="测试"))
    rows = []
    for code, (amount, turnover) in zip(codes, inputs):
        for day in dates:
            signal = day == dates[2]
            rows.append(dict(
                ts_code=code, trade_date=day, open=10.3 if signal else 10.,
                high=10.5, low=10., close=10.2 if signal else 10., pre_close=10.,
                amount=amount if signal else 900000, turnover_rate="18" if code == codes[0] else "8",
                turnover_rate_f=turnover if signal else "50",
                vol=200 if signal else 100, adj_factor=1., down_limit=9., up_limit=11., circ_mv=1e5,
            ))

    def read_df(sql, params=None):
        if "FROM hit_limit_up_shakeout" in sql:
            return hits
        if "FROM trade_cal" in sql:
            return pd.DataFrame({"cal_date": dates})
        assert "b.turnover_rate_f" in sql
        return pd.DataFrame(rows)

    monkeypatch.setattr(cash.db, "read_df", read_df)
    args = [
        "--start", dates[2], "--end", dates[2], "--report", "--output-dir", str(tmp_path),
        "--gap", "0", "0.11", "--close-chg", "0", "0.11", "--entry-gap", "-0.045", "-0.008",
        "--volume-ratio-range", "1.5", "--board-break-mode", "any", "--low-break-mode", "any",
        "--delta", "0", "--sell-n", "4", "--n-days-rise", "unlimited",
    ]
    cash.main(args, output_prefix="baseline")
    baseline = next(tmp_path.glob("baseline_*/cash_trades.csv"))
    assert len(pd.read_csv(baseline)) == len(inputs)
    cash.main([*args, "--amount-range", "1", "5", "--turnover-range", "0", "23"])
    folder = next(tmp_path.glob("limitup_shakeout_returns_*"))
    trades = pd.read_csv(folder / "cash_trades.csv")
    assert trades["股票代码"].tolist() == [codes[0]]
    assert trades["命中日成交额(亿元)"].tolist() == [1.]
    assert trades["命中日换手率(%)"].tolist() == [18.]
    assert trades["命中日自由流通换手率(%)"].tolist() == [22.9999]
    meta = json.loads((folder / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["amount_range"] == [1., 5.]
    assert meta["turnover_range"] == [None, 23.]
    assert meta["turnover_field"] == "daily_basic.turnover_rate_f"
    assert meta["big_loss_pct"] == 8.0
    assert (folder / "cash_period_stats.csv").exists()
    report = (folder / "report.md").read_text(encoding="utf-8")
    assert "[1, 5)" in report and "命中日自由流通换手率（%）：`< 23`" in report
    assert "## 盈亏比与大亏率" in report
    assert "### 按年" in report and "### 按季度" in report and "### 按月" in report


def test_big_loss_pct_cli_and_period_stats():
    assert cash.parse_args(["--big-loss-pct", "5"]).big_loss_pct == 5.0
    with pytest.raises(SystemExit):
        cash.parse_args(["--big-loss-pct", "0"])

    trades = pd.DataFrame({
        "hit_date": ["20240102", "20240115", "20240328", "20240402", "20240701"],
        "net_return": [0.041, -0.05, -0.03, -0.10, 0.04],
    })
    stats = cash.trade_period_stats(trades, 8.0)
    overall = stats["全部"].iloc[0]
    assert overall["样本数"] == 5
    assert overall["盈亏比"] == pytest.approx((0.041 + 0.04) / 2 / 0.06)
    assert overall["大亏笔数"] == 1
    assert overall["大亏率"] == pytest.approx(1 / 5)

    quarterly = stats["按季度"].set_index("期间")
    assert quarterly.loc["2024Q1", "样本数"] == 3
    assert quarterly.loc["2024Q1", "大亏笔数"] == 0
    assert quarterly.loc["2024Q2", "大亏率"] == pytest.approx(1.0)
    monthly = stats["按月"].set_index("期间")
    assert monthly.loc["2024-01", "样本数"] == 2
    assert stats["按年"].set_index("期间").loc["2024", "大亏笔数"] == 1

    strict = cash.trade_period_stats(trades, 5.0)["全部"].iloc[0]
    assert strict["大亏笔数"] == 2 and strict["大亏率"] == pytest.approx(2 / 5)
    assert cash.format_period_stats(stats["全部"]).iloc[0]["盈亏比"] == "0.68"
