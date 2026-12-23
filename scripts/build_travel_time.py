"""Travel time from every 100 m cell to the nearest Lobito Corridor station (GRUFS mx friction), per country.

Usage (repo root):
    uv run python scripts/build_travel_time.py --country ZMB --scenario existing
    uv run python scripts/build_travel_time.py --all

Per country (no border crossing: cells outside the country are impassable) and scenario ("existing" or
"with_proposed") the script writes to data/processed/travel_time/ (git-ignored):
    tt_lcstation_{scenario}_{iso3}_100m.tif   float32 minutes; -1 for unreachable and for cells outside the country
    pop_{iso3}_100m.tif                       float32 WorldPop 2025 people per cell (0 outside), same grid
    qa_{scenario}_{iso3}.json                 seeds, snapping, runtime and peak memory
The district values are computed by the registry builder travel_time_raster_zonal (src/locomotiv/layer_build.py).
Use --dry-run to print grid sizes, seed counts and a memory estimate without building.
"""
from __future__ import annotations

import argparse
import json
import resource
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import geopandas as gpd  # noqa: E402
import rasterio  # noqa: E402
from rasterio import features  # noqa: E402
from shapely.geometry import Point  # noqa: E402

from locomotiv import travel_time as T  # noqa: E402

GRUFS_DIR = ROOT / "data/geospatial/GRUFS_mx_africa"
POP = {"AGO": "ago", "COD": "cod", "ZMB": "zmb"}
ADM0 = ROOT / "data/geospatial/admin/WB_GAD_ADM0_LOBITO.geojson"
STATIONS = ROOT / "data/geospatial/lobito/LobitoCorridor_Stations.geojson"
OUT = ROOT / "data/processed/travel_time"
WORK = OUT / "work"
SCENARIOS = ("existing", "with_proposed")


def run(cmd: list[str]):
    print("  $ " + " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def vrt() -> Path:
    path = WORK / "grufs_mx.vrt"
    if not path.exists():
        run(["gdalbuildvrt", "-q", str(path), *map(str, sorted(GRUFS_DIR.glob("*.tif")))])
    return path


def country_geom(iso3: str):
    adm0 = gpd.read_file(ADM0)
    sub = adm0[adm0["ISO_A3"] == iso3]
    if len(sub) != 1:
        raise ValueError(f"{iso3}: {len(sub)} ADM0 polygons")
    return sub.to_crs(T.LAEA).geometry.union_all()


def grid_args(bounds) -> list[str]:
    x0, y0, x1, y1 = bounds
    return ["-te", str(x0), str(y0), str(x1), str(y1), "-tr", str(T.CELL_M), str(T.CELL_M), "-tap",
            "-t_srs", T.LAEA]


def build(iso3: str, scenario: str) -> dict:
    t0 = time.time()
    WORK.mkdir(parents=True, exist_ok=True)
    geom = country_geom(iso3)
    bounds = geom.bounds
    print(f"{iso3} {scenario}: country bounds (LAEA) {[round(b) for b in bounds]}", flush=True)

    # 1) GRUFS: stored integers warped with min only (q1, nearest, bilinear break roads).
    fr = WORK / f"grufs_{iso3}.tif"
    run(["gdalwarp", "-q", "-overwrite", "-r", "min", "-ot", "Int32", "-srcnodata", str(T.GRUFS_NODATA),
         "-dstnodata", str(T.GRUFS_NODATA), *grid_args(bounds), "-of", "GTiff", str(vrt()), str(fr)])
    # 2) WorldPop on the same grid, summed (people per cell). The raw warp is cached in WORK; the population file
    #    written to OUT is masked to the country (0 outside), so it is the population on the travel-time grid.
    pop_src = ROOT / f"data/geospatial/population/{POP[iso3]}_pop_2025_CN_100m_R2025A_v1.tif"
    pop_raw = WORK / f"popraw_{iso3}.tif"
    if not pop_raw.exists() or pop_raw.stat().st_mtime < pop_src.stat().st_mtime:
        run(["gdalwarp", "-q", "-overwrite", "-r", "sum", "-srcnodata", "-99999", "-dstnodata", "-1",
             "-ot", "Float32", *grid_args(bounds), str(pop_src), str(pop_raw)])

    with rasterio.open(fr) as src:
        stored = src.read(1)
        transform, crs, shape = src.transform, src.crs, src.shape
    with rasterio.open(pop_raw) as src:
        assert src.shape == shape and src.transform == transform, "pop and GRUFS grids differ"
        pop = src.read(1)
    pop = np.where(pop > 0, pop, 0).astype(np.float32)     # WorldPop nodata (-1) counts as zero people

    # 3) Mask to the country (cell-centre rule); outside = impassable; no border crossing.
    inside = features.geometry_mask([geom], out_shape=shape, transform=transform, invert=True)
    pop[~inside] = 0
    cost = T.friction_cost(stored, inside)
    del stored
    pop_out = OUT / f"pop_{iso3}_100m.tif"
    with rasterio.open(pop_out, "w", driver="GTiff", height=shape[0], width=shape[1], count=1, dtype="float32",
                       crs=crs, transform=transform, nodata=0, compress="deflate", tiled=True) as dst:
        dst.write(pop, 1)
    qa_pop = float(pop.sum())

    # 4) Seeds: destinations of this scenario, in this country (LC_Station == 1).
    st = gpd.read_file(STATIONS)
    st = st[st["LC_Station"] == 1]
    if scenario == "existing":
        st = st[st["Status"] == "Existing"]
    st = st.to_crs(T.LAEA)
    st = st[[geom.contains(p) for p in st.geometry]]
    n_seeds = len(st)
    qa = {"country": iso3, "scenario": scenario, "seeds": n_seeds, "shape": list(shape),
          "passable_cells": int(np.isfinite(cost).sum()), "inside_cells": int(inside.sum()),
          "population": qa_pop}
    if n_seeds == 0:
        qa["note"] = "no stations in this scenario; outputs are NaN"
        print(f"  no stations: {qa['note']}", flush=True)
        return qa
    cols_f = (~transform * (st.geometry.x.values, st.geometry.y.values))
    rows = np.floor(cols_f[1]).astype(int)
    cols = np.floor(cols_f[0]).astype(int)
    sr, sc, snap = T.snap_seeds(cost, rows, cols)
    qa["snap_m"] = [round(float(s)) for s in snap]
    qa["snapped_over_warn"] = int((snap > T.SNAP_WARN_M).sum())
    if (snap > T.SNAP_WARN_M).any():
        print(f"  WARNING: {int((snap > T.SNAP_WARN_M).sum())} seed(s) moved more than {T.SNAP_WARN_M:.0f} m: "
              f"{[round(float(s)) for s in snap]}", flush=True)
    seeds = list(zip(sr.tolist(), sc.tolist()))
    print(f"  {n_seeds} seeds, snap max {snap.max():.0f} m; MCP on {shape[0]} x {shape[1]} cells ...", flush=True)

    # 5) Accumulated minutes from the nearest station.
    minutes = T.travel_minutes(cost, seeds)
    reach = np.isfinite(minutes) & inside
    qa["reachable_cells"] = int(reach.sum())
    qa["unreachable_inside_cells"] = int((inside & ~np.isfinite(minutes)).sum())
    qa["seed_minutes_max"] = float(np.max([minutes[r, c] for r, c in seeds]))
    # seeds must be 0 min (a snapped seed is the source, so minutes there is 0)
    qa["seed_minutes_ok"] = bool(qa["seed_minutes_max"] == 0.0)

    # 6) Write outputs.
    out = OUT / f"tt_lcstation_{scenario}_{iso3}_100m.tif"
    arr = T.encode(minutes, inside)
    profile = {"driver": "GTiff", "height": shape[0], "width": shape[1], "count": 1, "dtype": "float32",
               "crs": crs, "transform": transform, "nodata": T.NODATA, "compress": "deflate",
               "tiled": True}
    with rasterio.open(out, "w", **profile) as dst:
        dst.write(arr, 1)
    qa["tt_path"] = str(out.relative_to(ROOT))
    qa["seconds"] = round(time.time() - t0)
    qa["peak_rss_gb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e9, 2)
    qa["minutes_median_reachable"] = float(np.median(minutes[reach]))
    qa["minutes_max_reachable"] = float(np.max(minutes[reach]))
    (OUT / f"qa_{scenario}_{iso3}.json").write_text(json.dumps(qa, indent=1))
    print(f"  wrote {out.name}: median {qa['minutes_median_reachable']:.0f} min, max "
          f"{qa['minutes_max_reachable']:.0f} min, {qa['seconds']} s, peak {qa['peak_rss_gb']} GB", flush=True)
    return qa


def plan(iso3: str, scenario: str) -> dict:
    """Grid size, seed count and a rough memory estimate for one job, without running anything."""
    geom = country_geom(iso3)
    x0, y0, x1, y1 = geom.bounds
    cols = int(np.ceil((x1 - x0) / T.CELL_M)) + 1
    rows = int(np.ceil((y1 - y0) / T.CELL_M)) + 1
    st = gpd.read_file(STATIONS)
    st = st[st["LC_Station"] == 1]
    if scenario == "existing":
        st = st[st["Status"] == "Existing"]
    st = st.to_crs(T.LAEA)
    n_seeds = int(sum(geom.contains(p) for p in st.geometry))
    return {"country": iso3, "scenario": scenario, "grid": [rows, cols], "cells": rows * cols,
            "seeds": n_seeds, "est_gb": round(rows * cols * 115 / 1e9, 1)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--country", choices=sorted(POP))
    ap.add_argument("--scenario", choices=SCENARIOS)
    ap.add_argument("--all", action="store_true", help="every country and scenario (order ZMB, AGO, COD)")
    ap.add_argument("--res", type=float, default=T.CELL_M, choices=[T.CELL_M],
                    help="grid cell size in metres (only 100 is supported by the layer registry)")
    ap.add_argument("--dry-run", action="store_true", help="print grid size, seeds and memory estimate; build nothing")
    a = ap.parse_args(argv)
    if a.all:
        jobs = [(c, s) for c in ("ZMB", "AGO", "COD") for s in SCENARIOS]
    elif a.country:
        jobs = [(a.country, s) for s in ([a.scenario] if a.scenario else SCENARIOS)]
    else:
        jobs = []
    if not jobs:
        ap.error("give --country (optionally --scenario) or --all")
    if a.dry_run:
        for iso3, scen in jobs:
            print(plan(iso3, scen))
        return
    OUT.mkdir(parents=True, exist_ok=True)
    for iso3, scen in jobs:
        build(iso3, scen)


if __name__ == "__main__":
    main()
