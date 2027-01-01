"""信号日固定和滚动五分钟炸板判定，所有行情均用离线样本。"""
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace

import pandas as pd
import pytest

from quant.research.shakeout import board, hf, returns
from quant.research.shakeout.tools import board_break_stats as stats

CODE = "000001.SZ"
DAY = "20261225"


def bars():
    # 09:33 上板，09:39 开板。两根都曾在板下成交。
    frame = pd.DataFrame(dict(
        date="2026-12-25", code="sz.000001", time=[DAY + t for t in board.END_TIMES],
        open=10., high=10.3, low=9.9, close=10., volume=100.,
    ))
    frame.loc[0, ["high", "close"]] = 11.
    frame.loc[1, ["open", "high"]] = 11.
    return frame


def sample():
    return pd.DataFrame([dict(
        ts_code=CODE, hit_date=DAY, t_open_raw=10., t_close_raw=10.,
        t_high_raw=11., t_low_raw=9.9, t_up_limit=11.,
    )], index=[21])


@pytest.fixture(autouse=True)
def cache(monkeypatch, tmp_path):
    monkeypatch.setenv("QUANT_CACHE_DIR", str(tmp_path))


@pytest.mark.parametrize("volume,expected", [(None, False), (0, False), (200, True)])
def test_fixed_bar_and_positive_volume(volume, expected):
    frame = bars()
    if volume is not None:
        frame.loc[24, ["open", "high", "low", "close"]] = 11.
        frame.at[24, "volume"] = volume
    board.cache_bars(frame, CODE, DAY)
    row = board.board_break_flags(sample()).loc[21]
    assert row.t_board_touch
    assert row.passed_board_break == expected
    assert row.passed_board_intact != expected
    assert row.t_full_bars == int(expected)


def test_close_sealed_no_fetch():
    frame = sample()
    frame["t_close_raw"] = 11.
    row = board.board_break_flags(frame, cache_only=False).loc[21]
    assert not row.passed_board_break and row.passed_board_intact


@pytest.mark.parametrize("change", ["missing", "duplicate", "wrong_day", "other_stock", "nan"])
def test_bad_coverage_not_cached(change):
    raw = bars()
    if change == "missing":
        raw = raw.iloc[:-1]
    elif change == "duplicate":
        raw.at[4, "time"] = raw.at[3, "time"]
    elif change == "wrong_day":
        raw.at[4, "date"] = "2026-12-24"
    elif change == "other_stock":
        raw["code"] = "sz.000002"
    else:
        raw.at[4, "volume"] = float("nan")
    with pytest.raises(ValueError):
        board.cache_bars(raw, CODE, DAY)
    assert not board.cache_path(CODE, DAY).exists()
    flags = board.board_break_flags(sample())
    assert not flags.passed_board_break.any()
    assert not flags.passed_board_intact.any()


def test_mismatch():
    board.cache_bars(bars(), CODE, DAY)
    x = sample()
    x["t_close_raw"] = 10.01
    row = board.board_break_flags(x).loc[21]
    assert not row.passed_board_break and not row.passed_board_intact
    x = sample()
    x["t_low_raw"] = 9.89
    row = board.board_break_flags(x).loc[21]
    assert row.passed_board_intact and "低点" in row.t_board_status


def test_retry_only_required_dates_and_reuse_cache(monkeypatch):
    calls = []
    class Client:
        @staticmethod
        def query_history_k_data_plus(code, fields, **kwargs):
            calls.append(code)
            assert code == "sz.000001" and kwargs == dict(
                start_date="2026-12-25", end_date="2026-12-25", frequency="5", adjustflag="3")
            if len(calls) == 1:
                raise RuntimeError("用户未登录")
            return SimpleNamespace(error_code="0", get_data=bars)

    @contextmanager
    def session():
        yield Client

    monkeypatch.setattr(board, "_session", session)
    monkeypatch.setattr(board.time, "sleep", lambda _: None)
    df = pd.concat([sample(), sample(), sample()], ignore_index=True)
    df.at[1, "ts_code"] = "000002.SZ"
    df.at[2, "t_high_raw"] = 10.99
    for _ in range(2):
        out = board.board_break_flags(df, eligible=pd.Series([True, False, True]), cache_only=False)
        assert out.passed_board_intact.tolist() == [True, False, True]
    assert len(calls) == 2


def test_report_preserves_unknown_and_distinguishes_touch(tmp_path):
    df = pd.DataFrame({"信号日是否触板": [True]*3, "信号日是否炸板": [True, False, None],
                       "信号日炸板核验": ["炸板", "触板无完整封板线", "无五分钟行情"]})
    report = stats.enrich_board_break(df, tmp_path / "unused.csv")
    assert report.judge.tolist() == ["是", "否", "无法判定"]


def minutes():
    times = pd.date_range("2026-12-25 09:30", periods=121, freq="min").append(
        pd.date_range("2026-12-25 13:01", periods=120, freq="min"))
    df = pd.DataFrame(dict(symbol="000001", exchange="SZ", timestamp=times,
                           open=10., high=10.3, low=9.9, close=10., volume=100.))
    df.loc[1:5, hf.PRICES] = 11.000002
    df.loc[121:125, hf.PRICES] = 11.
    return df


def rolling_minutes(start, length):
    raw = minutes()
    raw.loc[:, hf.PRICES] = [10., 10.3, 9.9, 10.]
    raw.loc[start:start + length - 1, hf.PRICES] = 11.
    return raw


@pytest.mark.parametrize("start,length,span", [
    (8, 6, "09:37～09:42"),  # 09:37 上板，09:43 开板
    (8, 5, "09:37～09:42"),
    (8, 4, None),
    (1, 5, "09:30～09:35"),  # 集合竞价低于涨停，不混入连续交易
    (119, 5, None),  # 午休前两分钟、午休后三分钟
    (123, 5, "13:02～13:07"),
])
@pytest.mark.parametrize("with_bao", [False, True])
def test_rolling_board_windows(start, length, span, with_bao):
    hf.cache_minutes(rolling_minutes(start, length), CODE, DAY)
    if with_bao:
        board.cache_bars(hf.five_minute_bars(CODE, DAY, cache_only=True), CODE, DAY)
    fixed = board.board_break_flags(sample(), hf_fallback=True, window="fixed")
    assert returns.board_break_category(fixed).at[21] == "touch"
    flags = board.board_break_flags(sample(), hf_fallback=True, window="rolling")
    assert flags.at[21, "t_full_bars"] == 0
    assert returns.board_break_mask(flags, "break").at[21] == bool(span)
    assert returns.board_break_mask(flags, "touch").at[21] == (span is None)
    if span:
        assert flags.at[21, "t_rolling_window"] == span
    else:
        assert pd.isna(flags.at[21, "t_rolling_window"])


def test_rolling_tdx_cache_is_local_validated_and_isolated(monkeypatch):
    board.cache_bars(bars(), CODE, DAY)
    monkeypatch.setattr(hf, "_download", lambda *_: pytest.fail("已有通达信缓存，无需联网"))
    path = board.tdx_cache_path(CODE, DAY)
    path.parent.mkdir(parents=True)
    raw = rolling_minutes(4, 6).iloc[1:]
    raw.to_csv(path, index=False)
    for cache_only in (True, False):
        flags = board.board_break_flags(sample(), window="rolling", cache_only=cache_only, hf_fallback=True)
        assert returns.board_break_category(flags).at[21] == "break"
        assert flags.at[21, "t_board_status"].startswith("通达信 · ")
    assert not hf.cache_path(CODE, DAY).exists()
    assert returns.board_break_category(board.board_break_flags(sample())).at[21] == "touch"
    raw.assign(source="tdx_transactions").to_csv(path, index=False)
    flags = board.board_break_flags(sample(), window="rolling", hf_fallback=True)
    assert flags.at[21, "t_board_status"].startswith("通达信分笔合成 · ")
    raw.iloc[1:].to_csv(path, index=False)
    flags = board.board_break_flags(sample(), window="rolling", hf_fallback=True)
    assert pd.isna(returns.board_break_category(flags).at[21])
    assert "时段不完整" in flags.at[21, "t_board_status"]


def test_rolling_unknown_and_fetch(monkeypatch):
    board.cache_bars(bars(), CODE, DAY)
    monkeypatch.setattr(hf, "_download", lambda *_: pytest.fail("只读模式禁止联网"))
    flags = board.board_break_flags(sample(), hf_fallback=True, window="rolling")
    assert pd.isna(returns.board_break_category(flags).at[21])
    assert not returns.board_break_mask(flags, ("touch", "break")).at[21]
    assert returns.board_break_mask(flags, "any").at[21]
    assert "缺少一分钟缓存" in flags.at[21, "t_board_status"]
    monkeypatch.setattr(hf, "_download", lambda *_: rolling_minutes(4, 6))
    flags = board.board_break_flags(sample(), window="rolling", hf_fallback=True, cache_only=False)
    assert returns.board_break_category(flags).at[21] == "break"
    assert hf.cache_path(CODE, DAY).exists()


def test_rolling_bad_minutes_and_isolated_touch():
    frame = bars()
    board.cache_bars(frame, CODE, DAY)
    raw = rolling_minutes(4, 6)
    raw.at[240, "close"] = 10.01
    hf.cache_minutes(raw, CODE, DAY)
    flags = board.board_break_flags(sample(), window="rolling", hf_fallback=True)
    assert pd.isna(returns.board_break_category(flags).at[21])
    assert "一分钟开高收与日线不符" in flags.at[21, "t_board_status"]
    frame.loc[0, ["high", "close"]] = [10.3, 10.]
    board.cache_bars(frame, CODE, DAY)
    flags = board.board_break_flags(sample(), window="rolling", hf_fallback=True)
    assert returns.board_break_category(flags).at[21] == "touch"


def test_rolling_requires_volume_and_excludes_auction():
    raw = rolling_minutes(8, 5)
    raw.loc[8:12, "volume"] = 0
    raw.loc[0:4, hf.PRICES] = 11.
    hf.cache_minutes(raw, CODE, DAY)
    flags = board.board_break_flags(sample().assign(t_open_raw=11.), window="rolling", hf_fallback=True)
    assert returns.board_break_category(flags).at[21] == "touch"


def test_rolling_cli_options():
    assert returns.parse_args([]).board_window == returns.DEFAULT_BOARD_WINDOW
    args = returns.parse_args(["--board-window", "fixed", "--fetch-board"])
    assert args.board_window == "fixed" and not args.board_cache_only
    assert returns.parse_args(["--board-cache-only"]).board_cache_only


def test_hf_fixed_windows_and_cache_isolation(monkeypatch):
    monkeypatch.setattr(hf, "_download", lambda *_: pytest.fail("只读模式禁止联网"))
    monkeypatch.setattr(board, "_session", lambda: pytest.fail("只读模式禁止联网"))
    assert not board.board_break_flags(sample(), hf_fallback=True).passed_board_intact.any()
    hf.cache_minutes(minutes(), CODE, DAY)
    frame = hf.five_minute_bars(CODE, DAY, cache_only=True)
    assert frame.time.tolist() == [DAY + t for t in board.END_TIMES]
    assert frame.open.iloc[0] == 10 and frame.volume.iloc[0] == 600
    assert frame.volume.iloc[24] == 500
    row = board.board_break_flags(sample(), hf_fallback=True).loc[21]
    assert row.passed_board_break and row.t_full_bars == 1
    assert "Hugging Face" in row.t_board_status
    assert not board.cache_path(CODE, DAY).exists()
    assert not board.board_break_flags(sample()).passed_board_break.any()
    board.cache_bars(bars(), CODE, DAY)
    row = board.board_break_flags(sample(), hf_fallback=True).loc[21]
    assert row.passed_board_intact and "Hugging Face" not in row.t_board_status


@pytest.mark.parametrize("reason", ["empty", "mismatch", "login"])
def test_hf_after_baostock_failure(monkeypatch, reason):
    calls = []

    @contextmanager
    def session():
        if reason == "login":
            raise RuntimeError("未登录")
        yield object()

    def download(code, date):
        calls.append((code, date))
        raw = minutes()
        raw.loc[121:125, "volume"] = 0
        raw.loc[1, "low"] = 9.8
        return raw

    if reason == "mismatch":
        board.cache_bars(bars().assign(close=10.01), CODE, DAY)
    monkeypatch.setattr(board, "_session", session)
    monkeypatch.setattr(board.time, "sleep", lambda _: None)
    monkeypatch.setattr(board, "_download", lambda *_: pd.DataFrame())
    monkeypatch.setattr(hf, "_download", download)
    for cache_only in (False, True):
        row = board.board_break_flags(sample(), cache_only=cache_only, hf_fallback=True).loc[21]
        assert row.passed_board_intact and not row.passed_board_break
        assert "低点" in row.t_board_status and "Hugging Face" in row.t_board_status
    assert calls == [(CODE, DAY)]


@pytest.mark.parametrize("problem", ["missing", "duplicate", "code", "close", "network"])
def test_hf_unverified_is_unknown(monkeypatch, problem):
    board.cache_bars(bars().assign(close=10.01), CODE, DAY)
    raw = minutes()
    if problem == "missing":
        raw = raw.drop(45)
    elif problem == "duplicate":
        raw.loc[2, "timestamp"] = raw.timestamp.iloc[1]
    elif problem == "code":
        raw["symbol"] = "000002"
    elif problem == "close":
        raw.loc[240, "close"] = 10.02

    def download(*_):
        if problem == "network":
            raise TimeoutError("超时")
        return raw

    monkeypatch.setattr(hf, "_download", download)
    row = board.board_break_flags(sample(), hf_fallback=True, cache_only=False).loc[21]
    assert not row.passed_board_break and not row.passed_board_intact
    assert pd.isna(row.t_full_bars) and "Hugging Face" in row.t_board_status
    assert hf.cache_path(CODE, DAY).exists() == (problem == "close")


def test_hf_reads_target_parquet_group(monkeypatch, tmp_path):
    raw = minutes()
    other = raw.assign(timestamp=raw.timestamp - pd.Timedelta(days=1))
    path = tmp_path / "two_days.parquet"
    pd.concat([other, raw]).to_parquet(path, row_group_size=len(raw), index=False)
    data = path.read_bytes()
    calls = []

    def read(url, span):
        calls.append(span)
        assert url.endswith("/SZ/000001.parquet")
        if span.startswith("-"):
            start = len(data) - int.from_bytes(data[-8:-4], "little") - 8
            return data[start:], start, len(data)
        start, end = map(int, span.split("-"))
        return data[start:end + 1], start, len(data)

    monkeypatch.setattr(hf, "_read_range", read)
    frame = hf.five_minute_bars(CODE, DAY, cache_only=False)
    assert len(calls) == 2 and len(frame) == 48


def test_cached_hf_reused_only_if_verified(monkeypatch):
    calls = []

    @contextmanager
    def session():
        calls.append("BaoStock")
        yield object()

    monkeypatch.setattr(board, "_session", session)
    monkeypatch.setattr(board, "_download", lambda *_: bars())
    monkeypatch.setattr(board.time, "sleep", lambda _: None)
    hf.cache_minutes(minutes(), CODE, DAY)
    assert board.board_break_flags(sample(), hf_fallback=True, cache_only=False).passed_board_break.any()
    assert not calls
    raw = minutes()
    raw.at[240, "close"] = 10.02
    hf.cache_minutes(raw, CODE, DAY)
    assert board.board_break_flags(sample(), hf_fallback=True, cache_only=False).passed_board_intact.any()
    assert calls == ["BaoStock"]


@pytest.mark.parametrize("opening", [True, False])
def test_fast_hf_values_match_original_windows(opening):
    raw = minutes()
    if not opening:
        raw = raw.iloc[1:]
    raw.loc[119:122, "low"] = 9.7
    raw.loc[234:238, "volume"] = 0
    hf.cache_minutes(raw, CODE, DAY)
    expected = hf.five_minute_bars(CODE, DAY, cache_only=True)
    values = board._local_values(hf.cache_path(CODE, DAY), CODE, DAY, minute=True)
    assert values.tolist() == expected[[*hf.PRICES, "volume"]].values.tolist()


def test_fast_cache_rechecks_timestamp_and_prices():
    frame = board.cache_bars(bars(), CODE, DAY)
    path = board.cache_path(CODE, DAY)
    assert board._local_values(path, CODE, DAY) is not None
    frame.iloc[::-1].to_csv(path, index=False)
    assert board._local_values(path, CODE, DAY) is None
    assert board.board_break_flags(sample()).loc[21, "passed_board_intact"]
    for field, value in [("time", frame.time.iloc[1]), ("low", 12.), ("volume", -1)]:
        bad = frame.copy()
        bad.at[0, field] = value
        bad.to_csv(path, index=False)
        assert board._local_values(path, CODE, DAY) is None
        assert pd.isna(board.board_break_flags(sample()).loc[21, "t_full_bars"])


def test_parallel_hf_reconnect_order_and_unknown(monkeypatch):
    # 第二只触发主源重连，并在第一只 HF 下载期间完成自己的补判。
    released = Event()
    calls = []

    @contextmanager
    def session():
        yield object()

    def download(bs, code, day):
        calls.append(code)
        if len(calls) == 2:
            raise RuntimeError("断线")
        return pd.DataFrame()

    def fallback(row, *, cache_only):
        assert not cache_only
        if row.ts_code == CODE:
            assert released.wait(5)
            raise TimeoutError("超时")
        released.set()
        return row.Index % 2, "备用核验"

    monkeypatch.setattr(board, "_session", session)
    monkeypatch.setattr(board, "_download", download)
    monkeypatch.setattr(board.time, "sleep", lambda _: None)
    monkeypatch.setattr(board, "_hf_result", fallback)
    monkeypatch.setattr(board, "HF_WORKERS", 2)
    data = pd.concat([sample()] * 9, ignore_index=True)
    data.index = range(15, 6, -1)
    data["ts_code"] = [f"{n:06d}.SZ" for n in range(1, 10)]
    result = board.board_break_flags(data, cache_only=False, hf_fallback=True)
    assert len(calls) == 10
    assert result.index.equals(data.index)
    assert pd.isna(result.at[15, "t_full_bars"])
    assert "超时" in result.at[15, "t_board_status"]
    assert result.t_full_bars.iloc[1:].tolist() == [0, 1] * 4
