"""固定参数与滚动结果复核。使用统一窗口、同一批信号和配对月度利润。"""
from itertools import product

import numpy as np
import pandas as pd

from quant.research.shakeout_forward import (
    BASE_EXIT, CURRENT, PREVIOUS, NARROW, EXITS, YEARS, PAST, FUTURE, allocation,
    screen, simulate, summary, save, filters, core_pool,
)
from quant.research.shakeout_diagnostics import resolve_long_halts


def account(f, a, mask, r, start, resumed):
    """百万初始资金，收盘盯市，卖出款次日可用，按信号日确定名额，不补单。"""
    first = np.searchsorted(a["dates"], str(start))
    days = f.day.to_numpy()
    ids = f.ts_code.to_numpy()
    cash = 1e6
    pos = {}
    nav = []
    count = 0
    ordered = {}
    for j in np.flatnonzero(allocation(f, mask, 1997)):
        if days[j] >= first:
            ordered.setdefault(days[j]+1, []).append(j)
    for day in range(first, len(a["dates"])):
        for j in ordered.get(day, []):
            if len(pos) >= 10 or ids[j] in pos or cash < r.cost[j]:
                continue
            cash -= r.cost[j]
            count += 1
            pos[ids[j]] = (j, r.cost[j])
        value = 0.
        for symbol, (j, prev) in list(pos.items()):
            k = day-days[j]
            if r.marked[j] and j in resumed and day >= resumed[j][0]:
                cash += r.cost[j]*(1+resumed[j][1]/100)
                del pos[symbol]
                continue
            if k >= r.hold[j] and not r.marked[j]:
                cash += r.cost[j]+r.pnl[j]
                del pos[symbol]
                continue
            if k <= FUTURE:
                price = a["close"][j, PAST+k]*a["adj_factor"][j, PAST+k]/a["adj_factor"][j, PAST+1]
                if price > 0:
                    shares = 100*np.floor(100000/(100*a["open"][j, PAST+1]*1.001))
                    prev = price*shares
                    pos[symbol] = (j, prev)
            value += prev
        nav.append((cash+value)/1e6)
    nav = np.array(nav)
    return dict(笔数=count, 累计=100*(nav[-1]-1), 最大回撤=100*(nav/np.maximum.accumulate(nav)-1).min(),
                未平仓=len(pos))


def paired(monthly, seed=2525):
    """同一月份同号翻转，双侧 max-|t| 近似校正整组搜索。"""
    diff = monthly-monthly[0]
    denom = np.linalg.norm(diff, axis=1)
    normalized = diff/np.where(denom > 1e-8, denom, np.inf)[:, None]
    stat = np.abs(normalized.sum(axis=1))
    rng = np.random.default_rng(seed)
    sims = np.abs(normalized @ rng.choice([-1., 1.], (diff.shape[1], 5000)))
    raw = ((sims >= stat[:, None]-1e-10).sum(axis=1)+1)/5001
    adjusted = ((sims.max(axis=0) >= stat[:, None]-1e-10).sum(axis=1)+1)/5001
    return raw, adjusted


def checks(f, a, valid, results):
    y = f.year.to_numpy()
    months, month = np.unique(f.trade_date.str[:6], return_inverse=True)
    mx = len(months)
    r = results[BASE_EXIT]
    flags = filters(f)
    def group_test(label, names, masks, exits):
        profits = []
        for mask in masks:
            w = allocation(f, mask & valid)
            idx = np.flatnonzero(w)
            for k in exits:
                profits.append(np.bincount(month[idx], weights=w[idx]*results[k].pnl[idx], minlength=mx))
        data = np.stack(profits)
        raw, adjusted = paired(data)
        for i, name in enumerate(names):
            diff = data[i]-data[0]
            records.append(dict(组=label, 条件=str(name), 净利润=data[i].sum(), 增利=diff.sum(),
                                去最好月增利=diff.sum()-diff.max(), 双侧p=raw[i], 组内校正p=adjusted[i]))
    records = []
    grid = core_pool()
    group_test("原参数", grid, (screen(f, sp) for sp in grid), [BASE_EXIT])
    configs = {}
    for label, sp in (("当前", CURRENT), ("日志", PREVIOUS), ("窄区间", NARROW)):
        base = screen(f, sp)
        group_test(label+"加一项", flags, (base & m for m in flags.values()), [BASE_EXIT])
        policies = [BASE_EXIT]+[e for e in EXITS if e != BASE_EXIT]
        group_test(label+"止盈", policies, [base], policies)
        configs[label] = base
        configs[label+"相对30"] = base & flags["relative<30"]
        configs[label+"前高10"] = base & flags["break20<10"]
    configs["收窄低开不限换手"] = screen(f, (5, 0, -3.5, -.8, True, False))
    save(records, "multiplicity")
    portfolio_rules = [BASE_EXIT, (4,"5"), (4,"10"), (4,"到期"), (6,"5")]
    needs = np.logical_or.reduce([results[k].marked for k in portfolio_rules])
    pending = valid & needs & np.logical_or.reduce(list(configs.values()))
    halted = f[pending].assign(
        method="估值", buy=a["open"][:, PAST+1][pending],
        offset=0, net=0., exit_date="")
    halted = resolve_long_halts(halted, a)
    resumed = {j:(np.searchsorted(a["dates"], row.exit_date), row.net) for j,row in halted.iterrows()}
    save(halted[["trade_date","ts_code","exit_date","net","method"]], "halts")

    # 统一按持有到 T+6 预留窗口，日内穿价只做成交压力情景。
    yearly, stress, exits, capital, detail, nearby = [], [], [], [], [], []
    alt = simulate(a, BASE_EXIT, slip=.003)
    years = {"全期": np.ones(len(f), bool), "2022至2026": y >= 2022,
             "近两年": y >= 2025, **{str(k):y == k for k in YEARS}}
    for label, mask in configs.items():
        w = allocation(f, mask & valid)
        seeded = allocation(f, mask & valid, 1997)
        for period, condition in years.items():
            yearly.append(dict(规则=label, 期间=period, **summary(w*condition, r)))
        for case, weights, res in (("均值", w, r), ("1997", seeded, r),
                                   ("千三", w, alt), ("回踩", w*f.through.to_numpy(), r),
                                   ("去2026年1月", w*~f.trade_date.str.startswith("202601").to_numpy(), r),
                                   ("剔除缺20日", w*f.relative.notna().to_numpy(), r)):
            for p in ("全期", "2022至2026", "近两年", "2026"):
                stress.append(dict(规则=label, 情景=case, 期间=p, **summary(weights*years[p], res)))
        for rule in EXITS:
            res = results[rule]
            for p in ("全期", "2022至2026", "近两年", "2026"):
                exits.append(dict(规则=label, 期间=p, 最晚=rule[0], 目标=rule[1],
                                  **summary(w*years[p], res)))
        for rule in portfolio_rules:
            for start in (2018, 2022, 2025):
                capital.append(dict(规则=label, 止盈=str(rule), 起点=start,
                                    **account(f, a, valid & mask, results[rule], start, resumed)))
        idx = np.flatnonzero(w)
        detail.append(pd.DataFrame(dict(规则=label, 信号日=f.trade_date.to_numpy()[idx],
                                        代码=f.ts_code.to_numpy()[idx], 抽中概率=w[idx],
                                        固定种子选中=seeded[idx], 相对涨幅=f.relative.to_numpy()[idx],
                                        净盈亏=r.pnl[idx], 净收益率=r.rate[idx],
                                        估值=r.marked[idx], 持仓日=r.hold[idx])))
    save(yearly,"yearly")
    save(stress,"stress")
    save(exits,"exits")
    save(capital,"accounts")
    save(pd.concat(detail),"trades")
    for turn, lo, rel in product((10, 15, 20, 0), (-3, -3.5, -4, -4.5, -5, -5.5), (0, 20, 25, 30, 35, 40)):
        mask = screen(f, (5, turn, lo, -.8, True, False)) & valid
        if rel:
            mask &= f.relative.to_numpy() < rel
        w = allocation(f, mask)
        for p in ("全期","2022至2026","近两年","2026"):
            nearby.append(dict(换手上限=turn, 低开下界=lo, 相对上限=rel, 期间=p,
                               **summary(w*years[p], r)))
    save(nearby,"nearby")


def cash_check(cash, f, a):
    """按原脚本函数逐笔对账。单独保留原始价格、卖出窗口和入选定义。"""
    h = f[["trade_date", "ts_code"]].rename(columns={"trade_date":"hit_date"}).assign(name="", industry="")
    dates = a["dates"].tolist()
    h = cash.attach_dates(h, dates, "unlimited", 4)
    rows = []
    for k in range(-2, FUTURE+1):
        p = pd.DataFrame({v:a[v][:, PAST+k] for v in
                          "open high low close pre_close vol amount adj_factor down_limit up_limit".split()})
        p["ts_code"] = h.ts_code
        p["trade_date"] = pd.Series(dates).reindex(f.day+k).to_numpy()
        p["circ_mv"] = 0.
        rows.append(p.dropna(subset=["trade_date"]))
    p = pd.concat(rows).drop_duplicates(["ts_code","trade_date"])
    prices = cash._finalize_prices(p.merge(f[["trade_date","ts_code","turn"]].rename(
        columns={"turn":"turnover_rate"}), how="left", validate="1:1"))
    cache = cash.build_price_cache(prices)
    records = []
    for rate in (.041, .05, .10):
        s = cash.build_samples(h, prices, (0,.11), (0,.11), "unlimited", ((None,None,rate),),
                               (-.045,-.008), low_break_mode="no_break", board_break_mode="any",
                               volume_ratio_range=(1.5,5), sell_n=4, compute_reasons=False)
        for label, spec in (("当前",CURRENT), ("日志",PREVIOUS), ("窄区间",NARROW),
                            ("收窄低开不限换手",(5,0,-3.5,-.8,True,False))):
            for add in (False,True):
                b = screen(f, spec)
                if add:
                    b = b & (f.relative.to_numpy()<30)
                subset = s.loc[s.included & b]
                sel,_ = cash.apply_signal_day_exclusions_to_samples(
                    subset, dict(daily_single_max_limit=3,random_seed=1997))
                inc = sel[sel.included]
                args = cash.parse_args(["--position","100000","--sell-n","4","--slippage","0","--delta","0"])
                t = cash.calc_trades(cash.build_cash_input(inc), args, calendar=dates, price_cache=cache)
                assert t.exit_status.eq("已卖出").all()
                check = simulate(a, (4,str(rate*100)), slip=0, strict=False)
                np.testing.assert_allclose(t.net_pnl, check.pnl[inc.index], atol=.00001)
                for period, g in [("全期",t), ("近两年", t[t.hit_date >= "20250101"]),
                                  *list(t.groupby(t.hit_date.str[:4]))]:
                    records.append(dict(版本=label, 相对30=add, 目标=round(rate*100,2),
                                        期间=period, 笔数=len(g), 净盈亏=g.net_pnl.sum(),
                                        均值=g.net_return.mean()*100, 胜率=100*g.net_pnl.gt(0).mean()))
    save(records,"script")


def exit_diagnostics(f, a, valid, results):
    """单独检验退出，不依赖默认参数优先的复杂度惩罚。"""
    years = f.year.to_numpy()
    rows, flow, nearby, rolling = [], [], [], []
    gain = 100*(a["close"][:, PAST+1]/a["open"][:, PAST+1]-1)
    base = results[BASE_EXIT]
    for name, spec in [("当前", CURRENT), ("日志", PREVIOUS), ("窄区间", NARROW)]:
        w = allocation(f, valid & screen(f, spec))
        for year in range(2022, 2027):
            train = (f.day.to_numpy()+FUTURE < np.searchsorted(a["dates"], str(year)))
            test = years == year
            for k, pool in [("保持", [BASE_EXIT]), ("同期限", [key for key in EXITS if key[0]==4]),
                            ("全退出", EXITS)]:
                best = max(pool, key=lambda pair: np.nansum(w*train*results[pair].pnl))
                rolling.append(dict(规则=name, 年份=year, 组=k, 训练最优=str(best),
                                    **summary(w*test, results[best])))
        for level in ("3.5", "4", "4.1", "4.5", "5", "5.5", "6", "8", "10", "到期"):
            r = results.get((4,level))
            if r is None:
                r = simulate(a,(4,level))
            for y in [0, *YEARS]:
                weight = w if not y else w*(years == y)
                nearby.append(dict(规则=name, 止盈=level, 年份=y, **summary(weight, r),
                                   相对基准利润=np.nansum(weight*(r.pnl-base.pnl))))
        for key in [BASE_EXIT, (4,"5"), (4,"10"), (4,"到期"), (4,"顺势"), (4,"三档")]:
            r = results[key]
            for label, m in [("≤-3%",gain<=-3), ("-3%至0%",(gain>-3)&(gain<=0)),
                             ("0%至3%",(gain>0)&(gain<=3)), (">3%",gain>3)]:
                rows.append(dict(规则=name, 目标=key[1], 买入日表现=label, **summary(w*m,r)))
        for k in (2,3,4):
            price = a["open"][:, PAST+1]*1.041*a["adj_factor"][:, PAST+1]/a["adj_factor"][:, PAST+k]
            opened = a["open"][:, PAST+k] > np.ceil(price*100-1e-8)/100+1e-6
            for label, flag in [("开盘超过目标",opened), ("盘中穿价",~opened)]:
                flow.append(dict(规则=name, 退出=f"T+{k}"+label,
                                 **summary(w*base.hit*(base.hold==k)*flag,base)))
        flow.append(dict(规则=name, 退出="未触发", **summary(w*~base.hit,base)))
    save(nearby,"targets")
    save(rolling,"exit_walk")
    save(rows,"tiers")
    save(flow,"exit_flow")


def relative_check(f, a, valid, base):
    """观察邻近窗口是否也有效，结果不回传选参器。"""
    rows = []
    i = PAST
    adj = a["close"]*a["adj_factor"]
    for horizon in (10, 15, 20, 25, 30):
        index_gain = pd.Series(a["market"]).pct_change(horizon).to_numpy()[a["row"]]
        rel = 100*(adj[:, i]/adj[:, i-horizon]-1-index_gain)
        for name, spec in [("当前",CURRENT), ("日志",PREVIOUS), ("窄区间",NARROW)]:
            raw = valid & screen(f,spec)
            for cap in (25, 30, 35):
                w = allocation(f, raw & (rel < cap))
                for period, year in (("全期",2018), ("近两年",2025)):
                    rows.append(dict(规则=name, 期间=period, 天数=horizon, 上限=cap,
                                     **summary(w*(f.year.to_numpy()>=year),base)))
    save(rows,"windows")
    bands = []
    for left, right in product((-3.5, -3, -2.5), (-2.0, -1.5, -1.0)):
        for turn in (15,0):
            w = allocation(f, valid & screen(f, (5,turn,left,right,True,False)))
            for period, year in (("全期",2018), ("近两年",2025)):
                bands.append(dict(换手上限=turn, 下界=left, 上界=right, 期间=period,
                                  **summary(w*(f.year.to_numpy()>=year),base)))
    save(bands, "narrow")

