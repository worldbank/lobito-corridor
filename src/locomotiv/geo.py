"""District (ADM2) base layer for Angola, DRC and Zambia + railway-proximity variables.

Needs the optional `geo` extra:  uv sync --extra geo
Build with:                       uv run python scripts/build_adm2_base.py

Two railway networks (config.RAIL_NETWORKS):
  corridor  (default)  lC_Corridor = 1, ALL statuses - includes the 796 km 'Proposed' segment to Zambia
  existing             the same, Status = 'Existing' only
Columns use no suffix for the default network and the suffix `_existing` for the other one:
  dist_to_rail_km, dist_centroid_to_rail_km, share_area_within_{R}km          (default)
  dist_to_rail_existing_km, dist_centroid_to_rail_existing_km, share_area_within_{R}km_existing

Outputs (data/processed/, paths in config.py):
  adm2_base.parquet                    GeoParquet, one row per ADM2 (full-resolution geometry)
  rail_buffers[_existing].parquet      GeoParquet, one dissolved polygon per radius (EPSG:4326)
  adm2_base_simplified.geojson         public copy: coverage-simplified geometry (shared borders kept)
  rail_buffers[_existing].geojson      public copies of the buffers
  SOURCES.md                           provenance

Method
  * distances: azimuthal equidistant CRS centred on the corridor (config.CRS_DISTANCE), never degrees.
    Polygon-to-line distance is 0 when the district touches/contains the railway.
  * areas and area shares: Lambert azimuthal equal-area CRS with the same centre (config.CRS_AREA).
    Buffers are built in the distance CRS, then reprojected to the area CRS for the intersection.
  * the railway is merged and simplified by RAIL_SIMPLIFY_M metres before buffering (speed only).
"""
from __future__ import annotations
from datetime import date
import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import shapely
from shapely.ops import nearest_points
from pyproj import Geod, Transformer

from . import config as cfg

BOM = "﻿"
SUFFIX = {"corridor": "", "existing": "_existing"}


def network_filter(network: str) -> dict:
    if network == "corridor":
        return dict(cfg.RAILWAY_FILTER)
    if network == "existing":
        return {**cfg.RAILWAY_FILTER, **cfg.RAILWAY_EXISTING_FILTER}
    raise ValueError(f"network must be one of {cfg.RAIL_NETWORKS}")


# ---- inputs ------------------------------------------------------------------------------------
def read_wb_adm2(refresh: bool = False) -> gpd.GeoDataFrame:
    """ADM2 polygons of cfg.ADM2_COUNTRIES from the global WB GAD file, filtered while reading and cached."""
    src, cache = cfg.WB_ADM2_GEOJSON, cfg.ADM2_CACHE
    if not refresh and cache.exists() and cache.stat().st_mtime >= src.stat().st_mtime:
        return gpd.read_parquet(cache)
    g = None
    for prefix in (BOM, ""):          # the 2025 WB GAD export prefixes field names AND values with a BOM
        isos = ",".join(f"'{prefix}{c}'" for c in cfg.ADM2_COUNTRIES)
        try:
            g = pyogrio.read_dataframe(src, where=f'"{prefix}ISO_A3" IN ({isos})', use_arrow=True)
        except Exception:             # field name without that prefix does not exist
            continue
        if len(g):
            break
    if g is None or g.empty:
        raise ValueError(f"No ADM2 features for {cfg.ADM2_COUNTRIES} in {src}")
    g.columns = [c.lstrip(BOM) for c in g.columns]
    for c in g.columns.drop("geometry"):
        g[c] = g[c].astype(str).str.lstrip(BOM)
    cache.parent.mkdir(parents=True, exist_ok=True)
    g.to_parquet(cache)
    return g


def load_railway(network: str = "corridor") -> gpd.GeoDataFrame:
    r = gpd.read_file(cfg.RAILWAY_GEOJSON)
    for col, allowed in network_filter(network).items():
        r = r[r[col].isin(allowed)]
    if r.empty:
        raise ValueError(f"railway filter for '{network}' selects no segments")
    return r


def _rail_line(rail: gpd.GeoDataFrame):
    """Single merged railway geometry in the distance CRS (unsimplified - used for distances)."""
    return shapely.line_merge(shapely.union_all(rail.to_crs(cfg.CRS_DISTANCE).geometry.values))


# ---- build -----------------------------------------------------------------------------------
def rail_buffers(line) -> gpd.GeoDataFrame:
    """One dissolved buffer polygon per radius in cfg.RAIL_BUFFER_KM (returned in EPSG:4326)."""
    simple = shapely.simplify(line, cfg.RAIL_SIMPLIFY_M)
    radii = sorted(cfg.RAIL_BUFFER_KM)
    polys = [shapely.buffer(simple, r * 1000, quad_segs=16) for r in radii]
    return gpd.GeoDataFrame({"radius_km": radii}, geometry=polys, crs=cfg.CRS_DISTANCE).to_crs(4326)


def build_adm2_base(refresh: bool = False):
    """Returns (base GeoDataFrame, {network: buffers}, {network: merged line in CRS_DISTANCE})."""
    g = read_wb_adm2(refresh)
    base = gpd.GeoDataFrame({
        "country": g["NAM_0"], "iso3": g["ISO_A3"],
        "adm1_name": g["NAM_1"], "adm1_code": g["ADM1CD_c"],
        "adm2_name": g["NAM_2"], "adm2_code": g["ADM2CD_c"],
    }, geometry=g.geometry.values, crs=g.crs)
    if base.adm2_code.duplicated().any():
        raise ValueError("duplicate adm2_code in WB ADM2")

    ea = base.geometry.to_crs(cfg.CRS_AREA)
    base["area_km2"] = ea.area.values / 1e6
    centroid_ea = ea.centroid
    c_ll = centroid_ea.to_crs(4326)
    base["lat"], base["lon"] = c_ll.y.values, c_ll.x.values
    dist_geoms = base.geometry.to_crs(cfg.CRS_DISTANCE).values
    centroid_d = centroid_ea.to_crs(cfg.CRS_DISTANCE).values
    ea_geoms, ea_area = ea.values, shapely.area(ea.values)

    lines, bufs = {}, {}
    for net in cfg.RAIL_NETWORKS:
        s = SUFFIX[net]
        line = lines[net] = _rail_line(load_railway(net))
        base[f"dist_to_rail{s}_km"] = shapely.distance(dist_geoms, line) / 1000
        base[f"dist_centroid_to_rail{s}_km"] = shapely.distance(centroid_d, line) / 1000
        b = bufs[net] = rail_buffers(line)
        for r, buf in zip(b.radius_km, b.to_crs(cfg.CRS_AREA).geometry):
            shapely.prepare(buf)
            inter = shapely.area(shapely.intersection(ea_geoms, buf))
            base[f"share_area_within_{r}km{s}"] = np.clip(100 * inter / ea_area, 0, 100)
    return base.sort_values("adm2_code").reset_index(drop=True), bufs, lines


def geodesic_check(base: gpd.GeoDataFrame, line, n: int = 8) -> pd.DataFrame:
    """Compare projected polygon-to-rail distances with the geodesic (WGS84 ellipsoid) distance between the
    same two nearest points, for n districts spread over the distance range (nearest first, farthest last)."""
    d = base[base.dist_to_rail_km > 0].sort_values("dist_to_rail_km")
    idx = np.unique(np.linspace(0, len(d) - 1, n).round().astype(int))
    to_ll = Transformer.from_crs(cfg.CRS_DISTANCE, 4326, always_xy=True)
    geod = Geod(ellps="WGS84")
    rows = []
    for _, s in d.iloc[idx].iterrows():
        poly = gpd.GeoSeries([s.geometry], crs=base.crs).to_crs(cfg.CRS_DISTANCE).iloc[0]
        p, q = nearest_points(poly, line)
        (x1, x2), (y1, y2) = to_ll.transform([p.x, q.x], [p.y, q.y])
        geo_km = geod.inv(x1, y1, x2, y2)[2] / 1000
        rows.append({"country": s.country, "adm2_name": s.adm2_name, "projected_km": s.dist_to_rail_km,
                     "geodesic_km": geo_km, "error_km": s.dist_to_rail_km - geo_km,
                     "error_pct": 100 * (s.dist_to_rail_km - geo_km) / geo_km})
    return pd.DataFrame(rows)


def simplify_for_public(base: gpd.GeoDataFrame):
    """Coverage simplification (shared borders simplified once -> no gaps/overlaps). Returns (gdf, stats)."""
    p = base.geometry.to_crs(cfg.CRS_DISTANCE).values
    s = shapely.coverage_simplify(p, cfg.PUBLIC_SIMPLIFY_M) if shapely.coverage_is_valid(p) \
        else shapely.simplify(p, cfg.PUBLIC_SIMPLIFY_M, preserve_topology=True)
    haus = shapely.hausdorff_distance(p, s)
    darea = np.abs(shapely.area(s) / shapely.area(p) - 1) * 100
    i = int(np.argmax(darea))
    stats = {"tolerance_m": cfg.PUBLIC_SIMPLIFY_M, "vertices_before": int(shapely.get_num_coordinates(p).sum()),
             "vertices_after": int(shapely.get_num_coordinates(s).sum()), "max_shift_km": float(haus.max() / 1000),
             "max_area_change_pct": float(darea.max()), "max_area_change_district": f"{base.adm2_name.iloc[i]} ({base.area_km2.iloc[i]:.1f} km2)",
             "median_area_change_pct": float(np.median(darea))}
    out = gpd.GeoDataFrame(base.drop(columns="geometry"), geometry=gpd.GeoSeries(s, crs=cfg.CRS_DISTANCE).to_crs(4326))
    return out, stats


def write_rail_line(path=None) -> gpd.GeoDataFrame:
    """Public railway layer: the default (corridor) network dissolved by Status, simplified, EPSG:4326.
    Source is OpenStreetMap-based (credit OpenStreetMap contributors, ODbL)."""
    path = path or cfg.RAIL_LINE_PUBLIC_GEOJSON
    r = load_railway("corridor").to_crs(cfg.CRS_DISTANCE)
    geod = Geod(ellps="WGS84")
    rows = []
    for status, grp in r.groupby("Status"):
        line = shapely.simplify(shapely.line_merge(shapely.union_all(grp.geometry.values)), cfg.RAIL_LINE_SIMPLIFY_M)
        rows.append({"status": status, "geometry": line})
    out = gpd.GeoDataFrame(rows, crs=cfg.CRS_DISTANCE).to_crs(4326)
    out["length_km"] = [round(geod.geometry_length(g) / 1000, 1) for g in out.geometry]
    out["source"] = "LC_MergedRailways (OpenStreetMap contributors, ODbL)"
    path.unlink(missing_ok=True)
    out.to_file(path, driver="GeoJSON", COORDINATE_PRECISION=cfg.PUBLIC_COORD_DECIMALS)
    return out


def _write_sources(text: str) -> None:
    """Write data/processed/SOURCES.md, keeping the layers block that scripts/build_layers.py maintains."""
    path, start, end = cfg.OUT_DIR / "SOURCES.md", "<!-- layers:start -->", "<!-- layers:end -->"
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    block = old[old.index(start):old.index(end) + len(end)] if start in old and end in old else ""
    path.write_text(text.rstrip() + ("\n\n" + block + "\n" if block else "\n"), encoding="utf-8")


def write_outputs(base, bufs) -> dict:
    cfg.OUT_DIR.mkdir(parents=True, exist_ok=True)
    base.to_parquet(cfg.ADM2_BASE)
    bufs["corridor"].to_parquet(cfg.RAIL_BUFFERS)
    bufs["existing"].to_parquet(cfg.RAIL_BUFFERS_EXISTING)
    simp, stats = simplify_for_public(base)
    gj = dict(driver="GeoJSON", COORDINATE_PRECISION=cfg.PUBLIC_COORD_DECIMALS)
    for path, gdf in ((cfg.ADM2_PUBLIC_GEOJSON, simp), (cfg.RAIL_BUFFERS_PUBLIC_GEOJSON, bufs["corridor"]),
                      (cfg.RAIL_BUFFERS_EXISTING_PUBLIC_GEOJSON, bufs["existing"])):
        path.unlink(missing_ok=True)               # GeoJSON driver refuses to overwrite
        gdf.to_file(path, **gj)
    write_rail_line()
    seg = {n: load_railway(n) for n in cfg.RAIL_NETWORKS}
    prop = seg["corridor"][seg["corridor"].Status != "Existing"]
    geod = Geod(ellps="WGS84")
    prop_km = sum(geod.geometry_length(x) for x in prop.geometry) / 1000
    _write_sources(f"""# data/processed - geospatial layers (generated {date.today()})

## Railway (two networks)
* Source: `{cfg.RAILWAY_GEOJSON.relative_to(cfg.ROOT)}`.
* **Default network ("corridor")**: filter {cfg.RAILWAY_FILTER}, {len(seg["corridor"])} segments, statuses
  {seg["corridor"]["Status"].value_counts().to_dict()}. **It includes the proposed segment(s)**
  ({", ".join(f"OBJECTID {o}" for o in prop.OBJECTID)}, {prop_km:.1f} km, Mucussueje/Luau (Angola) -> Chingola (Zambia)),
  because the reference buffer `LC_MergedRailways_Buffer100km.geojson` was built that way (IoU 0.9986).
  All selected segments are treated as one railway regardless of status.
* **"existing" network**: same filter plus {cfg.RAILWAY_EXISTING_FILTER}: {len(seg["existing"])} segments.
  Columns with suffix `_existing` and `rail_buffers_existing.*` use it.

## adm2_base.parquet (GeoParquet, EPSG:4326, full resolution)
* Districts: `{cfg.WB_ADM2_GEOJSON.relative_to(cfg.ROOT)}` (World Bank Global Administrative Divisions, ADM2),
  filtered to {", ".join(cfg.ADM2_COUNTRIES)}: {len(base)} units. Angola uses the 2024 division (21 provinces, 326 municipalities).
* area_km2: Lambert azimuthal equal-area (`{cfg.CRS_AREA}`); lat/lon = area centroid.
* dist_to_rail[_existing]_km / dist_centroid_to_rail[_existing]_km: azimuthal equidistant (`{cfg.CRS_DISTANCE}`);
  0 = district touches the railway.
* share_area_within_{{R}}km[_existing]: % of district area inside the R km buffer, R in {cfg.RAIL_BUFFER_KM}.

## rail_buffers[_existing].parquet / .geojson (EPSG:4326)
One dissolved polygon per radius {cfg.RAIL_BUFFER_KM} km, built in the azimuthal equidistant CRS from the railway
simplified by {cfg.RAIL_SIMPLIFY_M} m.

## adm2_base_simplified.geojson (public copy)
Coverage simplification, tolerance {stats["tolerance_m"]} m (shared borders kept, no gaps), coordinates rounded to
{cfg.PUBLIC_COORD_DECIMALS} decimals. Max boundary shift {stats["max_shift_km"]:.2f} km; max area change
{stats["max_area_change_pct"]:.2f}% ({stats["max_area_change_district"]}), median {stats["median_area_change_pct"]:.3f}%.
Attribute values (area, distances, shares) come from the full-resolution geometry.

## rail_line.geojson (public copy)
Default (corridor) network dissolved by Status, simplified by {cfg.RAIL_LINE_SIMPLIFY_M} m. OpenStreetMap-based:
(c) OpenStreetMap contributors, ODbL.
""")
    return stats
