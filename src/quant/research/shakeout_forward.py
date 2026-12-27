"""涨停洗盘：固定样本、每日限额、按年向前选参。百分比参数均用百分数。"""
from dataclasses import dataclass
from itertools import product
import zlib

import numpy as np
import pandas as pd

from quant.research.shakeout_events import OUT, PAST, FUTURE, features

DEST = OUT / "forward_20261225"
CURRENT = (5, 15, -4.5, -.8, True, False)
PREVIOUS = (5, 0, -4.5, -.8, True, False)
NARROW = (5, 15, -3, -2, True, False)
BASE_EXIT = (4, "4.1")
EXITS = [(n, key) for n in range(2, 7)
         for key in ("2", "3", "4", "4.1", "5", "6", "8", "10", "到期", "顺势", "三档", "反向", "递减")]
EXITS.append((2, "次开"))
YEARS = np.arange(2018, 2027)


def inputs():
    a = dict(np.load(OUT / "windows.npz"))
    f = features(pd.read_parquet(OUT / "hits.parquet"), a)
    if a["dates"][-1] != "20261225" or not f.day.is_monotonic_increasing:
        raise ValueError("需要按日期排序的 20261225 研究快照")
    i = PAST
    f["raw_gap"] = 100 * (a["open"][:, i+1] / a["close"][:, i] - 1)
    f["support"] = a["low"][:, i]*a["adj_factor"][:, i] >= a["close"][:, i-1]*a["adj_factor"][:, i-1]
    f["through"] = a["low"][:, i+1] < a["open"][:, i+1] - 1e-6
    f["mean_amt"] = a["amount"][:, i-21:i-1].mean(axis=1)/1e5
    f["prev_turn_proxy"] = f.turn / f.vr
    f["relative"] = f.ret20 - f.idx20
    f["gap_atr"] = f.raw_gap / f["range"]
    f["below_vwap"] = 100 * ((1+f.raw_gap/100)*(1+f.vwap/100)-1)
    return f, a


def screen(f, spec):
    vr, turn, lo, hi, support, intact = spec
    take = (f.gap.between(-1e-7, 11+1e-7) & f.chg.between(-1e-7, 11+1e-7)
            & f.raw_gap.between(lo-1e-7, hi+1e-7) & (f.vr >= 1.5-1e-9))
    if vr:
        take &= f.vr <= vr+1e-9
    if turn:
        take &= f.turn < turn
    if support:
        take &= f.support
    if intact:
        take &= f.touch == 0
    return take.to_numpy()


def filters(f):
    """粗阈值，每次只加一条或一个区间，不优化分位点。"""
    cfg = {
        "amount": (2, 5, 10, 20), "price": (5, 10, 20), "mv": (30, 80, 150),
        "gap": (3, 5, 8), "chg": (1, 2, 4), "floor": (0, 1, 2),
        "body": (2, 4, 6), "upper": (1, 3), "lower": (1, 3), "range": (6, 9, 12),
        "clv": (.2, .5), "vwap": (-3, -1), "board_body": (1, 5, 9),
        "board_amt": (.5, 2, 5), "board_range": (1, 5, 10), "one": (1,),
        "repeat": (1,), "board_v5": (1, 2, 3), "surge20": (3, 6, 10),
        "vol20": (2, 4), "break20": (-5, 0, 10), "ret3": (10, 20),
        "ret5": (10, 20, 30), "ret10": (10, 20, 30), "ret20": (10, 30, 50),
        "pre5": (-5, 0, 10), "pre20": (-10, 0, 20), "breadth": (30, 50, 70),
        "idx1": (-1, 0, 1), "idx5": (-3, 0, 3), "idx20": (-5, 0, 5),
        "count": (3, 6, 10), "hot": (30, 60, 90), "mean_amt": (.5, 1, 2, 5),
        "prev_turn_proxy": (2, 5, 10), "relative": (10, 30), "gap_atr": (-.6, -.3),
        "below_vwap": (-6, -3), "vs_low": (-2, 0), "vs_board": (-2, 0, 2),
    }
    masks = {"不加": np.ones(len(f), bool)}
    for key, cuts in cfg.items():
        x = f[key].round(8).to_numpy()
        for cut in cuts:
            masks[f"{key}<{cut}"] = x < cut
            masks[f"{key}>={cut}"] = x >= cut
    for lo, hi in [(1, 5), (1, 10), (2, 10)]:
        masks[f"amount[{lo},{hi})"] = ((f.amount >= lo) & (f.amount < hi)).to_numpy()
    return masks


def target(key, gain, k):
    """买入日收盘后设定，均相对买入基准价。"""
    if key == "顺势":
        return np.where(gain <= 0, .02, .06)
    if key == "反向":
        return np.where(gain <= 0, .06, .02)
    if key == "三档":
        return np.select([gain <= -.03, gain <= .03], [0., .041], default=.08)
    if key == "递减":
        return max(.02, .06-.02*(k-2))
    if key in ("到期", "次开"):
        return np.inf
    return float(key)/100


@dataclass
class Result:
    pnl: np.ndarray
    rate: np.ndarray
    hold: np.ndarray
    hit: np.ndarray
    marked: np.ndarray
    cost: np.ndarray


def simulate(a, rule, slip=.001, strict=True):
    """严格口径调除权、穿过目标、停牌顺延。复核口径沿用用户脚本的原价结算。"""
    n, key = rule
    i = PAST
    o, h, c, af, dn, s = (a[k] for k in "open high close adj_factor down_limit suspend_type".split())
    b = o[:, i+1]
    basis = af[:, i+1]
    gain = c[:, i+1]/b-1
    out = np.zeros(len(b), int)
    value = np.full(len(b), np.nan)
    hit = np.zeros(len(b), bool)
    last = np.zeros(len(b))
    last_k = np.zeros(len(b), int)
    for k in range(1, min(FUTURE, n+10)+1):
        j = i+k
        ratio = af[:, j] / basis
        known = (c[:, j] > 0) & (ratio > 0)
        last[known] = (c[:, j]*ratio)[known]
        last_k[known] = k
        if k < 2:
            continue
        can = (out == 0) & known & (o[:, j] > 0)
        if strict:
            can &= np.isnan(s[:, j]) & (dn[:, j] > 0)
        op = o[:, j]
        sellable = ~(op <= dn[:, j]+1e-6)
        if k > n or key == "次开":
            now = can & sellable
            px = op
        else:
            t = target(key, gain, k)
            if strict:
                limit = np.ceil(b*(1+t)/ratio*100-1e-8)/100
                opened = can & sellable & (op > limit+1e-6)
                touched = can & ~opened & (h[:, j] > limit+1e-6) & (limit > dn[:, j])
            else:
                limit = np.minimum(b*(1+t), h[:, j])
                opened = can & (op*af[:, j]/(b*basis)-1 > t)
                touched = can & ~opened & (h[:, j]*af[:, j]/(b*basis)-1 >= t)
            close = can & ~opened & ~touched & (k == n) & ~(c[:, j] <= dn[:, j]+1e-6)
            now = opened | touched | close
            hit |= opened | touched
            px = np.where(opened, op, np.where(touched, limit, c[:, j]))
        value[now] = (px*ratio if strict else px)[now]
        out[now] = k
    marked = out == 0
    out[marked] = last_k[marked]
    value[marked] = last[marked]
    shares = 100*np.floor(100000/(100*b*(1+slip)))
    pay = shares*b*(1+slip)
    cost = pay*1.00001+np.maximum(5, pay*.00015)
    sale = shares*value*(1-slip)
    pnl = sale*.99949-np.maximum(5, sale*.00015)-cost
    return Result(pnl, 100*pnl/cost, out, hit, marked, cost)


def allocation(f, mask, seed=None):
    """按代码排序抽样或对所有等概率三选组合求精确期望。"""
    mask = np.asarray(mask, dtype=bool)
    d = f.day.to_numpy()
    idx = np.flatnonzero(mask)
    counts = np.bincount(d[idx], minlength=d.max()+1)
    if seed is None:
        return mask * (3 / np.maximum(counts[d], 3))
    keep = np.asarray(mask, bool).copy()
    for day in np.flatnonzero(counts > 3):
        group = idx[d[idx] == day]
        group = group[np.argsort(f.ts_code.to_numpy()[group])]
        salt = zlib.crc32(f.trade_date.iat[group[0]].encode("utf-8"))
        rng = np.random.default_rng((seed+salt) % 2**32)
        keep[group] = False
        keep[rng.choice(group, size=3, replace=False)] = True
    return keep.astype(float)


def universe(f, a):
    return ((f.day.to_numpy()+6 < len(a["dates"])) & (a["open"][:, PAST+1] > 0)
            & (a["open"][:, PAST+1] < a["up_limit"][:, PAST+1]-1e-6)
            & np.isnan(a["suspend_type"][:, PAST+1]))


def save(rows, name):
    pd.DataFrame(rows).to_csv(DEST / (name+".csv"), index=False, encoding="utf-8-sig",
                              float_format="%.7f")


def core_pool():
    combos = product((4, 5, 6, 0), (10, 15, 20, 0), (-3.5, -4.5, -5.5),
                     (-.5, -.8, -1.25), (True, False), (False, True))
    return [CURRENT] + [k for k in combos if k != CURRENT]


def annual(f, weights, results, learn):
    """以信号年聚合，训练时剔除每段截止日之后才可能完成的标签。"""
    w = np.atleast_2d(weights)
    values = np.atleast_2d(results)
    y = f.year.to_numpy()
    rows = []
    for year in YEARS:
        ix = (y == year) & learn
        rows.append((w[:, ix] @ values[:, ix].T).ravel())
    return np.stack(rows, axis=1)


def choose(pnl, rates, counts, complexity):
    """只使用训练年份，按年度增量净利润减一年际标准误和复杂度代价排序。"""
    diff = pnl - pnl[0]
    avg = rates.sum(axis=1)/counts.sum(axis=1).clip(1)
    enough = (counts >= np.maximum(20, counts[0]*.5)).all(axis=1)
    # 每改一个条件收取每年 5000 元的入选门槛；单笔均值相对基准容忍 0.10 个百分点。
    score = (diff.mean(axis=1)-diff.std(axis=1, ddof=1)/np.sqrt(diff.shape[1])
             - 5000*np.asarray(complexity))
    score[~enough | (avg < avg[0]-.10)] = -np.inf
    score[0] = 0
    return int(np.argmax(score)), score


def summary(w, r):
    w = np.asarray(w, dtype=float)
    good = w > 0
    v = w[good]
    amount = v.sum()
    rate = r.rate[good]
    if not amount:
        return {"笔数": 0}
    ix = rate.argsort()
    tail = np.diff(np.minimum(np.r_[0, v[ix].cumsum()], amount*.05))
    return dict(笔数=round(amount, 3), 利润=v@r.pnl[good], 均值=v@rate/amount,
                胜率=100*(v@(rate > 0))/amount, 尾部5=tail@rate[ix]/tail.sum(),
                持仓日=v@r.hold[good]/amount, 每仓日元=(v@r.pnl[good])/(v@r.hold[good]),
                命中目标=100*(v@r.hit[good])/amount, 估值笔数=v@r.marked[good])


def walk(f, a, valid, outcomes):
    """分开考察调整原参数、增加一项、改变退出、三者依次选择。"""
    specs = core_pool()
    extra = filters(f)
    exits = [BASE_EXIT]+[k for k in EXITS if k != BASE_EXIT]
    y = f.year.to_numpy()
    baseline = outcomes[BASE_EXIT]
    all_weights = np.stack([allocation(f, screen(f, k) & valid) for k in specs])
    idx = np.flatnonzero(valid & screen(f, (0, 0, -5.5, -.5, False, False)))
    # 限定为搜索范围的并集，避免其他不可买事件的 NaN 参与矩阵乘法。
    assert np.isfinite([r.rate[idx] for r in outcomes.values()]).all()
    universe_mask = np.zeros(len(f), bool)
    universe_mask[idx] = True
    pool = {}
    selected, tables, paths = [], [], {}
    for test in range(2022, 2028):
        first = np.searchsorted(a["dates"], str(test))
        learn = universe_mask & (f.day.to_numpy()+FUTURE < first)
        if test == 2027:
            learn = universe_mask
        years = YEARS < test
        def fit(label, names, weights, choices, penalty, reference):
            pnl = annual(f, weights, [outcomes[c].pnl for c in choices], learn)[:, years]
            ret = annual(f, weights, [outcomes[c].rate for c in choices], learn)[:, years]
            n = annual(f, weights, np.ones(len(f)), learn)[:, years]
            n = np.repeat(n, len(choices), axis=0)
            pick, scores = choose(pnl, ret, n, penalty)
            if test in (2022, 2027):
                for i, key in enumerate(names):
                    tables.append(dict(截至=test-1, 方向=label, 参照=str(reference), 参数=str(key),
                                       笔数=n[i].sum(), 净利润=pnl[i].sum(),
                                       单笔=ret[i].sum()/max(n[i].sum(), 1),
                                       增利年份=int((pnl[i] > pnl[0]+.01).sum()),
                                       评分=scores[i], 入选=i==pick))
            return names[pick]

        core = fit("原参数", specs, all_weights, [BASE_EXIT],
                   [sum(i != j for i, j in zip(spec, CURRENT)) for spec in specs], CURRENT)

        def pick_filter(spec, label):
            if spec not in pool:
                mask = screen(f, spec) & valid
                pool[spec] = np.stack([allocation(f, mask & m) for m in extra.values()])
            return fit(label, list(extra), pool[spec], [BASE_EXIT], [0]+[1]*(len(extra)-1), spec)

        def pick_exit(spec, flag, label):
            w = allocation(f, valid & screen(f, spec) & extra[flag])
            penalties = [int(n != 4)+int(key != "4.1")+int(key in ("顺势", "三档", "反向", "递减"))
                         for n, key in exits]
            return fit(label, exits, w, exits, penalties, (spec, flag))

        addon = pick_filter(CURRENT, "当前加一项")
        joint_filter = pick_filter(core, "调整后加一项")
        old_filter = pick_filter(PREVIOUS, "日志版加一项")
        narrow_filter = pick_filter(NARROW, "窄区间加一项")
        choices = {
            "当前文件": (CURRENT, "不加", BASE_EXIT),
            "上轮日志": (PREVIOUS, "不加", BASE_EXIT),
            "仅调原参数": (core, "不加", BASE_EXIT),
            "仅加一项": (CURRENT, addon, BASE_EXIT),
            "仅调退出": (CURRENT, "不加", pick_exit(CURRENT, "不加", "当前退出")),
            "日志版加一项": (PREVIOUS, old_filter, BASE_EXIT),
            "日志版调退出": (PREVIOUS, "不加", pick_exit(PREVIOUS, "不加", "日志版退出")),
            "窄区间": (NARROW, "不加", BASE_EXIT),
            "窄区间加一项": (NARROW, narrow_filter, BASE_EXIT),
            "窄区间调退出": (NARROW, "不加", pick_exit(NARROW, "不加", "窄区间退出")),
            "分步组合": (core, joint_filter, pick_exit(core, joint_filter, "分步退出")),
        }
        paths[test] = choices
        for label, (spec, flag, exit_rule) in choices.items():
            mask = valid & screen(f, spec) & extra[flag]
            w = allocation(f, mask)
            row = dict(年份=test, 方向=label, 参数=str(spec), 新条件=flag, 退出=str(exit_rule))
            if test < 2027:
                row.update(summary(w*(y == test), outcomes[exit_rule]))
            selected.append(row)
    save(tables, "search")
    save(selected, "walk")
    return paths


def main():
    DEST.mkdir(exist_ok=True, parents=True)
    f, a = inputs()
    valid = universe(f, a)
    outcomes = {k:simulate(a, k) for k in EXITS}
    paths = walk(f, a, valid, outcomes)
    print("逐年选参完成，下一期训练结果", paths[2027])
    return f, a, valid, outcomes, paths

