"""独立研究涨停洗盘的二次筛选，默认复用本地快照。"""
import argparse

from quant.data import db
from quant.research.shakeout_diagnostics import report_tables
from quant.research.shakeout_events import OUT, dataset, extract
from quant.research.shakeout_search import choose


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="从 MySQL 只读提取命中，重建本地行情切片")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.refresh or not (OUT / "hits.parquet").exists():
        hits = db.read_df(
            "SELECT trade_date,ts_code,turnover_rate,market_capitalization,volume_ratio,"
            "change_pct,high_open_pct FROM hit_limit_up_shakeout ORDER BY trade_date,ts_code"
        )
        hits.to_parquet(OUT / "hits.parquet", index=False)
        extract()
    elif not (OUT / "windows.npz").exists():
        extract()
    events, windows = dataset()
    events.to_parquet(OUT / "events.parquet", index=False)
    print("命中", len(events), "可评估", events.net.count(), "截止", windows["dates"][-1])
    winners = choose(events)
    print("按验证评分入选", winners)
    report_tables(events, windows, winners)
    print("研究结果已保存至", OUT.resolve())


if __name__ == "__main__":
    main()
