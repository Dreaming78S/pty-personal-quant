import pandas as pd
import pytest

from quant.research.shakeout import returns as MODULE


def _frame(high, up_limit):
    return pd.DataFrame({"t_high_raw": high, "t_up_limit": up_limit})


def test_normalize_board_break_modes():
    assert MODULE.normalize_board_break_modes("break") == ("break",)
    assert MODULE.normalize_board_break_modes(" ANY ") == ("any",)
    assert MODULE.normalize_board_break_modes(("break", "touch")) == ("break", "touch")
    assert MODULE.normalize_board_break_modes("break,touch") == ("break", "touch")
    assert MODULE.normalize_board_break_modes(
        ["no_touch", "break", "break"]
    ) == ("no_touch", "break")
    for bad in ("some", None, [], "", ("any", "break")):
        with pytest.raises(ValueError):
            MODULE.normalize_board_break_modes(bad)


@pytest.mark.parametrize(
    "mode, expected",
    [
        ("touch", ("touch",)),
        ("break", ("break",)),
        ("no_touch", ("no_touch",)),
        ("any", ("any",)),
        (("break", "no_touch"), ("break", "no_touch")),
    ],
)
def test_board_break_mode_follows_config_and_cli(monkeypatch, mode, expected):
    # 回测时经常修改文件顶部的个人参数，显式传参应覆盖这些默认值。
    assert MODULE.BOARD_BREAK_MODES == ("break", "touch", "no_touch", "any")
    default_modes = MODULE.normalize_board_break_modes(MODULE.DEFAULT_BOARD_BREAK_MODE)
    assert set(default_modes) <= set(MODULE.BOARD_BREAK_MODES)
    monkeypatch.setattr(MODULE, "DEFAULT_BOARD_BREAK_MODE", mode)
    assert MODULE.parse_args([]).board_break_mode == expected
    assert MODULE.parse_args(
        ["--board-break-mode", "break", "touch"]
    ).board_break_mode == ("break", "touch")
    assert MODULE.parse_args(
        ["--board-break-mode", "break,touch"]
    ).board_break_mode == ("break", "touch")


def test_fmt_board_break_mode_texts():
    texts = {
        mode: MODULE.fmt_board_break_mode(mode)
        for mode in MODULE.BOARD_BREAK_MODES
    }
    assert "炸板" in texts["break"]
    assert "触板但不是炸板" in texts["touch"]
    assert "不触板" in texts["no_touch"]
    assert texts["any"] == "不限"
    assert MODULE.fmt_board_break_mode(("break", "no_touch")) == (
        "炸板（存在五分钟一字K线） + 不触板"
    )


@pytest.mark.parametrize("high", [11.0, 10.999999999])
def test_daily_touch_alone_does_not_prove_break(high):
    flags = MODULE.board_break_flags(_frame([high], [11.0]))
    assert flags.t_board_touch.iloc[0]
    assert not flags.passed_board_break.iloc[0]
    assert pd.isna(MODULE.board_break_category(flags).iloc[0])
    for mode in ("break", "touch", "no_touch"):
        assert not MODULE.board_break_mask(flags, mode).iloc[0]
    assert MODULE.board_break_mask(flags, "any").iloc[0]


def test_board_break_flags_below_limit_is_no_touch():
    flags = MODULE.board_break_flags(_frame([10.9], [11.0]))

    assert bool(flags["passed_board_break"].iloc[0]) is False
    assert bool(flags["passed_board_intact"].iloc[0]) is True
    assert MODULE.board_break_category(flags).iloc[0] == "no_touch"
    assert MODULE.board_break_mask(flags, "no_touch").iloc[0]
    assert not MODULE.board_break_mask(flags, ("break", "touch")).iloc[0]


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
    assert pd.isna(MODULE.board_break_category(flags).iloc[0])
    for mode in MODULE.BOARD_BREAK_MODES:
        if mode != "any":
            assert not MODULE.board_break_mask(flags, mode).iloc[0]
    assert MODULE.board_break_mask(flags, "any").iloc[0]


def test_board_break_flags_without_columns():
    flags = MODULE.board_break_flags(pd.DataFrame({"x": [1, 2]}))

    assert flags["passed_board_break"].tolist() == [False, False]
    assert flags["passed_board_intact"].tolist() == [False, False]
    assert MODULE.board_break_mask(flags, ("break", "touch", "no_touch")).tolist() == [
        False, False,
    ]


def _category_frame():
    return pd.DataFrame({
        "t_board_touch": pd.array([True, True, False, pd.NA], dtype="boolean"),
        "t_full_bars": pd.array([3, 0, 0, pd.NA], dtype="Int64"),
        "passed_board_break": [True, False, False, False],
    })


def test_board_break_mask_modes_are_disjoint_and_cover_known():
    samples = _category_frame()
    assert MODULE.board_break_category(samples).tolist()[:3] == [
        "break", "touch", "no_touch",
    ]
    assert pd.isna(MODULE.board_break_category(samples).iloc[3])

    break_mask = MODULE.board_break_mask(samples, "break")
    touch_mask = MODULE.board_break_mask(samples, "touch")
    no_touch_mask = MODULE.board_break_mask(samples, "no_touch")
    any_mask = MODULE.board_break_mask(samples, "any")
    combined = MODULE.board_break_mask(samples, ("break", "touch", "no_touch"))

    assert break_mask.tolist() == [True, False, False, False]
    assert touch_mask.tolist() == [False, True, False, False]
    assert no_touch_mask.tolist() == [False, False, True, False]
    assert any_mask.tolist() == [True, True, True, True]
    assert combined.tolist() == [True, True, True, False]
    assert (
        break_mask.astype(int) + touch_mask.astype(int) + no_touch_mask.astype(int)
    ).tolist() == [1, 1, 1, 0]
    assert MODULE.board_break_mask(samples, ("break", "touch")).tolist() == [
        True, True, False, False,
    ]


def test_board_break_mask_treats_unknown_as_excluded():
    # 第四行无法判定：break/touch/no_touch 都不得纳入，仅 any 保留。
    samples = _category_frame()

    assert not MODULE.board_break_mask(samples, "break").iloc[3]
    assert not MODULE.board_break_mask(samples, "touch").iloc[3]
    assert not MODULE.board_break_mask(samples, "no_touch").iloc[3]
    assert MODULE.board_break_mask(samples, "any").iloc[3]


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
