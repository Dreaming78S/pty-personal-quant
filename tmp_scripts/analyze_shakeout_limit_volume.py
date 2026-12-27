"""复核涨停日一字板及涨停前成交量对洗盘量比的影响。"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq


def main():
    parser = argparse.ArgumentParser(description='分析前日涨停形态与量比')
    parser.add_argument('trades', help='涨停洗盘基准 cash_trades.csv')
    args = parser.parse_args()
    trades = pd.read_csv(args.trades, dtype={'命中日期': str, '股票代码': str})
    cal = pd.read_parquet('data_cache/trade_cal.parquet')
    dates = sorted(cal.loc[(cal.exchange == 'SSE') & (cal.is_open == 1), 'cal_date'].astype(str).unique())
    positions = {date: i for i, date in enumerate(dates)}
    keys = set()
    windows = []
    for code, date in zip(trades['股票代码'], trades['命中日期']):
        i = positions.get(date, -1)
        window = [(code, dates[i-k]) for k in range(7)] if i >= 6 else []
        windows.append(window)
        keys.update(f'{c}|{d}' for c, d in window)
    wanted = pa.array(sorted(keys), type=pa.string())
    parts = []
    source = pq.ParquetFile('data_cache/daily.parquet')
    for batch in source.iter_batches(batch_size=200000, columns=['ts_code', 'trade_date', 'open', 'high', 'low', 'close', 'vol']):
        pair = pc.binary_join_element_wise(pc.cast(batch.column(0), pa.string()), pc.cast(batch.column(1), pa.string()), '|')
        filtered = batch.filter(pc.is_in(pair, value_set=wanted))
        if len(filtered):
            parts.append(filtered.to_pandas())
    bars = pd.concat(parts, ignore_index=True)
    bars['trade_date'] = bars.trade_date.astype(str)
    bars = bars.set_index(['ts_code', 'trade_date'])
    records = []
    for window in windows:
        record = {'one_word': np.nan, 'limit_vol_vs_prior5': np.nan, 'signal_vol_vs_prior5': np.nan}
        if window and all(k in bars.index for k in window):
            w = bars.loc[window]
            prev = w.iloc[1]
            avg = w.iloc[2:7].vol.mean()
            record = {'one_word': bool(abs(prev.high - prev.low) < 1e-8 and abs(prev.open - prev.close) < 1e-8),
                      'limit_vol_vs_prior5': prev.vol / avg if avg > 0 else np.nan,
                      'signal_vol_vs_prior5': w.iloc[0].vol / avg if avg > 0 else np.nan}
        records.append(record)
    data = pd.concat([trades.reset_index(drop=True), pd.DataFrame(records)], axis=1)
    data['r'] = data['净盈亏'] / (data['买入金额'] + data['买入费用'])
    data['gap'] = data['T+1日高开比例(原始价)'].str.rstrip('%').astype(float)
    data.to_csv('outputs/shakeout_robustness/limit_volume_details.csv', index=False, encoding='utf-8-sig')
    for subset, d in [('全部', data), ('低开2～3%', data[data.gap.between(-3, -2)])]:
        print(subset, '缺少完整前5日行情', int(d.one_word.isna().sum()))
        for (one, high), g in d.dropna(subset=['one_word']).assign(high=lambda x: x.volume_ratio > 4).groupby(['one_word', 'high']):
            print('一字板', one, '量比>4', high, 'n', len(g), '均值', round(g.r.mean(), 5), '胜率', round((g.r > 0).mean(), 4),
                  '涨停量/前5均量中位', round(g.limit_vol_vs_prior5.median(), 3),
                  '信号量/前5均量中位', round(g.signal_vol_vs_prior5.median(), 3))


if __name__ == '__main__':
    main()
