import importlib.util
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "limitup_shakeout_returns",
    ROOT / "tmp_scripts" / "limitup_shakeout_returns.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_normalize_volume_ratio_range_accepts_supported_shapes():
    assert MODULE.normalize_volume_ratio_range(None) == (None, None)
    assert MODULE.normalize_volume_ratio_range(1.5) == (1.5, None)
    assert MODULE.normalize_volume_ratio_range((1.5, None)) == (1.5, None)
    assert MODULE.normalize_volume_ratio_range((1.5, 5)) == (1.5, 5.0)
    assert MODULE.normalize_volume_ratio_range((None, 5)) == (None, 5.0)
    assert MODULE.normalize_volume_ratio_range((0, 0)) == (None, None)
    assert MODULE.normalize_volume_ratio_range([1.5]) == (1.5, None)
    assert MODULE.normalize_volume_ratio_range([1.5, 5]) == (1.5, 5.0)


@pytest.mark.parametrize(
    "value",
    [
        (5, 1.5),
        (-1, None),
        (1, 2, 3),
        True,
        ("x", None),
    ],
)
def test_normalize_volume_ratio_range_rejects_invalid(value):
    with pytest.raises(ValueError):
        MODULE.normalize_volume_ratio_range(value)


def test_volume_ratio_in_range():
    values = pd.Series([1.0, 1.5, 3.0, 5.0, 6.0])

    assert MODULE.volume_ratio_in_range(values, (1.5, 5)).tolist() == [
        False,
        True,
        True,
        True,
        False,
    ]
    assert MODULE.volume_ratio_in_range(values, (1.5, None)).tolist() == [
        False,
        True,
        True,
        True,
        True,
    ]
    assert MODULE.volume_ratio_in_range(values, (None, 5)).tolist() == [
        True,
        True,
        True,
        True,
        False,
    ]
    assert MODULE.volume_ratio_in_range(values, None).tolist() == [True] * 5


def test_fmt_volume_ratio_range():
    assert MODULE.fmt_volume_ratio_range((1.5, None)) == "[1.5, +∞)"
    assert MODULE.fmt_volume_ratio_range((1.5, 5)) == "[1.5, 5]"
    assert MODULE.fmt_volume_ratio_range((None, 5)) == "(-∞, 5]"
    assert MODULE.fmt_volume_ratio_range(None) == "不限"


def test_parse_args_volume_ratio_range():
    assert (
        MODULE.parse_args([]).volume_ratio_range
        == MODULE.DEFAULT_VOLUME_RATIO_RANGE
    )
    assert MODULE.parse_args(
        ["--volume-ratio-range", "1.5"]
    ).volume_ratio_range == (1.5, None)
    assert MODULE.parse_args(
        ["--volume-ratio-range", "1.5", "5"]
    ).volume_ratio_range == (1.5, 5.0)
    assert MODULE.parse_args(
        ["--volume-ratio-range", "0", "0"]
    ).volume_ratio_range == (None, None)


def test_parse_args_rejects_reversed_volume_ratio_range():
    with pytest.raises(SystemExit):
        MODULE.parse_args(["--volume-ratio-range", "5", "1.5"])
