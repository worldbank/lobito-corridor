"""Travel-time surface overlay: one hour-bin PNG per scenario from the three country rasters.

Reads data/processed/travel_time/tt_lcstation_{scenario}_{AGO,COD,ZMB}_100m.tif (float32 minutes, nodata -1),
averages the valid 100 m cells into ~1 km cells on one EPSG:3857 grid, and colours them in hour bins.
Writes to data/processed/overlays/ (the bundle copies them to data/public/overlays/):
  tt_lcstation_{scenario}.png   palette PNG, index 0 transparent (no data / unreachable)
  tt_lcstation_{scenario}.json  lon/lat bounds, the bins and their colours (read by the app legend)

Usage: uv run python scripts/build_travel_time_overlay.py [--scenario existing|with_proposed] [--res 1000]
"""
from __future__ import annotations

import argparse
import json
import math
import resource
import sys
import time
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject, transform_bounds

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from locomotiv import config as cfg  # noqa: E402

TT_DIR = cfg.OUT_DIR / "travel_time"
COUNTRIES = ("AGO", "COD", "ZMB")
SCENARIOS = ("existing", "with_proposed")
DST_CRS = "EPSG:3857"
# hour bins, edges in minutes; colours = ColorBrewer Purples (same family as the travel-time district layers)
EDGES_MIN = [60, 120, 240, 480, 1440]
BIN_LABELS = ["0-1 h", "1-2 h", "2-4 h", "4-8 h", "8-24 h", "> 24 h"]
BIN_COLOURS = ["#e6e4f2", "#cbc9e2", "#9e9ac8", "#756bb1", "#54278f", "#3f007d"]
NODATA = -1.0


def tt_path(scenario: str, iso3: str) -> Path:
    return TT_DIR / f"tt_lcstation_{scenario}_{iso3}_100m.tif"


def grid_for(paths: list[Path], res: float):
    """Shared EPSG:3857 grid covering all country rasters, snapped to `res`."""
    lefts, bottoms, rights, tops = [], [], [], []
    for p in paths:
        with rasterio.open(p) as src:
            l, b, r, t = transform_bounds(src.crs, DST_CRS, *src.bounds)
        lefts.append(l); bottoms.append(b); rights.append(r); tops.append(t)
    left, bottom, right, top = min(lefts), min(bottoms), max(rights), max(tops)
    width, height = math.ceil((right - left) / res), math.ceil((top - bottom) / res)
    return from_origin(left, top, res, res), height, width, (left, bottom, right, top)


def build_scenario(scenario: str, res: float) -> dict:
    t0 = time.time()
    paths = [tt_path(scenario, c) for c in COUNTRIES]
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        raise SystemExit(f"missing travel-time rasters (run scripts/build_travel_time.py): {missing}")
    transform, height, width, (l, b, r, t) = grid_for(paths, res)
    mean = np.full((height, width), np.nan, dtype=np.float32)
    for p in paths:
        with rasterio.open(p) as src:
            layer = np.full((height, width), np.nan, dtype=np.float32)
            reproject(source=rasterio.band(src, 1), destination=layer,
                      src_transform=src.transform, src_crs=src.crs, src_nodata=NODATA,
                      dst_transform=transform, dst_crs=DST_CRS, dst_nodata=np.nan,
                      resampling=Resampling.average)
        mean = np.where(np.isnan(mean), layer, mean)   # the countries do not overlap
    # 0 = transparent (no data / unreachable), 1..6 = hour bins
    idx = np.digitize(mean, EDGES_MIN).astype(np.uint8) + 1
    idx[np.isnan(mean)] = 0
    img = Image.fromarray(idx, mode="P")
    palette = [0, 0, 0] + [c for hx in BIN_COLOURS for c in (int(hx[i:i + 2], 16) for i in (1, 3, 5))]
    img.putpalette(palette + [0] * (768 - len(palette)))
    out = cfg.OVERLAY_DIR
    out.mkdir(parents=True, exist_ok=True)
    png = out / f"tt_lcstation_{scenario}.png"
    img.save(png, optimize=True, transparency=0)
    west, south, east, north = transform_bounds(DST_CRS, "EPSG:4326", l, b, r, t)
    meta = {
        "scenario": scenario,
        "image": png.name,
        "crs_of_image": DST_CRS,
        "resolution_m": res,
        "bounds_lonlat": [round(west, 5), round(south, 5), round(east, 5), round(north, 5)],   # west, south, east, north
        "bins": [{"label": lab, "colour": col, "min_minutes": lo, "max_minutes": hi}
                 for lab, col, lo, hi in zip(BIN_LABELS, BIN_COLOURS,
                                              [0] + EDGES_MIN, EDGES_MIN + [None])],
        "source": "Travel time modelled from GRUFS V1 (Kosmidou-Bradley et al. 2026, 4TU.ResearchData), CC BY-NC-SA 4.0",
    }
    (out / f"tt_lcstation_{scenario}.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    peak_gb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 ** 3
    print(f"[{scenario}] {width}x{height} px -> {png.name} {png.stat().st_size / 1e6:.2f} MB; "
          f"{time.time() - t0:.0f} s, peak {peak_gb:.2f} GB")
    return meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", choices=SCENARIOS, action="append")
    ap.add_argument("--res", type=float, default=1000.0, help="output cell size, metres (EPSG:3857)")
    a = ap.parse_args()
    for s in a.scenario or SCENARIOS:
        build_scenario(s, a.res)


if __name__ == "__main__":
    main()
