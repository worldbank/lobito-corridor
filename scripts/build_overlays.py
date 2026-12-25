#!/usr/bin/env python
"""Build the point and tile overlays for the map: data/processed/overlays/<id>.parquet (the public bundle copies them).

Raw inputs are read (read only) from $LOCOMOTIV_DATA (default ~/data/lobito):
  admin/WB_GAD_ADM0_LOBITO.geojson                         country outlines (Angola, Zambia, DRC) = the AOI
  conflict/acled/acled_{ISO3}_{YYYYMMDD}.csv
  telecom/ookla/ookla_{mobile,fixed}_2026Q3_aoi.parquet
  telecom/opencellid/opencellid_mcc{630_COD,631_AGO,645_ZMB}.csv.gz
  pois/overture_places_{ISO3}_*.parquet
  pois/osm/{zambia,angola,congo-democratic-republic}/gis_osm_pois{,_a}_free_1.shp
Each output keeps only the fields the tooltips and filters need, with coordinates rounded to 5 dp. Points outside
the three countries are dropped, and each point's iso3 comes from the country polygon it falls in.
POI categories come from config/poi_categories.yaml; unmapped values are dropped and reported.
The snapshot date and source are stored in each parquet file's metadata.

    uv run python scripts/build_overlays.py [--layer acled_events|ookla_tiles|pois|opencellid_cells|all] [--dry-run]
"""
import argparse, os, re
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import yaml
from shapely import wkb, wkt
from shapely.geometry import Polygon

from locomotiv import config as cfg

DATA_ROOT = Path(os.environ.get("LOCOMOTIV_DATA", "~/data/lobito")).expanduser()
OUT = cfg.OUT_DIR / "overlays"
COUNTRIES = DATA_ROOT / "admin" / "WB_GAD_ADM0_LOBITO.geojson"
CATS = cfg.ROOT / "config" / "poi_categories.yaml"
ISO3S = ("AGO", "ZMB", "COD")
OSM_DIRS = {"zambia": "ZMB", "angola": "AGO", "congo-democratic-republic": "COD"}
MCC_FILES = ("630_COD", "631_AGO", "645_ZMB")
MIN_OVERTURE_CONFIDENCE = 0.5
ACLED_SNAPSHOT_RE = re.compile(r"_(\d{8})\.csv$")


def load_countries() -> gpd.GeoDataFrame:
    g = gpd.read_file(COUNTRIES)
    return g[g["ISO_A3"].isin(ISO3S)][["ISO_A3", "geometry"]].reset_index(drop=True)


def assign_country(df: pd.DataFrame, countries: gpd.GeoDataFrame) -> pd.DataFrame:
    """Keep points inside the three countries and set iso3 from the polygon they fall in."""
    df = df.reset_index(drop=True)
    pts = gpd.GeoDataFrame(df[["lon", "lat"]], geometry=gpd.points_from_xy(df.lon, df.lat), crs=4326)
    joined = gpd.sjoin(pts, countries, how="inner", predicate="within")
    first = joined[~joined.index.duplicated()]              # border points can match two polygons
    out = df.loc[first.index].copy()
    out["iso3"] = first["ISO_A3"].values
    return out


def round5(df: pd.DataFrame) -> pd.DataFrame:
    df["lon"] = df["lon"].astype(float).round(5)
    df["lat"] = df["lat"].astype(float).round(5)
    return df


def _four_corners(tile_wkt: str) -> str:
    """Closed 5-point WKT ring -> 4 corners, rounded to 5 dp."""
    poly: Polygon = wkt.loads(tile_wkt)
    pts = list(poly.exterior.coords)[:-1]
    return "POLYGON((" + ", ".join(f"{x:.5f} {y:.5f}" for x, y in pts) + "))"


def build_acled(countries) -> tuple[pd.DataFrame, dict]:
    frames, snapshot = [], None
    for p in sorted((DATA_ROOT / "conflict" / "acled").glob("acled_*_*.csv")):
        m = ACLED_SNAPSHOT_RE.search(p.name)
        if m:
            snapshot = pd.to_datetime(m.group(1)).date().isoformat()
        d = pd.read_csv(p, usecols=["event_id_cnty", "event_date", "year", "event_type", "sub_event_type",
                                    "fatalities", "admin1", "admin2", "location", "geo_precision",
                                    "latitude", "longitude"])
        frames.append(d.rename(columns={"latitude": "lat", "longitude": "lon"}))
    df = pd.concat(frames, ignore_index=True).dropna(subset=["lat", "lon"])
    df = round5(assign_country(df, countries))
    df["fatalities"] = df["fatalities"].fillna(0).astype("int32")
    df["year"] = df["year"].astype("int32")
    df["geo_precision"] = df["geo_precision"].astype("int8")
    cols = ["lon", "lat", "iso3", "event_id_cnty", "event_date", "year", "event_type", "sub_event_type",
            "fatalities", "admin1", "admin2", "location", "geo_precision"]
    return df[cols].reset_index(drop=True), {"snapshot": snapshot, "source": "ACLED, acleddata.com"}


def build_ookla(countries) -> tuple[pd.DataFrame, dict]:
    frames = []
    for kind in ("mobile", "fixed"):
        p = DATA_ROOT / "telecom" / "ookla" / f"ookla_{kind}_2026Q3_aoi.parquet"
        d = pd.read_parquet(p, columns=["tile", "avg_d_kbps", "avg_u_kbps", "avg_lat_ms", "tests", "devices",
                                        "type", "lon", "lat"])
        d["tile"] = d["tile"].map(_four_corners)
        frames.append(d)
    df = round5(assign_country(pd.concat(frames, ignore_index=True), countries))
    df["tests"] = df["tests"].astype("int32")
    df["devices"] = df["devices"].astype("int32")
    cols = ["lon", "lat", "iso3", "type", "tile", "avg_d_kbps", "avg_u_kbps", "avg_lat_ms", "tests", "devices"]
    return df[cols].reset_index(drop=True), {"quarter": "2026Q3", "source": "Ookla Open Data (CC BY-NC-SA 4.0)"}


def build_opencellid(countries) -> tuple[pd.DataFrame, dict]:
    frames = []
    for tag in MCC_FILES:
        p = DATA_ROOT / "telecom" / "opencellid" / f"opencellid_mcc{tag}.csv.gz"
        d = pd.read_csv(p, usecols=["radio", "net", "range", "samples", "updated", "lon", "lat"])
        frames.append(d.rename(columns={"range": "range_m"}))
    df = round5(assign_country(pd.concat(frames, ignore_index=True), countries))
    df["updated"] = pd.to_datetime(df["updated"], unit="s").dt.date.astype(str)
    for c in ("range_m", "samples", "net"):
        df[c] = df[c].astype("int32")
    cols = ["lon", "lat", "iso3", "radio", "net", "range_m", "samples", "updated"]
    return df[cols].reset_index(drop=True), {"source": "OpenCelliD (CC BY-SA 4.0)"}


def load_categories() -> tuple[dict, dict]:
    spec = yaml.safe_load(CATS.read_text(encoding="utf-8"))
    osm_map, ov_map = {}, {}
    for cat, src in spec.items():
        for v in src.get("osm") or []:
            osm_map[v] = cat
        for v in src.get("overture") or []:
            ov_map[v] = cat
    return osm_map, ov_map


def build_pois(countries) -> tuple[pd.DataFrame, dict, dict]:
    osm_map, ov_map = load_categories()
    rows, unmapped = [], {}
    for folder in OSM_DIRS:
        base = DATA_ROOT / "pois" / "osm" / folder
        for fname, is_area in (("gis_osm_pois_free_1.shp", False), ("gis_osm_pois_a_free_1.shp", True)):
            g = gpd.read_file(base / fname, columns=["fclass", "name"], engine="pyogrio").to_crs(4326)
            if is_area:                                              # centroids need a projected CRS
                g = g.set_geometry(g.to_crs(3857).centroid.to_crs(4326))
            rows.append(pd.DataFrame({"lon": g.geometry.x, "lat": g.geometry.y, "name": g["name"],
                                      "source": "OSM", "subcategory": g["fclass"]}))
    for p in sorted((DATA_ROOT / "pois").glob("overture_places_*_*.parquet")):
        d = pd.read_parquet(p, columns=["geometry", "confidence", "names", "taxonomy"])
        d = d[d["confidence"] >= MIN_OVERTURE_CONFIDENCE]
        if d.empty:
            continue
        pts = d["geometry"].map(wkb.loads)
        rows.append(pd.DataFrame({
            "lon": pts.map(lambda q: q.x), "lat": pts.map(lambda q: q.y),
            "name": d["names"].map(lambda n: (n or {}).get("primary") if isinstance(n, dict) else None),
            "source": "Overture",
            "subcategory": d["taxonomy"].map(lambda t: (t or {}).get("primary") if isinstance(t, dict) else None)}))
    df = round5(assign_country(pd.concat(rows, ignore_index=True), countries))
    df["subcategory"] = df["subcategory"].fillna("(none)")
    df["name"] = df["name"].fillna("")
    df["category"] = [osm_map.get(s) if src == "OSM" else ov_map.get(s)
                      for s, src in zip(df["subcategory"], df["source"])]
    for src, mapping in (("OSM", osm_map), ("Overture", ov_map)):
        vals = df.loc[df["source"] == src, "subcategory"]
        for v, n in vals[~vals.isin(mapping)].value_counts().items():
            unmapped[(src, v)] = int(n)
    mapped = df.dropna(subset=["category"]).reset_index(drop=True)
    cols = ["lon", "lat", "iso3", "name", "source", "category", "subcategory"]
    top_unmapped = sorted(unmapped.items(), key=lambda kv: -kv[1])[:20]
    meta = {"source": "OSM (ODbL 1.0); Overture Maps Foundation (CDLA-Permissive-2.0)"}
    return mapped[cols], meta, {"top_unmapped": top_unmapped}


BUILDERS = {
    "acled_events": build_acled,
    "ookla_tiles": build_ookla,
    "pois": build_pois,
    "opencellid_cells": build_opencellid,
}


def write(layer: str, df: pd.DataFrame, meta: dict, dry_run: bool) -> None:
    print(f"{layer}: {len(df):,} rows; by country {df['iso3'].value_counts().to_dict()}")
    if dry_run:
        return
    OUT.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pandas(df, preserve_index=False)
    table = table.replace_schema_metadata({k: str(v) for k, v in meta.items() if v is not None})
    path = OUT / f"{layer}.parquet"
    pq.write_table(table, path, compression="zstd")
    print(f"  wrote {path} ({path.stat().st_size / 1e6:.2f} MB)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", choices=[*BUILDERS, "all"], default="all")
    ap.add_argument("--dry-run", action="store_true", help="print counts only; write nothing")
    a = ap.parse_args()
    countries = load_countries()
    for layer in (BUILDERS if a.layer == "all" else [a.layer]):
        result = BUILDERS[layer](countries)
        df, meta = result[0], result[1]
        write(layer, df, meta, a.dry_run)
        if layer == "pois":
            print("  top unmapped (source, value, rows):")
            for (src, v), n in result[2]["top_unmapped"]:
                print(f"    {src:8s} {v:40s} {n:,}")


if __name__ == "__main__":
    main()
