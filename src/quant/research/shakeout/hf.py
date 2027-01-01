"""回测备用行情。只取 Hugging Face 公开快照中目标股票、目标日的一分钟线。"""
from __future__ import annotations

from http.client import HTTPException
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from quant.data.cache import cache_dir

BASE = "https://huggingface.co/datasets/neigezhu/china-a-share-1min-ohlcv/resolve/main/data/stock_1m"
PRICES = ["open", "high", "low", "close"]
COLUMNS = ["symbol", "exchange", "timestamp", *PRICES, "volume"]
MAX_BYTES = 64 * 1024 * 1024


def cache_path(code: str, date: str) -> Path:
    if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code) or not re.fullmatch(r"\d{8}", date):
        raise ValueError("无效股票代码或交易日")
    return cache_dir() / "shakeout_hf_1m" / date[:4] / f"{code}_{date}.csv"


def _read_range(url: str, span: str) -> tuple[bytes, int, int]:
    """校验返回区间。服务器忽略 Range 时允许返回有上限的整只股票文件。"""
    request = Request(url, headers={"Range": f"bytes={span}", "Accept-Encoding": "identity"})
    try:
        with urlopen(request, timeout=35) as resp:
            data = resp.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("分钟文件过大")
            if resp.status == 200:
                return data, 0, len(data)
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp.headers.get("Content-Range", ""))
            if resp.status != 206 or not match:
                raise ValueError("分钟文件区间响应异常")
            start, end, size = map(int, match.groups())
            if not (start <= end < size <= MAX_BYTES and end - start + 1 == len(data)):
                raise ValueError("分钟文件区间长度异常")
            return data, start, size
    except (OSError, HTTPException) as exc:
        raise ValueError(f"分钟下载失败（{getattr(exc, 'code', type(exc).__name__)}）") from exc


def _download(code: str, date: str) -> pd.DataFrame:
    symbol, exchange = code.split(".")
    url = f"{BASE}/{exchange}/{symbol}.parquet"
    start = pd.Timestamp(date)
    stop = start + pd.Timedelta(days=1)
    tail, offset, size = _read_range(url, "-65536")
    if offset + len(tail) != size or not tail.endswith(b"PAR1"):
        raise ValueError("分钟文件尾异常")
    # 用 Parquet 页脚定位目标日所在的行组，只下载需要的数据段。
    buf = bytearray(size)
    buf[:4] = b"PAR1"
    buf[offset:] = tail
    doc = pq.ParquetFile(pa.BufferReader(buf))
    names = doc.schema.names
    if not set(COLUMNS).issubset(names):
        raise ValueError("分钟文件字段缺失")
    groups = []
    for i in range(doc.num_row_groups):
        group = doc.metadata.row_group(i)
        ts = group.column(names.index("timestamp")).statistics
        if ts and ts.has_min_max and (ts.max < start or ts.min >= stop):
            continue
        groups.append(i)
        if not offset:
            continue
        cols = [group.column(names.index(name)) for name in COLUMNS]
        spans = [(c.dictionary_page_offset or c.data_page_offset, c.total_compressed_size)
                 for c in cols]
        lo, hi = min(pos for pos, _ in spans), max(pos + length for pos, length in spans)
        if not 4 <= lo < hi <= size:
            raise ValueError("分钟文件行组异常")
        block, pos, total = _read_range(url, f"{lo}-{hi - 1}")
        if total != size:
            raise ValueError("分钟文件已变化")
        if len(block) == size and block.endswith(tail):
            buf[:] = block
            offset = 0
        elif pos == lo and len(block) == hi - lo:
            buf[lo:hi] = block
        else:
            raise ValueError("分钟文件行组不匹配")
    if not groups:
        raise ValueError("无当日一分钟行情")
    frame = pq.ParquetFile(pa.BufferReader(buf)).read_row_groups(groups, columns=COLUMNS).to_pandas()
    return frame.loc[(frame.timestamp >= start) & (frame.timestamp < stop)]


def validate_minutes(raw: pd.DataFrame, code: str, date: str) -> pd.DataFrame:
    if raw.empty:
        raise ValueError("无当日一分钟行情")
    if not set(COLUMNS).issubset(raw.columns):
        raise ValueError("一分钟字段缺失")
    frame = raw[COLUMNS].copy()
    if (frame[["symbol", "exchange"]].isna().any().any()
            or not (frame.symbol + "." + frame.exchange).eq(code).all()):
        raise ValueError("一分钟股票不符")
    frame["timestamp"] = pd.to_datetime(frame.timestamp, errors="coerce")
    frame = frame.sort_values("timestamp").reset_index(drop=True)
    day = pd.Timestamp(date)
    expected = pd.date_range(day + pd.Timedelta("9h31min"), periods=120, freq="min").append(
        pd.date_range(day + pd.Timedelta("13h1min"), periods=120, freq="min"))
    if len(frame) == 241:
        expected = expected.insert(0, day + pd.Timedelta("9h30min"))
    if len(frame) != len(expected) or not frame.timestamp.eq(expected).all():
        raise ValueError("一分钟日期或时段不完整")
    cols = [*PRICES, "volume"]
    frame[cols] = frame[cols].apply(pd.to_numeric, errors="coerce")
    # 快照以浮点数存储价格，还原为分后与不复权日线核验。
    frame[PRICES] = frame[PRICES].round(2)
    if (not np.isfinite(frame[cols].to_numpy(dtype=float)).all()
            or (frame.volume < 0).any() or (frame.low <= 0).any()
            or (frame.low > frame[PRICES].min(axis=1)).any()
            or (frame.high < frame[PRICES].max(axis=1)).any()):
        raise ValueError("一分钟价格或成交量异常")
    return frame


def cache_minutes(raw: pd.DataFrame, code: str, date: str) -> pd.DataFrame:
    path = cache_path(code, date)
    frame = validate_minutes(raw, code, date)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        frame.to_csv(temp, index=False)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return frame


def minute_bars(code: str, date: str, *, cache_only: bool) -> pd.DataFrame:
    """返回完整的原始一分钟时段，保留可能单列的 09:30 集合竞价。"""
    path = cache_path(code, date)
    try:
        raw = pd.read_csv(path, dtype={"symbol": str, "exchange": str})
        minutes = validate_minutes(raw, code, date)
    except (FileNotFoundError, ValueError) as exc:
        if cache_only:
            if isinstance(exc, FileNotFoundError):
                raise ValueError("缺少一分钟缓存") from exc
            raise
        try:
            minutes = cache_minutes(_download(code, date), code, date)
        except pa.ArrowException as err:
            raise ValueError("分钟文件无法解析") from err
    return minutes


def five_minute_bars(code: str, date: str, *, cache_only: bool) -> pd.DataFrame:
    minutes = minute_bars(code, date, cache_only=cache_only)
    # 09:30 若单列则并入第一根，保留真实开盘价。其余按结束时间向上取整，午休断开。
    end = minutes.timestamp.dt.ceil("5min")
    end = end.clip(lower=pd.Timestamp(date) + pd.Timedelta("9h35min"))
    bars = minutes.groupby(end).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    bars["time"] = bars.index.strftime("%Y%m%d%H%M00000")
    bars["date"] = bars.index.strftime("%Y-%m-%d")
    bars["code"] = f"{code[-2:].lower()}.{code[:6]}"
    return bars.reset_index(drop=True)
