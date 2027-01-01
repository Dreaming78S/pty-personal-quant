"""涨停洗盘实盘策略（A+B 共享资金）复利回测脚本。

规则见仓库根目录《当前实盘策略.md》：
- 初始资金 20 万元，每笔预算 = 前一交易日收盘总资产 × 15%；
- A 组隔夜，两档合计最多 3 只，均须未触板、自由流通换手率 <23%，收盘价上浮 1% 限价。
  0 < 量比 < 1.5 时 0 < 成交额 < 2 亿（含不足 1 亿），1.5 ≤ 量比 ≤ 4 时成交额 [1,5) 亿。
- B 组观察：A 池外，量比 1.5~5、未刺破前收、未炸板、T+1 低开 0.8%~4.5%。
  信号日量比 >4 且自由流通换手率 ≥30% 时排除。
- 每组每日最多 3 只（种子 999 固定随机抽取），先 A 后 B，共享现金；
- 止盈 +4.1%（按实际买入价向上取到分），T+2~T+4 执行，T+4 尾盘卖出；
  跌停或停牌顺延，下一可交易日开盘继续尝试卖出。

用法：
    uv run python -m quant.research.shakeout live
    uv run python -m quant.research.shakeout live --fetch-board
    uv run python -m quant.research.shakeout live --start 2024-01-01 --end latest
    uv run python -m quant.research.shakeout live --capital 200000 --ratio 0.15
    uv run python src/quant/research/shakeout/live_compound.py  # 直接运行本文件
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from math import isfinite
from pathlib import Path

import numpy as np
import pandas as pd

from quant.research.shakeout import live as lc
from quant.research.shakeout import returns as base
from quant.research.shakeout.account import Account, yearly_summary
from quant.research.shakeout.charts import write_charts

DEFAULT_START = "20180101"
DEFAULT_END = "latest"
DEFAULT_CAPITAL = 200_000.0
DEFAULT_RATIO = 0.15


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="涨停洗盘实盘策略复利回测（A/B 两组共享资金，默认 20 万、每笔 15%%、2018 起）"
    )
    parser.add_argument("--start", default=DEFAULT_START,
                        help=f"命中日起始，默认 {DEFAULT_START}")
    parser.add_argument("--end", default=DEFAULT_END,
                        help="命中日/账户估值结束，默认 latest（行情表最新日期）")
    parser.add_argument("--capital", type=float, default=DEFAULT_CAPITAL,
                        help=f"初始资金（元），默认 {DEFAULT_CAPITAL:,.0f}")
    parser.add_argument("--ratio", "--position-ratio", dest="ratio", type=float,
                        default=DEFAULT_RATIO,
                        help=(f"每只预算占前一交易日收盘净资产比例，"
                              f"默认 {DEFAULT_RATIO:.0%}").replace("%", "%%"))
    parser.add_argument("--commission", type=float, default=Account.commission,
                        help=f"佣金率，默认 {Account.commission}")
    parser.add_argument("--min-commission", type=float, default=Account.min_commission,
                        help=f"最低佣金（元），默认 {Account.min_commission:g}")
    parser.add_argument("--stamp", type=float, default=Account.stamp,
                        help=f"卖出印花税率，默认 {Account.stamp}")
    parser.add_argument("--transfer", type=float, default=Account.transfer,
                        help=f"过户费率（双边），默认 {Account.transfer}")
    parser.add_argument("--slippage", type=float, default=Account.slippage,
                        help=f"单边滑点，默认 {Account.slippage}")
    parser.add_argument("--big-loss", type=float, default=lc.BIG_LOSS_THRESHOLD,
                        help=("大亏阈值：已平仓单笔净收益率 <= 该值计入大亏，"
                              f"默认 {lc.BIG_LOSS_THRESHOLD:g}"
                              f"（{lc.BIG_LOSS_THRESHOLD:.0%}）").replace("%", "%%"))
    board = parser.add_mutually_exclusive_group()
    board.add_argument("--fetch-board", dest="fetch_board", action="store_true", default=False,
                       help="缺失五分钟线时联网补取 BaoStock/Hugging Face（默认只读本地缓存）")
    board.add_argument("--board-cache-only", dest="fetch_board", action="store_false",
                       help="只读本地五分钟缓存（默认行为，保留该参数便于兼容）")
    parser.add_argument("--report", dest="generate_report", action="store_true", default=True,
                        help="生成 report.md / CSV（默认开启）")
    parser.add_argument("--no-report", dest="generate_report", action="store_false",
                        help="只打印控制台，不写报告文件")
    parser.add_argument("--output-dir", default="outputs",
                        help="报告输出根目录，默认 outputs")
    return parser.parse_args(argv)


def _attach_role(df: pd.DataFrame, date_col: str, mapping: dict[str, str],
                 prices: pd.DataFrame) -> pd.DataFrame:
    fields = list(mapping)
    if prices.empty or date_col not in df.columns:
        for target in mapping.values():
            df[target] = np.nan
        return df
    role = prices[["ts_code", "trade_date", *fields]].rename(
        columns={"trade_date": date_col, **mapping})
    return df.merge(role, on=["ts_code", date_col], how="left")


def _mark_suspended(prices: pd.DataFrame, suspend_set: set[tuple[str, str]]) -> pd.DataFrame:
    if prices.empty:
        return prices
    prices = prices.copy()
    prices["suspended"] = [
        (str(code), str(day)) in suspend_set
        for code, day in zip(prices["ts_code"], prices["trade_date"])
    ]
    return prices


def load_suspended(calendar_keys) -> set[tuple[str, str]]:
    days = [str(d) for d in calendar_keys if d is not None and pd.notna(d)]
    if not days:
        return set()
    lo, hi = min(days), max(days)
    try:
        frame = base.db.read_df(
            """SELECT ts_code, trade_date FROM suspend_d
               WHERE suspend_type='S' AND trade_date BETWEEN %s AND %s""",
            (lo, hi),
        )
    except Exception:
        return set()
    if frame.empty:
        return set()
    return set(zip(frame["ts_code"].astype(str), frame["trade_date"].astype(str)))


def load_inputs(args):
    start = base.compact_date(args.start)
    latest = base.db.scalar("SELECT MAX(trade_date) FROM daily")
    if not latest:
        raise SystemExit("daily 行情表为空")
    end = min(base.resolve_end_date(args.end), str(latest))
    calendar = base.load_calendar()
    dates = [d for d in calendar if start <= d <= end]
    if not dates:
        raise SystemExit("指定区间没有可回测的交易日")
    hits = base.load_hits(start, end)
    print(f"回测区间 {dates[0]} ~ {dates[-1]}，命中 {len(hits):,} 条")
    if hits.empty:
        return dates, pd.DataFrame(), pd.DataFrame(), set()
    turnover = base.db.read_df(
        """SELECT h.trade_date AS hit_date, h.ts_code, h.turnover_rate, dbs.turnover_rate_f
           FROM hit_limit_up_shakeout h
           LEFT JOIN daily_basic dbs ON dbs.ts_code=h.ts_code AND dbs.trade_date=h.trade_date
           WHERE h.trade_date BETWEEN %s AND %s""",
        (start, end),
    )
    turnover["hit_date"] = turnover["hit_date"].astype(str)
    turnover["ts_code"] = turnover["ts_code"].astype(str)
    hits = hits.merge(turnover, on=["hit_date", "ts_code"], how="left")
    hits = base.attach_dates(hits, calendar, "unlimited", 4)
    # 只保留 T+1 落在回测区间内的信号，末日命中没有次日行情不参与。
    hits = hits[hits["t1_date"].notna() & (hits["t1_date"].astype(str) <= end)]
    if hits.empty:
        return dates, pd.DataFrame(), pd.DataFrame(), set()
    keys = base.price_keys_for_hits(hits)
    prices = base.load_prices_by_keys(keys)
    if prices.empty:
        raise SystemExit("没有读取到行情数据")
    all_dates = [d for _, d in keys if d is not None and pd.notna(d)]
    suspend_set = load_suspended(all_dates + [end])
    prices = _mark_suspended(prices, suspend_set)

    samples = hits.copy()
    samples = _attach_role(samples, "hit_date", {
        "open": "t_open_raw", "high": "t_high_raw", "low": "t_low_raw",
        "close": "t_close_raw", "up_limit": "t_up_limit", "vol": "volume",
        "amount": "amount", "adj_factor": "factor",
    }, prices)
    samples = _attach_role(samples, "prev_date", {
        "close": "prev_close", "vol": "prev_volume", "adj_factor": "prev_factor",
    }, prices)
    samples = _attach_role(samples, "t1_date", {
        "open": "t1_open_raw", "up_limit": "t1_up_limit",
        "down_limit": "t1_down_limit",
    }, prices)
    samples["buy_date"] = samples["t1_date"]
    samples["t1_suspended"] = [
        (str(code), str(day)) in suspend_set if pd.notna(day) else False
        for code, day in zip(samples["ts_code"], samples["t1_date"])
    ]
    return dates, samples, prices, suspend_set


def _needs_forward_bars(orders: pd.DataFrame, prices: pd.DataFrame, dates: list[str],
                        account: Account, target: float) -> set[tuple[str, str]]:
    """找出 T+4 收盘仍卖不出、需要顺延行情的订单。"""
    if orders.empty or prices.empty:
        return set()
    bars = lc._bars_from_prices(prices)
    pos = {d: i for i, d in enumerate(dates)}
    extra: set[tuple[str, str]] = set()
    for row in orders.itertuples(index=False):
        code = str(row.ts_code)
        buy = str(row.buy_date)
        idx0 = pos.get(buy)
        if idx0 is None:
            continue
        bar = bars.get((code, buy))
        limit = float(row.buy_limit_raw)
        if (bar is None or bar["suspended"] or not isfinite(bar["open"])
                or bar["open"] <= 0 or not isfinite(limit) or limit <= 0
                or bar["open"] > limit + lc.LIMIT_EPS):
            continue
        factor_buy = lc.valid_factor(bar["adj_factor"])
        target_adj = lc.round_target(bar["open"] * (1 + account.slippage), target)
        deferred = False
        for offset in range(2, 5):
            j = idx0 + offset - 1
            if j >= len(dates):
                break
            b = bars.get((code, dates[j]))
            valid = (b is not None and not b["suspended"]
                     and all(isfinite(b[k]) and b[k] > 0 for k in ("open", "high", "close")))
            if valid:
                ratio = lc.valid_factor(b["adj_factor"]) / factor_buy
                day_target_raw = lc.target_price_for_day(target_adj, ratio)
                if (b["open"] >= day_target_raw - lc.EPS
                        or b["high"] >= day_target_raw - lc.EPS):
                    break
                if offset == 4:
                    if not lc.is_limit_down(b["close"], b["down_limit"]):
                        break
                    deferred = True
            elif offset == 4:
                deferred = True
        if deferred:
            extra.update((code, d) for d in dates[idx0 + 4:])
    return extra


def render_report(args, account, dates, stats, daily, trades, skipped, yearly, groups, out_dir=None):
    big_loss = float(getattr(args, "big_loss", lc.BIG_LOSS_THRESHOLD))
    last = daily.iloc[-1]
    closed = trades.dropna(subset=["卖出日"])
    win = f"{(closed['净盈亏'] > 0).mean():.2%}" if len(closed) else "无平仓"
    realized = closed["净盈亏"].sum() if len(closed) else 0.0
    floating = trades.loc[trades["卖出日"].isna(), "净盈亏"].sum() if len(trades) else 0.0
    profit = last["净资产"] - account.capital
    if len(closed):
        closed_ret = pd.to_numeric(closed["净收益率"], errors="coerce")
        closed_pnl = pd.to_numeric(closed["净盈亏"], errors="coerce")
        big_count = int((closed_ret <= big_loss + 1e-12).sum())
        big_line = (f"大亏口径：已平仓单笔净收益率 ≤ {big_loss:.2%}，"
                    f"大亏 {big_count} 笔（大亏率 {big_count / len(closed):.2%}），"
                    f"最大单笔亏损 {min(0.0, float(closed_ret.min())):.2%}"
                    f"（{min(0.0, float(closed_pnl.min())):,.2f} 元）")
    else:
        big_line = f"大亏口径：已平仓单笔净收益率 ≤ {big_loss:.2%}，无平仓"
    lines = [
        f"涨停洗盘实盘策略（A+B 共享资金）复利回测 {dates[0]} ~ {dates[-1]}",
        f"A 组隔夜，未触板、自由流通换手率 <{lc.A_FREE_TURNOVER_MAX}%，收盘价上浮 1% 限价。"
        "0 < 量比 < 1.5 时 0 < 成交额 < 2 亿（含不足 1 亿），1.5 ≤ 量比 ≤ 4 时成交额 [1,5) 亿，两档共用名额。",
        f"B 组观察：A 池外，量比 1.5~5、未刺破前收、未炸板、T+1 低开 0.8%~4.5%。{lc.B_EXCLUSION_RULE}。",
        "B 组触板核验使用 BaoStock，回测另用 Hugging Face 备用行情，名单可能与实盘卡不同。",
        f"每组每日最多 3 只，随机种子 {lc.SEED}；止盈 +{lc.TARGET:.1%}（向上取分），T+2~T+4，跌停/停牌顺延。",
        f"初始资金 {account.capital:,.2f} 元，每笔 {account.ratio:.2%}（前一交易日收盘净资产），100 股一手",
        (f"命中 {stats.get('hits', 0)} 条，A 池 {stats.get('a_pool', 0)} 只（入选 {stats.get('a_selected', 0)}），"
         f"B 池 {stats.get('b_pool', 0)} 只（缺口通过 {stats.get('b_gap_passed', 0)}，入选 {stats.get('b_selected', 0)}），"
         f"待核验 {stats.get('pending', 0)} 条"),
        f"实际买入 {len(trades)} 笔，跳过 {len(skipped)} 笔，平仓 {len(closed)} 笔，平仓胜率 {win}",
        big_line,
        (f"期末净资产 {last['净资产']:,.2f} 元，现金 {last['现金']:,.2f} 元，"
         f"持仓 {int(last['持仓数'])} 只，市值 {last['持仓市值']:,.2f} 元"),
        (f"总盈亏 {profit:+,.2f} 元，已实现 {realized:+,.2f} 元，浮动 {floating:+,.2f} 元，"
         f"累计收益率 {last['净值'] - 1:+.2%}，最大回撤 {daily['回撤'].min():.2%}，"
         f"最多同时持有 {int(daily['持仓数'].max())} 只"),
    ]
    span = (pd.Timestamp(dates[-1]) - pd.Timestamp(dates[0])).days + 1
    if span >= 365:
        lines.append(f"复合年化收益率 {last['净值'] ** (365.25 / span) - 1:+.2%}")
    if len(skipped):
        lines.append("跳过原因 " + str(skipped["原因"].value_counts().to_dict()))
    if daily["缺行情持仓数"].sum():
        lines.append(f"缺行情 {int(daily['缺行情持仓数'].sum())} 个持仓日，沿用最近可见价格估值")
    lines.append("记账口径：每日先买后卖、卖出款下一交易日可用；A 组限价取 T 日收盘价 × 1.01 向下取分与次日涨停价的较低值，"
                 "开盘价高于限价则跳过，不模拟撤单前的盘中成交。"
                 "B 组按开盘价附近成交记账（委托限价为开盘价×1.01 向下取分与涨停价较低者），"
                 "日线触价成交为近似；除权除息按复权因子折算目标价、持仓市值和赎回收益，"
                 "成交价/卖出价保留原始价格，复权卖出价按买入日口径列示。")
    lines.append("分年度/季度/月度交易表现按买入日归属，胜率与大亏仅统计已平仓交易；"
                 "胜率 = 净盈亏 > 0 的平仓笔数 / 平仓笔数，"
                 f"大亏 = 单笔净收益率 ≤ {big_loss:.2%}，"
                 "最大单笔亏损与最大亏损额无亏损时记 0。")
    period_specs = [
        ("年度交易表现", "年份", lc.period_summary(trades, "year", big_loss)),
        ("季度交易表现", "季度", lc.period_summary(trades, "quarter", big_loss)),
        ("月度交易表现", "月份", lc.period_summary(trades, "month", big_loss)),
    ]
    period_formatters = {
        "胜率": lambda v: "-" if pd.isna(v) else f"{float(v):.2%}",
        "大亏率": lambda v: "-" if pd.isna(v) else f"{float(v):.2%}",
        "最大单笔亏损": lambda v: "-" if pd.isna(v) else f"{float(v):.2%}",
        "最大亏损额": lambda v: "-" if pd.isna(v) else f"{float(v):,.2f}",
        "已实现盈亏": lambda v: "-" if pd.isna(v) else f"{float(v):,.2f}",
        "平均净收益率": lambda v: "-" if pd.isna(v) else f"{float(v):+.2%}",
    }
    print("\n".join(lines))
    print(yearly.to_string(index=False, formatters={
        **{k: "{:,.2f}".format for k in ("期初资产", "期末资产", "年度盈亏")},
        **{k: "{:+.2%}".format for k in ("年度收益率", "年内最大回撤")},
    }))
    if len(groups):
        print(groups.to_string(index=False, formatters={
            **{k: "{:,.2f}".format for k in ("已实现盈亏", "浮动盈亏", "合计盈亏")},
            "胜率": "{:.2%}".format, "平均净收益率": "{:+.2%}".format,
        }))
    for title, _, frame in period_specs:
        print(f"\n{title}（按买入日归属，已平仓口径；大亏 = 净收益率 ≤ {big_loss:.2%}）")
        print(frame.to_string(index=False, formatters=period_formatters))

    if not args.generate_report:
        return None
    out = out_dir or (Path(args.output_dir) / f"limitup_shakeout_live_compound_{datetime.now():%Y%m%d_%H%M%S_%f}")
    out.mkdir(parents=True, exist_ok=True)
    for name, frame in (("daily", daily), ("trades", trades), ("skipped", skipped),
                        ("yearly", yearly), ("groups", groups),
                        ("trade_stats_yearly", period_specs[0][2]),
                        ("trade_stats_quarterly", period_specs[1][2]),
                        ("trade_stats_monthly", period_specs[2][2])):
        frame.to_csv(out / f"{name}.csv", index=False, encoding="utf-8-sig",
                     float_format="%.10f")
    chart_paths = write_charts(daily, trades, yearly, groups, out, account.capital,
                               big_loss_threshold=big_loss)
    if chart_paths:
        print(f"已生成图表 {len(chart_paths)} 张：{out.resolve() / 'figures'}")
    config = {**vars(args), "target": lc.TARGET, "seed": lc.SEED,
              "a_turnover_rate_f_max_exclusive": lc.A_FREE_TURNOVER_MAX,
              "b_exclude_when_both": {"volume_ratio_gt": lc.B_RATIO_THRESHOLD,
                                      "turnover_rate_f_gte": lc.B_FREE_TURNOVER_MAX},
              "b_gap_range": [lc.B_GAP_LOW, lc.B_GAP_HIGH]}
    table = ["| 年份 | 买入笔数 | 期末资产（元） | 年度收益率 | 年内最大回撤 |",
             "|---|---:|---:|---:|---:|"]
    for y in yearly.itertuples():
        table.append(f"| {y.年份} | {y.买入笔数} | {y.期末资产:,.2f} | "
                     f"{y.年度收益率:+.2%} | {y.年内最大回撤:.2%} |")
    period_sections = [
        f"## {title}\n\n" + lc.period_markdown(frame, label)
        for title, label, frame in period_specs
    ]
    report = ("# " + "\n\n".join(lines) + "\n\n"
              "## 年度资产与收益\n\n" + "\n".join(table) + "\n\n"
              + "\n\n".join(period_sections) + """

## 图表

![总资产与回撤](figures/01_equity_drawdown.png)

![资产构成与持仓数量](figures/02_cash_holdings_positions.png)

![年度收益率与最大回撤](figures/03_yearly_returns_drawdown.png)

![月度收益率热力图](figures/04_monthly_returns_heatmap.png)

![滚动收益率](figures/05_rolling_returns.png)

![单笔净收益率分布](figures/06_trade_return_distribution.png)

![A/B 组表现](figures/07_group_performance.png)

## 参数

```json
""" + json.dumps(config, ensure_ascii=False, indent=2, default=sorted) + "\n```\n")
    (out / "report.md").write_text(report, encoding="utf-8")
    print(f"报告目录 {out.resolve()}")
    return out


def main(argv=None):
    args = parse_args(argv)
    if not -1 < args.big_loss < 0:
        raise SystemExit("--big-loss 须在 (-1, 0) 内，例如 -0.05 表示大亏阈值 -5%")
    try:
        account = Account(capital=args.capital, ratio=args.ratio,
                          commission=args.commission, min_commission=args.min_commission,
                          transfer=args.transfer, stamp=args.stamp, slippage=args.slippage)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    dates, samples, prices, suspend_set = load_inputs(args)
    orders, stats = lc.prepare_live_orders(
        samples, cache_only=not args.fetch_board, hf_fallback=True)
    date_set = set(dates)
    orders = orders[orders["buy_date"].isin(date_set)].reset_index(drop=True)
    print(f"A 组入选 {stats['a_selected']}，B 组入选 {stats['b_selected']}，待核验 {stats['pending']}")
    if not samples.empty:
        extra = _needs_forward_bars(orders, prices, dates, account, lc.TARGET)
        if extra:
            more = base.load_prices_by_keys(extra)
            if not more.empty:
                more = _mark_suspended(more, suspend_set)
                prices = pd.concat([prices, more], ignore_index=True).drop_duplicates(
                    ["ts_code", "trade_date"], keep="last")
    daily, trades, skipped = lc.simulate_live(dates, orders, prices, account)
    yearly = yearly_summary(daily, account.capital)
    groups = lc.group_summary(trades)
    render_report(args, account, dates, stats, daily, trades, skipped, yearly, groups)


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parents[4])
    main()
