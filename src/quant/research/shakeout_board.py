"""信号日固定五分钟炸板判定。BaoStock 优先，回测可启用 Hugging Face 补判。"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from pathlib import Path
import re
import socket
from tempfile import NamedTemporaryFile
import time

import numpy as np
import pandas as pd

from quant.data.cache import cache_dir
from quant.research import shakeout_hf

EPS = 1e-6
FIELDS = "date,time,code,open,high,low,close,volume"
END_TIMES = [
    f"{m // 60:02d}{m % 60:02d}00000"
    for start in (9 * 60 + 30, 13 * 60)
    for m in range(start + 5, start + 121, 5)
]


def _symbol(ts_code: str) -> str:
    if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", ts_code):
        raise ValueError(f"无效股票代码 {ts_code}")
    return f"{ts_code[-2:].lower()}.{ts_code[:6]}"


def cache_path(ts_code: str, date: str) -> Path:
    if not re.fullmatch(r"\d{8}", date):
        raise ValueError(f"无效交易日 {date}")
    return cache_dir() / "shakeout_5m" / date[:4] / f"{date}_{_symbol(ts_code)}.csv"


def validate_bars(bars: pd.DataFrame, ts_code: str, date: str) -> pd.DataFrame:
    """验证股票、信号日和固定的 48 个时段。缺失、重复或错位均不能证明未炸板。"""
    if bars.empty:
        raise ValueError("无五分钟行情")
    if not set(FIELDS.split(",")).issubset(bars.columns):
        raise ValueError("五分钟字段缺失")
    frame = bars[FIELDS.split(",")].sort_values("time").reset_index(drop=True)
    if (not frame.code.eq(_symbol(ts_code)).all()
            or not frame.date.eq(pd.Timestamp(date).strftime("%Y-%m-%d")).all()
            or frame[["code", "date"]].isna().any().any()
            or frame.time.astype(str).tolist() != [date + t for t in END_TIMES]):
        raise ValueError("五分钟代码、日期或时段不完整")
    cols = ["open", "high", "low", "close", "volume"]
    frame[cols] = frame[cols].apply(pd.to_numeric, errors="coerce")
    if (not np.isfinite(frame[cols].to_numpy(dtype=float)).all()
            or (frame.volume < 0).any() or (frame.low <= 0).any()
            or (frame.low > frame[["open", "close"]].min(axis=1)).any()
            or (frame.high < frame[["open", "close"]].max(axis=1)).any()):
        raise ValueError("五分钟价格或成交量异常")
    return frame


def cache_bars(bars: pd.DataFrame, ts_code: str, date: str) -> pd.DataFrame:
    """只保存完整原始分钟行情，不固化涨停价、判定或请求失败结果。"""
    frame = validate_bars(bars, ts_code, date)
    path = cache_path(ts_code, date)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        frame.to_csv(temp, index=False)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return frame


@contextmanager
def _session():
    import baostock as bs

    # BaoStock 连接使用进程缺省超时，只在创建连接时暂时调整。
    old = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(35)
        result = bs.login()
    finally:
        socket.setdefaulttimeout(old)
    if result.error_code != "0":
        raise RuntimeError(f"BaoStock 登录失败 {result.error_msg}")
    try:
        yield bs
    finally:
        bs.logout()


def _download(bs, code, date):
    day = pd.Timestamp(date).strftime("%Y-%m-%d")
    result = bs.query_history_k_data_plus(
        _symbol(code), FIELDS, start_date=day, end_date=day, frequency="5", adjustflag="3"
    )
    if result.error_code != "0":
        raise RuntimeError(f"BaoStock 查询失败 {code} {date} {result.error_msg}")
    return result.get_data()


def full_bars(frame, row) -> tuple[int, str]:
    """只对已确认日线触板且收盘未封的票调用。低点仍用项目日线判断刺破。"""
    if not np.allclose(
        [frame.open.iloc[0], frame.high.max(), frame.close.iloc[-1]],
        [row.t_open_raw, row.t_high_raw, row.t_close_raw], rtol=0, atol=EPS,
    ):
        raise ValueError("五分钟开高收与日线不符")
    at_limit = frame[["open", "high", "low", "close"]].sub(row.t_up_limit).abs().le(EPS)
    if not (at_limit.high & frame.volume.gt(0)).any():
        raise ValueError("五分钟未核实触板")
    count = int((at_limit.all(axis=1) & frame.volume.gt(0)).sum())
    label = "炸板" if count else "触板无完整封板线"
    if abs(frame.low.min() - row.t_low_raw) > EPS:
        label += "（低点与日线不同）"
    return count, label


def _hf_result(row, *, cache_only):
    code, date = row.ts_code, row.hit_date
    raw = shakeout_hf.five_minute_bars(code, date, cache_only=cache_only)
    count, label = full_bars(validate_bars(raw, code, date), row)
    return count, f"Hugging Face · {label}"


def board_break_flags(samples, *, eligible=None, cache_only=True, hf_fallback=False):
    """日线先排除未触板和收盘封板。只有其他条件通过的触板回落样本需要五分钟线。"""
    def price(name):
        return pd.to_numeric(samples.get(name, pd.Series(np.nan, index=samples.index)),
                             errors="coerce").astype(float)

    high, limit, close = map(price, ("t_high_raw", "t_up_limit", "t_close_raw"))
    known = high.gt(0) & limit.gt(0) & np.isfinite(high) & np.isfinite(limit)
    touched = known & high.ge(limit - EPS)
    result = pd.DataFrame(index=samples.index)
    result["t_board_touch"] = touched.astype("boolean").where(known)
    result["t_full_bars"] = pd.Series(pd.NA, index=samples.index, dtype="Int64")
    result["t_board_status"] = "缺少最高价或涨停价"
    result.loc[known & ~touched, "t_board_status"] = "未触板"
    result.loc[known & ~touched, "t_full_bars"] = 0
    result.loc[touched, "t_board_status"] = "缺少收盘价"
    sealed = touched & close.ge(limit - EPS) & np.isfinite(close)
    result.loc[sealed, "t_board_status"] = "收盘封板"
    need = touched & close.gt(0) & close.lt(limit - EPS)
    result.loc[need, "t_board_status"] = "未核验五分钟"
    if eligible is not None:
        need &= eligible
    with ExitStack() as stack:
        bs = None
        offline = False
        total = int(need.sum())
        for number, (idx, row) in enumerate(samples.loc[need].iterrows(), 1):
            if number % 100 == 0:
                print(f"信号日五分钟核验进度 {number}/{total}", flush=True)
            code, date = row.ts_code, row.hit_date
            path = cache_path(code, date)
            # 上次 BaoStock 无数据时，优先复用已经补齐的本地行情。
            # 损坏或无法核验的备用缓存不能阻止下一次联网查询主源。
            if (hf_fallback and not cache_only and not path.exists()
                    and shakeout_hf.cache_path(code, date).exists()):
                try:
                    count, status = _hf_result(row, cache_only=True)
                except (ValueError, OSError):
                    pass
                else:
                    result.at[idx, "t_full_bars"] = count
                    result.at[idx, "t_board_status"] = status
                    continue
            try:
                if path.exists():
                    frame = validate_bars(pd.read_csv(path, dtype={"time": str}), code, date)
                elif cache_only:
                    raise ValueError("缺少五分钟缓存")
                elif offline:
                    raise ValueError("BaoStock 连接不可用")
                else:
                    if bs is None:
                        print("正在补取触板样本的信号日五分钟行情，成功后自动缓存…", flush=True)
                    for attempt in range(3):
                        try:
                            if bs is None:
                                bs = stack.enter_context(_session())
                            time.sleep(0.1)
                            raw = _download(bs, code, date)
                            break
                        except (RuntimeError, OSError) as exc:
                            login_failed = bs is None
                            stack.close()
                            bs = None
                            if attempt == 2:
                                if hf_fallback:
                                    if login_failed:
                                        offline = True
                                        print("BaoStock 重连失败，本轮其余缺失行情改用 Hugging Face。")
                                    raise ValueError("BaoStock 连接不可用") from exc
                                raise RuntimeError(
                                    f"{exc}。已缓存的数据仍可复用，重试或加 --board-cache-only。"
                                ) from exc
                            print(f"BaoStock 连接异常，准备重连（{attempt + 1}/2）", flush=True)
                            time.sleep(2 ** attempt)
                    frame = cache_bars(raw, code, date)
                count, status = full_bars(frame, row)
            except (ValueError, OSError) as exc:
                if not hf_fallback:
                    if isinstance(exc, OSError):
                        raise
                    result.at[idx, "t_board_status"] = str(exc)
                    continue
                status = str(exc)
                try:
                    count, status = _hf_result(row, cache_only=cache_only)
                except (ValueError, OSError) as fallback_error:
                    result.at[idx, "t_board_status"] = (
                        f"BaoStock {status}，Hugging Face {fallback_error}"
                    )
                    continue
            result.at[idx, "t_full_bars"] = count
            result.at[idx, "t_board_status"] = status
    result["passed_board_break"] = result.t_full_bars.gt(0).fillna(False).astype(bool)
    result["passed_board_intact"] = sealed | result.t_full_bars.eq(0).fillna(False).astype(bool)
    return result
