"""Ookla Speedtest tiles aggregated to districts (fixed and mobile, last four quarters pooled), plus a mobile change table.

Usage (repo root):
    uv run python scripts/build_ookla_districts.py
    uv run python scripts/build_ookla_districts.py --dry-run

Raw input (read only): $LOCOMOTIV_DATA/telecom/ookla/ookla_{fixed,mobile}_{quarter}_aoi.parquet (default ~/data/lobito).
Each tile is assigned to the district that contains its centre point (lon, lat). Quarters in POOL_QUARTERS are
pooled: download per district is the test-weighted mean of avg_d_kbps / 1000 over all pooled tests. Districts with
fewer than MIN_TESTS pooled tests are NaN ("too few tests"). No 2025 quarter is in the raw store.

Writes to data/processed/ookla/ (git-ignored):
    ookla_districts_pooled.parquet         adm2_code, ookla_{fixed,mobile}_{down_mbps,tests,tiles}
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
# Last four quarters with data in the raw store (no 2025 quarter is available), pooled test-weighted.
POOL_QUARTERS = ["2022Q4", "2023Q4", "2024Q4", "2026Q3"]
POOL_LABEL = "last 4 quarters to 2026 Q3"
MIN_TESTS = 20
ADM2 = ROOT / "data/public/adm2_base.geojson"
OUT_DIR = ROOT / "data/processed/ookla"
DATA_ROOT = Path(os.environ.get("LOCOMOTIV_DATA", "~/data/lobito")).expanduser()
OOKLA = DATA_ROOT / "telecom/ookla"


def tile_sums(path: Path, adm2: gpd.GeoDataFrame) -> pd.DataFrame:
    """Per district, for one tile file: sum of kbps x tests, total tests and tiles with data (unthresholded)."""
    con = duckdb.connect()
    tiles = con.execute(
        f"SELECT lon, lat, avg_d_kbps, tests FROM read_parquet('{path}') WHERE tests > 0"
    ).df()
    pts = gpd.GeoDataFrame(tiles, geometry=gpd.points_from_xy(tiles.lon, tiles.lat), crs="EPSG:4326")
    hit = gpd.sjoin(pts, adm2[["adm2_code", "geometry"]], how="inner", predicate="within")
    hit["kbps_x_tests"] = hit.avg_d_kbps * hit.tests
    return hit.groupby("adm2_code").agg(tests=("tests", "sum"), tiles=("tests", "size"),
                                        kbps_x_tests=("kbps_x_tests", "sum"))


def pooled_summary(sums: list[pd.DataFrame]) -> pd.DataFrame:
    """Add quarters together, then take the test-weighted mean download (Mbps) per district.

    Districts with fewer than MIN_TESTS pooled tests are NaN ("too few tests"). Tests and tiles are totals.
    """
    total = pd.concat(sums).groupby(level=0).sum()
    total["down_mbps"] = total.kbps_x_tests / total.tests / 1000.0
    total.loc[total.tests < MIN_TESTS, "down_mbps"] = np.nan
    return total[["down_mbps", "tests", "tiles"]]


def tile_summary(path: Path, adm2: gpd.GeoDataFrame) -> pd.DataFrame:
    """Single-quarter summary (used for the change table)."""
    return pooled_summary([tile_sums(path, adm2)])


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--dry-run", action="store_true", help="list input files and tile counts; write nothing")
    args = p.parse_args()
    adm2 = gpd.read_file(ADM2)[["adm2_code", "geometry"]]
    files = {f"{t}_{q}": OOKLA / f"ookla_{t}_{q}_aoi.parquet" for t in ("fixed", "mobile")
             for q in sorted(set(POOL_QUARTERS + [BASE_QUARTER]))}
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
        sums = [tile_sums(files[f"{t}_{q}"], adm2) for q in POOL_QUARTERS]
        s = pooled_summary(sums).reindex(out.index)
        out[f"ookla_{t}_down_mbps"] = s.down_mbps
        out[f"ookla_{t}_tests"] = s.tests.fillna(0).astype(int)
        out[f"ookla_{t}_tiles"] = s.tiles.fillna(0).astype(int)
        print(f"{t} {POOL_LABEL}: {int(s.tests.sum()):,} tests, {int(s.tiles.sum()):,} tiles with data, "
              f"{int(s.down_mbps.notna().sum())} districts reported", flush=True)
        if t == "mobile":
            latest_only = tile_summary(files[f"mobile_{LATEST}"], adm2).reindex(out.index)
            print(f"mobile {LATEST} alone: {int(latest_only.down_mbps.notna().sum())} districts reported "
                  f"(baseline before pooling: 171)", flush=True)
    out.reset_index().to_parquet(OUT_DIR / "ookla_districts_pooled.parquet", index=False)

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
