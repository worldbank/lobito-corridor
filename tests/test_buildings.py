"""Gridding of building centres onto a north-up grid: outside points are dropped, areas are summed per cell."""
import numpy as np

from locomotiv.buildings import accumulate, cell_index


def test_points_land_in_expected_cells_and_outside_points_are_dropped():
    # 2x2 grid of 100 m cells, upper-left corner at (0, 200)
    x = np.array([10.0, 150.0, 150.0, 250.0, -5.0])
    y = np.array([190.0, 190.0, 90.0, 190.0, 190.0])
    index, inside = cell_index(x, y, left=0.0, top=200.0, cell=100.0, width=2, height=2)
    assert inside.tolist() == [True, True, True, False, False]
    count, area = accumulate(index, inside, 2, 2, area=np.array([10.0, 20.0, 30.0, 99.0, 99.0]))
    assert count.tolist() == [[1, 1], [0, 1]]
    assert area.tolist() == [[10.0, 20.0], [0.0, 30.0]]
