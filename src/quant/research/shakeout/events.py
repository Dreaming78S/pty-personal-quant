"""涨停洗盘命中研究。仅在命中日前后提取日线，不修改选股策略或缓存。"""
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from quant.data.cache import cache_path

OUT = Path("outputs/shakeout_study")
PAST, FUTURE = 62, 14
TARGET = 0.041


def extract(folder=OUT):
    """按交易日偏移对齐，停牌不压缩日期。按块扫描以限制内存。"""
    hits = pd.read_parquet(folder / "hits.parquet")
    if hits.duplicated(["trade_date", "ts_code"]).any():
        raise ValueError("命中键重复")
    idx = pd.read_parquet(cache_path("index_daily"))
    index = idx[idx.ts_code == "000852.SH"].set_index("trade_date").sort_index()
    dates = index.index
    cal = pd.read_parquet(cache_path("trade_cal"))
    days = cal.loc[(cal.exchange == "SSE") & (cal.is_open == 1)
                   & cal.cal_date.between(dates.min(), dates.max()), "cal_date"].sort_values()
    if not dates.equals(pd.Index(days)) or not hits.trade_date.isin(dates).all():
        raise ValueError("请核对交易日历、命中和指数镜像范围")
    codes = pd.Index(hits.ts_code.unique())
    row = dates.get_indexer(hits.trade_date)
    col = codes.get_indexer(hits.ts_code)
    windows = row[:, None] + np.arange(-PAST, FUTURE + 1)
    size = len(dates)
    valid = (windows >= 0) & (windows < size)
    keys, inverse = np.unique((col[:, None] * size + windows)[valid], return_inverse=True)
    lookup = np.full(size * len(codes), -1, dtype=np.int32)
    lookup[keys] = np.arange(len(keys))
    fields = {"daily": "open high low close pre_close vol amount",
              "stk_limit": "up_limit down_limit", "adj_factor": "adj_factor",
              "suspend_d": "suspend_type"}
    arrays = {}
    breadth = np.zeros((3, size))
    for table, names in fields.items():
        print("扫描", table, flush=True)
        cols = names.split()
        values = {c: np.full(len(keys), np.nan) for c in cols}
        for batch in pq.ParquetFile(cache_path(table)).iter_batches(
                columns=["ts_code", "trade_date"] + cols, batch_size=262144):
            ticker = batch.column("ts_code")
            d = pc.index_in(batch.column("trade_date"), value_set=pa.array(dates)).fill_null(-1).to_numpy()
            s = pc.index_in(ticker, value_set=pa.array(codes)).fill_null(-1).to_numpy()
            if table == "daily":
                main = pc.match_substring_regex(ticker, "^(00|60)").to_numpy(zero_copy_only=False)
                ret = batch.column("close").to_numpy(zero_copy_only=False) / batch.column("pre_close").to_numpy(zero_copy_only=False) - 1
                for j, m in enumerate([np.isfinite(ret), ret > 0, ret >= .095]):
                    breadth[j] += np.bincount(d[(d >= 0) & main & m], minlength=size)
            loc = lookup[s * size + d]
            keep = (s >= 0) & (d >= 0) & (loc >= 0)
            if table == "suspend_d":
                keep &= pc.equal(batch.column("suspend_type"), "S").to_numpy(zero_copy_only=False)
                values["suspend_type"][loc[keep]] = 1
            else:
                for c in cols:
                    values[c][loc[keep]] = batch.column(c).to_numpy(zero_copy_only=False)[keep]
        for c, v in values.items():
            w = np.full(windows.shape, np.nan)
            w[valid] = v[inverse]
            arrays[c] = w
    np.savez_compressed(folder / "windows.npz", **arrays, dates=dates.to_numpy(dtype=str),
                        row=row, ticker=hits.ts_code.to_numpy(dtype=str),
                        market=index.close.to_numpy(), breadth=breadth[1] / breadth[0],
                        hot=breadth[2])


def features(h, a):
    """特征统一使用百分数。只有竞价组使用 T+1 开盘信息。"""
    r = a["row"]
    if not (np.array_equal(a["dates"][r], h.trade_date) and np.array_equal(a["ticker"], h.ts_code)):
        raise ValueError("行情切片与命中快照不一致")
    i = PAST
    o, c, l, hi, v, amt, p, up, af = (a[k] for k in
        "open close low high vol amount pre_close up_limit adj_factor".split())
    adj = c * af
    prev = p[:, i]
    b = o[:, i + 1]
    f = h[["trade_date", "ts_code"]].copy()
    f["day"] = r
    f["year"] = h.trade_date.str[:4].astype(int)
    f["count"] = h.groupby("trade_date").ts_code.transform("size")
    f["mv"] = h.market_capitalization.astype(float)
    f["turn"] = h.turnover_rate.astype(float)
    f["price"] = c[:, i]
    f["amount"] = amt[:, i] / 1e5
    f["vr"] = v[:, i] / v[:, i-1]
    f["ar"] = amt[:, i] / amt[:, i-1]
    f["gap"] = 100 * (o[:, i] / prev - 1)
    f["chg"] = 100 * (c[:, i] / prev - 1)
    f["floor"] = 100 * (l[:, i] / prev - 1)
    f["touch"] = np.where(up[:, i] > 0, hi[:, i] >= up[:, i] - 1e-6, np.nan)
    f["body"] = 100 * (1 - c[:, i] / o[:, i])
    f["upper"] = 100 * (hi[:, i] - o[:, i]) / prev
    f["lower"] = 100 * (c[:, i] - l[:, i]) / prev
    f["range"] = 100 * (hi[:, i] - l[:, i]) / prev
    f["clv"] = f.lower / f["range"]
    f["vwap"] = 100 * (c[:, i] * v[:, i] / (amt[:, i] * 10) - 1)
    f["board_body"] = 100 * (c[:, i-1] / o[:, i-1] - 1)
    f["board_amt"] = amt[:, i-1] / 1e5
    f["board_range"] = 100 * (hi[:, i-1] - l[:, i-1]) / p[:, i-1]
    f["repeat"] = np.where(up[:, i-2] > 0, c[:, i-2] >= up[:, i-2] - 1e-6, np.nan)
    f["one"] = (hi[:, i-1] == l[:, i-1]).astype(int)
    for n in (3, 5, 10, 20, 60):
        f[f"ret{n}"] = 100 * (adj[:, i] / adj[:, i-n] - 1)
        f[f"pre{n}"] = 100 * (adj[:, i-2] / adj[:, i-2-n] - 1)
    for n in (5, 20):
        w = slice(i-1-n, i-1)
        f[f"vol{n}"] = 100 * np.std(c[:, w] / p[:, w], axis=1)
        f[f"break{n}"] = 100 * (adj[:, i] / np.max(hi[:, w]*af[:, w], axis=1) - 1)
        f[f"board_v{n}"] = v[:, i-1] / v[:, w].mean(axis=1)
        f[f"surge{n}"] = v[:, i] / v[:, w].mean(axis=1)
    f["breadth"] = 100 * a["breadth"][r]
    f["hot"] = a["hot"][r]
    for n in (1, 5, 20):
        f[f"idx{n}"] = pd.Series(a["market"]).pct_change(n).to_numpy()[r] * 100
    f["entry"] = 100 * (b / p[:, i+1] - 1)
    f["vs_board"] = 100 * (b * af[:, i+1] / adj[:, i-1] - 1)
    f["vs_low"] = 100 * (b / p[:, i+1] * c[:, i] / l[:, i] - 1)
    f["vs_avg"] = 100 * (b / p[:, i+1] * (1 + f.vwap / 100) - 1)
    raw_gap = np.round(100 * (b / c[:, i] - 1), 8)
    f["old"] = ((f.gap >= 0) & (f.gap <= 11) & (f.chg >= 0) & (f.chg <= 11)
                & (f.vr >= 1.5) & (l[:, i]*af[:, i] >= adj[:, i-1])
                & (raw_gap >= -4.5) & (raw_gap <= -.8))
    return f.replace([np.inf, -np.inf], np.nan)



def outcomes(a, horizon=4, target=TARGET, slip=.001):
    """开盘基准，费用含最低佣金。跨除权按复权因子近似总回报。"""
    i = PAST
    o, hi, l, c, up, dn, af, susp = (a[k] for k in
        "open high low close up_limit down_limit adj_factor suspend_type".split())
    b = o[:, i+1]
    tradable = np.isnan(susp) & (o > 0) & (dn > 0) & (af > 0)
    buy = tradable[:, i+1] & (b < up[:, i+1] - 1e-6)
    # 开盘后按开盘价挂单，至少向下穿过一档。日线无法验证异步报单成交。
    through = l[:, i+1] < b - 1e-6
    end = len(a["dates"]) - 1 - a["row"]
    shares = 100 * np.floor(1e5 / (100 * b * (1 + slip)))
    eligible = buy & (shares > 0) & (end >= horizon)
    out = np.zeros(len(b), int)
    price = np.full(len(b), np.nan)
    kind = np.full(len(b), "", dtype="U8")
    for k in range(2, horizon + 11):
        j = i + k
        can = eligible & (out == 0) & tradable[:, j]
        unlocked = o[:, j] > dn[:, j] + 1e-6
        ratio = af[:, j] / af[:, i+1]
        limit = np.ceil(b * (1 + target) / ratio * 100 - 1e-8) / 100
        if k <= horizon:
            at_open = can & unlocked & (o[:, j] > limit + 1e-6)
            intraday = can & ~at_open & (hi[:, j] > limit + 1e-6) & (limit > dn[:, j])
            close = can & ~at_open & ~intraday & (k == horizon) & (c[:, j] > dn[:, j] + 1e-6)
            price[at_open] = o[at_open, j]
            price[intraday] = limit[intraday]
            price[close] = c[close, j]
            kind[at_open], kind[intraday], kind[close] = "开盘", "止盈", "收盘"
            exit_now = at_open | intraday | close
        else:
            exit_now = can & unlocked
            price[exit_now] = o[exit_now, j]
            kind[exit_now] = "顺延"
        out[exit_now] = k
        price[exit_now] *= ratio[exit_now]
    # 未退出以最后可见复权收盘估值，保留在风险统计中，不冒充已实现。
    for k in range(horizon + 10, 0, -1):
        mark = eligible & (out == 0) & (c[:, i+k] > 0) & (af[:, i+k] > 0)
        price[mark] = c[mark, i+k] * af[mark, i+k] / af[mark, i+1]
        kind[mark] = "估值"
        out[mark] = k
    cost = shares * b * (1 + slip)
    value = shares * price * (1 - slip)
    paid = cost * 1.00001 + np.maximum(5., cost * .00015)
    received = value * .99949 - np.maximum(5., value * .00015)
    return pd.DataFrame(dict(buy=b, through=through, offset=out, method=kind,
                             net=100 * (received / paid - 1), pnl=received-paid))


def dataset(folder=OUT):
    a = dict(np.load(folder / "windows.npz"))
    h = pd.read_parquet(folder / "hits.parquet")
    f = features(h, a).join(outcomes(a))
    f["end_day"] = f.day + f.offset
    f["exit_date"] = np.where(f.offset > 0, a["dates"][f.end_day], "")
    for key, kwargs in {"fast": dict(horizon=2), "fixed": dict(target=np.inf),
                        "stress": dict(slip=.003), "free": dict(slip=0)}.items():
        f[key] = outcomes(a, **kwargs).net
    return f, a

