"""涨停洗盘复利回测。

参数默认值来自 returns.py 顶部的 DEFAULT_*；可直接修改后运行：
    uv run python src/quant/research/shakeout/compound.py
或查看命令行参数：
    uv run python -m quant.research.shakeout compound --help
"""
from datetime import datetime
import json
from math import isfinite
from pathlib import Path

import pandas as pd

from quant.research.shakeout import returns as base
from quant.research.shakeout.account import Account, simulate, yearly_summary


def load_inputs(args, tiers):
    start = base.compact_date(args.start)
    latest = base.db.scalar("SELECT MAX(trade_date) FROM daily")
    if not latest:
        raise SystemExit("行情表为空")
    end = min(base.resolve_end_date(args.end), str(latest))
    calendar = [d for d in base.load_calendar() if d <= end]
    dates = [d for d in calendar if d >= start]
    if not dates:
        raise SystemExit("指定区间没有可回测的交易日")
    hits = base.load_hits(start, end)
    print(f"回测区间 {dates[0]} ~ {dates[-1]}，命中 {len(hits):,} 条")
    if hits.empty:
        return dates, pd.DataFrame(), pd.DataFrame()
    hits = base.attach_dates(hits, calendar, args.n_days_rise, args.sell_n)
    keys = base.price_keys_for_hits(hits)
    prices = base.load_prices_by_keys(keys)
    if prices.empty:
        raise SystemExit("没有读取到行情数据")
    samples = base.build_samples(
        hits, prices, args.gap, args.close_chg, args.n_days_rise, tiers, args.entry_gap,
        delta_pct=args.delta, low_break_mode=args.low_break_mode,
        board_break_mode=args.board_break_mode, compute_reasons=False, sell_n=args.sell_n,
        board_cache_only=args.board_cache_only, board_report=args.generate_report,
        board_window=args.board_window,
        volume_ratio_range=args.volume_ratio_range, amount_range=args.amount_range,
        turnover_range=args.turnover_range,
    )
    args.board_check_counts = samples.loc[
        samples["board_check_required"], "t_board_status"
    ].value_counts().to_dict()
    samples["included"] = samples["entry_eligible"]
    samples, _ = base.apply_signal_day_exclusions_to_samples(samples, base.DEFAULT_EXCLUDE_SIGNAL_DAYS)
    selected = samples.loc[samples["included"]]
    # 只有到期缺行情或收盘跌停才需补价。超期后仍须按收盘价估值。
    delayed = selected.loc[selected["buy_filled"] &
                           (selected["sell_limit_down"] | selected["exit_date"].isna())]
    extra = set()
    for row in delayed.itertuples():
        first = int(row.cal_pos) + args.sell_n + 1
        extra.update((row.ts_code, d) for d in calendar[first:first + args.max_delay_days])
    if extra - keys:
        prices = pd.concat([prices, base.load_prices_by_keys(extra - keys)], ignore_index=True)
    if not delayed.empty:
        bars = {(r.ts_code, r.trade_date): r for r in prices.itertuples()}
        remaining = set()
        for row in delayed.itertuples():
            first = int(row.cal_pos) + args.sell_n + 1
            stop = first + args.max_delay_days
            for d in calendar[first:stop]:
                bar = bars.get((row.ts_code, d))
                if bar and bar.open > 0 and not base.is_limit_down(bar.open, bar.down_limit):
                    break
            else:
                remaining.update((row.ts_code, d) for d in calendar[stop:])
        if remaining - bars.keys():
            more = base.load_prices_by_keys(remaining - bars.keys())
            prices = pd.concat([prices, more], ignore_index=True)
    return dates, selected, prices


def main(argv=None):
    args = base.parse_args(argv, compound=True, description=(
        "涨停洗盘复利回测。每笔按前日净资产分配，100 股一手，卖出款次日可用。"
        "--end 同时是账户估值截止日。"))
    try:
        account = Account(**{key: getattr(args, key) for key in Account.__dataclass_fields__})
        tiers, _ = base.resolve_exit_tiers(args)
        if args.sell_n < 2 or args.max_delay_days < 0 or not isfinite(args.delta) or args.delta < 0:
            raise ValueError("卖出日须至少为 T+2，顺延天数和限价下探须非负")
        if any(not (lo <= hi) for lo, hi in (args.gap, args.close_chg)):
            raise ValueError("高开或收盘涨幅下界不能超过上界")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    dates, signals, prices = load_inputs(args, tiers)
    daily, trades, skipped = simulate(dates, signals, prices, account, args.sell_n, args.max_delay_days)
    yearly = yearly_summary(daily, account.capital)
    last = daily.iloc[-1]
    closed = trades.dropna(subset=["卖出日"])
    win = f"{(closed['净盈亏'] > 0).mean():.2%}" if len(closed) else "无平仓"
    realized = closed["净盈亏"].sum()
    floating = trades.loc[trades["卖出日"].isna(), "净盈亏"].sum()
    profit = last.净资产 - account.capital
    lines = [
        f"涨停洗盘复利回测 {dates[0]} ~ {dates[-1]}",
        f"信号日炸板条件 {base.fmt_board_break_mode(args.board_break_mode)}",
        f"炸板核验窗口 {base.fmt_board_window(args.board_window)}",
        f"初始资金 {account.capital:,.2f} 元，每笔 {account.ratio:.2%}，100 股一手",
        f"入选 {len(signals)} 笔，买入 {len(trades)} 笔，跳过 {len(skipped)} 笔，"
        f"平仓 {len(closed)} 笔，平仓胜率 {win}",
        f"期末净资产 {last.净资产:,.2f} 元，现金 {last.现金:,.2f} 元，"
        f"持仓 {last.持仓数} 只，市值 {last.持仓市值:,.2f} 元",
        f"总盈亏 {profit:+,.2f} 元，已实现 {realized:+,.2f} 元，浮动 {floating:+,.2f} 元",
        f"累计收益率 {last.净值-1:+.2%}，最大回撤 {daily.回撤.min():.2%}，最多同时持有 {daily.持仓数.max()} 只",
    ]
    span = (pd.Timestamp(dates[-1]) - pd.Timestamp(dates[0])).days + 1
    if span >= 365:
        lines.append(f"复合年化收益率 {last.净值 ** (365.25 / span) - 1:+.2%}")
    if len(skipped):
        lines.append("跳过原因 " + str(skipped["原因"].value_counts().to_dict()))
    if daily["缺行情持仓数"].sum():
        lines.append(f"缺行情 {daily['缺行情持仓数'].sum()} 个持仓日，沿用最近可见价格估值")
    print("\n".join(lines))
    print(yearly.to_string(index=False, formatters={
        **{k: "{:,.2f}".format for k in ("期初资产", "期末资产", "年度盈亏")},
        **{k: "{:+.2%}".format for k in ("年度收益率", "年内最大回撤")},
    }))
    if args.generate_report:
        out = Path(args.output_dir) / f"limitup_shakeout_compound_{datetime.now():%Y%m%d_%H%M%S_%f}"
        out.mkdir(parents=True)
        if not signals.empty:
            keys = ["信号日", "股票代码"]
            context = base.build_export_context(signals)[
                ["hit_date", "ts_code", "t_board_touch", "t_board_break", "t_full_bars",
                 "t_board_window", "t_rolling_window", "t_board_status"]
            ].rename(columns={**base.CONTEXT_CN, "hit_date": keys[0], "ts_code": keys[1]})
            trades = trades.merge(context, on=keys, how="left", validate="many_to_one")
        for name, frame in (("daily", daily), ("trades", trades), ("skipped", skipped), ("yearly", yearly)):
            frame.to_csv(out / f"{name}.csv", index=False, encoding="utf-8-sig", float_format="%.10f")
        config = {**vars(args), "exit_tiers": base.tiers_to_jsonable(tiers),
                  "signal_days": base.DEFAULT_EXCLUDE_SIGNAL_DAYS}
        table = ["| 年份 | 买入笔数 | 期末资产（元） | 年度收益率 | 年内最大回撤 |",
                 "|---|---:|---:|---:|---:|"]
        for y in yearly.itertuples():
            table.append(f"| {y.年份} | {y.买入笔数} | {y.期末资产:,.2f} | "
                         f"{y.年度收益率:+.2%} | {y.年内最大回撤:.2%} |")
        report = "# " + "\n\n".join(lines) + "\n\n" + "\n".join(table) + """

## 记账口径

每日先买后卖，每笔预算为前日收盘净资产乘仓位比例，含买入费用。按代码顺序分配可用现金，
整手向下取整，持有期间不重复买入。卖出款下一交易日可用。收益率和回撤在 CSV 中用小数表示。
截止日未平仓的股票按最近可见收盘价估值，超出顺延期限的持仓继续估值，不虚构回款。
沿用原脚本的原始成交价口径，未单独模拟分红送转。按日线假设触价成交，实际成交可能有偏差。

## 参数

```json
""" + json.dumps(config, ensure_ascii=False, indent=2, default=sorted) + "\n```\n"
        (out / "report.md").write_text(report, encoding="utf-8")
        print(f"报告目录 {out.resolve()}")


if __name__ == "__main__":
    import os
    from pathlib import Path

    os.chdir(Path(__file__).resolve().parents[4])
    main()
