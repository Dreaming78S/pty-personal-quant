"""涨停洗盘二筛研究的复核表。搜索后的探索规则与事先锁定的规则分列。"""
from itertools import product

import numpy as np
import pandas as pd

from quant.research.shakeout_events import OUT, PAST
from quant.research.shakeout_search import GRID, PERIODS, conditions, combine, period


def volume_screen(f, turnover=15, ratio=4, amount=5):
    """信号日换手率（百分数）、量比（倍）、成交额（亿元）均使用严格上限。"""
    return (f.turn < turnover) & (f.vr < ratio) & (f.amount < amount)


def rules(f, winners):
    m = conditions(f)
    screens = {k: combine(m, v.split(" & ")) for k, v in winners.items()}
    vol = volume_screen(f)
    return {
        "全命中": f.net.notna(), "原规则": f.old,
        "原规则且回踩": f.old & f.through,
        "原规则且未炸板": f.old & (f.touch == 0),
        "原规则且未炸板且回踩": f.old & (f.touch == 0) & f.through,
        "原规则且炸板": f.old & (f.touch == 1),
        "仅未破昨收": f.floor >= 0, "仅开盘区间": f.entry.between(-4.5, -.8),
        "盘后搜索": screens["盘后"], "含开盘搜索": screens["开盘"],
        "回踩搜索": screens["回踩"] & f.through,
        "仅涨停前五日回撤": m["pre5<-5"], "仅当日命中数": m["count>=6"],
        "量价三项": vol, "量价且回踩": vol & f.through,
        "量价且未炸板": vol & (f.touch == 0), "量价且炸板": vol & (f.touch == 1),
        "量价且未破昨收": vol & (f.floor >= 0), "量价且破昨收": vol & (f.floor < 0),
        "量价且原规则": vol & f.old, "量价且成交额至少一亿": vol & (f.amount >= 1),
        "一至五亿且回踩": vol & (f.amount >= 1) & f.through,
        "一至五亿且未炸板": vol & (f.amount >= 1) & (f.touch == 0),
        "一至五亿且未破昨收": vol & (f.amount >= 1) & (f.floor >= 0),
        "一至五亿且开盘负五至正一": vol & (f.amount >= 1) & m["entry[-5,1]"],
        "一至五亿且开盘负五至正一且回踩": vol & (f.amount >= 1) & m["entry[-5,1]"] & f.through,
        "量价且开盘负五至正一": vol & m["entry[-5,1]"],
        "量价且开盘负五至正一且回踩": vol & m["entry[-5,1]"] & f.through,
        "仅换手": f.turn < 15, "仅量比": f.vr < 4, "仅成交额": f.amount < 5,
        "去换手": (f.vr < 4) & (f.amount < 5), "去量比": (f.turn < 15) & (f.amount < 5),
        "去成交额": (f.turn < 15) & (f.vr < 4),
    }


def summarize(g):
    y = g.net
    return dict(笔数=len(g), 信号日=g.day.nunique(), 均值=y.mean(), 中位数=y.median(),
                胜率=100*(y > 0).mean(), 日等权=g.groupby("day").net.mean().mean(),
                最差一笔=y.min(), 尾部均值=y.nsmallest(max(1, int(np.ceil(len(g)*.05)))).mean(),
                单边千三=g.stress.mean(), 无滑点=g.free.mean(), 两日退出=g.fast.mean(),
                四日无止盈=g.fixed.mean(), 估值笔数=(g.method == "估值").sum(),
                估值全损=y.mask(g.method == "估值", -100.).mean())


def intervals(f, masks, dates, samples=5000, width=20):
    """共同抽取连续交易日块，保留同日相关性、持仓重叠及两规则交集。"""
    rng = np.random.default_rng(719)
    rows = []
    for label, lo, hi in (("全期", 2018, 2026), ("留出", 2025, 2026)):
        valid = f.year.between(lo, hi) & f.net.notna()
        first = np.searchsorted(dates, str(lo))
        size = np.searchsorted(dates, str(hi+1)) - first
        starts = rng.integers(size, size=(samples, (size + width - 1)//width))
        blocks = ((starts[:, :, None] + np.arange(width)) % size).reshape(samples, -1)[:, :size]
        sims = {}
        for name in ("全命中", "原规则", "盘后搜索", "量价三项", "量价且成交额至少一亿", "量价且回踩", "原规则且回踩",
                     "量价且开盘负五至正一", "量价且开盘负五至正一且回踩"):
            g = f[valid & masks[name]]
            count = np.bincount(g.day-first, minlength=size)
            total = np.bincount(g.day-first, weights=g.net, minlength=size)
            sims[name] = total[blocks].sum(axis=1) / count[blocks].sum(axis=1)
        for left, right in (("量价三项", "原规则"), ("量价三项", "全命中"), ("量价且成交额至少一亿", "原规则"),
                            ("原规则", "全命中"), ("量价且回踩", "原规则且回踩"),
                            ("量价且开盘负五至正一", "量价三项")):
            sims[left + "减" + right] = sims[left] - sims[right]
        for name, draws in sims.items():
            low, high = np.quantile(draws, [.025, .975])
            rows.append(dict(期间=label, 规则=name, 下限=low, 上限=high))
    return pd.DataFrame(rows)


def portfolio(f, a, mask, start, auction=True):
    """100 万、最多十仓，每笔预算十万。开盘先买，卖出资金下一交易日才释放。"""
    cash = 1e6
    positions = {}
    curve = []
    n = 0
    candidates = f[mask & (f.year >= start) & (f.day + 4 < len(a["dates"]))]
    candidates = candidates.sort_values(["day", "amount", "ts_code"], ascending=[True, False, True])
    by_day = candidates.groupby("day").groups
    for day in range(np.searchsorted(a["dates"], str(start)), len(a["dates"])):
        available = min(10 - len(positions), int(cash // 100000))
        held = {f.ts_code[j] for j in positions}
        for j in by_day.get(day - 1, []):
            if available <= 0:
                break
            if f.ts_code[j] in held:
                continue
            available -= 1  # 未成交也不回头补选
            if not np.isfinite(f.net[j]):
                continue
            # 竞价前按当日涨停价预算整手，避免依赖开盘价倒推委托数量。
            cap = a["up_limit"][j, PAST+1] if auction else f.buy[j]
            shares = 100 * np.floor(100000 / (100 * cap * 1.002))
            if shares <= 0:
                continue
            amount = shares * f.buy[j] * 1.001
            paid = amount * 1.00001 + max(5., amount * .00015)
            cash -= paid
            positions[j] = (shares, paid, amount)
            n += 1
        value = 0.
        for j, (shares, paid, last) in list(positions.items()):
            k = day - f.day[j]
            if k >= f.offset[j] and f.method[j] != "估值":
                cash += paid * (1 + f.net[j]/100)
                del positions[j]
                continue
            if k <= 14:
                px = a["close"][j, PAST+k] * a["adj_factor"][j, PAST+k] / a["adj_factor"][j, PAST+1]
                if np.isfinite(px):
                    last = shares * px
                    positions[j] = (shares, paid, last)
            value += last
        curve.append((a["dates"][day], (cash+value)/1e6, len(positions), n))
    return pd.DataFrame(curve, columns=["日期", "净值", "持仓数", "累计笔数"])


def report_tables(f, a, winners, folder=OUT):
    def save(name, frame):
        frame.to_csv(folder / (name + ".csv"), index=False, encoding="utf-8-sig", float_format="%.6f")

    masks = rules(f, winners)
    parts = {"全期": f.net.notna(), **{p: period(f, p) for p in PERIODS},
             **{str(y): (f.year == y) & f.net.notna() for y in sorted(f.year.unique())}}
    rows = [dict(期间=p, 规则=name, **summarize(f[b & subset]))
            for name, b in masks.items() for p, subset in parts.items()]
    save("summary", pd.DataFrame(rows))
    save("intervals", intervals(f, masks, a["dates"]))
    rows = []
    for turn, ratio, amount in product((12, 15, 18), (3.5, 4, 4.5), (4, 5, 6)):
        g = f[volume_screen(f, turn, ratio, amount) & f.net.notna()]
        rows.append(dict(换手上限=turn, 量比上限=ratio, 成交额上限=amount, 笔数=len(g),
                         均值=g.net.mean(), 最差年=g.groupby("year").net.mean().min(),
                         近两年=g[g.year >= 2025].net.mean()))
    save("neighbors", pd.DataFrame(rows))
    rows = []
    for key, cuts in GRID.items():
        for band, group in f[f.net.notna()].groupby(
                pd.cut(f[key].round(8), [-np.inf, *cuts, np.inf], right=False), observed=True):
            rows.append(dict(指标=key, 区间=str(band), 笔数=len(group), 均值=group.net.mean(),
                             **{p: group[period(group, p)].net.mean() for p in PERIODS}))
    save("bins", pd.DataFrame(rows))
    save("rolling", rolling(f))
    stressed = resolve_long_halts(f, a)
    tests = []
    for lower, turn, ratio, amount in product((0, .5, 1, 1.5, 2), (12, 15, 18), (3.5, 4, 4.5), (4, 5, 6)):
        b = volume_screen(f, turn, ratio, amount) & (f.amount >= lower) & f.net.notna()
        tests.append(dict(成交额下限=lower, 换手上限=turn, 量比上限=ratio, 成交额上限=amount,
                          笔数=b.sum(), 均值=f.net[b].mean(), 长停压力均值=stressed.net[b].mean(),
                          近两年=f.net[b & (f.year >= 2025)].mean()))
    save("liquidity", pd.DataFrame(tests))
    save("halts", stressed.loc[f.method == "估值", ["trade_date", "ts_code", "exit_date",
                                                   "method", "net"]])
    controls = []
    for name, mask in masks.items():
        for part in ("全期", "留出"):
            g = stressed[parts[part] & stressed.net.notna()]
            selected = g[np.asarray(mask)[g.index]]
            other = g[~np.asarray(mask)[g.index]]
            diff = (selected.groupby("day").net.mean() - other.groupby("day").net.mean()).dropna()
            controls.append(dict(规则=name, 期间=part, 长停压力均值=selected.net.mean(),
                                 同日可比天数=len(diff), 同日对照差=diff.mean(),
                                 去最佳五天=selected[~selected.day.isin(
                                     selected.groupby("day").net.sum().nlargest(5).index)].net.mean()))
    save("controls", pd.DataFrame(controls))
    portfolios, curves = [], []
    for start in (2018, 2025):
        for name in ("全命中", "盘后搜索", "原规则", "量价三项", "量价且成交额至少一亿", "量价且开盘负五至正一",
                     "原规则且回踩", "量价且开盘负五至正一且回踩"):
            auction = name in ("全命中", "盘后搜索", "量价三项", "量价且成交额至少一亿")
            # 回踩成交在下单后才能知道。先按开盘信息预约资金，未穿价保留现金。
            data = stressed
            entry = name.removesuffix("且回踩")
            if name != entry:
                data = stressed.copy(deep=False)
                data["net"] = data.net.where(data.through)
            curve = portfolio(data, a, np.ones(len(f), bool) if name == "全命中" else masks[entry], start, auction)
            nav = curve["净值"]
            portfolios.append(dict(开始=start, 规则=name, 笔数=curve["累计笔数"].iloc[-1],
                                   累计收益=100*(nav.iloc[-1]-1),
                                   最大回撤=100*(nav/nav.cummax()-1).min(),
                                   平均持仓=curve["持仓数"].mean()))
            curves.append(curve.assign(开始=start, 规则=name))
    save("portfolio", pd.DataFrame(portfolios))
    save("daily_nav", pd.concat(curves))
    trades = f[["trade_date", "ts_code", "turn", "vr", "amount", "entry", "floor", "touch",
                "buy", "exit_date", "method", "net", "through", "old"]].assign(
                    量价三项=masks["量价三项"], 盘后搜索=masks["盘后搜索"],
                    一至五亿候选=masks["量价且成交额至少一亿"], 长停压力净收益=stressed.net)
    save("trades", trades)


def resolve_long_halts(f, a):
    """单独追溯超期估值。复牌后等可卖开盘，无后续行情则按全损做压力测试。"""
    from quant.data.cache import cache_path

    marked = f[f.method == "估值"]
    if marked.empty:
        return f
    filters = [("ts_code", "in", marked.ts_code.tolist())]
    bars = None
    for table, field in (("daily", "open"), ("stk_limit", "down_limit"), ("adj_factor", "adj_factor")):
        part = pd.read_parquet(cache_path(table), filters=filters, columns=["ts_code", "trade_date", field])
        bars = part if bars is None else bars.merge(part, on=["ts_code", "trade_date"])
    susp = pd.read_parquet(cache_path("suspend_d"), filters=filters)
    bars = bars.merge(susp.loc[susp.suspend_type == "S", ["trade_date", "ts_code", "suspend_type"]],
                      how="left", on=["ts_code", "trade_date"])
    days = pd.Index(a["dates"])
    result = f.copy(deep=False)
    for j, r in marked.iterrows():
        stop = min(r.day+14, len(days)-1)
        live = bars.loc[(bars.ts_code == r.ts_code) & (bars.trade_date > days[stop])
                        & (bars.trade_date <= days[-1]) & (bars.open > bars.down_limit + 1e-6)
                        & (bars.down_limit > 0) & bars.suspend_type.isna()].sort_values("trade_date")
        if live.empty:
            date, net, method = days[stop], -100., "全损假设"
        else:
            bar = live.iloc[0]
            ratio = bar.adj_factor / a["adj_factor"][j, PAST+1]
            date, method = bar.trade_date, "复牌开盘"
            net = 100*(bar.open * ratio * .999 * .99934 / (r.buy * 1.001 * 1.00016)-1)
        result.loc[j, ["exit_date", "offset", "net", "method"]] = (
            date, days.get_loc(date)-r.day, net, method)
    return result


def rolling(f):
    """在事后选定的指标族内滚动，先前各年等权，考察参数漂移。"""
    rows = []
    for year in range(2021, 2027):
        past = f[(f.year < year) & (f.exit_date < str(year)) & f.net.notna()]
        future = f[(f.year == year) & f.net.notna()]
        def rank(params):
            annual = past[volume_screen(past, *params)].groupby("year").net.mean()
            return annual.mean() - .35*annual.std(ddof=0)
        params = max(product((12, 15, 18), (3.5, 4, 4.5), (4, 5, 6)), key=rank)
        g = future[volume_screen(future, *params)]
        rows.append(dict(年份=year, 换手上限=params[0], 量比上限=params[1], 成交额上限=params[2],
                         笔数=len(g), 前期选参当年均值=g.net.mean(),
                         固定当年均值=future[volume_screen(future)].net.mean()))
    return pd.DataFrame(rows)


