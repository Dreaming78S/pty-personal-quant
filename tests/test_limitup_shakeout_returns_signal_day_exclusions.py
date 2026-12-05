import importlib.util
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "limitup_shakeout_returns_signal_days",
    ROOT / "tmp_scripts" / "limitup_shakeout_returns.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _samples() -> pd.DataFrame:
    dates = [
        "20241008",
        "20241008",
        "20241008",  # 2 included, 1 not
        "20241009",  # 1 included
        "20241010",
        "20241010",
        "20241010",
        "20241010",  # 3 included, 1 not
        "20241011",  # 1 included
        "20241012",  # 0 included, 1 not
    ]
    included = [
        True,
        True,
        False,
        True,
        True,
        True,
        True,
        False,
        True,
        False,
    ]
    reasons = [
        "",
        "",
        "T日高开不在区间",
        "",
        "",
        "",
        "",
        "T日收盘涨跌幅不在区间",
        "",
        "T日最低价低于前收",
    ]
    return pd.DataFrame(
        {
            "hit_date": dates,
            "ts_code": [f"00000{i}.SZ" for i in range(len(dates))],
            "included": included,
            "exclusion_reason": reasons,
        }
    )


def test_normalize_signal_day_exclusions():
    assert MODULE.normalize_signal_day_exclusions(None) == {
        "some_date": set(),
        "daily_single_max_limit": None,
        "random_seed": 42,
    }
    assert MODULE.normalize_signal_day_exclusions({}) == {
        "some_date": set(),
        "daily_single_max_limit": None,
        "random_seed": 42,
    }
    assert MODULE.normalize_signal_day_exclusions(
        {"some_date": {"20241008"}}
    ) == {
        "some_date": {"20241008"},
        "daily_single_max_limit": None,
        "random_seed": 42,
    }
    assert MODULE.normalize_signal_day_exclusions(
        {"some_date": ["2024-10-08"]}
    ) == {
        "some_date": {"20241008"},
        "daily_single_max_limit": None,
        "random_seed": 42,
    }
    assert MODULE.normalize_signal_day_exclusions(
        {"daily_single_max_limit": 5}
    ) == {
        "some_date": set(),
        "daily_single_max_limit": 5,
        "random_seed": 42,
    }
    assert MODULE.normalize_signal_day_exclusions(
        {"daily_single_max_limit": 0}
    ) == {
        "some_date": set(),
        "daily_single_max_limit": None,
        "random_seed": 42,
    }
    assert MODULE.normalize_signal_day_exclusions(
        {"daily_single_max_limit": 5, "random_seed": 7}
    ) == {
        "some_date": set(),
        "daily_single_max_limit": 5,
        "random_seed": 7,
    }


@pytest.mark.parametrize(
    "rules",
    [
        {"unknown": 1},
        {"daily_single_max_limit": -1},
        {"daily_single_max_limit": 1.5},
        {"some_date": {"not-a-date"}},
        {"random_seed": -1},
        {"random_seed": 1.5},
        ["20241008"],
    ],
)
def test_normalize_signal_day_exclusions_rejects_invalid(rules):
    with pytest.raises(ValueError):
        MODULE.normalize_signal_day_exclusions(rules)


def test_apply_signal_day_exclusions_by_date_uses_included_only():
    out, stats = MODULE.apply_signal_day_exclusions_to_samples(
        _samples(), {"some_date": {"20241008"}}
    )

    assert stats["pre_exclusion_included"] == 7
    assert stats["excluded_dates"] == ["20241008"]
    assert stats["dropped_signals"] == 2
    assert stats["affected_rows"] == 3
    assert stats["post_exclusion_included"] == 5
    assert out["included"].sum() == 5
    assert out.loc[out["hit_date"] == "20241008", "included"].sum() == 0
    dropped = out[out["dropped_by_signal_day_rule"]]
    assert set(dropped["hit_date"]) == {"20241008"}
    assert set(dropped["included"]) == {False}


def test_apply_signal_day_exclusions_by_limit_randomly_keeps_n():
    out, stats = MODULE.apply_signal_day_exclusions_to_samples(
        _samples(), {"daily_single_max_limit": 2, "random_seed": 42}
    )

    # 20241008 有 3 行但只有 2 条入选，不应触发随机保留；
    # 20241010 有 4 行、3 条入选，随机保留 2 条。
    assert stats["pre_exclusion_included"] == 7
    assert stats["excluded_dates"] == ["20241010"]
    assert stats["excluded_by_limit"] == ["20241010"]
    assert stats["capped_signals"] == 3
    assert stats["kept_on_capped_dates"] == 2
    assert stats["dropped_signals"] == 1
    assert stats["affected_rows"] == 4
    assert stats["post_exclusion_included"] == 6
    assert out.loc[out["hit_date"] == "20241010", "included"].sum() == 2
    dropped = out[out["dropped_by_signal_day_rule"]]
    assert len(dropped) == 1
    assert dropped["hit_date"].tolist() == ["20241010"]
    assert "随机保留" in dropped["exclusion_reason"].iloc[0]


def test_apply_signal_day_exclusions_random_seed_is_reproducible():
    out1, _ = MODULE.apply_signal_day_exclusions_to_samples(
        _samples(), {"daily_single_max_limit": 2, "random_seed": 7}
    )
    out2, _ = MODULE.apply_signal_day_exclusions_to_samples(
        _samples(), {"daily_single_max_limit": 2, "random_seed": 7}
    )

    kept1 = set(out1.loc[out1["included"], "ts_code"])
    kept2 = set(out2.loc[out2["included"], "ts_code"])
    assert kept1 == kept2


def test_apply_signal_day_exclusions_combines_rules():
    out, stats = MODULE.apply_signal_day_exclusions_to_samples(
        _samples(),
        {
            "some_date": {"20241008"},
            "daily_single_max_limit": 2,
            "random_seed": 42,
        },
    )

    assert stats["excluded_dates"] == ["20241008", "20241010"]
    assert stats["excluded_by_date"] == ["20241008"]
    assert stats["excluded_by_limit"] == ["20241010"]
    assert stats["capped_signals"] == 3
    assert stats["kept_on_capped_dates"] == 2
    assert stats["dropped_signals"] == 3
    assert stats["affected_rows"] == 7
    assert stats["post_exclusion_included"] == 4
    assert out["included"].sum() == 4
    assert out.loc[out["hit_date"] == "20241008", "included"].sum() == 0
    assert out.loc[out["hit_date"] == "20241010", "included"].sum() == 2


def test_apply_signal_day_exclusions_reports_missing_and_no_included():
    out, stats = MODULE.apply_signal_day_exclusions_to_samples(
        _samples(),
        {"some_date": {"20241008", "20241012", "20241013"}},
    )

    assert stats["requested_dates_not_found"] == ["20241013"]
    assert stats["requested_dates_no_included"] == ["20241012"]
    assert stats["dropped_signals"] == 2
    assert stats["affected_rows"] == 4
    assert "20241012" in stats["excluded_dates"]


def test_apply_signal_day_exclusions_noop():
    samples = _samples()
    out, stats = MODULE.apply_signal_day_exclusions_to_samples(samples, {})

    assert out["included"].sum() == 7
    assert stats["excluded_dates"] == []
    assert stats["dropped_signals"] == 0
    assert stats["affected_rows"] == 0
    assert stats["pre_exclusion_included"] == 7
    assert stats["post_exclusion_included"] == 7
    assert not out["dropped_by_signal_day_rule"].any()


def test_fmt_signal_day_exclusions():
    assert (
        MODULE.fmt_signal_day_exclusions(
            {
                "some_date": {"20241008"},
                "daily_single_max_limit": 5,
                "random_seed": 42,
            }
        )
        == "日期=20241008；当日入选信号数 > 5 时随机保留 5 条（seed=42）"
    )
    assert MODULE.fmt_signal_day_exclusions({}) == "无"
