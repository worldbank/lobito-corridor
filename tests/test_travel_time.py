"""Travel-time helpers (locomotiv.travel_time): reachability on a toy grid and district population statistics."""
from __future__ import annotations

import numpy as np
import pytest

from locomotiv import travel_time as T

pytest.importorskip("skimage")


def test_barrier_cells_are_unreachable_and_seed_is_zero():
    # 3x3 grid; stored 100000 x 1e-7 x 100 m = 1 min per cell. Column 1 is nodata, which splits the grid.
    stored = np.full((3, 3), 100000, dtype=np.int64)
    stored[:, 1] = T.GRUFS_NODATA
    inside = np.ones((3, 3), dtype=bool)
    cost = T.friction_cost(stored, inside)
    minutes = T.travel_minutes(cost, [(0, 0)])
    tt = T.encode(minutes, inside)
    assert tt[0, 0] == 0
    assert tt[1, 0] == pytest.approx(1.0)
    assert tt[0, 1] == T.NO_PATH and tt[0, 2] == T.NO_PATH     # behind the nodata column


def test_two_seeds_one_barrier_and_outside_cells_are_minus_one():
    # 1x5 row, 1 min per cell. Seeds at both ends; column 2 is a barrier (nodata); column 4 lies outside the country.
    stored = np.full((1, 5), 100000, dtype=np.int64)
    stored[0, 2] = T.GRUFS_NODATA
    inside = np.array([[True, True, True, True, False]])
    cost = T.friction_cost(stored, inside)
    minutes = T.travel_minutes(cost, [(0, 0), (0, 3)])
    tt = T.encode(minutes, inside)
    assert tt.tolist() == [[0.0, 1.0, T.NO_PATH, 0.0, T.NODATA]]


def test_district_stats_mean_shares_and_unreachable():
    tt = np.array([[0.0, 50.0, 100.0, T.NO_PATH, 5.0]], dtype=np.float32)
    pop = np.array([[10.0, 10.0, 10.0, 10.0, 5.0]])
    codes = np.array([[0, 0, 1, 1, -1]])                        # last cell lies outside every district
    st = T.district_stats(tt, pop, codes, n_codes=2)
    assert st["pop_total"].tolist() == [20.0, 20.0]
    assert st["mean_min"][0] == pytest.approx(25.0)             # (0*10 + 50*10) / 20
    assert st["mean_min"][1] == pytest.approx(100.0)            # the unreachable cell is not averaged in
    assert st["share_le_60"].tolist() == [1.0, 0.0]
    assert st["share_unreach"].tolist() == [0.0, 0.5]
