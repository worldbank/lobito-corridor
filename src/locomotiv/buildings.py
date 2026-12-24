"""Gridding of building centres and footprint areas onto the 100 m travel-time grid."""
from __future__ import annotations

import numpy as np


def cell_index(x: np.ndarray, y: np.ndarray, left: float, top: float, cell: float,
               width: int, height: int) -> tuple[np.ndarray, np.ndarray]:
    """Flat row-major cell index for each point, and a mask of points inside the grid.

    Parameters
    ----------
    x, y : np.ndarray
        Point coordinates in the grid CRS.
    left, top : float
        Upper-left corner of the grid.
    cell : float
        Cell size in metres (square cells, north-up).
    width, height : int
        Grid size in cells.

    Returns
    -------
    tuple[np.ndarray, np.ndarray]
        ``(index, inside)``: flat index (valid where ``inside``) and boolean mask.
    """
    col = np.floor((np.asarray(x, dtype=float) - left) / cell).astype(np.int64)
    row = np.floor((top - np.asarray(y, dtype=float)) / cell).astype(np.int64)
    inside = (col >= 0) & (col < width) & (row >= 0) & (row < height)
    index = np.where(inside, row * width + col, 0)
    return index, inside


def accumulate(index: np.ndarray, inside: np.ndarray, width: int, height: int,
               area: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Count points and sum their areas per cell.

    Parameters
    ----------
    index, inside : np.ndarray
        Output of :func:`cell_index`.
    width, height : int
        Grid size in cells.
    area : np.ndarray, optional
        Footprint area per point (m2). If None, the area grid is all zeros.

    Returns
    -------
    tuple[np.ndarray, np.ndarray]
        ``(count, area_m2)`` arrays of shape (height, width), count as uint32, area as float32.
    """
    idx = index[inside]
    n = height * width
    count = np.bincount(idx, minlength=n).astype(np.uint32).reshape(height, width)
    if area is None:
        area_sum = np.zeros(n, dtype=float)
    else:
        area_sum = np.bincount(idx, weights=np.asarray(area, dtype=float)[inside], minlength=n)
    return count, area_sum.astype(np.float32).reshape(height, width)
