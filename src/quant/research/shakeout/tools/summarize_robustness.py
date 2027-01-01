"""离线复核涨停洗盘基准逐笔结果，输出分年及资金约束统计。"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd


def portfolio(trades, seed):
    rng = np.random.default_rng(seed)
    cash = 310000.0
    positions = []
    equity = [cash]
    entries = {day: group.to_dict('records') for day, group in trades.groupby('买入日')}
    days = sorted(set(trades['买入日']) | set(trades['实际卖出日']))
    count = 0
    for day in days:
        candidates = entries.get(day, [])
        for i in rng.permutation(len(candidates)):
            row = candidates[i]
            cost = row['买入金额'] + row['买入费用']
            if len(positions) >= 3 or cash < cost or any(p[2] == row['股票代码'] for p in positions):
                continue
            cash -= cost
            positions.append((row['实际卖出日'], row['卖出金额'] - row['卖出费用'], row['股票代码'], cost))
            count += 1
        # 当日卖出资金不用于当日开盘买入。
        cash += sum(p[1] for p in positions if p[0] == day)
        positions = [p for p in positions if p[0] != day]
        # 持仓按成本计价，不能代表真实市值回撤。
        equity.append(cash + sum(p[3] for p in positions))
    a = np.array(equity)
    return count, a[-1] / 310000 - 1, (a / np.maximum.accumulate(a) - 1).min()


def main():
    parser = argparse.ArgumentParser(description='离线复核涨停洗盘逐笔结果')
    parser.add_argument('trades', help='基准回测 cash_trades.csv')
    parser.add_argument('--output', default='outputs/shakeout_robustness')
    args = parser.parse_args()
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    d = pd.read_csv(args.trades, dtype={'命中日期': str, '股票代码': str, '买入日': str, '实际卖出日': str})
    d['r'] = d['净盈亏'] / (d['买入金额'] + d['买入费用'])
    d['year'] = d['命中日期'].str[:4]
    d['month'] = d['命中日期'].str[:6]
    records = []
    for label, x in [('baseline', d), ('cap4', d[d.volume_ratio <= 4])]:
        for year, g in x.groupby('year'):
            records.append({'rule': label, 'year': year, 'n': len(g), 'mean': g.r.mean(), 'win': (g.r > 0).mean()})
        m = x.groupby('month').r.agg(['sum', 'size'])
        rng = np.random.default_rng(1997)
        idx = rng.integers(0, len(m), (10000, len(m)))
        boot = m['sum'].to_numpy()[idx].sum(axis=1) / m['size'].to_numpy()[idx].sum(axis=1)
        print(label, '月块重采样均值区间', np.quantile(boot, [.025, .975]))
    pd.DataFrame(records).to_csv(out / 'yearly.csv', index=False, encoding='utf-8-sig')
    selected = d[d.volume_ratio <= 4]
    sims = pd.DataFrame([portfolio(selected, seed) for seed in range(30)],
                        columns=['trades', 'return', 'cost_basis_drawdown'])
    sims.to_csv(out / 'portfolio_cost_basis.csv', index=False, encoding='utf-8-sig')
    print(sims.describe().to_string())


if __name__ == '__main__':
    main()
