import numpy as np
import pandas as pd

from quant.research.shakeout_diagnostics import volume_screen
from quant.research.shakeout_events import FUTURE, PAST, features, outcomes
from quant.research.shakeout_search import period, score_batch


def market():
    size = PAST + FUTURE + 1
    a = {k: np.full((1, size), 10.) for k in
         "open high low close vol amount pre_close up_limit down_limit adj_factor suspend_type".split()}
    a["high"][:] = 10.1
    a["up_limit"][:] = 11
    a["down_limit"][:] = 9
    a["suspend_type"][:] = np.nan
    a["dates"] = np.arange(size).astype(str)
    a["row"] = np.array([PAST])
    a["ticker"] = np.array(["600000.SH"])
    for k in ("market", "hot", "breadth"):
        a[k] = np.ones(size)
    return a


def test_volume_screen_strict_caps():
    f = pd.DataFrame(dict(turn=[14, 15, 14, 14, np.nan],
                          vr=[3.9, 3, 4, 3, 3], amount=[4.9, 4, 4, 5, 4]))
    assert volume_screen(f).tolist() == [True, False, False, False, False]


def test_outcome_ticks_and_suspension():
    a = market()
    a["high"][0, PAST+2] = 10.41
    a["high"][0, PAST+3] = 10.42
    r = outcomes(a).iloc[0]
    assert r.offset == 3 and r.method == "止盈" and not r.through
    assert 3.80 < r.net < 3.83
    a["suspend_type"][0, PAST+3] = 1
    a["close"][0, PAST+4] = 9
    a["open"][0, PAST+5] = 9
    assert outcomes(a).iloc[0].offset == 6
    a["open"][0, PAST+1] = 11
    assert outcomes(a).net.isna().all()


def test_no_future_in_close_features():
    a = market()
    h = pd.DataFrame(dict(trade_date=[str(PAST)], ts_code=a["ticker"],
                          turnover_rate=[6.], market_capitalization=[60.]))
    a["open"][0, PAST] = 10.1
    a["close"][0, PAST-7] = 11
    before = features(h, a)
    assert before.pre5.iat[0] < -9
    for x in a.values():
        if x.ndim == 2:
            x[:, PAST+1:] *= 2
    after = features(h, a)
    omit = ["entry", "vs_board", "vs_avg", "vs_low", "old"]
    pd.testing.assert_frame_equal(before.drop(columns=omit), after.drop(columns=omit))


def test_purge_and_annual_minimum():
    f = pd.DataFrame(dict(year=[2022, 2022, 2023], net=[1., 2., 3.],
                          exit_date=["20221230", "20230103", "20230110"]))
    assert period(f, "训练").tolist() == [True, False, False]
    score, _, _ = score_batch(np.array([[True, True, False], [True, False, True]]),
                              f.net.to_numpy(), [slice(0, 2), slice(2, 3)], 1, 2, 1)
    assert np.isneginf(score[0]) and np.isfinite(score[1])
