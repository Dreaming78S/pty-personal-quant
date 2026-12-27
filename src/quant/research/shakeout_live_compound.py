"""涨停洗盘实盘策略（A/B 两组共享资金）复利回测。

规则来源：仓库根目录《当前实盘策略.md》。A 组 T 日盘后按资格选出并抽签，
B 组 T+1 开盘后按低开缺口筛选并抽签；两组共享账户现金，先 A 后 B，
每只预算为前一交易日收盘总资产的固定比例，统一 +4.1% 止盈、T+4 收盘退出。
"""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from math import isfinite
import zlib

import numpy as np
import pandas as pd

from quant.research.shakeout_board import board_break_flags
from quant.research.shakeout_compound import Account, LOT

SEED = 999
MAX_PER_GROUP = 3
TARGET = 0.041
B_GAP_LOW = -0.045
B_GAP_HIGH = -0.008
EPS = 1e-9
LIMIT_EPS = 1e-6
GROUP_A = "A"
GROUP_B = "B"

TRADE_COLUMNS = [
    "组别", "信号日", "股票代码", "名称", "买入日", "上日净资产", "每笔预算",
    "开盘缺口", "量比", "T日成交额(亿)", "T日换手率", "委托限价", "成交价",
    "手数", "股数", "买入费用", "买入总成本", "止盈目标价", "买入复权因子",
    "卖出日", "卖出方式", "卖出价", "卖出复权因子", "复权卖出价", "卖出费用",
    "卖出净回款", "期末持仓市值", "净盈亏", "净收益率",
]
SKIPPED_COLUMNS = ["信号日", "买入日", "组别", "股票代码", "原因", "每笔预算", "剩余可用现金"]


def _seed(date: str, seed: int = SEED) -> int:
    return (seed + zlib.crc32(str(date).encode("utf-8"))) % 2**32


def select_capped(index, date: str, seed: int = SEED, limit: int = MAX_PER_GROUP):
    """按实盘约定抽签：超过 limit 只时以 999+日期 为种子固定随机抽取。"""
    arr = np.asarray(list(index))
    if len(arr) <= limit:
        return arr
    return np.random.default_rng(_seed(date, seed)).choice(arr, limit, replace=False)


def classify_rows(
    rows: pd.DataFrame,
    target: str,
    *,
    flags_fn=None,
    cache_only: bool = True,
    hf_fallback: bool = True,
    seed: int = SEED,
) -> pd.DataFrame:
    """复现 ``quant.engine.shakeout_live.classify`` 的 T 日分组。

    ``group``：A=已抽取的 A 组；超额=A 池中落选；B=B 池（缺口筛选前）；
    待核验=数据不足；排除=不合格。A 池中落选不会进入 B 池。
    """
    flags_fn = board_break_flags if flags_fn is None else flags_fn
    work = rows.sort_values("ts_code").reset_index(drop=True)
    for key in ("t_open_raw", "t_high_raw", "t_low_raw", "t_close_raw", "t_up_limit",
                "volume", "prev_volume", "amount", "turnover_rate", "factor",
                "prev_close", "prev_factor"):
        if key not in work.columns:
            work[key] = np.nan
        work[key] = pd.to_numeric(work[key], errors="coerce").astype(float)
    work["ratio"] = work.volume / work.prev_volume.where(work.prev_volume > 0)
    work["amount_yi"] = work.amount / 100000
    work["support"] = (work.t_low_raw * work.factor >= work.prev_close * work.prev_factor)
    work["support_known"] = work[["t_low_raw", "factor", "prev_close", "prev_factor"]].gt(0).all(axis=1)
    basic = work.ratio.between(1.5, 5) & work.t_close_raw.gt(0)
    check = basic & work.support_known & work.support
    try:
        flags = flags_fn(work, eligible=check, cache_only=cache_only, hf_fallback=hf_fallback)
    except (RuntimeError, OSError):
        # 外部行情断连时只使用已经核验的缓存，未知样本不纳入。
        flags = flags_fn(work, eligible=check, cache_only=True, hf_fallback=hf_fallback)
    work = work.join(flags)
    amount_ok = work.amount_yi.ge(1) & work.amount_yi.lt(5)
    turn_ok = work.turnover_rate.ge(0) & work.turnover_rate.lt(15)
    untouched = work.t_board_touch.eq(False).fillna(False)
    a_pool = basic & work.ratio.le(4) & amount_ok & turn_ok & untouched
    missing_a = (basic & work.ratio.le(4) & untouched
                 & ((work.amount.isna() & (turn_ok | work.turnover_rate.isna()))
                    | (amount_ok & work.turnover_rate.isna())))
    b_pool = check & ~a_pool & ~missing_a & work.passed_board_intact
    unknown = (work.ratio.isna() | ~work.t_close_raw.gt(0) | missing_a
               | (basic & ~a_pool & ~work.support_known)
               | (check & ~flags.passed_board_break & ~flags.passed_board_intact))
    work["group"] = "排除"
    work.loc[unknown, "group"] = "待核验"
    work.loc[b_pool, "group"] = "B"
    work.loc[a_pool, "group"] = "A"
    if a_pool.sum() > MAX_PER_GROUP:
        selected = select_capped(work.index[a_pool], target, seed)
        work.loc[a_pool & ~work.index.isin(selected), "group"] = "超额"
    return work


def round_target(buy_price: float, target: float = TARGET) -> float:
    """止盈目标价 = 实际买入价 × (1+target)，向上取到分。"""
    value = Decimal(str(buy_price)) * (Decimal("1") + Decimal(str(target)))
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_CEILING))


def target_price_for_day(target_adj: float, factor_ratio: float) -> float:
    """把买入日口径的目标价折算到当日不复权价格，并按分向上取整。"""
    if not isfinite(factor_ratio) or factor_ratio <= 0:
        return target_adj
    value = Decimal(str(target_adj)) / Decimal(str(factor_ratio))
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_CEILING))


def valid_factor(value, default: float = 1.0) -> float:
    """复权因子缺失或非法时按 1 处理，兼容无除权因子的旧测试数据。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if isfinite(number) and number > 0 else default


def b_limit_price(open_raw: float, up_limit: float) -> float:
    """B 组买入限价 = min(开盘价×1.01 向下取分, 当日涨停价)。"""
    if not isfinite(open_raw) or open_raw <= 0:
        return float("nan")
    if not isfinite(up_limit) or up_limit <= 0:
        return float("nan")
    raw = (Decimal(str(open_raw)) * Decimal("1.01")).quantize(
        Decimal("0.01"), rounding=ROUND_FLOOR)
    return min(float(raw), float(up_limit))


def prepare_live_orders(
    samples: pd.DataFrame,
    *,
    flags_fn=None,
    cache_only: bool = True,
    hf_fallback: bool = True,
    seed: int = SEED,
):
    """从命中样本生成 T+1 要执行的 A、B 组订单。

    ``samples`` 需含 T-1/T/T+1 字段（字段名见 ``classify_rows`` 与
    ``t1_open_raw``、``t1_up_limit``、``buy_date``/``t1_date``）。
    返回 ``(orders, stats)``；B 组在这里完成缺口筛选与抽签。
    """
    columns = ["hit_date", "buy_date", "ts_code", "name", "group", "buy_limit_raw",
               "entry_gap", "volume_ratio", "amount_yi", "turnover_rate", "t_board_status"]
    stats = dict.fromkeys(
        ("hits", "a_pool", "a_selected", "b_pool", "b_gap_passed", "b_selected",
         "pending", "excluded"), 0)
    if samples is None or samples.empty:
        return pd.DataFrame(columns=columns), stats
    work = samples.copy()
    if "buy_date" not in work.columns:
        work["buy_date"] = work.get("t1_date")
    for col, default in (("t1_open_raw", np.nan), ("t1_up_limit", np.nan),
                         ("name", ""), ("turnover_rate", np.nan)):
        if col not in work.columns:
            work[col] = default
    if "name" in work:
        work["name"] = work["name"].fillna("").astype(str)
    work["hit_date"] = work["hit_date"].astype(str)
    work["ts_code"] = work["ts_code"].astype(str)

    orders: list[dict] = []
    for date, frame in work.groupby("hit_date", sort=True):
        classified = classify_rows(
            frame, date, flags_fn=flags_fn, cache_only=cache_only,
            hf_fallback=hf_fallback, seed=seed)
        groups = classified["group"].value_counts()
        stats["hits"] += len(classified)
        stats["a_pool"] += int(groups.get("A", 0) + groups.get("超额", 0))
        stats["a_selected"] += int(groups.get("A", 0))
        stats["b_pool"] += int(groups.get("B", 0))
        stats["pending"] += int(groups.get("待核验", 0))
        stats["excluded"] += int(groups.get("排除", 0))

        def record(row, group: str, gap: float | None = None) -> dict:
            open_raw = pd.to_numeric(pd.Series([row.t1_open_raw]), errors="coerce").iloc[0]
            up_limit = pd.to_numeric(pd.Series([row.t1_up_limit]), errors="coerce").iloc[0]
            close_raw = pd.to_numeric(pd.Series([row.t_close_raw]), errors="coerce").iloc[0]
            if gap is None:
                gap = (float(open_raw) / float(close_raw) - 1.0
                       if pd.notna(open_raw) and pd.notna(close_raw) and close_raw > 0
                       else np.nan)
            if group == GROUP_A:
                limit = float(up_limit) if pd.notna(up_limit) and up_limit > 0 else np.nan
            else:
                limit = b_limit_price(float(open_raw), float(up_limit)) \
                    if pd.notna(open_raw) and pd.notna(up_limit) else np.nan
            return {
                "hit_date": str(row.hit_date),
                "buy_date": None if pd.isna(row.buy_date) else str(row.buy_date),
                "ts_code": str(row.ts_code),
                "name": row.name,
                "group": group,
                "buy_limit_raw": limit,
                "entry_gap": float(gap) if pd.notna(gap) else np.nan,
                "volume_ratio": float(row.ratio) if pd.notna(row.ratio) else np.nan,
                "amount_yi": float(row.amount_yi) if pd.notna(row.amount_yi) else np.nan,
                "turnover_rate": float(row.turnover_rate) if pd.notna(row.turnover_rate) else np.nan,
                "t_board_status": str(getattr(row, "t_board_status", "") or ""),
            }

        for row in classified.loc[classified.group == "A"].itertuples(index=False):
            orders.append(record(row, GROUP_A))

        b_frame = classified.loc[classified.group == "B"]
        b_pass = b_frame.iloc[0:0].copy()
        if not b_frame.empty:
            op = pd.to_numeric(b_frame["t1_open_raw"], errors="coerce")
            cl = pd.to_numeric(b_frame["t_close_raw"], errors="coerce")
            gap = op / cl.where(cl > 0) - 1.0
            keep = (op.gt(0) & cl.gt(0) & np.isfinite(gap)
                    & gap.ge(B_GAP_LOW - EPS) & gap.le(B_GAP_HIGH + EPS))
            # 缺少验证数据或次日无开盘的股票不进入 B 抽签。
            if "t1_suspended" in b_frame.columns:
                keep &= ~b_frame["t1_suspended"].fillna(False).astype(bool)
            b_pass = b_frame.loc[keep].copy()
            b_pass["entry_gap"] = gap.loc[keep]
        stats["b_gap_passed"] += len(b_pass)
        if len(b_pass) > 0:
            chosen = sorted(select_capped(b_pass.index, date, seed))
            b_selected = b_pass.loc[chosen]
            stats["b_selected"] += len(b_selected)
            for row in b_selected.itertuples(index=False):
                orders.append(record(row, GROUP_B, gap=float(row.entry_gap)))

    return pd.DataFrame(orders, columns=columns), stats


def _bars_from_prices(prices: pd.DataFrame) -> dict:
    bars = {}
    if prices is None or prices.empty:
        return bars
    for row in prices.itertuples(index=False):
        def number(name):
            value = getattr(row, name, np.nan)
            try:
                return float(value)
            except (TypeError, ValueError):
                return np.nan
        suspended = getattr(row, "suspended", False)
        if isinstance(suspended, str):
            suspended = suspended.strip().upper() in ("S", "TRUE", "1", "YES")
        elif pd.isna(suspended):
            suspended = False
        bars[(str(row.ts_code), str(row.trade_date))] = {
            "open": number("open"), "high": number("high"), "low": number("low"),
            "close": number("close"), "up_limit": number("up_limit"),
            "down_limit": number("down_limit"),
            "adj_factor": valid_factor(number("adj_factor")),
            "suspended": bool(suspended),
        }
    return bars


def is_limit_down(price: float, down_limit: float) -> bool:
    return (isfinite(price) and isfinite(down_limit) and down_limit > 0
            and price <= down_limit + LIMIT_EPS)


def simulate_live(
    dates,
    orders: pd.DataFrame,
    prices: pd.DataFrame,
    account: Account | None = None,
    *,
    target: float = TARGET,
):
    """按实盘 A/B 规则逐日模拟：先买后卖，卖出款下一交易日可用。"""
    if not dates:
        raise ValueError("交易日列表不能为空")
    account = account or Account()
    bars = _bars_from_prices(prices)
    orders_by_date: dict[str, list] = {}
    if orders is not None and not orders.empty:
        ordered = orders.copy()
        ordered["_group_order"] = ordered["group"].map({GROUP_A: 0, GROUP_B: 1}).fillna(2)
        ordered = ordered.sort_values(["buy_date", "_group_order", "ts_code"])
        for row in ordered.itertuples(index=False):
            orders_by_date.setdefault(str(row.buy_date), []).append(row)

    cash = equity = peak = account.capital
    positions: dict[str, dict] = {}
    ledger: list[dict] = []
    trades: list[dict] = []
    skipped: list[dict] = []

    for i, date in enumerate(dates):
        budget = equity * account.ratio
        buys = sales = 0
        for row in orders_by_date.get(date, ()):
            code = str(row.ts_code)
            group = str(row.group)
            bar = bars.get((code, date))
            reason = ""
            price = limit = float("nan")
            if code in positions:
                reason = "已持有"
            elif bar is None:
                reason = "无T+1行情"
            elif bar["suspended"]:
                reason = "停牌"
            elif not isfinite(bar["open"]) or bar["open"] <= 0:
                reason = "无有效开盘价"
            else:
                limit = float(getattr(row, "buy_limit_raw", np.nan))
                if not isfinite(limit) or limit <= 0:
                    reason = "无有效委托限价"
                elif bar["open"] > limit + LIMIT_EPS:
                    reason = "开盘价高于委托限价"
                else:
                    price = bar["open"] * (1 + account.slippage)
                    reserve_price = limit * (1 + account.slippage)
                    qty = account.shares(min(budget, cash), reserve_price)
                    if not qty:
                        reason = "可用现金不足一手" if cash + EPS < budget else "预算不足一手"
                    else:
                        amount = qty * price
                        fee = account.fees(amount)
                        cost = amount + fee
                        while qty and cost > min(budget, cash) + 1e-8:
                            qty -= LOT
                            amount = qty * price
                            fee = account.fees(amount) if qty else 0.0
                            cost = amount + fee
                        if not qty:
                            reason = "可用现金不足一手" if cash + EPS < budget else "预算不足一手"
                        else:
                            cash -= cost
                            buys += 1
                            factor_buy = valid_factor(bar["adj_factor"])
                            target_price = round_target(price, target)
                            trade = {
                                "组别": group,
                                "信号日": str(getattr(row, "hit_date", "")),
                                "股票代码": code,
                                "名称": str(getattr(row, "name", "") or ""),
                                "买入日": date,
                                "上日净资产": equity,
                                "每笔预算": budget,
                                "开盘缺口": float(getattr(row, "entry_gap", np.nan)),
                                "量比": float(getattr(row, "volume_ratio", np.nan)),
                                "T日成交额(亿)": float(getattr(row, "amount_yi", np.nan)),
                                "T日换手率": float(getattr(row, "turnover_rate", np.nan)),
                                "委托限价": limit,
                                "成交价": price,
                                "手数": qty // LOT,
                                "股数": qty,
                                "买入费用": fee,
                                "买入总成本": cost,
                                "止盈目标价": target_price,
                                "买入复权因子": factor_buy,
                                "卖出日": None,
                                "卖出方式": "持仓中",
                                "卖出价": None,
                                "卖出复权因子": None,
                                "复权卖出价": None,
                                "卖出费用": None,
                                "卖出净回款": None,
                                "期末持仓市值": 0.0,
                                "净盈亏": None,
                                "净收益率": None,
                            }
                            trades.append(trade)
                            close = bar["close"]
                            mark = close if isfinite(close) and close > 0 else price
                            positions[code] = {"trade": trade, "buy_idx": i,
                                               "mark": mark, "qty": qty,
                                               "buy_factor": factor_buy}
            if reason:
                skipped.append({
                    "信号日": str(getattr(row, "hit_date", "")),
                    "买入日": date, "组别": group, "股票代码": code,
                    "原因": reason, "每笔预算": budget, "剩余可用现金": cash,
                })

        value = 0.0
        stale = 0
        for code, pos in list(positions.items()):
            trade = pos["trade"]
            bar = bars.get((code, date))
            buy_factor = pos["buy_factor"]
            factor_ratio = (valid_factor(bar["adj_factor"]) / buy_factor
                            if bar is not None else 1.0)
            mark = pos["mark"]
            if bar is not None and isfinite(bar["close"]) and bar["close"] > 0:
                mark = bar["close"] * factor_ratio
            else:
                stale += 1
            pos["mark"] = mark
            qty = pos["qty"]
            offset = i - pos["buy_idx"] + 1
            valid_trade = (
                bar is not None and not bar["suspended"]
                and all(isfinite(bar[k]) and bar[k] > 0 for k in ("open", "high", "close"))
            )
            sold = False
            sell_raw = np.nan
            mode = ""
            if offset >= 2:
                target_adj = trade["止盈目标价"]
                if offset <= 4:
                    if valid_trade:
                        day_target_raw = target_price_for_day(target_adj, factor_ratio)
                        if bar["open"] >= day_target_raw - EPS:
                            sell_raw, mode, sold = bar["open"], f"T+{offset} 开盘", True
                        elif bar["high"] >= day_target_raw - EPS:
                            sell_raw, mode, sold = day_target_raw, f"T+{offset} 盘中", True
                        elif offset == 4:
                            if not is_limit_down(bar["close"], bar["down_limit"]):
                                sell_raw, mode, sold = bar["close"], "T+4 收盘", True
                            else:
                                trade["卖出方式"] = "顺延持仓"
                    elif offset == 4:
                        trade["卖出方式"] = "顺延持仓"
                else:
                    if (valid_trade
                            and not is_limit_down(bar["open"], bar["down_limit"])):
                        sell_raw = bar["open"]
                        mode = f"顺延{offset - 4}日开盘"
                        sold = True
                    else:
                        trade["卖出方式"] = "顺延持仓"
            if sold:
                sell_price = sell_raw * (1 - account.slippage)
                sell_econ_price = sell_price * factor_ratio
                amount = qty * sell_econ_price
                fee = account.fees(amount, selling=True)
                proceeds = amount - fee
                cash += proceeds
                sales += 1
                del positions[code]
                trade.update({
                    "卖出日": date, "卖出方式": mode, "卖出价": sell_price,
                    "卖出复权因子": valid_factor(bar["adj_factor"]),
                    "复权卖出价": sell_econ_price,
                    "卖出费用": fee, "卖出净回款": proceeds,
                    "期末持仓市值": 0.0,
                })
                pnl = proceeds - trade["买入总成本"]
                trade["净盈亏"] = pnl
                trade["净收益率"] = pnl / trade["买入总成本"]
            else:
                trade["期末持仓市值"] = qty * mark
                pnl = qty * mark - trade["买入总成本"]
                trade["净盈亏"] = pnl
                trade["净收益率"] = pnl / trade["买入总成本"]
                value += qty * mark

        previous = equity
        equity = cash + value
        peak = max(peak, equity)
        ledger.append({
            "交易日": date, "每笔预算": budget, "买入笔数": buys, "卖出笔数": sales,
            "持仓数": len(positions), "缺行情持仓数": stale, "现金": cash,
            "持仓市值": value, "净资产": equity, "净值": equity / account.capital,
            "当日盈亏": equity - previous, "回撤": equity / peak - 1,
        })

    daily = pd.DataFrame(ledger, columns=[
        "交易日", "每笔预算", "买入笔数", "卖出笔数", "持仓数", "缺行情持仓数",
        "现金", "持仓市值", "净资产", "净值", "当日盈亏", "回撤"])
    trade_log = pd.DataFrame(trades, columns=TRADE_COLUMNS)
    skipped_log = pd.DataFrame(skipped, columns=SKIPPED_COLUMNS)
    return daily, trade_log, skipped_log


def group_summary(trades: pd.DataFrame) -> pd.DataFrame:
    """按 A/B 组汇总买入、平仓胜率和盈亏。"""
    columns = ["组别", "买入笔数", "平仓笔数", "胜率", "已实现盈亏", "浮动盈亏",
               "合计盈亏", "平均净收益率"]
    if trades is None or trades.empty:
        return pd.DataFrame(columns=columns)
    rows = []
    for group, frame in trades.groupby("组别", sort=True):
        closed = frame.dropna(subset=["卖出日"])
        realized = float(closed["净盈亏"].sum()) if len(closed) else 0.0
        floating = float(frame.loc[frame["卖出日"].isna(), "净盈亏"].sum())
        total = realized + floating
        win = float((closed["净盈亏"] > 0).mean()) if len(closed) else np.nan
        rows.append({
            "组别": group, "买入笔数": len(frame), "平仓笔数": len(closed),
            "胜率": win, "已实现盈亏": realized, "浮动盈亏": floating,
            "合计盈亏": total, "平均净收益率": float(frame["净收益率"].mean()),
        })
    return pd.DataFrame(rows, columns=columns)
