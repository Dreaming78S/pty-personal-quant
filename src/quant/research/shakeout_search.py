"""对涨停洗盘事件做按时间分离的规则搜索。输入收益均为百分数。"""
from itertools import combinations

import numpy as np
import pandas as pd

from quant.research.shakeout_events import OUT

# 只用训练期量级设计粗网格。缺值不满足该条件，不影响其他候选。
GRID = {
    "count": [3, 6, 10], "mv": [25, 50, 100, 200], "turn": [5, 10, 15, 20, 30],
    "price": [5, 10, 20], "amount": [2, 5, 10, 20],
    "vr": [2, 2.5, 3, 4, 6], "ar": [2, 3, 5],
    "gap": [3, 5, 7, 9], "chg": [1, 2, 3, 5], "floor": [-2, -1, 0, 1, 2],
    "touch": [1], "body": [1, 2, 3, 5], "upper": [1, 3, 5],
    "lower": [1, 2, 3, 4], "range": [6, 8, 10, 12], "clv": [.15, .3, .5],
    "vwap": [-3, -2, -1, 0], "board_body": [1, 5, 9],
    "board_amt": [.5, 1, 2, 5], "board_range": [1, 5, 10], "repeat": [1], "one": [1],
    "breadth": [30, 50, 70], "hot": [30, 50, 80], "idx1": [-1, 0, 1],
    "idx5": [-2, 0, 3], "idx20": [-5, 0, 5, 10],
    "entry": [-6, -5, -4, -3, -2, -1, 0, 1, 2],
    "vs_board": [-3, -1, 0, 1, 3], "vs_low": [-3, -1, 0, 1, 3],
    "vs_avg": [-6, -4, -2, 0],
}
for n in (3, 5, 10, 20, 60):
    GRID[f"ret{n}"] = [5, 10, 15, 20, 30]
    GRID[f"pre{n}"] = [-5, 0, 5, 10, 20]
for n in (5, 20):
    GRID[f"vol{n}"] = [2, 3, 4, 5]
    GRID[f"break{n}"] = [-5, 0, 5, 10]
    GRID[f"board_v{n}"] = [.8, 1.5, 2, 3]
    GRID[f"surge{n}"] = [2, 4, 6, 8]
OPEN = {"entry", "vs_board", "vs_low", "vs_avg"}
PERIODS = {"训练": (2018, 2022), "验证": (2023, 2024), "留出": (2025, 2026)}


def conditions(f):
    masks = {}
    for name, cuts in GRID.items():
        x = f[name].round(8).to_numpy()
        for cut in cuts:
            masks[f"{name}>={cut}"] = x >= cut
            masks[f"{name}<{cut}"] = x < cut
        if name == "entry":
            for lo in (-6, -5, -4, -3, -2):
                for hi in (-1, 0, 1, 2):
                    masks[f"entry[{lo},{hi}]"] = (x >= lo) & (x <= hi)
    return masks


def feature(key):
    return key.split(">")[0].split("<")[0].split("[")[0]


def period(f, label):
    lo, hi = PERIODS[label]
    return (f.year.between(lo, hi) & f.net.notna()
            & (f.exit_date.str[:4] <= str(hi))).to_numpy()


def combine(masks, keys):
    return np.logical_and.reduce([masks[k] for k in keys])


def score_batch(m, y, groups, depth, minimum, yearly):
    """逐年等权，惩罚跨年波动、小样本和额外条件；分数仅用于排序。"""
    n = m.sum(axis=1)
    ns = np.array([m[:, sl].sum(axis=1) for sl in groups])
    valid = (n >= minimum) & (ns.min(axis=0) >= yearly)
    annual = np.array([np.einsum("ij,j->i", m[:, sl], y[sl]) for sl in groups]) / ns.clip(1)
    mean = np.einsum("ij,j->i", m, y) / n.clip(1)
    sd = np.sqrt(np.maximum(0, np.einsum("ij,j->i", m, y*y) / n.clip(1) - mean**2))
    score = annual.mean(axis=0) - .35 * annual.std(axis=0) - 1.5*sd/np.sqrt(n.clip(1))
    return np.where(valid, score - .10*(depth-1), -np.inf), n, mean


def rank_rules(data, masks, rules, years, minimum, yearly):
    y = data.net.to_numpy()
    starts = np.searchsorted(data.year.to_numpy(), np.arange(years[0], years[1]+2))
    groups = [slice(a, b) for a, b in zip(starts, starts[1:])]
    scores = []
    for start in range(0, len(rules), 256):
        batch = rules[start:start+256]
        m = np.stack([combine(masks, keys) for keys in batch])
        s, n, avg = score_batch(m, y, groups, len(batch[0]), minimum, yearly)
        scores.extend((s[j], keys, n[j], avg[j]) for j, keys in enumerate(batch) if np.isfinite(s[j]))
    return sorted(scores, reverse=True)


def diverse(ranked, limit):
    seen = set()
    for row in ranked:
        family = tuple(sorted(map(feature, row[1])))
        if family not in seen:
            yield row
            seen.add(family)
            if len(seen) == limit:
                break


def search(f, mode):
    """只接收截至验证末期的数据。先穷举单/双因子，再扩展训练中靠前的组合。"""
    assert f.year.max() <= 2024 and f.year.is_monotonic_increasing
    if mode == "回踩":
        f = f[f.through]
    t, v = (f[period(f, part)] for part in ("训练", "验证"))
    tm, vm = conditions(t), conditions(v)
    names = [k for k in tm if mode != "盘后" or feature(k) not in OPEN]
    pairs = [(a, b) for a, b in combinations(names, 2) if feature(a) != feature(b)]
    rows = []
    rules = [(k,) for k in names]
    for depth in (1, 2, 3):
        ranked = rank_rules(t, tm, rules, PERIODS["训练"], 350, 40)
        short = list(diverse(ranked, 12))
        print(mode, depth, "尝试", len(rules), "达标", len(ranked), "入围", len(short), flush=True)
        val = rank_rules(v, vm, [r[1] for r in short], PERIODS["验证"], 100, 30)
        by_key = {r[1]: r for r in short}
        for vs, key, vn, va in val:
            ts, _, tn, ta = by_key[key]
            rows.append(dict(mode=mode, depth=depth, rule=" & ".join(key), train_n=tn,
                             train_mean=ta, train_score=ts, valid_n=vn, valid_mean=va,
                             valid_score=vs, score=.5*ts + .5*vs))
        if depth == 1:
            rules = pairs
        elif depth == 2:
            rules = sorted({tuple(sorted((*pair, k))) for _, pair, _, _ in diverse(ranked, 80)
                            for k in names if feature(k) not in tuple(map(feature, pair))})
    return pd.DataFrame(rows).sort_values("score", ascending=False)


def choose(f, folder=OUT):
    train_valid = f[f.year <= 2024]
    result = pd.concat([search(train_valid, mode) for mode in ("盘后", "开盘", "回踩")])
    result.to_csv(folder / "candidates.csv", index=False, encoding="utf-8-sig")
    print(result.groupby("mode").head(5).round(3).to_string(index=False))
    return result.groupby("mode", sort=False).first().rule.to_dict()
