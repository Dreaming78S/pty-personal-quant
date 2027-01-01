"""涨停洗盘的单账户复利回测。买入先占用现金，收盘后统一结算净资产。"""

from dataclasses import dataclass
from math import floor, isfinite

import pandas as pd

DEFAULT_CAPITAL = 200_000.0
DEFAULT_RATIO = 0.15
LOT = 100


@dataclass(frozen=True)
class Account:
    capital: float = DEFAULT_CAPITAL
    ratio: float = DEFAULT_RATIO
    commission: float = 0.00015
    min_commission: float = 5.0
    transfer: float = 0.00001
    stamp: float = 0.0005
    slippage: float = 0.0

    def __post_init__(self):
        if not isfinite(self.capital) or self.capital <= 0:
            raise ValueError("初始资金必须为正数")
        if not 0 < self.ratio <= 1:
            raise ValueError("每笔比例须在 (0, 1] 内")
        if not isfinite(self.min_commission) or self.min_commission < 0:
            raise ValueError("最低佣金须为非负数")
        if not all(
            0 <= x < 1
            for x in (self.commission, self.transfer, self.stamp, self.slippage)
        ):
            raise ValueError("费率和滑点须在 [0, 1) 内")

    def fees(self, amount, selling=False):
        commission = max(self.min_commission, amount * self.commission)
        return commission + amount * (self.transfer + (self.stamp if selling else 0))

    def shares(self, budget, price):
        """佣金有最低收费与比例收费两条约束，两者均须满足。"""
        limit = min(
            (budget - self.min_commission) / (1 + self.transfer),
            budget / (1 + self.transfer + self.commission),
        )
        qty = max(0, floor(limit / (price * LOT) + 1e-10)) * LOT
        if qty and qty * price + self.fees(qty * price) > budget + 1e-8:
            qty -= LOT
        return qty


def simulate(dates, signals, prices, account, sell_n=4, max_delay_days=10):
    """signals 由 build_samples 生成，已做信号日限额。仅到达卖出日才兑现计划。"""
    if not dates or sell_n < 2 or max_delay_days < 0:
        raise ValueError("请检查回测日历、卖出日和顺延天数")
    orders = {}
    if not signals.empty:
        for row in signals.sort_values(["t1_date", "ts_code"]).itertuples():
            orders.setdefault(row.t1_date, []).append(row)
    bars = {(r.ts_code, r.trade_date): r for r in prices.itertuples()}
    cash = equity = peak = account.capital
    positions = {}
    ledger, trades, skipped = [], [], []
    for i, date in enumerate(dates):
        budget = equity * account.ratio
        available = cash
        buys = sales = 0
        for row in orders.get(date, ()):
            code = row.ts_code
            bar = bars.get((code, date))
            price = row.buy_price_raw * (1 + account.slippage)
            reason = ""
            if code in positions:
                reason = "已持有"
            elif bar is None or not isfinite(price) or price <= 0:
                reason = "无有效买价"
            elif bar.up_limit > 0 and row.buy_price_raw >= bar.up_limit - 1e-6:
                reason = "涨停价不买"
            else:
                qty = account.shares(min(budget, available), price)
                if not qty:
                    reason = (
                        "可用现金不足一手" if available < budget else "预算不足一手"
                    )
                else:
                    fee = account.fees(qty * price)
                    cost = qty * price + fee
                    # 未成交的限价单同样冻结当日资金，避免用盘中最低价决定次序。
                    available = max(0.0, available - cost)
                    if not row.buy_filled:
                        reason = "限价未成交"
            if reason:
                skipped.append((row.hit_date, date, code, reason, budget, available))
                continue
            cash = max(0.0, cash - cost)
            buys += 1
            trade = dict(
                信号日=row.hit_date,
                股票代码=code,
                名称=row.name,
                买入日=date,
                上日净资产=equity,
                每笔预算=budget,
                成交价=price,
                手数=qty // LOT,
                股数=qty,
                买入费用=fee,
                买入总成本=cost,
                止盈阈值=row.exit_threshold,
                卖出日=None,
                卖出方式="持仓中",
                卖出价=None,
                卖出费用=None,
                卖出净回款=None,
                期末持仓市值=0.0,
                净盈亏=None,
                净收益率=None,
            )
            trades.append(trade)
            positions[code] = (i, row, trade, row.buy_price_raw)

        value = 0.0
        stale = 0
        for code, (entered, row, trade, mark) in list(positions.items()):
            bar = bars.get((code, date))
            if bar is not None and bar.close > 0:
                mark = bar.close
            else:
                stale += 1
            qty = trade["股数"]
            offset = i - entered + 1
            delay = offset - sell_n
            raw = None
            if offset >= 2 and date == row.exit_date and not row.sell_limit_down:
                raw, mode = row.exit_price_raw, row.exit_type
            elif 0 < delay <= max_delay_days and bar is not None and bar.open > 0:
                if not (bar.down_limit > 0 and bar.open <= bar.down_limit + 1e-6):
                    raw, mode = bar.open, f"顺延{delay}日开盘"
            if raw is None:
                if delay > max_delay_days:
                    trade["卖出方式"] = "超期持仓"
                positions[code] = (entered, row, trade, mark)
                value += qty * mark
                trade["期末持仓市值"] = qty * mark
                pnl = qty * mark - trade["买入总成本"]
            else:
                if not isfinite(raw) or raw <= 0:
                    raise ValueError(f"{code} {date} 卖出价格无效")
                price = raw * (1 - account.slippage)
                fee = account.fees(qty * price, selling=True)
                proceeds = qty * price - fee
                cash += proceeds
                sales += 1
                del positions[code]
                trade.update(
                    卖出日=date,
                    卖出方式=mode,
                    卖出价=price,
                    卖出费用=fee,
                    卖出净回款=proceeds,
                    期末持仓市值=0.0,
                )
                pnl = proceeds - trade["买入总成本"]
            trade.update(净盈亏=pnl, 净收益率=pnl / trade["买入总成本"])

        previous = equity
        equity = cash + value
        peak = max(peak, equity)
        ledger.append(
            dict(
                交易日=date,
                每笔预算=budget,
                买入笔数=buys,
                卖出笔数=sales,
                持仓数=len(positions),
                缺行情持仓数=stale,
                现金=cash,
                持仓市值=value,
                净资产=equity,
                净值=equity / account.capital,
                当日盈亏=equity - previous,
                回撤=equity / peak - 1,
            )
        )
    trade_log = (
        pd.DataFrame(trades)
        if trades
        else pd.DataFrame(
            columns=(
                "信号日 股票代码 名称 买入日 上日净资产 每笔预算 成交价 手数 股数 买入费用 买入总成本 "
                "止盈阈值 卖出日 卖出方式 卖出价 卖出费用 卖出净回款 期末持仓市值 净盈亏 净收益率"
            ).split()
        )
    )
    return (
        pd.DataFrame(ledger),
        trade_log,
        pd.DataFrame(
            skipped,
            columns=[
                "信号日",
                "买入日",
                "股票代码",
                "原因",
                "每笔预算",
                "剩余可用现金",
            ],
        ),
    )


def yearly_summary(daily, initial):
    rows = []
    for year, frame in daily.groupby(daily["交易日"].str[:4]):
        end = frame["净资产"].iloc[-1]
        peaks = frame["净资产"].cummax().clip(lower=initial)
        rows.append(
            dict(
                年份=year,
                买入笔数=frame["买入笔数"].sum(),
                期初资产=initial,
                期末资产=end,
                年度盈亏=end - initial,
                年度收益率=end / initial - 1,
                年内最大回撤=(frame["净资产"] / peaks - 1).min(),
            )
        )
        initial = end
    return pd.DataFrame(rows)
