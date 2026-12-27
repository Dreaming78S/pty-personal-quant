"""跨年研究的离线检查。"""
import numpy as np
import pandas as pd
import pytest

from quant.research.shakeout_forward import (
    BASE_EXIT, CURRENT, FUTURE, PAST, allocation, choose, screen, simulate, target,
)
from quant.research.shakeout_forward_checks import paired


def bars():
    n = PAST + FUTURE + 1
    a = {name: np.full((1, n), 10.) for name in
         "open high close adj_factor down_limit suspend_type".split()}
    a["down_limit"][:] = 9
    a["suspend_type"][:] = np.nan
    return a


def test_open_above_target_takes_open_and_touch_is_not_through():
    a = bars()
    a["high"][0, PAST+2] = 10.41
    a["open"][0, PAST+3] = 10.9
    a["high"][0, PAST+3] = 11
    r = simulate(a, BASE_EXIT)
    assert r.hold[0] == 3 and r.hit[0] and 8 < r.rate[0] < 9
    assert simulate(a, (4,"4"), strict=False).hold[0] == 2


def test_locked_close_and_suspension():
    a = bars()
    a["close"][0, PAST+4] = 9
    a["open"][0, PAST+5] = 9
    a["suspend_type"][0, PAST+6] = 1
    r = simulate(a, BASE_EXIT)
    assert r.hold[0] == 7 and not r.hit[0]
    assert not r.marked[0]


def test_gain_tiers_known_after_buy_day_only():
    np.testing.assert_allclose(target("三档", np.array([-.03, 0, .03, .04]), 2), [0,.041,.041,.08])
    a = bars()
    a["high"][0, PAST+2] = 10.4
    assert simulate(a,(4,"顺势")).hold[0] == 2
    a["close"][0, PAST+1] = 10.1
    assert simulate(a,(4,"顺势")).hold[0] == 4


def test_signal_boundaries_and_daily_cap():
    f = pd.DataFrame(dict(day=[1]*5+[2], trade_date=["20220104"]*5+["20220105"],
                          ts_code=list("fedcba"), gap=2., chg=1., raw_gap=[-4.5,-.8,-5,-2,-3,-1],
                          vr=[5,2,2,6,2,2], turn=[14,13,5,5,15,5], support=True, touch=0))
    assert screen(f,CURRENT).tolist() == [True,True,False,False,False,True]
    m = np.ones(6,bool)
    np.testing.assert_allclose(allocation(f,m), [.6]*5+[1])
    seed = allocation(f,m,1997)
    assert seed.sum() == 4
    assert seed[-1] == 1
    np.testing.assert_array_equal(seed, allocation(f.iloc[::-1].reset_index(drop=True),m,1997)[::-1])


def test_no_change_under_unstable_gain_and_adjusted_p():
    pnl = np.array([[10000]*4, [10000,10000,10000,50000], [25000]*4],float)
    n = np.full_like(pnl,100)
    idx, score = choose(pnl, n, n, [0,1,1])
    assert idx == 2 and score[1] < 0
    raw, adjusted = paired(pnl)
    assert np.all(raw <= adjusted)
    assert adjusted[0] == pytest.approx(1)

