"""涨停洗盘实盘卡。只读取 T 及以前行情，B 组仅给出次日观察区间。"""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

import numpy as np
import pandas as pd

from quant.data import db
from quant.research.shakeout.board import board_break_flags
from quant.research.shakeout.live import (
    A_FREE_TURNOVER_MAX, B_EXCLUSION_RULE, B_RATIO_THRESHOLD, SEED,
    a_amount_ok, a_limit_price, classify_rows,
)

RULES = (
    "**实盘规则速查**\n"
    f"A 隔夜 · 未触板，自由流通换手率 < {A_FREE_TURNOVER_MAX}%，两档合计最多 3 只。\n"
    "0 < 量比 < 1.5 时，0 < 成交额 < 2 亿，含不足 1 亿。\n"
    "1.5 ≤ 量比 ≤ 4 时，1 亿 ≤ 成交额 < 5 亿。\n"
    "隔夜限价取信号日收盘价 × 1.01 向下取分，不超过次日涨停价。\n"
    "B 观察 · A 池外，量比 1.5～5，未刺破前收、未炸板，次日低开 0.8%～4.5%。\n"
    f"B 组{B_EXCLUSION_RULE}。\n"
    "每组最多 3 只 · 单只上限 15% · 止盈 4.1% · T+4 到期"
)


def load_rows(target: str, previous: str) -> pd.DataFrame:
    # 直接用原始量、额计算，避免命中表的四舍五入改变边界。
    return db.read_df(
        """SELECT h.ts_code, h.name, h.trade_date AS hit_date,
                  d.open AS t_open_raw, d.high AS t_high_raw, d.low AS t_low_raw,
                  d.close AS t_close_raw, l.up_limit AS t_up_limit,
                  d.vol AS volume, p.vol AS prev_volume, d.amount, dbs.turnover_rate_f,
                  a.adj_factor AS factor, p.close AS prev_close, b.adj_factor AS prev_factor
           FROM hit_limit_up_shakeout h
           LEFT JOIN daily_basic dbs ON dbs.ts_code=h.ts_code AND dbs.trade_date=h.trade_date
           LEFT JOIN daily d ON d.ts_code=h.ts_code AND d.trade_date=h.trade_date
           LEFT JOIN stk_limit l ON l.ts_code=h.ts_code AND l.trade_date=h.trade_date
           LEFT JOIN adj_factor a ON a.ts_code=h.ts_code AND a.trade_date=h.trade_date
           LEFT JOIN daily p ON p.ts_code=h.ts_code AND p.trade_date=%s
           LEFT JOIN adj_factor b ON b.ts_code=h.ts_code AND b.trade_date=%s
           WHERE h.trade_date=%s ORDER BY h.ts_code""",
        (previous, previous, target),
    )


def opening_range(close: float) -> tuple[Decimal, Decimal]:
    """实际可报价的闭区间，下界向上、上界向下取整到分。"""
    price = Decimal(str(close))
    return ((price * Decimal("0.955")).quantize(Decimal("0.01"), rounding=ROUND_CEILING),
            (price * Decimal("0.992")).quantize(Decimal("0.01"), rounding=ROUND_FLOOR))


def classify(rows: pd.DataFrame, target: str) -> pd.DataFrame:
    """A 先定资格再抽签。B 等到次日开盘筛完缺口后才能抽签。"""
    return classify_rows(rows, target, flags_fn=board_break_flags, cache_only=False,
                         hf_fallback=False, seed=SEED)


def _ratio(value: float) -> str:
    # 避免舍入后看起来跨档。
    if 0 < value < 1.5 and round(value, 2) == 1.5:
        return "<1.5"
    if value > B_RATIO_THRESHOLD and round(value, 2) == B_RATIO_THRESHOLD:
        return f">{B_RATIO_THRESHOLD}"
    return f"{value:.2f}"


def _amount(value: float) -> str:
    for boundary in (1, 2, 5):
        if value < boundary and round(value, 2) == boundary:
            return f"<{boundary}"
    return f"{value:.2f}"


def _free_turnover(rate: float) -> str:
    # 保留数据库精度，避免 22.9999% 在卡片上被显示成 23%。
    return f"自由流通换手率 {rate:.6f}".rstrip("0").rstrip(".") + "%"


def _reason(r) -> str:
    if r.b_excluded:
        return f"B 组排除，量比 {_ratio(r.ratio)}，{_free_turnover(r.turnover_rate_f)}"
    if r.group == "待核验":
        if B_RATIO_THRESHOLD < r.ratio <= 5 and not (0 <= r.turnover_rate_f < np.inf):
            return f"量比 {_ratio(r.ratio)}，自由流通换手率缺失或无效"
        if r.t_board_status not in ("未触板", "未核验五分钟"):
            return r.t_board_status
        if a_amount_ok(r.ratio, r.amount_yi) and not (0 <= r.turnover_rate_f < np.inf):
            return "自由流通换手率缺失或无效"
        return "日线或复权数据不全"
    if r.passed_board_break:
        return f"炸板，完整封板线 {r.t_full_bars} 根"
    if not 0 < r.ratio <= 5:
        return f"量比 {r.ratio:.2f} 超出范围"
    reasons = []
    if pd.notna(r.t_board_touch) and r.t_board_touch:
        reasons.append("触板")
    if r.ratio > 4:
        reasons.append(f"量比 {r.ratio:.2f}")
    if r.ratio <= 4 and not a_amount_ok(r.ratio, r.amount_yi):
        reasons.append(f"成交额 {_amount(r.amount_yi)} 亿" + ("（低量比须低于 2 亿）" if r.ratio < 1.5 else ""))
    if r.turnover_rate_f >= A_FREE_TURNOVER_MAX:
        reasons.append(_free_turnover(r.turnover_rate_f))
    if r.ratio >= 1.5 and not r.support:
        reasons.append("刺破前收")
    return "，".join(reasons) or "未通过筛选"


def sections(target: str, future: list[str], rows: pd.DataFrame) -> tuple[list[str], bool, bool]:
    """返回飞书各分区、是否有候选、是否有数据缺口。"""
    def date_at(index, fallback):
        if len(future) <= index:
            return fallback
        day = future[index]
        return f"{day[:4]}-{day[4:6]}-{day[6:]}"

    next_day = date_at(0, "下一交易日")
    if rows.empty:
        return [f"**{next_day} · 无新开仓计划**\n信号日涨停洗盘策略无命中。", RULES], False, False
    plan = classify(rows, target)
    a = plan[plan.group == "A"]
    b = plan[plan.group == "B"]
    pending = plan[plan.group == "待核验"]
    dropped = plan[plan.group == "排除"]
    extra = (plan.group == "超额").sum()
    active = bool(len(a) + len(b))
    action = "交易计划" if active else ("暂无可确认名单" if len(pending) else "无新开仓计划")
    parts = [f"**{next_day} · {action}**\n命中 {len(plan)} 只　｜　A 隔夜 {len(a)} 只　｜　B 观察 {len(b)} 只"]
    if not a.empty:
        lines = ["**A 组　隔夜委托**　信号日收盘价上浮 1% 向下取分，不超过次日涨停价"]
        if a.ratio.lt(1.5).any():
            lines.append("量比低于 1.5 时，成交额须低于 2 亿，含不足 1 亿。两档共用 3 个名额。")
        for r in a.itertuples():
            lines.append(f"**{r.name}** {r.ts_code}　收 {r.t_close_raw:.2f}　"
                         f"**参考限价 {a_limit_price(r.t_close_raw):.2f} 元**\n"
                         f"量比 {_ratio(r.ratio)} · 成交 {_amount(r.amount_yi)} 亿 · {_free_turnover(r.turnover_rate_f)}")
        if extra:
            lines.append(f"已按种子 {SEED} 从 {len(a) + extra} 只中抽取 3 只，其余不转 B 组。")
        lines.append("09:25 核对成交，申请撤销未成交部分，不等回落。09:30 起确认撤单结果。"
                     "撤单生效前若成交，按实际成交均价执行原卖出规则。")
        parts.append("\n".join(lines))
    if not b.empty:
        lines = ["**B 组　09:25 核对开盘价**　低开 0.8%～4.5%，含两端",
                 f"信号日{B_EXCLUSION_RULE}。"]
        for r in b.itertuples():
            lo, hi = opening_range(r.t_close_raw)
            tag = "触板未炸" if r.t_board_touch else "未触板"
            rate = (f" · {_free_turnover(r.turnover_rate_f)}"
                    if r.ratio > B_RATIO_THRESHOLD else "")
            lines.append(f"**{r.name}** {r.ts_code}　开盘 **{lo}～{hi} 元**\n"
                         f"收 {r.t_close_raw:.2f} · 量比 {_ratio(r.ratio)}{rate} · {tag}")
        lines.append("仅区间内有效，筛后最多 3 只，超额按种子 999 抽取。\n"
                     "限价取开盘价 × 1.01 向下取分与当日涨停价的较低值，未成交不追。")
        parts.append("\n".join(lines))
    if not pending.empty:
        parts.append(f"**数据待核验 · {len(pending)} 只暂不参与**\n" + "\n".join(
            f"{r.name} {r.ts_code}　{_reason(r)}" for r in pending.itertuples()))
    if not dropped.empty:
        lines = [f"**未入选 · {len(dropped)} 只**"]
        lines.extend(f"{r.name} {r.ts_code}　{_reason(r)}" for r in dropped.head(6).itertuples())
        if len(dropped) > 6:
            lines.append("仅列前 6 只，全部命中见涨停洗盘明细。")
        parts.append("\n".join(lines))
    if active:
        parts.append("**资金与退出**\n每只上限为前一日收盘总资产的 15%，预留费用，100 股取整。先 A 后 B，B 组以券商显示的可用资金为准，持仓不重复买。\n"
                     f"若成交，{date_at(1, 'T+2')} 至 {date_at(3, 'T+4')} 按成交均价 **+4.1%** 止盈（向上取分）。"
                     "到期尾盘卖出，无法成交则顺延。")
    else:
        parts.append(RULES)
    return parts, active, not pending.empty
