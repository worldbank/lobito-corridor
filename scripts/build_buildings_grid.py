"""Buildings per 100 m cell on the travel-time grid, from Overture Maps cell files (per country).

Usage (repo root):
    uv run python scripts/build_buildings_grid.py --country ZMB
    uv run python scripts/build_buildings_grid.py --all
    uv run python scripts/build_buildings_grid.py --country COD --dry-run

Raw input (read only): $LOCOMOTIV_DATA/buildings/overture/overture_buildings_*.parquet (default ~/data/lobito).
Grid: the travel-time rasters data/processed/travel_time/tt_lcstation_existing_{iso3}_100m.tif, so cells line up
exactly with the travel-time and population rasters.

A building is assigned by the bbox centre, kept only if that centre is inside the country's ADM0 polygon
(lon/lat test, same rule as the buildings check). Writes to data/processed/buildings/ (git-ignored):
    bld_count_{iso3}_100m.tif   uint32 building count per cell
    bld_area_{iso3}_100m.tif    float32 footprint area per cell (m2, ST_Area_Spheroid)
    qa_{iso3}.json              building total, files, runtime and peak memory
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import duckdb  # noqa: E402
import geopandas as gpd  # noqa: E402
import rasterio  # noqa: E402
from pyproj import Transformer  # noqa: E402
from shapely import contains_xy, prepare  # noqa: E402

from locomotiv import buildings as B  # noqa: E402
from locomotiv import travel_time as T  # noqa: E402

ISOS = ["ZMB", "AGO", "COD"]  # run order
ADM0 = ROOT / "data/geospatial/admin/WB_GAD_ADM0_LOBITO.geojson"
TT_DIR = ROOT / "data/processed/travel_time"
OUT_DIR = ROOT / "data/processed/buildings"
DATA_ROOT = Path(os.environ.get("LOCOMOTIV_DATA", "~/data/lobito")).expanduser()
OVERTURE = DATA_ROOT / "buildings/overture"


def peak_mb() -> float:
    """Peak resident memory of this process in MB (macOS reports bytes, Linux kilobytes)."""
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss / 1e6 if sys.platform == "darwin" else rss / 1e3


def grid_for(iso: str) -> tuple[float, float, int, int]:
    """Upper-left corner, size of the travel-time grid for a country."""
    with rasterio.open(TT_DIR / f"tt_lcstation_existing_{iso}_100m.tif") as s:
        tr = s.transform
        return tr.c, tr.f, s.width, s.height


def overture_files() -> list[Path]:
    """All Overture cell files; each is filtered by bbox in SQL, so files outside the country return no rows."""
    files = sorted(OVERTURE.glob("overture_buildings_*.parquet"))
    if not files:
        raise SystemExit(f"No Overture cell files in {OVERTURE} (set LOCOMOTIV_DATA).")
    return files


def build_country(iso: str, dry_run: bool) -> dict:
    """Count buildings and area for one country and write its two rasters."""
    t0 = time.time()
    left, top, width, height = grid_for(iso)
    adm0 = gpd.read_file(ADM0).set_index("ISO_A3").geometry[iso]
    prepare(adm0)
    minx, miny, maxx, maxy = adm0.bounds
    files = overture_files()
    print(f"{iso}: grid {width} x {height} cells, origin ({left:.0f}, {top:.0f}), {len(files)} cell files",
          flush=True)
    if dry_run:
        return {"iso3": iso, "dry_run": True, "width": width, "height": height, "files": len(files)}

    to_laea = Transformer.from_crs("EPSG:4326", T.LAEA, always_xy=True)
    con = duckdb.connect()
    con.sql("LOAD spatial")
    con.sql("SET geometry_always_xy = true")

    count = np.zeros((height, width), dtype=np.uint32)
    area = np.zeros((height, width), dtype=np.float32)
    total = 0
    for f in files:
        # Pre-filter by bbox so only centres near the country are returned.
        d = con.execute(
            "SELECT (bbox.xmin + bbox.xmax) / 2 AS cx, (bbox.ymin + bbox.ymax) / 2 AS cy, "
            f"ST_Area_Spheroid(CAST(geometry AS GEOMETRY)) AS a FROM read_parquet('{f}') "
            "WHERE bbox.xmax >= ? AND bbox.xmin <= ? AND bbox.ymax >= ? AND bbox.ymin <= ?",
            [minx, maxx, miny, maxy],
        ).fetchnumpy()
        cx, cy, a = d["cx"], d["cy"], d["a"]
        if len(cx) == 0:
            continue
        keep = contains_xy(adm0, cx, cy)  # assignment by bbox centre, inside the country polygon
        cx, cy, a = cx[keep], cy[keep], a[keep]
        total += len(cx)
        x, y = to_laea.transform(cx, cy)
        idx, inside = B.cell_index(np.asarray(x), np.asarray(y), left, top, T.CELL_M, width, height)
        c, ar = B.accumulate(idx, inside, width, height, area=np.asarray(a))
        count += c
        area += ar
    binned = int(count.sum())
    print(f"{iso}: {total:,} buildings in country; {binned:,} binned to grid "
          f"({total - binned:,} outside grid); {time.time() - t0:.0f}s", flush=True)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    profile = dict(driver="GTiff", width=width, height=height, count=1, crs=T.LAEA,
                   transform=rasterio.transform.from_origin(left, top, T.CELL_M, T.CELL_M), compress="deflate")
    with rasterio.open(OUT_DIR / f"bld_count_{iso}_100m.tif", "w", dtype="uint32", nodata=0, **profile) as s:
        s.write(count, 1)
    with rasterio.open(OUT_DIR / f"bld_area_{iso}_100m.tif", "w", dtype="float32", nodata=0, **profile) as s:
        s.write(area, 1)

    qa = {"iso3": iso, "buildings_in_country": total, "buildings_binned": binned, "cell_files": len(files),
          "seconds": round(time.time() - t0, 1), "peak_mb": round(peak_mb())}
    (OUT_DIR / f"qa_{iso}.json").write_text(json.dumps(qa, indent=2))
    return qa


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--country", choices=ISOS)
    g.add_argument("--all", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="print grid and file counts; write nothing")
    args = p.parse_args()
    for iso in (ISOS if args.all else [args.country]):
        print(build_country(iso, args.dry_run))


if __name__ == "__main__":
    main()
