"""信号日固定五分钟炸板判定，所有行情均用离线样本。"""
from contextlib import contextmanager
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from quant.research import shakeout_board as board
from quant.research import shakeout_hf as hf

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
    spec = spec_from_file_location("board_stats", Path(__file__).resolve().parents[1]
                                   / "tmp_scripts/limitup_shakeout_board_break_stats.py")
    stats = module_from_spec(spec)
    spec.loader.exec_module(stats)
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
