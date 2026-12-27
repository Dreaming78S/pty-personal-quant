"""涨停洗盘参数稳健性研究。复用现有现金回测的成交及顺延规则。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tmp_scripts'))
sys.path.insert(0, str(ROOT / 'src'))
import limitup_shakeout_returns as cash


def make_plan(base, target, horizon):
    """按主回测的复权涨幅触发规则构造卖出计划。"""
    b = base.copy(deep=False)
    n = len(b)
    price = b['t1_open_raw'].to_numpy(dtype=float)
    remaining = np.isfinite(price) & (price > 0)
    exit_price = np.full(n, np.nan)
    dates = np.full(n, None, dtype=object)
    modes = np.full(n, '', dtype=object)
    offsets = np.full(n, np.nan)
    for k in range(2, horizon + 1):
        op = b[f't{k}_open_ret'].to_numpy(dtype=float)
        hi = b[f't{k}_high_ret'].to_numpy(dtype=float)
        at_open = remaining & (op > target)
        intraday = remaining & ~at_open & (hi >= target)
        exit_price[at_open] = b.loc[at_open, f't{k}_open_raw']
        exit_price[intraday] = np.minimum(price[intraday] * (1 + target), b.loc[intraday, f't{k}_high_raw'])
        for mask, label in ((at_open, '开盘'), (intraday, '盘中')):
            dates[mask] = b.loc[mask, f't{k}_date']
            modes[mask] = f'T+{k} {label}'
            offsets[mask] = k
        remaining &= ~(at_open | intraday)
    k = horizon
    valid = remaining & b[f't{k}_close_raw'].notna().to_numpy()
    exit_price[valid] = b.loc[valid, f't{k}_close_raw']
    dates[valid] = b.loc[valid, f't{k}_date']
    modes[valid] = f'T+{k} 收盘'
    offsets[valid] = k
    down = b[f't{k}_down_limit'].to_numpy(dtype=float)
    close = b[f't{k}_close_raw'].to_numpy(dtype=float)
    b = b.assign(exit_price_raw=exit_price, exit_date=dates, exit_type=modes,
                 exit_offset=offsets, exit_threshold=target,
                 final_sell_date=b[f't{k}_date'],
                 sell_limit_down=valid & (down > 0) & (close <= down + cash.LIMIT_EPS),
                 exit_status=np.where(np.isfinite(exit_price), '已卖出', '无行情'),
                 exit_error='', included=np.isfinite(exit_price))
    return b


def summarize(trades, slip):
    r = trades['net_return'].dropna().astype(float) - 2 * slip
    if r.empty:
        return {'n': 0}
    gains, losses = r[r > 0], r[r <= 0]
    return {'n': len(r), 'mean': r.mean(), 'median': r.median(),
            'win': (r > 0).mean(), 'avg_win': gains.mean(), 'avg_loss': losses.mean(),
            'worst': r.min(), 'p05': r.quantile(.05),
            'profit_factor': gains.sum() / -losses.sum() if losses.sum() < 0 else np.nan}


def main():
    parser = argparse.ArgumentParser(description='涨停洗盘稳健性检验')
    parser.add_argument('--start', default='20180101')
    parser.add_argument('--end', default='latest')
    parser.add_argument('--output', default='outputs/shakeout_robustness')
    args = parser.parse_args()
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    end = cash.resolve_end_date(args.end)
    hits = cash.attach_dates(cash.load_hits(args.start, end), cash.load_calendar(), 'unlimited', 5)
    calendar = cash.load_calendar()
    print(f'读取 {len(hits)} 条命中，加载行情', flush=True)
    prices = cash.load_prices_by_keys(cash.price_keys_for_hits(hits))
    base = cash.build_samples(hits, prices, (0, .11), (0, .11), 'unlimited',
                              ((None, None, .041),), (-.11, .11), sell_n=5,
                              compute_reasons=False)
    base = base.loc[base['passed_gap'] & base['passed_close'] &
                    base['entry_gap'].between(-.08, .03) & (base['volume_ratio'] >= 1.5)].copy()
    plans = [make_plan(base, tp, h) for tp in (.03, .041, .05, .06) for h in (2, 3, 4, 5)]
    keys = set().union(*(cash.delay_price_keys(p, calendar, 10) for p in plans))
    keys -= set(zip(prices['ts_code'], prices['trade_date']))
    if keys:
        prices = pd.concat([prices, cash.load_prices_by_keys(keys)], ignore_index=True)
    cache = cash.build_price_cache(prices)
    rows = []
    for p, (tp, h) in zip(plans, ((tp, h) for tp in (.03, .041, .05, .06) for h in (2, 3, 4, 5))):
        config = SimpleNamespace(delta=0, sell_n=h, max_delay_days=10, slippage=0,
                                 position=100000, lot_mode='floor', commission=.00015,
                                 min_commission=5, stamp=.0005, transfer=.00001)
        valid = p.loc[p['included']]
        t = cash.calc_trades(cash.build_cash_input(valid), config, calendar=calendar, price_cache=cache)
        t.index = valid.index
        t = t.loc[t['exit_status'] == '已卖出'].copy()
        features = base.loc[t.index]
        for lo, hi in ((-.045, -.008), (-.05, -.01), (-.04, -.01), (-.06, -.01), (-.08, .03)):
            for support in (True, False):
                for cap in (None, 4.0):
                    mask = features['entry_gap'].between(lo - 1e-9, hi + 1e-9)
                    if support:
                        mask &= features['passed_low_support']
                    if cap is not None:
                        mask &= features['volume_ratio'] <= cap
                    sub = t.loc[mask]
                    years = sub['hit_date'].str[:4].astype(int)
                    periods = {'train': years <= 2022, 'validation': years.between(2023, 2024),
                               'test': years >= 2025, 'all': years >= 2018}
                    for period, selected in periods.items():
                        s = sub.loc[selected]
                        for slip in (0, .001, .002):
                            rows.append({'gap_lo': lo, 'gap_hi': hi, 'support': support,
                                         'vol_cap': cap, 'tp': tp, 'horizon': h,
                                         'period': period, 'slip_per_side': slip, **summarize(s, slip)})
        print(f'完成止盈 {tp:.1%} / T+{h}', flush=True)
    pd.DataFrame(rows).to_csv(out / 'grid.csv', index=False, encoding='utf-8-sig')
    print(f'结果保存在 {out.resolve()}', flush=True)


if __name__ == '__main__':
    main()
