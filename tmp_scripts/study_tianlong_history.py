"""天龙股份历史涨停洗盘形态及次日低开研究。"""
from pathlib import Path

import numpy as np
import pandas as pd

from quant.data import db


def main():
    d = db.read_df("""
        SELECT d.trade_date,d.open,d.high,d.low,d.close,d.pre_close,d.vol,
               l.up_limit,l.down_limit,a.adj_factor
        FROM daily d LEFT JOIN stk_limit l
          ON d.ts_code=l.ts_code AND d.trade_date=l.trade_date
        LEFT JOIN adj_factor a ON d.ts_code=a.ts_code AND d.trade_date=a.trade_date
        WHERE d.ts_code=%s ORDER BY d.trade_date
    """, ('603266.SH',))
    d['trade_date'] = d['trade_date'].astype(str)
    d = d.set_index('trade_date')
    for col in d:
        d[col] = pd.to_numeric(d[col], errors='coerce')
    cal = db.read_df("SELECT cal_date FROM trade_cal WHERE exchange='SSE' AND is_open=1 AND cal_date BETWEEN %s AND %s ORDER BY cal_date", (d.index.min(), d.index.max()))
    d = d.reindex(cal['cal_date'].astype(str))
    d.index.name = 'date'
    limit = (d.close >= d.up_limit - 1e-9) & d.up_limit.gt(0)
    vol = d.vol / d.vol.shift(1)
    gap = d.open / d.pre_close - 1
    change = d.close / d.pre_close - 1
    support = d.low * d.adj_factor >= (d.close * d.adj_factor).shift(1)
    signal = limit.shift(1, fill_value=False) & (d.close < d.open) & (d.close * d.adj_factor >= (d.close * d.adj_factor).shift(1)) & (vol > 1.5)
    selected = signal & gap.between(0, .11) & change.between(0, .11) & support
    rows = []
    for i in np.flatnonzero(selected.to_numpy()):
        if i + 4 >= len(d):
            continue
        t = d.iloc[i]
        entry = d.iloc[i + 1]
        if pd.isna(entry.open) or entry.open <= 0 or pd.isna(entry.adj_factor):
            continue
        buy = entry.open * entry.adj_factor
        target = .041
        sell_ret, mode, exit_day = np.nan, '', ''
        for k in range(2, 5):
            bar = d.iloc[i + k]
            op = bar.open * bar.adj_factor / buy - 1
            hi = bar.high * bar.adj_factor / buy - 1
            if op > target or hi >= target:
                sell_ret = op if op > target else target
                mode = f'T+{k} 开盘' if op > target else f'T+{k} 盘中'
                exit_day = d.index[i + k]
                break
        if not np.isfinite(sell_ret):
            for j in range(i + 4, min(i + 15, len(d))):
                bar = d.iloc[j]
                if j == i + 4:
                    if pd.isna(bar.close) or (bar.down_limit > 0 and bar.close <= bar.down_limit + 1e-6):
                        continue
                    sell_ret = bar.close * bar.adj_factor / buy - 1
                    mode = 'T+4 收盘'
                else:
                    if pd.isna(bar.open) or (bar.down_limit > 0 and bar.open <= bar.down_limit + 1e-6):
                        continue
                    sell_ret = bar.open * bar.adj_factor / buy - 1
                    mode = '顺延开盘'
                exit_day = d.index[j]
                break
        rows.append({'date': d.index[i], 'volume_ratio': vol.iloc[i], 'open_gap': gap.iloc[i],
                     'close_change': change.iloc[i], 'next_gap': entry.open / t.close - 1,
                     'gross_return': sell_ret, 'net_approx': sell_ret - .00082,
                     'exit_mode': mode, 'exit_date': exit_day})
    result = pd.DataFrame(rows)
    out = Path('outputs/tianlong_history')
    out.mkdir(parents=True, exist_ok=True)
    result.to_csv(out / 'signals.csv', index=False, encoding='utf-8-sig')
    adj = (d.close * d.adj_factor).dropna()
    years = []
    previous = None
    for year, prices in adj.groupby(adj.index.str[:4]):
        start = previous if previous is not None else prices.iloc[0]
        years.append({'year': year, 'return': prices.iloc[-1] / start - 1,
                      'drawdown': (prices / prices.cummax() - 1).min()})
        previous = prices.iloc[-1]
    annual = pd.DataFrame(years)
    annual.to_csv(out / 'yearly.csv', index=False, encoding='utf-8-sig')
    print('年度复权收盘收益及年内回撤')
    print(annual.to_string(index=False))
    print('全期收盘最大回撤', (adj / adj.cummax() - 1).min())
    print('基础信号', int(signal.sum()), '加高开收涨及最低价支撑', int(selected.sum()))
    detail = []
    for _, row in result.iterrows():
        i = d.index.get_loc(row['date'])
        for k in range(5):
            bar = d.iloc[i + k]
            detail.append({'signal_date': row['date'], 'offset': k, 'date': d.index[i + k],
                           'open': bar.open, 'high': bar.high, 'low': bar.low, 'close': bar.close})
    pd.DataFrame(detail).to_csv(out / 'paths.csv', index=False, encoding='utf-8-sig')
    print('行情范围', d.index.min(), d.index.max(), '涨停次数', int(limit.sum()))
    for label, mask in [('全部形态', result.net_approx.notna()),
                        ('量比>4', result.volume_ratio > 4),
                        ('量比>4且低开2～3%', (result.volume_ratio > 4) & result.next_gap.between(-.03, -.02)),
                        ('量比6～10且低开2～3%', result.volume_ratio.between(6, 10) & result.next_gap.between(-.03, -.02))]:
        g = result.loc[mask].dropna(subset=['net_approx'])
        print(label, 'n=', len(g), '均值=', g.net_approx.mean(), '胜率=', (g.net_approx > 0).mean())
        if '且低开' in label:
            print(g.to_string(index=False))
    print('逐笔结果', (out / 'signals.csv').resolve())


if __name__ == '__main__':
    main()
