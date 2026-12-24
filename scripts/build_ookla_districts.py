"""Ookla Speedtest tiles aggregated to districts (fixed and mobile, latest quarter), plus a mobile change table.

Usage (repo root):
    uv run python scripts/build_ookla_districts.py
    uv run python scripts/build_ookla_districts.py --dry-run

Raw input (read only): $LOCOMOTIV_DATA/telecom/ookla/ookla_{fixed,mobile}_{quarter}_aoi.parquet (default ~/data/lobito).
Each tile is assigned to the district that contains its centre point (lon, lat). Download per district is the
test-weighted mean of avg_d_kbps / 1000; districts with fewer than MIN_TESTS tests are NaN ("too few tests").

Writes to data/processed/ookla/ (git-ignored):
    ookla_districts_2026Q3.parquet       adm2_code, ookla_{fixed,mobile}_{down_mbps,tests,tiles}
    ookla_mobile_change_2019Q4_2026Q3.csv  per district mobile download in both quarters and the difference
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import duckdb  # noqa: E402
import geopandas as gpd  # noqa: E402

LATEST = "2026Q3"
BASE_QUARTER = "2019Q4"
MIN_TESTS = 20
ADM2 = ROOT / "data/public/adm2_base.geojson"
OUT_DIR = ROOT / "data/processed/ookla"
DATA_ROOT = Path(os.environ.get("LOCOMOTIV_DATA", "~/data/lobito")).expanduser()
OOKLA = DATA_ROOT / "telecom/ookla"


def tile_summary(path: Path, adm2: gpd.GeoDataFrame) -> pd.DataFrame:
    """Per district: test-weighted mean download (Mbps), tests and tiles with data, for one tile file."""
    con = duckdb.connect()
    tiles = con.execute(
        f"SELECT lon, lat, avg_d_kbps, tests FROM read_parquet('{path}') WHERE tests > 0"
    ).df()
    pts = gpd.GeoDataFrame(tiles, geometry=gpd.points_from_xy(tiles.lon, tiles.lat), crs="EPSG:4326")
    hit = gpd.sjoin(pts, adm2[["adm2_code", "geometry"]], how="inner", predicate="within")
    hit["kbps_x_tests"] = hit.avg_d_kbps * hit.tests
    g = hit.groupby("adm2_code").agg(tests=("tests", "sum"), tiles=("tests", "size"),
                                     kbps_x_tests=("kbps_x_tests", "sum"))
    g["down_mbps"] = g.kbps_x_tests / g.tests / 1000.0
    g.loc[g.tests < MIN_TESTS, "down_mbps"] = np.nan          # too few tests to report a speed
    return g[["down_mbps", "tests", "tiles"]]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--dry-run", action="store_true", help="list input files and tile counts; write nothing")
    args = p.parse_args()
    adm2 = gpd.read_file(ADM2)[["adm2_code", "geometry"]]
    files = {f"{t}_{q}": OOKLA / f"ookla_{t}_{q}_aoi.parquet" for t in ("fixed", "mobile")
             for q in (LATEST, BASE_QUARTER)}
    for name, f in files.items():
        if not f.exists():
            raise SystemExit(f"missing {f}")
    if args.dry_run:
        for name, f in files.items():
            print(name, f.name, f"{f.stat().st_size / 1e6:.2f} MB")
        return

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = pd.DataFrame(index=pd.Index(adm2.adm2_code.values, name="adm2_code"))
    for t in ("fixed", "mobile"):
        s = tile_summary(files[f"{t}_{LATEST}"], adm2).reindex(out.index)
        out[f"ookla_{t}_down_mbps"] = s.down_mbps
        out[f"ookla_{t}_tests"] = s.tests.fillna(0).astype(int)
        out[f"ookla_{t}_tiles"] = s.tiles.fillna(0).astype(int)
        print(f"{t} {LATEST}: {int(s.tests.sum()):,} tests, {int(s.tiles.sum()):,} tiles with data, "
              f"{int(s.down_mbps.notna().sum())} districts reported", flush=True)
    out.reset_index().to_parquet(OUT_DIR / f"ookla_districts_{LATEST}.parquet", index=False)

    base = tile_summary(files[f"mobile_{BASE_QUARTER}"], adm2).reindex(out.index)
    change = pd.DataFrame({
        f"mobile_down_mbps_{BASE_QUARTER}": base.down_mbps,
        f"mobile_down_mbps_{LATEST}": out["ookla_mobile_down_mbps"],
        f"mobile_tests_{BASE_QUARTER}": base.tests.fillna(0).astype(int),
        f"mobile_tests_{LATEST}": out["ookla_mobile_tests"],
    })
    change["change_mbps"] = change[f"mobile_down_mbps_{LATEST}"] - change[f"mobile_down_mbps_{BASE_QUARTER}"]
    change.to_csv(OUT_DIR / f"ookla_mobile_change_{BASE_QUARTER}_{LATEST}.csv")
    print(f"change table: {int(change.change_mbps.notna().sum())} districts with both quarters reported", flush=True)


if __name__ == "__main__":
    main()
