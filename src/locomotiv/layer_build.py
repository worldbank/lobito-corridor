"""Builders for the layer registry (layers/layers.yaml). Needs the `geo` extra; run via scripts/build_layers.py.

Every builder has the signature  builder(layer, ctx) -> pd.Series (district_variable, indexed by adm2_code)
or -> geopandas.GeoDataFrame (overlay). `ctx` carries the districts, the registry, finished columns and a report.

CRSs: areas and lengths in cfg.CRS_AREA (Lambert azimuthal equal-area; road lengths checked against geodesic:
total error <= 0.015 %), distances in cfg.CRS_DISTANCE (azimuthal equidistant centred on the corridor).
"""
from __future__ import annotations
import hashlib, json, re, time, unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
import geopandas as gpd
import pyogrio
import shapely

from . import config as cfg
from . import layers as L


@dataclass
class Ctx:
    reg: dict
    base: gpd.GeoDataFrame                      # full-resolution districts (EPSG:4326), adm2_code, iso3, area_km2
    columns: dict = field(default_factory=dict) # layer id -> pd.Series (finished district variables)
    cache: dict = field(default_factory=dict)   # dataset name -> loaded data
    report: list = field(default_factory=list)  # human-readable lines (printed + written to the build report)
    qa: dict = field(default_factory=dict)      # tables written next to the outputs

    def log(self, msg: str):
        print(msg, flush=True)
        self.report.append(msg)

    def ds(self, name: str) -> dict:
        return self.reg["datasets"][name]


def _path(p: str) -> Path:
    return cfg.ROOT / p


# ------------------------------------------------------------------------------------------------ datasets
def roads(ctx: Ctx, name: str, classes: list[str], extra: list[str] = ()) -> gpd.GeoDataFrame:
    """Features of the given classes from all country extracts (`paths`) or from one file (`path`),
    de-duplicated on id_field (EPSG:4326). `extra` are further attribute columns to keep."""
    key = (name, tuple(sorted(classes)), tuple(extra))
    if key not in ctx.cache:
        ds = ctx.ds(name)
        where = f"{ds['class_field']} IN ({', '.join(repr(c) for c in classes)})"
        parts = []
        for iso3, p in (ds["paths"] if "paths" in ds else {"": ds["path"]}).items():
            g = pyogrio.read_dataframe(_path(p), columns=[ds["id_field"], ds["class_field"], *extra], where=where,
                                       use_arrow=True)
            g["extract"] = iso3
            parts.append(g)
        g = pd.concat(parts, ignore_index=True)
        n = len(g)
        g = g.drop_duplicates(ds["id_field"]).reset_index(drop=True)
        ctx.log(f"  {name}: {n:,} features of {len(classes)} classes, {n - len(g):,} duplicate osm_id across extracts dropped")
        ctx.cache[key] = gpd.GeoDataFrame(g.rename(columns={ds["class_field"]: "fclass"}), geometry="geometry", crs=4326)
    return ctx.cache[key]


def _norm_tokens(s, min_len: int, stop: set) -> set:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    return {t for t in re.findall(r"[a-z]+", s) if len(t) >= min_len and t not in stop}


def _classify(g: pd.DataFrame, rule: dict) -> pd.Series:
    """Record class (e.g. mine / processing / other) from a field map, or from regex rules on the name."""
    default = rule.get("default", "other")
    if "field" in rule:
        vals = g[rule["field"]].astype(str).str.strip().str.lower()
        cmap = {str(k).strip().lower(): v for k, v in rule["map"].items()}
        return vals.map(cmap).fillna(default)
    out = pd.Series(default, index=g.index)
    for r in reversed(rule.get("name_rules", [])):               # first rule wins
        out[g["name"].str.contains(r["pattern"], regex=True, na=False)] = r["class"]
    return out


FACILITY_KEY_DP = 6                          # decimal places of lat/lon in a facility key (about 0.1 m)


def _join_distinct(values: pd.Series) -> str | None:
    """Distinct non-empty values in source order, joined with ', ' (None when there are none)."""
    vals = [str(v).strip() for v in values if pd.notna(v) and str(v).strip()]
    return ", ".join(dict.fromkeys(vals)) or None


def _facility_source_id(fid: str, name: str, lat: float, lon: float, ftype: str) -> str:
    digest = hashlib.sha1(f"{name}|{lat:.6f}|{lon:.6f}|{ftype}".encode("utf-8")).hexdigest()[:8]
    return f"{fid}-{digest}"


def collapse_facilities(g: gpd.GeoDataFrame, ds: dict, log=print,
                        countries: gpd.GeoDataFrame | None = None) -> gpd.GeoDataFrame:
    """One point per facility, for a release that lists a facility once per commodity (`facilities:` in layers.yaml).

    1. Exact duplicate rows (every attribute and the geometry identical) are dropped.
    2. Rows with the same id, name, type and lat/lon (6 dp) become one point: commodity = the distinct commodities
       in source order joined with ", "; other fields keep their first non-empty value. Facilities whose operator
       or status differ between rows are logged.
    3. source_id = id + "-" + sha1(name|lat|lon|type)[:8]; raises if the ids are not unique.
    Returns the input columns plus source_id. The ids do not depend on row order.
    """
    f = ds["facilities"]
    id_f, name_f, comm_f = ds["id_field"], ds["name_field"], ds["commodity_field"]
    type_f, op_f, st_f = f["type_field"], f["operator_field"], f["status_field"]
    cols = [c for c in g.columns if c != "geometry"]

    def where(rows: gpd.GeoDataFrame) -> str:
        if countries is None or rows.empty:
            return ""
        j = gpd.sjoin(rows[["geometry"]], countries, predicate="within", how="inner")
        return f" ({len(j)} inside the three countries: {j.iso3.value_counts().sort_index().to_dict()})"

    raw = g
    attrs = raw[cols].astype(object).where(raw[cols].notna(), "").astype(str)
    sig = pd.Series(["|".join(t) for t in attrs.itertuples(index=False, name=None)], index=raw.index)
    sig = sig + "|" + raw.geometry.to_wkt()
    dup = sig.duplicated(keep="first").to_numpy()
    log(f"  facilities: {int(dup.sum())} exact duplicate rows dropped, globally{where(raw[dup])}")
    g = raw[~dup].assign(lat=lambda d: d.geometry.y.round(FACILITY_KEY_DP),
                         lon=lambda d: d.geometry.x.round(FACILITY_KEY_DP))

    key = [id_f, name_f, "lat", "lon", type_f]
    grp = g.drop(columns="geometry").groupby(key, sort=False, dropna=False)
    sizes = grp.size()
    conflicts = grp[[op_f, st_f]].nunique(dropna=True).gt(1).any(axis=1)
    log(f"  facilities: {int((sizes > 1).sum())} listed once per commodity ({int((sizes - 1).sum())} rows merged); "
        f"{int(conflicts.sum())} with differing operator or status")
    for k in conflicts[conflicts].index:
        log(f"    differing operator/status: {k[0]} {k[1]} ({k[4]})")

    out = grp.first()                                         # first non-empty value per field
    out[comm_f] = grp[comm_f].agg(_join_distinct)
    out = out.reset_index()
    out["source_id"] = [_facility_source_id(i, n, la, lo, t) for i, n, la, lo, t in
                        zip(out[id_f].astype(str), out[name_f].astype(str), out["lat"], out["lon"],
                            out[type_f].astype(str))]
    clash = out["source_id"].duplicated(keep=False)
    if clash.any():
        raise ValueError(f"source_id not unique for {int(clash.sum())} facilities: "
                         f"{out.loc[clash, [id_f, name_f, 'lat', 'lon', type_f]].values.tolist()}")
    geometry = gpd.points_from_xy(out["lon"], out["lat"], crs=g.crs)
    out = gpd.GeoDataFrame(out[cols + ["source_id"]], geometry=geometry, crs=g.crs)
    log(f"  facilities: {len(raw)} rows -> {len(out)} points")
    return out


def points(ctx: Ctx, name: str) -> gpd.GeoDataFrame:
    """Point dataset clipped to the three countries (point in district), with source/source_id/name/commodity."""
    if name in ctx.cache:
        return ctx.cache[name]
    ds = ctx.ds(name)
    if ds["type"] == "points_merged":
        out = _merge_points(ctx, name, ds)
    else:
        if ds["type"] == "points_csv":
            df = pd.read_csv(_path(ds["path"]), encoding="utf-8-sig")
            g = gpd.GeoDataFrame(df, geometry=gpd.points_from_xy(df[ds["x"]], df[ds["y"]]), crs=4326)
        else:
            g = pyogrio.read_dataframe(_path(ds["path"]), layer=ds.get("layer")).to_crs(4326)   # layer: None = default
        g = g[ds["keep_fields"] + ["geometry"]].copy()
        for col, vals in (ds.get("placeholders") or {}).items():
            g[col] = g[col].where(~g[col].isin(vals), None)          # placeholders -> missing
        g.insert(0, "source", name)
        if ds.get("facilities"):                                    # one point per facility; adds source_id
            g = collapse_facilities(g, ds, log=ctx.log, countries=ctx.base[["iso3", "geometry"]])
        else:
            g.insert(1, "source_id", g[ds["id_field"]].astype(str))
        names = g[ds["name_field"]].astype(str)
        if "name" in g.columns:                                     # name_field is already called "name" (stations)
            g = g.drop(columns="name")
        g.insert(2, "name", names)
        g.insert(3, "commodity", g[ds["commodity_field"]].astype(str) if ds.get("commodity_field") else None)   # text (USGS) or code (CSV): never relabelled
        g.insert(4, "licence", ds["licence"])
        g.insert(5, "class", _classify(g, ds.get("classify") or {}))
        n = len(g)
        how = "left" if ds.get("keep_outside") else "inner"      # keep_outside: points outside the districts stay
        j = gpd.sjoin(g, ctx.base[["adm2_code", "iso3", "geometry"]], predicate="within", how=how)
        out = j.drop(columns="index_right").reset_index(drop=True)
        inside = out[out.iso3.notna()]
        ctx.log(f"  {name}: {n} records, {len(inside)} inside the three countries "
                f"({inside.iso3.value_counts().sort_index().to_dict()}), {len(out) - len(inside)} outside")
        out["count_in_merged"] = out.iso3.notna()
        out["count_class"] = out["class"]
    ctx.cache[name] = out
    return out


def _sites(P: gpd.GeoDataFrame, km: float, linkage: str = "single") -> np.ndarray:
    """Clusters of points (projected, metres). single: chained, each record within km of some other member;
    complete: every member within km of every other member (scipy hierarchical clustering). Site number per row."""
    xy = np.c_[P.geometry.x, P.geometry.y] / 1000
    if len(xy) < 2:
        return np.zeros(len(xy), int)
    from scipy.cluster.hierarchy import fcluster, linkage as hlinkage
    from scipy.spatial.distance import pdist
    z = hlinkage(pdist(xy), method=linkage)
    lab = fcluster(z, t=km, criterion="distance")
    _, out = np.unique(lab, return_inverse=True)       # renumber 0.. in order of first appearance of label value
    first = {}
    return np.array([first.setdefault(v, len(first)) for v in out])


NOT_GIVEN = "not_given"


def _merge_points(ctx: Ctx, name: str, ds: dict) -> gpd.GeoDataFrame:
    """Keep every record of every source; flag duplicates (counted once) and ambiguous pairs (counted twice).
    A duplicate needs the same class (a plant never merges with a mine), except class not_given, which may merge
    with any class within dedupe.not_given_max_km and a shared name word; the merged record counts as the known class."""
    a_name, b_name = ds["sources"]
    a, b = points(ctx, a_name).copy(), points(ctx, b_name).copy()
    dd = ds["dedupe"]
    stop = set(dd["stopwords"])
    A, B = a.to_crs(cfg.CRS_DISTANCE), b.to_crs(cfg.CRS_DISTANCE)
    dist = np.array([[pa.distance(pb) / 1000 for pb in A.geometry] for pa in B.geometry])   # rows: b, cols: a
    tok_a = [_norm_tokens(x, dd["min_token_len"], stop) for x in a.name]
    tok_b = [_norm_tokens(x, dd["min_token_len"], stop) for x in b.name]
    reach = max(dd["ambiguous_max_km"], (ds.get("review_pairs") or {}).get("max_km", 0))
    pairs = []
    for i in range(len(b)):
        for j in np.where(dist[i] <= reach)[0]:
            ca, cb = a["class"].iat[j], b["class"].iat[i]
            kind = "same" if ca == cb else ("not_given" if NOT_GIVEN in (ca, cb) else "differ")
            pairs.append({"b": i, "a": int(j), "km": float(dist[i, j]),
                          "shared_words": " ".join(sorted(tok_b[i] & tok_a[j])), "kind": kind})
    pairs = pd.DataFrame(pairs, columns=["b", "a", "km", "shared_words", "kind"]).sort_values(["km", "a", "b"])
    review_km = (ds.get("review_pairs") or {}).get("max_km")
    if review_km:                                       # for manual review only: never used to merge
        rv = pairs[(pairs.kind == "same") & (pairs.km <= review_km) & (pairs.shared_words != "")]
        ctx.qa[f"{name}_name_pairs_review"] = rv
    pairs = pairs[pairs.km <= dd["ambiguous_max_km"]]
    for df in (a, b):
        df["dedupe"], df["match_source_id"], df["match_km"] = "unique", None, np.nan
        df["count_class"] = df["class"]
    used_a, used_b, rows = set(), set(), []
    ng_km = dd.get("not_given_max_km", 0)
    for p in pairs.itertuples():                       # one-to-one duplicates, closest first
        if p.a in used_a or p.b in used_b or not p.shared_words:
            continue
        if (p.kind == "same" and p.km <= dd["max_km"]) or (p.kind == "not_given" and p.km <= ng_km):
            used_a.add(p.a); used_b.add(p.b)
            b.loc[p.b, ["dedupe", "match_source_id", "match_km"]] = ["duplicate", a.source_id[p.a], round(p.km, 2)]
            a.loc[p.a, ["dedupe", "match_source_id", "match_km"]] = ["has_duplicate", b.source_id[p.b], round(p.km, 2)]
            if a.loc[p.a, "class"] == NOT_GIVEN:      # counted record takes the known class of its pair
                a.loc[p.a, "count_class"] = b.loc[p.b, "class"]
            rows.append({**p._asdict(), "status": "duplicate" if p.kind == "same" else "duplicate_not_given"})
    for p in pairs.itertuples():                       # ambiguous: flagged, kept separate (both counted)
        if p.a in used_a or p.b in used_b or p.kind == "differ":
            continue
        if (p.km <= dd["max_km"] and not p.shared_words) or (p.km > dd["max_km"] and p.shared_words) or \
           (p.kind == "not_given" and p.shared_words):    # not_given + shared word beyond not_given_max_km
            for df, k, other, oid in ((b, p.b, a, p.a), (a, p.a, b, p.b)):
                if df.loc[k, "dedupe"] == "unique":
                    df.loc[k, ["dedupe", "match_source_id", "match_km"]] = ["ambiguous", other.source_id[oid], round(p.km, 2)]
            rows.append({**p._asdict(), "status": "ambiguous"})
    for p in pairs[pairs.kind == "differ"].itertuples():   # would have matched: shown, never merged
        if p.km <= dd["max_km"] and p.shared_words:
            rows.append({**p._asdict(), "status": "class_differs"})
    b["count_in_merged"] = b.dedupe != "duplicate"
    a["count_in_merged"] = True
    out = pd.concat([a, b], ignore_index=True)
    sites = ds.get("sites") or {}
    out["site_id"], out["site_representative"] = None, False
    if sites.get("cluster_km"):                        # sites: counted records, any class, any source
        c = out[out.count_in_merged].sort_values(["source", "source_id"])
        P = gpd.GeoDataFrame(c, geometry="geometry", crs=4326).to_crs(cfg.CRS_DISTANCE)
        sid = _sites(P, sites["cluster_km"], sites.get("linkage", "single"))
        out.loc[c.index, "site_id"] = [f"S{n:04d}" for n in sid]
        first = pd.Series(sid, index=c.index).drop_duplicates().index    # one representative per site
        out.loc[first, "site_representative"] = True
        sens = {f"{lk} {km} km": len(set(_sites(P, km, lk))) for km in (1, 2) for lk in ("single", "complete")}
        ctx.qa[f"{name}_sites_sensitivity"] = pd.DataFrame([{"rule": k, "sites": v} for k, v in sens.items()])
        ctx.log(f"  {name}: {len(c)} counted records form {len(first)} sites ({sites.get('linkage', 'single')} linkage, "
                f"{sites['cluster_km']} km); sensitivity: {sens}")

    def _cols(df_):
        return df_.assign(**{f"{a_name}_id": [a.source_id[i] for i in df_.a], f"{a_name}_name": [a.name[i] for i in df_.a],
                             f"{a_name}_class": [a["class"][i] for i in df_.a],
                             f"{a_name}_commodity": [a.commodity[i] for i in df_.a],
                             f"{b_name}_id": [b.source_id[i] for i in df_.b], f"{b_name}_name": [b.name[i] for i in df_.b],
                             f"{b_name}_class": [b["class"][i] for i in df_.b],
                             f"{b_name}_commodity": [b.commodity[i] for i in df_.b]}
                          ).drop(columns=["a", "b", "Index", "kind"], errors="ignore")
    qa = pd.DataFrame(rows)
    if len(qa):
        qa = _cols(qa)
    ctx.qa[f"{name}_pairs"] = qa
    rk = f"{name}_name_pairs_review"
    if rk in ctx.qa:
        rv = ctx.qa[rk]
        status = {(r.a, r.b): r.status for r in pd.DataFrame(rows).itertuples()} if rows else {}
        rv = _cols(rv.assign(current_status=[status.get((x.a, x.b), "not merged, not flagged") for x in rv.itertuples()]))
        ctx.qa[rk] = rv.assign(verdict="", verdict_note="").round({"km": 2})
    st = qa.status.value_counts() if len(qa) else pd.Series(dtype=int)
    ctx.log(f"  {name}: {len(a)} + {len(b)} records -> {int(out.count_in_merged.sum())} counted "
            f"({st.get('duplicate', 0)} same-class duplicate pairs and {st.get('duplicate_not_given', 0)} not-given "
            f"merges counted once; {st.get('ambiguous', 0)} ambiguous pairs kept separate and flagged; "
            f"{st.get('class_differs', 0)} close name matches of different class not merged)")
    return gpd.GeoDataFrame(out, geometry="geometry", crs=4326)


# ------------------------------------------------------------------------------------------------ builders
def raster_zonal_sum(layer: dict, ctx: Ctx) -> pd.Series:
    import rasterio
    from rasterstats import zonal_stats
    ds = ctx.ds(layer["inputs"]["dataset"])
    out = pd.Series(np.nan, index=ctx.base.adm2_code, name=layer["id"])
    for iso3, p in ds["paths"].items():
        sub = ctx.base[ctx.base.iso3 == iso3]
        with rasterio.open(_path(p)) as r:
            nodata = ds.get("nodata", r.nodata)
            stats = zonal_stats(list(sub.geometry.to_crs(r.crs)), str(_path(p)), stats=["sum", "count"],
                                nodata=nodata, all_touched=False)
            total = 0.0
            for _, w in r.block_windows(1):
                a = r.read(1, window=w, masked=True)
                total += float(a.sum() or 0)
        vals = [s["sum"] if s["sum"] is not None else np.nan for s in stats]
        out.loc[sub.adm2_code.values] = vals
        got = np.nansum(vals)
        ctx.log(f"  {layer['id']} {iso3}: districts sum {got:,.0f} vs raster total {total:,.0f} "
                f"({100 * (got / total - 1):+.2f} %); districts without valid cells: {int(np.isnan(vals).sum())}")
    zero = out[(out == 0) | out.isna()]
    names = ctx.base.set_index("adm2_code").loc[zero.index, ["adm2_name", "iso3"]]
    ctx.log(f"  {layer['id']}: {len(zero)} districts with zero or missing population: "
            + (", ".join(f"{r.adm2_name} ({r.iso3}, {'missing' if np.isnan(zero[c]) else 0})"
                         for c, r in names.iterrows()) or "none"))
    return out


def travel_time_raster_zonal(layer: dict, ctx: Ctx) -> pd.Series:
    """Population statistics of districts from the per-country travel-time rasters (scripts/build_travel_time.py):
    population-weighted mean minutes to the nearest station, or population shares within 60 / 120 minutes or
    without a path. Cell centre rule; each country on its own grid; a country with no output file gets NaN."""
    import rasterio
    from rasterio import features
    from . import travel_time as T
    i = layer["inputs"]
    ds = ctx.ds(i["dataset"])
    out = pd.Series(np.nan, index=ctx.base.adm2_code, name=layer["id"])
    for iso3 in ds["countries"]:
        sub = ctx.base[ctx.base.iso3 == iso3].reset_index(drop=True)
        tt_path = _path(ds["dir"]) / f"tt_lcstation_{i['scenario']}_{iso3}_100m.tif"
        pop_path = _path(ds["dir"]) / f"pop_{iso3}_100m.tif"
        if not tt_path.exists():
            ctx.log(f"  {layer['id']} {iso3}: no travel-time raster for scenario {i['scenario']!r}; NaN")
            continue
        with rasterio.open(tt_path) as r:
            tt, transform, shape, crs = r.read(1), r.transform, r.shape, r.crs
        with rasterio.open(pop_path) as r:
            assert r.shape == shape and r.transform == transform, f"{pop_path.name} is not on the travel-time grid"
            pop = np.clip(r.read(1), 0, None)       # WorldPop nodata (-1 after the warp) counts as zero people
        geoms = sub.to_crs(T.LAEA).geometry
        codes = features.rasterize(((g, k) for k, g in enumerate(geoms)), out_shape=shape, transform=transform,
                                   fill=-1, dtype="int32")
        st = T.district_stats(tt, pop, codes, len(sub))
        out.loc[sub.adm2_code.values] = st[i["stat"]]
        covered = float(st["pop_total"].sum())
        inside_pop = float(pop.sum())               # the population raster is 0 outside the country
        ctx.log(f"  {layer['id']} {iso3}: population in districts {covered:,.0f} of {inside_pop:,.0f} in the country "
                f"({100 * covered / inside_pop:.2f} %); districts with no population: {int((st['pop_total'] == 0).sum())}")
    return out


def building_zonal(layer: dict, ctx: Ctx) -> pd.Series:
    """Building statistics of districts from the buildings rasters (scripts/build_buildings_grid.py) on the
    travel-time grid. stat: count (buildings), footprint_share (footprint m2 / district m2), or share_1h
    (share of the district's buildings within 60 min of a station; needs `scenario`). Cell centre rule."""
    import rasterio
    from rasterio import features
    from . import travel_time as T
    i = layer["inputs"]
    ds = ctx.ds(i["dataset"])
    out = pd.Series(np.nan, index=ctx.base.adm2_code, name=layer["id"])
    for iso3 in ds["countries"]:
        sub = ctx.base[ctx.base.iso3 == iso3].reset_index(drop=True)
        cnt_path = _path(ds["dir"]) / f"bld_count_{iso3}_100m.tif"
        area_path = _path(ds["dir"]) / f"bld_area_{iso3}_100m.tif"
        if i["stat"] == "share_1h":
            tt_path = _path(ds["tt_dir"]) / f"tt_lcstation_{i['scenario']}_{iso3}_100m.tif"
            if not tt_path.exists():
                ctx.log(f"  {layer['id']} {iso3}: no travel-time raster for scenario {i['scenario']!r}; NaN")
                continue
        with rasterio.open(cnt_path) as r:
            cnt, transform, shape = r.read(1).astype(np.float64), r.transform, r.shape
        with rasterio.open(area_path) as r:
            assert r.shape == shape and r.transform == transform, f"{area_path.name} is not on the grid"
            area = r.read(1).astype(np.float64)
        geoms = sub.to_crs(T.LAEA).geometry
        codes = features.rasterize(((g, k) for k, g in enumerate(geoms)), out_shape=shape, transform=transform,
                                   fill=-1, dtype="int32")
        ok = codes >= 0
        c = codes[ok]
        n = len(sub)
        total = np.bincount(c, weights=cnt[ok], minlength=n)
        if i["stat"] == "count":
            vals = total
        elif i["stat"] == "footprint_share":
            footprint = np.bincount(c, weights=area[ok], minlength=n)
            vals = footprint / (sub.area_km2.values * 1e6)
        elif i["stat"] == "share_1h":
            with rasterio.open(tt_path) as r:
                assert r.shape == shape and r.transform == transform, f"{tt_path.name} is off the grid"
                tt = r.read(1)[ok]
            within = np.bincount(c[(tt >= 0) & (tt <= 60)], weights=cnt[ok][(tt >= 0) & (tt <= 60)], minlength=n)
            with np.errstate(invalid="ignore", divide="ignore"):
                vals = np.where(total > 0, within / total, np.nan)
        else:
            raise ValueError(f"unknown building stat {i['stat']!r}")
        out.loc[sub.adm2_code.values] = vals
        ctx.log(f"  {layer['id']} {iso3}: {int(total.sum()):,} buildings in districts; "
                f"districts with no buildings: {int((total == 0).sum())}")
    return out


def processed_district_column(layer: dict, ctx: Ctx) -> pd.Series:
    """One column of a district table written by a processing script into data/processed/ (e.g. Ookla speeds).
    inputs: {dataset, column}; the dataset's `path` is a parquet keyed by adm2_code. Districts missing from the
    table are NaN."""
    i = layer["inputs"]
    ds = ctx.ds(i["dataset"])
    table = pd.read_parquet(_path(ds["path"])).set_index("adm2_code")
    out = table[i["column"]].reindex(ctx.base.adm2_code).rename(layer["id"])
    ctx.log(f"  {layer['id']}: {int(out.notna().sum())} districts with values, from {ds['path']}")
    return out


def ratio_of_two_variables(layer: dict, ctx: Ctx) -> pd.Series:
    i = layer["inputs"]
    def col(name):
        if name in ctx.columns:
            return ctx.columns[name]
        return ctx.base.set_index("adm2_code")[name]          # e.g. area_km2 from adm2_base
    num, den = col(i["numerator"]), col(i["denominator"])
    out = (num / den.where(den > 0)).rename(layer["id"])
    ctx.log(f"  {layer['id']} = {i['numerator']} / {i['denominator']}: median {out.median():.3g}, max {out.max():.3g}")
    return out


def _voltage_extra(i: dict) -> list[str]:
    """Extra attribute columns a line builder needs for its voltage rule."""
    return [i["voltage_field"]] if "voltage_field" in i else []


def _voltage_filter(r: gpd.GeoDataFrame, i: dict) -> gpd.GeoDataFrame:
    """Optional voltage selection for line datasets (volts): `min_voltage` keeps lines at or above it,
    `unknown_voltage: true` keeps lines with no voltage. Both need `voltage_field`."""
    if "min_voltage" not in i and not i.get("unknown_voltage"):
        return r
    if "voltage_field" not in i:
        raise ValueError("min_voltage / unknown_voltage need voltage_field")
    v = r[i["voltage_field"]]
    return r[v.isna() if i.get("unknown_voltage") else v >= i["min_voltage"]]


def vector_length_by_class(layer: dict, ctx: Ctx) -> pd.Series:
    """km of lines of the given classes inside each district (lines cut at district borders), equal-area CRS."""
    i = layer["inputs"]
    r = _voltage_filter(roads(ctx, i["dataset"], i["classes"], _voltage_extra(i)), i)
    r = r[r.geom_type.isin(["LineString", "MultiLineString"])].to_crs(cfg.CRS_AREA)   # drops stray polygons (power)
    polys = ctx.base[["adm2_code", "geometry"]].to_crs(cfg.CRS_AREA)
    pairs = gpd.sjoin(r[["fclass", "geometry"]], polys, predicate="intersects", how="inner")
    line = pairs.geometry.values
    poly = polys.geometry.values[pairs["index_right"].to_numpy()]
    shapely.prepare(poly)
    inside = shapely.within(line, poly)
    length = np.where(inside, shapely.length(line), 0.0)
    cut = ~inside
    length[cut] = shapely.length(shapely.intersection(line[cut], poly[cut]))
    pairs = pairs.assign(km=length / 1000)
    out = pairs.groupby("adm2_code").km.sum().reindex(ctx.base.adm2_code).fillna(0.0).rename(layer["id"])
    total_in = float(r.length.sum() / 1000)
    by_class = pairs.groupby("fclass").km.sum().sort_values(ascending=False)
    ctx.log(f"  {layer['id']}: field 'fclass', classes {i['classes']}"
            + (f", voltage >= {i['min_voltage']} V" if "min_voltage" in i else "")
            + (", voltage unknown only" if i.get("unknown_voltage") else "")
            + f"; {len(r):,} lines, {total_in:,.0f} km in the extracts, "
            f"{out.sum():,.0f} km inside the districts ({int(cut.sum()):,} line-district pieces cut at borders)")
    ctx.log("     km by class inside districts: " + ", ".join(f"{k} {v:,.0f}" for k, v in by_class.items()))
    return out


def point_count(layer: dict, ctx: Ctx) -> pd.Series:
    i = layer["inputs"]
    p = points(ctx, i["dataset"])
    p = p[p.count_in_merged]
    if i.get("classes"):                                # count_class: a not_given record merged with a known one
        p = p[p["count_class"].isin(i["classes"])]
    if i.get("unit") == "site":                         # each site counted once, in its representative's district
        p = p[p.site_representative.astype(bool)]
    out = p.groupby("adm2_code").size().reindex(ctx.base.adm2_code).fillna(0).astype(int).rename(layer["id"])
    ctx.log(f"  {layer['id']}: {int(out.sum())} points in {int((out > 0).sum())} districts")
    return out


def nearest_point_distance(layer: dict, ctx: Ctx) -> pd.Series:
    p = points(ctx, layer["inputs"]["dataset"])
    p = p[p.count_in_merged][["geometry"]].to_crs(cfg.CRS_DISTANCE)
    d = ctx.base[["adm2_code", "geometry"]].to_crs(cfg.CRS_DISTANCE)
    j = gpd.sjoin_nearest(d, p, distance_col="m")
    out = (j.groupby("adm2_code").m.min() / 1000).reindex(ctx.base.adm2_code).rename(layer["id"])
    ctx.log(f"  {layer['id']}: 0 km for {int((out == 0).sum())} districts, median {out.median():.0f} km, max {out.max():.0f} km")
    return out


def nearest_class_distance(layer: dict, ctx: Ctx) -> pd.Series:
    """km from each district to the nearest feature of the given classes (0 if the feature is inside it)."""
    i = layer["inputs"]
    p = roads(ctx, i["dataset"], i["classes"]).to_crs(cfg.CRS_DISTANCE)[["geometry"]]
    d = ctx.base[["adm2_code", "geometry"]].to_crs(cfg.CRS_DISTANCE)
    j = gpd.sjoin_nearest(d, p, distance_col="m")
    out = (j.groupby("adm2_code").m.min() / 1000).reindex(ctx.base.adm2_code).rename(layer["id"])
    ctx.log(f"  {layer['id']}: {len(p):,} features of classes {i['classes']}; 0 km for {int((out == 0).sum())} districts, "
            f"median {out.median():.0f} km, max {out.max():.0f} km")
    return out


def vector_overlay(layer: dict, ctx: Ctx) -> gpd.GeoDataFrame:
    i = layer["inputs"]
    ds = ctx.ds(i["dataset"])
    if ds["type"].startswith("points"):
        g = points(ctx, i["dataset"]).drop(columns=["count_in_merged"], errors="ignore")
        for c in g.columns:                                     # GeoJSON-safe values
            if c != "geometry" and g[c].dtype == object:
                g[c] = g[c].where(g[c].notna(), None)
        ctx.log(f"  {layer['id']}: {len(g)} points ({g.source.value_counts().to_dict()})")
        return g
    r = _voltage_filter(roads(ctx, i["dataset"], i["classes"], _voltage_extra(i)), i)
    buf = gpd.read_parquet(cfg.RAIL_BUFFERS if i.get("clip_network", "corridor") == "corridor" else cfg.RAIL_BUFFERS_EXISTING)
    zone = buf[buf.radius_km == i["clip_rail_buffer_km"]].to_crs(4326)
    clipped = gpd.clip(r[["fclass", "geometry"]], zone).explode(ignore_index=True)
    clipped = clipped[clipped.geom_type == "LineString"]
    m = clipped.to_crs(cfg.CRS_DISTANCE)
    merged = m.dissolve("fclass").geometry.apply(shapely.line_merge)        # fewer, longer lines per class
    km = float(m.length.sum() / 1000)
    for tol in i["simplify_m"]:
        simp = merged.simplify(tol, preserve_topology=False)
        g = gpd.GeoDataFrame({"fclass": merged.index}, geometry=simp.values, crs=cfg.CRS_DISTANCE).to_crs(4326)
        g["geometry"] = shapely.set_precision(g.geometry.values, 10 ** -cfg.PUBLIC_COORD_DECIMALS)
        g = g.explode(ignore_index=True)                       # as written (see scripts/build_layers.py)
        size = len(json.dumps(g.to_geo_dict(drop_id=True), separators=(",", ":"), ensure_ascii=False).encode()) / 1e6
        if size <= i["max_mb"]:
            break
    hd = max(shapely.hausdorff_distance(a, b) for a, b in zip(merged.values, simp.values))
    ctx.log(f"  {layer['id']}: {len(clipped):,} road pieces, {km:,.0f} km within {i['clip_rail_buffer_km']} km of the "
            f"railway; simplified at {tol} m (Douglas-Peucker), {cfg.PUBLIC_COORD_DECIMALS} decimals -> {size:.2f} MB, "
            f"{len(g):,} features; largest displacement (Hausdorff) {hd:,.0f} m")
    ctx.qa[f"{layer['id']}_simplification"] = {"tolerance_m": tol, "size_mb": round(size, 2), "hausdorff_m": round(hd),
                                                "km_original": round(km)}
    return g


BUILDER_FUNCS = {f.__name__: f for f in (raster_zonal_sum, travel_time_raster_zonal, ratio_of_two_variables,
                                         vector_length_by_class, point_count, nearest_point_distance,
                                         nearest_class_distance, vector_overlay, building_zonal,
                                         processed_district_column)}
assert set(BUILDER_FUNCS) | {L.SURFACE_BUILDER, *L.OVERLAY_BUILDERS} == set(L.BUILDERS)  # surfaces, points, tiles and density PNGs are built by their own scripts


def order(reg: dict) -> list[dict]:
    """Registry order, with ratio layers after the variables they divide."""
    ids = {l["id"] for l in reg["layers"]}
    done, out, todo = set(), [], list(reg["layers"])
    while todo:
        for l in list(todo):
            deps = {v for k, v in l["inputs"].items() if k in ("numerator", "denominator") and v in ids}
            if deps <= done:
                out.append(l); done.add(l["id"]); todo.remove(l)
                break
        else:
            raise ValueError(f"circular or unknown layer dependencies: {[l['id'] for l in todo]}")
    return out


# ------------------------------------------------------------------------------------------------ zone totals
def zone_totals(ctx: Ctx) -> pd.DataFrame:
    """Exact totals of registry variables inside each railway buffer, per district piece (registry zone_totals).
    Rows: adm2_code, network, radius_km, <layer ids> (districts that intersect the buffer only).
    raster_zonal_sum layers: zonal sum over district ∩ buffer, cell centre rule (all_touched=False) as for districts.
    building_zonal (stat: count) layers: the same on the building count rasters (zonal sum = buildings).
    vector_length_by_class layers: line pieces (lines cut at district borders) cut again at the buffer edge, LAEA."""
    import rasterio
    from rasterstats import zonal_stats
    spec = ctx.reg.get("zone_totals") or {}
    lays = [L.by_id(ctx.reg)[i] for i in spec.get("layers", [])]
    base = ctx.base[["adm2_code", "iso3", "geometry"]].reset_index(drop=True)
    zones = []
    for net, fname in spec.get("networks", {}).items():
        z = gpd.read_parquet(cfg.OUT_DIR / f"{fname}.parquet").to_crs(4326)
        zones += [(net, int(r.radius_km), r.geometry) for r in z.itertuples()]
    if not zones or not lays:
        return pd.DataFrame()
    big = shapely.union_all([g for _, _, g in zones])                     # widest extent of all zones
    pieces = {}                                                           # (net, R) -> GeoDataFrame of district pieces
    for net, R, g in zones:
        hit = base[base.intersects(g)]
        pg = shapely.intersection(hit.geometry.values, g)
        keep = ~shapely.is_empty(pg)
        pieces[(net, R)] = gpd.GeoDataFrame({"adm2_code": hit.adm2_code.values[keep], "iso3": hit.iso3.values[keep]},
                                            geometry=pg[keep], crs=4326)
    out = {k: p[["adm2_code"]].assign(network=k[0], radius_km=k[1]).reset_index(drop=True) for k, p in pieces.items()}
    for lay in lays:
        t0 = time.time()
        if lay["builder"] in ("raster_zonal_sum", "building_zonal"):
            ds = ctx.ds(lay["inputs"]["dataset"])
            if lay["builder"] == "raster_zonal_sum":
                paths = ds["paths"]
            else:                                                         # building counts per cell: zonal sum = count
                if lay["inputs"].get("stat") != "count":
                    raise ValueError(f"zone_totals: {lay['id']} needs stat: count")
                paths = {iso3: f"{ds['dir']}/bld_count_{iso3}_100m.tif" for iso3 in ds["countries"]}
            for k, p in pieces.items():
                vals = pd.Series(np.nan, index=p.index)
                for iso3, path in paths.items():
                    sub = p[p.iso3 == iso3]
                    if not len(sub):
                        continue
                    with rasterio.open(_path(path)) as r:
                        st = zonal_stats(list(sub.geometry.to_crs(r.crs)), str(_path(path)), stats=["sum"],
                                         nodata=ds.get("nodata", r.nodata), all_touched=False)
                    vals.loc[sub.index] = [s["sum"] if s["sum"] is not None else 0.0 for s in st]
                out[k][lay["id"]] = vals.fillna(0.0).values
        elif lay["builder"] == "vector_length_by_class":
            i = lay["inputs"]
            r = roads(ctx, i["dataset"], i["classes"])
            r = r[r.intersects(big)].to_crs(cfg.CRS_AREA)
            polys = base.to_crs(cfg.CRS_AREA)
            pr = gpd.sjoin(r[["geometry"]], polys[["adm2_code", "geometry"]], predicate="intersects", how="inner")
            line, poly = pr.geometry.values, polys.geometry.values[pr["index_right"].to_numpy()]
            shapely.prepare(poly)
            inside = shapely.within(line, poly)
            seg = line.copy()
            seg[~inside] = shapely.intersection(line[~inside], poly[~inside])    # road pieces per district
            codes = pr.adm2_code.to_numpy()
            zones_area = {(n, R): g for (n, R), g in zip([(n, R) for n, R, _ in zones],
                          gpd.GeoSeries([g for _, _, g in zones], crs=4326).to_crs(cfg.CRS_AREA).values)}
            for k, p in pieces.items():
                zg = zones_area[k]
                shapely.prepare(zg)
                cand = shapely.intersects(seg, zg)
                s_ = seg[cand]
                w = shapely.within(s_, zg)
                km = np.where(w, shapely.length(s_), 0.0)
                km[~w] = shapely.length(shapely.intersection(s_[~w], zg))
                by = pd.Series(km / 1000, index=codes[cand]).groupby(level=0).sum()
                out[k][lay["id"]] = out[k].adm2_code.map(by).fillna(0.0).values
        else:
            raise ValueError(f"zone_totals: builder {lay['builder']} of {lay['id']} is not supported")
        ctx.log(f"  zone totals {lay['id']}: {len(pieces)} zones ({time.time() - t0:.0f} s)")
    res = pd.concat(out.values(), ignore_index=True).sort_values(["network", "radius_km", "adm2_code"])
    return res.reset_index(drop=True)
