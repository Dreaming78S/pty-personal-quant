"""信号日炸板核验。固定五分钟线初判，研究回测可用一分钟线复核跨窗封板。"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, ExitStack
from pathlib import Path
import re
import socket
from tempfile import NamedTemporaryFile
import time

import numpy as np
import pandas as pd

from quant.data.cache import cache_dir
from . import hf as shakeout_hf

EPS = 1e-6
FIELDS = "date,time,code,open,high,low,close,volume"
HF_WORKERS = 4
_VALUES = ["open", "high", "low", "close", "volume"]
# 仅加速项目自身写出的常规原始行情。精度、字段或时段有差异就交回原解析逻辑。
_NUMBERS = re.compile(r"(?:[0-9]{1,8}(?:\.[0-9]{1,2})?,){4}[0-9]{1,14}(?:\.0+)?")
_MINUTE_TIMES = [
    f"{m // 60:02d}:{m % 60:02d}:00"
    for start in (9 * 60 + 30, 13 * 60)
    for m in range(start + 1, start + 121)
]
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
    frame[_VALUES] = frame[_VALUES].apply(pd.to_numeric, errors="coerce")
    if not _valid_values(frame[_VALUES].to_numpy(dtype=float)):
        raise ValueError("五分钟价格或成交量异常")
    return frame


def _valid_values(values):
    op, hi, lo, cl, vol = values.T
    return (np.isfinite(values).all() and (vol >= 0).all() and (lo > 0).all()
            and (lo <= np.minimum(op, cl)).all() and (hi >= np.maximum(op, cl)).all())


def _local_values(path, code, date, *, minute=False, aggregate=True):
    """快速读标准缓存。逐行核对股票、日期、时段与数值，异常或旧格式返回 None。"""
    day = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    try:
        lines = path.read_text(encoding="ascii").splitlines()
    except (FileNotFoundError, UnicodeError):
        return None
    if minute:
        if len(lines) not in (241, 242) or lines[0] != ",".join(shakeout_hf.COLUMNS):
            return None
        times = ["09:30:00", *_MINUTE_TIMES] if len(lines) == 242 else _MINUTE_TIMES
        base = f"{code.replace('.', ',')},{day} "
        prefixes = (f"{base}{t}," for t in times)
    else:
        if len(lines) != 49 or lines[0] != FIELDS:
            return None
        symbol = _symbol(code)
        prefixes = (f"{day},{date}{t},{symbol}," for t in END_TIMES)
    rows = []
    for line, prefix in zip(lines[1:], prefixes, strict=True):
        if not line.startswith(prefix) or not _NUMBERS.fullmatch(line, len(prefix)):
            return None
        rows.append(line[len(prefix):].split(","))
    values = np.asarray(rows, dtype=float)
    if not _valid_values(values):
        return None
    if not minute or not aggregate:
        return values
    # 09:30 可选，合入第一组。其余 240 根已按固定时点核对，午休恰在第 24 组后。
    starts = np.arange(0, 240, 5) + (len(values) - 240)
    ends = starts + 4
    starts[0] = 0
    op, hi, lo, cl, vol = values.T
    return np.column_stack((op[starts], np.maximum.reduceat(hi, starts),
                            np.minimum.reduceat(lo, starts), cl[ends],
                            np.add.reduceat(vol, starts)))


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

    # 整个会话期间保持 35 秒超时，避免查询阶段网络卡住时无限等待。
    old = socket.getdefaulttimeout()
    socket.setdefaulttimeout(35)
    try:
        result = bs.login()
        if result.error_code != "0":
            raise RuntimeError(f"BaoStock 登录失败 {result.error_msg}")
        try:
            yield bs
        finally:
            bs.logout()
    finally:
        socket.setdefaulttimeout(old)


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
    return _count_bars(frame[_VALUES].to_numpy(dtype=float), row)


def _checked_limit(values, row, unit):
    op, hi, lo, cl, vol = values.T
    if not np.allclose(
        [op[0], hi.max(), cl[-1]],
        [row.t_open_raw, row.t_high_raw, row.t_close_raw], rtol=0, atol=EPS,
    ):
        raise ValueError(f"{unit}开高收与日线不符")
    at_limit = np.abs(values[:, :4] - row.t_up_limit) <= EPS
    if not (at_limit[:, 1] & (vol > 0)).any():
        raise ValueError(f"{unit}未核实触板")
    return at_limit


def _count_bars(values, row):
    at_limit = _checked_limit(values, row, "五分钟")
    vol = values[:, 4]
    count = int((at_limit.all(axis=1) & (vol > 0)).sum())
    label = "炸板" if count else "触板无完整封板线"
    if abs(values[:, 2].min() - row.t_low_raw) > EPS:
        label += "（低点与日线不同）"
    return count, label


def _needs_minutes(values, limit):
    """固定线未封满时，跨窗必涉及同一半日内相邻的两根触板线。"""
    touched = (np.abs(values[:, 1] - limit) <= EPS).reshape(2, 24)
    # 第一根还可能混入单列的集合竞价，开盘价低于涨停不能否定其后五分钟。
    opening = values[0, 0] < limit - EPS and abs(values[0, 3] - limit) <= EPS
    return opening or (touched[:, :-1] & touched[:, 1:]).any()


def tdx_cache_path(code: str, date: str) -> Path:
    """通达信一分钟缓存与公开快照分开存放，沿用相同的股票和日期校验。"""
    name = shakeout_hf.cache_path(code, date).name
    return cache_dir() / "shakeout_tdx_1m" / date[:4] / name


def _rolling_result(row, cache_only):
    """按结束时点检查连续五个完整分钟，不把集合竞价算作一分钟，不跨午休。"""
    code, date = row.ts_code, row.hit_date
    try:
        path = shakeout_hf.cache_path(code, date)
        tdx = tdx_cache_path(code, date)
        if not path.exists() and tdx.exists():
            source = "通达信"
            raw = pd.read_csv(tdx, dtype={"symbol": str, "exchange": str})
            if "source" in raw and raw.source.eq("tdx_transactions").all():
                source = "通达信分笔合成"
            minutes = shakeout_hf.validate_minutes(raw, code, date)
            values = minutes[_VALUES].to_numpy(dtype=float)
        else:
            source = "Hugging Face"
            values = _local_values(path, code, date, minute=True, aggregate=False)
            if values is None:
                raw = shakeout_hf.minute_bars(code, date, cache_only=cache_only)
                values = raw[_VALUES].to_numpy(dtype=float)
        if not _valid_values(values):
            raise ValueError("一分钟价格或成交量异常")
        # 09:30 仅用于核对日线。缓存已严格校验 09:31～11:30、13:01～15:00。
        at_limit = _checked_limit(values, row, "一分钟")[-240:]
    except (ValueError, OSError) as exc:
        return None, f"滚动五分钟无法核验（{exc}）"

    sealed = at_limit.all(axis=1).reshape(2, 120)
    traded = (values[-240:, 4] > 0).reshape(2, 120)
    windows = np.lib.stride_tricks.sliding_window_view
    # 与原固定线一致，五分钟合计成交量必须大于零。
    hits = windows(sealed, 5, axis=1).all(axis=-1) & windows(traded, 5, axis=1).any(axis=-1)
    found = np.argwhere(hits)
    note = "（低点与日线不同）" if abs(values[:, 2].min() - row.t_low_raw) > EPS else ""
    if not len(found):
        return "", f"{source} · 滚动核验未炸板{note}"
    session, offset = found[0]
    start = (570 if session == 0 else 780) + int(offset)
    end = start + 5
    span = f"{start // 60:02d}:{start % 60:02d}～{end // 60:02d}:{end % 60:02d}"
    return span, f"{source} · 滚动炸板{note}"


def _review_windows(result, rows, cache_only):
    """只复核固定线无法排除的窗口。保留固定线根数，最终分类由两个判定标志给出。"""
    if not rows:
        return
    print(f"滚动五分钟复核 {len(rows)} 条，按一分钟步长检查…", flush=True)
    added = missing = 0
    with ThreadPoolExecutor(max_workers=HF_WORKERS) as pool:
        for i in range(0, len(rows), 2 * HF_WORKERS):
            batch = rows[i:i + 2 * HF_WORKERS]
            jobs = [pool.submit(_rolling_result, r, cache_only) for r in batch]
            for row, job in zip(batch, jobs):
                span, status = job.result()
                idx = row.Index
                result.at[idx, "t_board_status"] = status
                result.at[idx, "passed_board_break"] = bool(span)
                result.at[idx, "passed_board_intact"] = span == ""
                if span:
                    result.at[idx, "t_rolling_window"] = span
                    added += 1
                elif span is None:
                    missing += 1
            if not cache_only and (i + len(batch)) % 40 == 0:
                print(f"滚动五分钟复核进度 {i + len(batch)}/{len(rows)}", flush=True)
    print(f"滚动复核新增炸板 {added} 条，确认未炸板 {len(rows)-added-missing} 条，"
          f"无法核验 {missing} 条（不入选 break/touch）", flush=True)


def _hf_result(row, *, cache_only):
    code, date = row.ts_code, row.hit_date
    path = shakeout_hf.cache_path(code, date)
    values = _local_values(path, code, date, minute=True) if path.exists() else None
    if values is None:
        raw = shakeout_hf.five_minute_bars(code, date, cache_only=cache_only)
        count, label = full_bars(validate_bars(raw, code, date), row)
    else:
        count, label = _count_bars(values, row)
    return count, f"Hugging Face · {label}"


def _fallback_result(row, error, cache_only):
    try:
        return _hf_result(row, cache_only=cache_only)
    except (ValueError, OSError) as exc:
        return pd.NA, f"BaoStock {error}，Hugging Face {exc}"


def board_break_flags(samples, *, eligible=None, cache_only=True, hf_fallback=False,
                      window="fixed"):
    """日线先排除未触板和收盘封板。只有其他条件通过的触板回落样本需要五分钟线。"""
    if window not in ("fixed", "rolling"):
        raise ValueError("炸板窗口必须为 fixed 或 rolling")

    def price(name):
        return pd.to_numeric(samples.get(name, pd.Series(np.nan, index=samples.index)),
                             errors="coerce").astype(float)

    high, limit, close = map(price, ("t_high_raw", "t_up_limit", "t_close_raw"))
    known = high.gt(0) & limit.gt(0) & np.isfinite(high) & np.isfinite(limit)
    touched = known & high.ge(limit - EPS)
    result = pd.DataFrame(index=samples.index)
    result["t_board_touch"] = touched.astype("boolean").where(known)
    result["t_full_bars"] = pd.Series(pd.NA, index=samples.index, dtype="Int64")
    result["t_board_window"] = window
    result["t_rolling_window"] = pd.Series(pd.NA, index=samples.index, dtype="string")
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
    started = time.perf_counter()
    crossing = set()
    with ExitStack() as stack, ExitStack() as workers:
        bs = None
        offline = False
        fields = ["ts_code", "hit_date", "t_open_raw", "t_high_raw", "t_low_raw",
                  "t_close_raw", "t_up_limit"]
        rows = list(samples.filter(items=fields).loc[need].itertuples())
        total = len(rows)
        pool = None
        pending = {}

        def record(idx, count, status, *, check_crossing=True):
            result.at[idx, "t_full_bars"] = count
            result.at[idx, "t_board_status"] = status
            if window == "rolling" and check_crossing and pd.notna(count) and count == 0:
                crossing.add(idx)

        def collect():
            # 工作线程只读行情、写独立的原始缓存。所有判定按原索引在主线程回填。
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for job in done:
                index = pending.pop(job)
                record(index, *job.result())

        if total:
            missing = [r for r in rows if not cache_path(r.ts_code, r.hit_date).exists()]
            backups = sum(shakeout_hf.cache_path(r.ts_code, r.hit_date).exists()
                          for r in missing) if hf_fallback else 0
            mode = "只读分钟缓存" if cache_only else "缺失时联网补取"
            print(
                f"触板待核验 {total} 条，BaoStock 缓存 {total - len(missing)} 条，"
                + (f"仅 HF 缓存 {backups} 条，" if hf_fallback else "")
                + f"缺少缓存 {len(missing) - backups} 条（{mode}，文件仍需核验）",
                flush=True,
            )
        last_log = started
        for number, row in enumerate(rows, 1):
            idx = row.Index
            if time.perf_counter() - last_log >= 10:
                last_log = time.perf_counter()
                waiting = f"，HF 队列 {len(pending)} 条" if pending else ""
                print(
                    f"信号日五分钟核验处理中 {number}/{total}{waiting}"
                    f"（{row.ts_code} {row.hit_date}）",
                    flush=True,
                )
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
                    record(idx, count, status)
                    continue
            try:
                if path.exists():
                    values = _local_values(path, code, date)
                    if values is None:
                        frame = validate_bars(pd.read_csv(path, dtype={"time": str}), code, date)
                        values = frame[_VALUES].to_numpy(dtype=float)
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
                    values = frame[_VALUES].to_numpy(dtype=float)
                count, status = _count_bars(values, row)
            except (ValueError, OSError) as exc:
                if not hf_fallback:
                    if isinstance(exc, OSError):
                        raise
                    result.at[idx, "t_board_status"] = str(exc)
                    continue
                status = str(exc)
                # BaoStock 共用登录会话，保持串行和限速。仅重叠独立的 HF 请求。
                if not cache_only and total > 1:
                    if pool is None:
                        pool = workers.enter_context(ThreadPoolExecutor(max_workers=HF_WORKERS))
                    if len(pending) >= 2 * HF_WORKERS:
                        collect()
                    job = pool.submit(_fallback_result, row, status, False)
                    pending[job] = idx
                    continue
                record(idx, *_fallback_result(row, status, cache_only))
            else:
                # BaoStock 先排除不可能跨窗的情况，避免不必要的 HF 请求。
                check = window == "rolling" and not count and _needs_minutes(values, row.t_up_limit)
                record(idx, count, status, check_crossing=check)
        while pending:
            collect()
        if total:
            print(f"信号日五分钟核验完成 {total} 条，耗时 {time.perf_counter() - started:.1f} 秒",
                  flush=True)
    result["passed_board_break"] = result.t_full_bars.gt(0).fillna(False).astype(bool)
    result["passed_board_intact"] = sealed | result.t_full_bars.eq(0).fillna(False).astype(bool)
    if crossing:
        _review_windows(result, [r for r in rows if r.Index in crossing], cache_only or not hf_fallback)
    return result
