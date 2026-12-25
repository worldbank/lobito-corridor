"""Building density overlay (PNG + bounds JSON) from the 100 m building-count rasters.

Input : data/processed/buildings/bld_count_{AGO,COD,ZMB}_100m.tif (buildings per 100 m cell, equal-area CRS)
Steps : sum 5x5 blocks to 500 m (or 10x10 to 1 km), convert to buildings per km², reproject each country to
        EPSG:3857, mosaic, colour in log bins; zero is transparent.
Output: data/processed/overlays/building_density_<res>.png and .json (bounds in lon/lat, bins, colours, licence).
        The public-bundle step copies them to data/public/overlays/ and the PNG to app/static/.
Run   : uv run python scripts/build_building_overlay.py [--block 5] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.crs import CRS
from rasterio.transform import from_origin
from rasterio.warp import Resampling, calculate_default_transform, reproject, transform_bounds

from locomotiv import config as cfg

COUNTRIES = ("AGO", "COD", "ZMB")
SRC_DIR = cfg.ROOT / "data" / "processed" / "buildings"
OUT_DIR = cfg.OUT_DIR / "overlays"
MAX_MB = 8
WEB_MERC = CRS.from_epsg(3857)
# (lower bound inclusive, upper bound exclusive, colour RGBA); values are buildings per km²
BINS = [(1, 10, "1-10", (254, 229, 217, 200)), (10, 50, "10-50", (252, 174, 145, 210)),
        (50, 200, "50-200", (251, 106, 74, 220)), (200, 1000, "200-1,000", (203, 24, 29, 230)),
        (1000, float("inf"), ">1,000", (103, 0, 13, 240))]


def block_density(path: Path, block: int) -> tuple[np.ndarray, rasterio.Affine, CRS]:
    """Sum block x block cells of the count raster; return buildings per km² on the coarser grid."""
    with rasterio.open(path) as src:
        arr = src.read(1).astype("float64")
        res = src.res[0]
        transform, crs = src.transform, src.crs
    h, w = arr.shape
    arr = np.pad(arr, ((0, (-h) % block), (0, (-w) % block)))           # pad to whole blocks
    sums = arr.reshape(arr.shape[0] // block, block, arr.shape[1] // block, block).sum(axis=(1, 3))
    cell_km2 = (res * block / 1000.0) ** 2
    new_transform = from_origin(transform.c, transform.f, res * block, res * block)
    return sums / cell_km2, new_transform, crs


def to_web_mercator(dens: np.ndarray, transform, crs, target_res: float):
    """Reproject one country's density grid to EPSG:3857 at target_res metres (nearest, keeps zero)."""
    left, bottom, right, top = rasterio.transform.array_bounds(dens.shape[0], dens.shape[1], transform)
    dst_tr, w, h = calculate_default_transform(crs, WEB_MERC, dens.shape[1], dens.shape[0],
                                               left=left, bottom=bottom, right=right, top=top,
                                               resolution=target_res)
    out = np.zeros((h, w), dtype="float32")
    reproject(dens.astype("float32"), out, src_transform=transform, src_crs=crs, dst_transform=dst_tr,
              dst_crs=WEB_MERC, resampling=Resampling.nearest, dst_nodata=0)
    out[out < 1] = 0                    # reprojection leaves denormal float residue (~1e-45) where there are no buildings
    return out, dst_tr


def mosaic(parts: list[tuple[np.ndarray, object]], target_res: float):
    """Combine country grids on one EPSG:3857 canvas (countries do not overlap; max keeps any non-zero value)."""
    xs0 = min(tr.c for _, tr in parts)
    ys1 = max(tr.f for _, tr in parts)
    xs1 = max(tr.c + tr.a * a.shape[1] for a, tr in parts)
    ys0 = min(tr.f + tr.e * a.shape[0] for a, tr in parts)
    w, h = int(round((xs1 - xs0) / target_res)), int(round((ys1 - ys0) / target_res))
    canvas = np.zeros((h, w), dtype="float32")
    transform = from_origin(xs0, ys1, target_res, target_res)
    for a, tr in parts:
        c0 = int(round((tr.c - xs0) / target_res))
        r0 = int(round((ys1 - tr.f) / target_res))
        win = canvas[r0:r0 + a.shape[0], c0:c0 + a.shape[1]]
        np.maximum(win, a[:win.shape[0], :win.shape[1]], out=win)
    return canvas, transform


def colourise(dens: np.ndarray) -> np.ndarray:
    rgba = np.zeros(dens.shape + (4,), dtype="uint8")                     # zero -> transparent
    for lo, hi, _, colour in BINS:
        m = (dens >= lo) & (dens < hi)
        rgba[m] = colour
    return rgba


def build(block: int, dry_run: bool) -> dict:
    res_m = 100 * block
    parts = []
    for iso in COUNTRIES:
        dens, tr, crs = block_density(SRC_DIR / f"bld_count_{iso}_100m.tif", block)
        parts.append(to_web_mercator(dens, tr, crs, target_res=res_m))
        print(f"{iso}: {dens.shape} at {res_m} m, max {dens.max():,.0f} buildings per km²")
    canvas, tr = mosaic(parts, res_m)
    rgba = colourise(canvas)
    nonzero = int((canvas > 0).sum())
    w_, s_, e_, n_ = transform_bounds(WEB_MERC, CRS.from_epsg(4326), tr.c, tr.f + tr.e * canvas.shape[0],
                                      tr.c + tr.a * canvas.shape[1], tr.f)
    meta = {"id": "building_density", "bounds_lonlat": [round(w_, 5), round(s_, 5), round(e_, 5), round(n_, 5)],
            "size_px": [canvas.shape[1], canvas.shape[0]], "resolution_m": res_m, "crs": "EPSG:3857",
            "units": "buildings per km²", "bins": [{"label": lab, "min": lo, "colour": f"rgb({c[0]},{c[1]},{c[2]})"}
                                                   for lo, _, lab, c in BINS],
            "licence": "ODbL 1.0", "attribution": "Overture Maps Foundation", "release": "2026-12-16.0",
            "nonzero_cells": nonzero, "source": "data/processed/buildings bld_count_{AGO,COD,ZMB}_100m.tif"}
    print(f"mosaic {canvas.shape[1]} x {canvas.shape[0]} px, {nonzero:,} non-zero cells")
    if dry_run:
        return meta
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    png = OUT_DIR / f"building_density_{res_m // 1000 if res_m >= 1000 else res_m}{'km' if res_m >= 1000 else 'm'}.png"
    Image.fromarray(rgba, "RGBA").save(png, optimize=True)
    meta["png"] = png.name
    png.with_suffix(".json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    mb = png.stat().st_size / 1e6
    print(f"wrote {png} ({mb:.2f} MB)" + ("  OVER " + str(MAX_MB) + " MB" if mb > MAX_MB else ""))
    return meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--block", type=int, default=5, help="cells per side to sum (5 = 500 m)")
    ap.add_argument("--dry-run", action="store_true", help="compute and print, write nothing")
    a = ap.parse_args()
    build(a.block, a.dry_run)


if __name__ == "__main__":
    main()
