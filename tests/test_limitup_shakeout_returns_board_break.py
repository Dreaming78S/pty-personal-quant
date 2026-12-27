import importlib.util
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "limitup_shakeout_returns_board_break",
    ROOT / "tmp_scripts" / "limitup_shakeout_returns.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _frame(high, up_limit):
    return pd.DataFrame({"t_high_raw": high, "t_up_limit": up_limit})


def test_normalize_board_break_mode():
    assert MODULE.normalize_board_break_mode("break") == "break"
    assert MODULE.normalize_board_break_mode(" NO_BREAK ") == "no_break"
    assert MODULE.normalize_board_break_mode("any") == "any"
    with pytest.raises(ValueError):
        MODULE.normalize_board_break_mode("some")
    with pytest.raises(ValueError):
        MODULE.normalize_board_break_mode(None)


@pytest.mark.parametrize("mode", ["no_break", "any", "no_touch", "break"])
def test_board_break_mode_follows_config_and_cli(monkeypatch, mode):
    # 回测时经常修改文件顶部的个人参数，显式传参应覆盖这些默认值。
    assert MODULE.BOARD_BREAK_MODES == ("break", "no_break", "no_touch", "any")
    assert MODULE.DEFAULT_BOARD_BREAK_MODE in MODULE.BOARD_BREAK_MODES
    monkeypatch.setattr(MODULE, "DEFAULT_BOARD_BREAK_MODE", mode)
    assert MODULE.parse_args([]).board_break_mode == mode
    assert MODULE.parse_args(["--board-break-mode", "no_break"]).board_break_mode == "no_break"


def test_fmt_board_break_mode_texts():
    texts = {
        mode: MODULE.fmt_board_break_mode(mode)
        for mode in MODULE.BOARD_BREAK_MODES
    }
    assert "炸板" in texts["break"]
    assert "未炸板" in texts["no_break"]
    assert texts["any"] == "不要求"


@pytest.mark.parametrize("high", [11.0, 10.999999999])
def test_daily_touch_alone_does_not_prove_break(high):
    flags = MODULE.board_break_flags(_frame([high], [11.0]))
    assert flags.t_board_touch.iloc[0]
    assert not flags.passed_board_break.iloc[0]
    assert not flags.passed_board_intact.iloc[0]
    assert not MODULE.board_break_mask(flags, "no_touch").iloc[0]


def test_board_break_flags_below_limit_is_intact():
    flags = MODULE.board_break_flags(_frame([10.9], [11.0]))

    assert bool(flags["passed_board_break"].iloc[0]) is False
    assert bool(flags["passed_board_intact"].iloc[0]) is True


@pytest.mark.parametrize(
    "high, up_limit",
    [
        (float("nan"), 11.0),   # 缺最高价
        (11.0, float("nan")),   # 缺涨停价
        (11.0, 0.0),            # 涨停价无效
        (11.0, None),
    ],
)
def test_board_break_flags_missing_data_judged_unknown(high, up_limit):
    flags = MODULE.board_break_flags(_frame([high], [up_limit]))

    assert bool(flags["passed_board_break"].iloc[0]) is False
    assert bool(flags["passed_board_intact"].iloc[0]) is False


def test_board_break_flags_without_columns():
    flags = MODULE.board_break_flags(pd.DataFrame({"x": [1, 2]}))

    assert flags["passed_board_break"].tolist() == [False, False]
    assert flags["passed_board_intact"].tolist() == [False, False]


def _passed_frame():
    return pd.DataFrame(
        {
            "passed_board_break": [True, False, False],
            "passed_board_intact": [False, True, False],
        }
    )


def test_board_break_mask_modes():
    samples = _passed_frame()

    break_mask = MODULE.board_break_mask(samples, "break")
    intact_mask = MODULE.board_break_mask(samples, "no_break")
    any_mask = MODULE.board_break_mask(samples, "any")

    assert break_mask.tolist() == [True, False, False]
    assert intact_mask.tolist() == [False, True, False]
    assert any_mask.tolist() == [True, True, True]


def test_board_break_mask_treats_unknown_as_excluded():
    # 第三行两列均为 False（无法判定）：break 与 no_break 都不得纳入。
    samples = _passed_frame()

    assert not MODULE.board_break_mask(samples, "break").iloc[2]
    assert not MODULE.board_break_mask(samples, "no_break").iloc[2]
    assert MODULE.board_break_mask(samples, "any").iloc[2]


def _included_frame(with_flag: bool) -> pd.DataFrame:
    data = {
        "hit_date": ["20241008", "20241009"],
        "ts_code": ["000001.SZ", "000002.SZ"],
        "industry": ["银行", "地产"],
        "t_close_raw": [10.0, 10.0],
        "t_circ_mv": [10000.0, 20000.0],
        "volume_ratio": [2.0, 2.5],
        "amount_ratio_t_prev": [2.0, 2.2],
        "entry_gap_close_raw": [-0.01, -0.02],
        "amount_ratio_t1_t": [0.5, 0.6],
        "t1_kline": ["阴线", "阴线"],
        "t1_intraday_adj": [0.0, 0.0],
        "t2_close_vs_t1_open_adj": [0.0, 0.0],
        "t2_high_vs_t1_open_adj": [0.0, 0.0],
        "t1_low_drawdown_adj": [0.0, 0.0],
        "t1_high_upside_adj": [0.0, 0.0],
        "t1_close_change_adj": [0.0, 0.0],
        "t_open_vs_prev_close_adj": [0.01, 0.01],
        "t_close_vs_prev_close_adj": [0.0, 0.0],
        "t_low_vs_prev_close_adj": [0.0, 0.0],
        "t_low_raw": [9.0, 9.5],
        "t_pre_close_raw": [10.0, 10.0],
    }
    if with_flag:
        data["passed_board_break"] = [True, False]
    return pd.DataFrame(data)


def test_export_context_carries_board_break_flag():
    context = MODULE.build_export_context(_included_frame(with_flag=True))

    assert context["t_board_break"].tolist() == [True, False]
    assert MODULE.CONTEXT_CN["t_board_break"] == "信号日是否炸板"
    # 列顺序紧跟刺破百分比（同为 T 日盘后可知字段）。
    order = MODULE.CASH_TRADES_COLUMN_ORDER
    assert order[order.index("t_low_pierce_pct") + 1] == "t_board_break"


def test_export_context_preserves_unknown_when_missing():
    context = MODULE.build_export_context(_included_frame(with_flag=False))

    assert context["t_board_break"].isna().all()


def test_export_context_does_not_convert_unverified_to_intact():
    included = _included_frame(with_flag=True)
    included["passed_board_intact"] = [False, False]
    context = MODULE.build_export_context(included)
    assert pd.isna(context.at[1, "t_board_break"])
