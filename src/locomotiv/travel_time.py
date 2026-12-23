"""Travel time to the nearest Lobito Corridor station from the GRUFS Mixed friction surface.

Method (docs/GRUFS_USAGE_NOTES.md): friction [min/m] = stored value x GRUFS_SCALE; cost per cell = friction x cell
size [m]; skimage MCP_Geometric with fully_connected=True; all stations of a scenario are seeds in one run. Cells
outside the country and nodata cells are impassable (inf). Used by scripts/build_travel_time.py and by the
registry builder travel_time_raster_zonal (layer_build.py). Needs the `geo` extra.
"""
from __future__ import annotations

import numpy as np

GRUFS_SCALE = 1e-7            # README.txt: stored value x 1e-7 = minutes per metre (mx)
GRUFS_NODATA = 2147483647
CELL_M = 100.0
LAEA = "+proj=laea +lat_0=-8 +lon_0=24 +datum=WGS84 +units=m"
NODATA = -1.0                 # raster nodata; also the value for cells that no station can reach
NO_PATH = NODATA              # inside the country, no station reachable
OUTSIDE = NODATA              # outside the country (same nodata; population is 0 there)
SNAP_WARN_M = 500.0           # seeds moved further than this to a passable cell are logged


def friction_cost(stored: np.ndarray, inside: np.ndarray, cell_m: float = CELL_M) -> np.ndarray:
    """Cost (minutes per cell) from the stored GRUFS integers. Nodata and cells outside `inside` are inf."""
    cost = stored.astype(np.float64) * GRUFS_SCALE * cell_m
    cost[(stored == GRUFS_NODATA) | ~inside] = np.inf
    return cost


def snap_seeds(cost: np.ndarray, rows: np.ndarray, cols: np.ndarray, cell_m: float = CELL_M):
    """Move each seed (row, col) to the nearest passable cell (finite cost). Returns (rows, cols, snap_m)."""
    from scipy import ndimage

    passable = np.isfinite(cost)
    rows = np.asarray(rows, dtype=int)
    cols = np.asarray(cols, dtype=int)
    if not passable.any():
        raise ValueError("no passable cell in this country")
    # distance_transform_edt measures to the nearest zero, so pass the impassable mask.
    _, (ir, ic) = ndimage.distance_transform_edt(~passable, return_indices=True)
    new_r, new_c = ir[rows, cols], ic[rows, cols]
    snap = np.hypot(new_r - rows, new_c - cols) * cell_m
    return new_r, new_c, snap


def travel_minutes(cost: np.ndarray, seeds: list[tuple[int, int]]) -> np.ndarray:
    """Minutes from the nearest seed to every cell (inf where unreachable)."""
    from skimage.graph import MCP_Geometric

    if not seeds:
        raise ValueError("no seeds")
    mcp = MCP_Geometric(cost, fully_connected=True)
    cum, _ = mcp.find_costs(seeds)
    return cum


def encode(minutes: np.ndarray, inside: np.ndarray) -> np.ndarray:
    """float32 raster: minutes; NODATA (-1) for unreachable cells and for cells outside the country."""
    out = np.where(np.isfinite(minutes), minutes, NO_PATH).astype(np.float32)
    out[~inside] = OUTSIDE
    return out


def district_stats(tt: np.ndarray, pop: np.ndarray, codes: np.ndarray, n_codes: int,
                   thresholds=(60.0, 120.0)) -> dict:
    """Per-district population statistics on one country grid.

    tt: encoded minutes (see encode); pop: population per cell (0 outside); codes: district index per cell
    (-1 outside any district). Returns arrays of length n_codes:
      pop_total       population in the district
      mean_min        population-weighted mean minutes over reachable population (NaN if none reachable)
      share_le_<t>    population within t minutes / district population (NaN if district population is 0)
      share_unreach   population with no path / district population
    """
    ok = codes >= 0
    c = codes[ok]
    p = pop[ok].astype(np.float64)
    t = tt[ok]
    reach = t >= 0
    total = np.bincount(c, weights=p, minlength=n_codes)
    reach_pop = np.bincount(c[reach], weights=p[reach], minlength=n_codes)
    weighted = np.bincount(c[reach], weights=(p * t)[reach], minlength=n_codes)
    out = {"pop_total": total}
    with np.errstate(invalid="ignore", divide="ignore"):
        out["mean_min"] = np.where(reach_pop > 0, weighted / reach_pop, np.nan)
        for th in thresholds:
            within = np.bincount(c[reach & (t <= th)], weights=p[reach & (t <= th)], minlength=n_codes)
            out[f"share_le_{int(th)}"] = np.where(total > 0, within / total, np.nan)
        out["share_unreach"] = np.where(total > 0, (total - reach_pop) / total, np.nan)
    return out
