"""Consolidate every local mining source into one GeoPackage.

Sources (all kept, none dropped):
  usgs2004  USGS Open-File Report 2006-1135 via Data Basin (non-commercial terms)
  csv       'All Mines SSA_469.csv' (source unknown, commodity codes without codebook)
  usgs2021  USGS data release doi:10.5066/P97EQWXP, AFR_Mineral_Facilities (public domain; usgs.gov page marks it CC0 1.0)
  mrds      USGS Mineral Resources Data System, edition 2016-03-15 (use constraints "none"; no updates after 2011),
            only the three target countries

Output: data/processed/mining/mines_consolidated.gpkg (layer "mines").
Exploratory comparison of mine sources; the app uses the registry (layers.yaml), not this file.
Exploration and deposit points of the USGS 2021 release are not operations and are left out.
MRDS records are occurrences and prospects as well as producers; their status is kept as recorded.

Each record gets a shared schema, a class (mine, processing, other, not_given), its country from the
WB ADM0 boundaries, and a ``dup_group`` id when it lies within 3 km of a record from another source,
with the same (or unknown) class and a shared distinctive name word. Duplicates are flagged, not removed.

Run: uv run python scripts/consolidate_mines.py
"""

import re
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
MINING = ROOT / "data" / "geospatial" / "mining"
PATH_2004 = MINING / "Mineral Operations of Africa and the Middle East" / "data" / "commonData\\Data0\\Mines_Africa_MiddleEast.shp"
PATH_CSV = MINING / "All Mines SSA_469.csv"
PATH_2021 = MINING / "usgs_africa_2021" / "Africa_GIS.gdb"
PATH_MRDS = MINING / "usgs_mrds" / "mrds.csv"
PATH_ADM0 = ROOT / "data" / "geospatial" / "admin" / "WB_GAD_ADM0.geojson"
OUT = ROOT / "data" / "processed" / "mining" / "mines_consolidated.gpkg"

TARGET_ISO3 = {"AGO", "COD", "ZMB"}
DUP_KM = 3.0
STOPWORDS = {"mine", "mines", "mining", "plant", "project", "area", "deposit", "deposits", "near", "phase",
             "province", "mill", "smelter", "refinery", "cement", "copper", "cobalt", "gold", "diamond", "diamonds",
             "coal", "the", "and", "west", "east", "north", "south", "field", "fields", "quarry", "quarries"}

CLASS_2004 = {"mine": "mine", "mines": "mine", "quarry": "mine", "quarries": "mine", "offshore mine": "mine",
              "plant": "processing", "brine plant": "processing", "mill": "processing", "rolling mill": "processing",
              "kiln, mill": "processing", "smelter": "processing", "refinery": "processing",
              "smelter, refinery": "processing", "plant, refinery": "processing",
              "well": "other", "oilfield": "other", "gas field": "other", "-": "not_given"}
CLASS_2021 = {"Mines and Quarries": "mine", "Mineral Processing Plants": "processing",
              "Oil and Gas Refineries and (or) Petrochemical Complexes": "processing",
              "Oil and Gas Fields": "other", "Brine": "other"}
CSV_PROCESSING = re.compile(r"(?i)cement|lafarge|plant|smelter|refinery|\bSTL\b")
MRDS_COUNTRIES = {"Angola", "Congo (Kinshasa)", "Zambia"}   # MRDS country names for the three target countries
CLASS_MRDS = {"Producer": "mine", "Past Producer": "mine", "Plant": "processing",
              "Occurrence": "other", "Prospect": "other", "Unknown": "not_given"}


def _tokens(name):
    """Distinctive lower-case words of a site name (length >= 4, not a stopword)."""
    if not isinstance(name, str):
        return set()
    return {w for w in re.findall(r"[a-z]+", name.lower()) if len(w) >= 4 and w not in STOPWORDS}


def load_2004():
    g = gpd.read_file(PATH_2004)
    cls = g["FACILITY"].fillna("-").str.strip().str.lower().map(CLASS_2004).fillna("not_given")
    return gpd.GeoDataFrame({
        "source": "usgs2004", "source_id": g["ID"].astype(str), "name": g["SITE"],
        "source_country": g["COUNTRY"], "commodity": g["COMMODITY"], "class": cls,
        "status": g["STATUS"], "operator": g["COMPANY"], "reference_year": 2004,
        "licence_group": "usgs2004_noncommercial",
    }, geometry=g.geometry, crs=g.crs)


def load_csv():
    df = pd.read_csv(PATH_CSV, encoding="utf-8-sig")
    names = df["MINE_NAME"].fillna("")
    cls = np.where(names.str.contains(CSV_PROCESSING), "processing", "mine")
    return gpd.GeoDataFrame({
        "source": "csv", "source_id": df["Mine_ID"].astype(str), "name": df["MINE_NAME"],
        "source_country": df["COUNTRY_ID"].astype(str), "commodity": df["COMMODITY"].astype(str), "class": cls,
        "status": None, "operator": df["MINE_OPERA"], "reference_year": None,
        "licence_group": "unknown",
    }, geometry=gpd.points_from_xy(df["LONG_X"], df["LAT_Y"]), crs="EPSG:4326")


def load_2021():
    """USGS 2021, one point per facility (same merge and source_id as layer_build.points, from the registry)."""
    from locomotiv import layers as L
    from locomotiv.layer_build import collapse_facilities
    ds = L.load_registry()["datasets"]["mines_usgs2021"]
    g = gpd.read_file(PATH_2021, layer=ds["layer"])[ds["keep_fields"] + ["geometry"]].to_crs(4326)
    for col, vals in (ds.get("placeholders") or {}).items():
        g[col] = g[col].where(~g[col].isin(vals), None)
    g = collapse_facilities(g, ds)
    cls = g[ds["classify"]["field"]].str.strip().map(CLASS_2021).fillna("not_given")
    return gpd.GeoDataFrame({
        "source": "usgs2021", "source_id": g["source_id"], "name": g[ds["name_field"]],
        "source_country": g["Country"], "commodity": g[ds["commodity_field"]], "class": cls,
        "status": g["LocOpStat"], "operator": g["OperateNam"], "reference_year": g["DsgAttr06"],
        "licence_group": "usgs2021_stated_public_domain",
    }, geometry=g.geometry, crs="EPSG:4326")


def load_mrds():
    df = pd.read_csv(PATH_MRDS, low_memory=False)
    df = df[df["country"].isin(MRDS_COUNTRIES) & df["latitude"].notna() & df["longitude"].notna()]
    cls = df["dev_stat"].map(CLASS_MRDS).fillna("not_given")
    return gpd.GeoDataFrame({
        "source": "mrds", "source_id": df["dep_id"].astype(str), "name": df["site_name"],
        "source_country": df["country"], "commodity": df["commod1"], "class": cls,
        "status": df["dev_stat"], "operator": None, "reference_year": None,
        "licence_group": "usgs_mrds_no_constraints",
    }, geometry=gpd.points_from_xy(df["longitude"], df["latitude"]), crs="EPSG:4326")


def flag_duplicates(gdf):
    """Union-find over cross-source pairs within DUP_KM sharing a distinctive name word and a compatible class."""
    xy = np.radians(np.column_stack([gdf.geometry.y, gdf.geometry.x]))
    n = len(gdf)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    lat1, lon1 = xy[:, None, 0], xy[:, None, 1]
    lat2, lon2 = xy[None, :, 0], xy[None, :, 1]
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    dist_km = 2 * 6371.0 * np.arcsin(np.sqrt(a))
    src = gdf["source"].to_numpy()
    cls = gdf["class"].to_numpy()
    toks = [_tokens(x) for x in gdf["name"]]
    for i, j in zip(*np.where(np.triu(dist_km <= DUP_KM, k=1))):
        if src[i] == src[j] or not (cls[i] == cls[j] or "not_given" in (cls[i], cls[j])):
            continue
        if toks[i] & toks[j]:
            parent[find(i)] = find(j)
    roots = np.array([find(i) for i in range(n)])
    counts = pd.Series(roots).value_counts()
    group = pd.Series(roots).where(pd.Series(roots).map(counts) > 1)
    codes = {r: k + 1 for k, r in enumerate(sorted(group.dropna().unique()))}
    gdf["dup_group"] = [codes.get(r) if pd.notna(r) else None for r in group]
    return gdf


def main():
    parts = [load_2004(), load_csv(), load_2021(), load_mrds()]
    gdf = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs="EPSG:4326")
    # source_id is not unique in the USGS 2021 release (same FeatureUID on several facilities), so number rows within each source.
    seq = gdf.groupby(["source", "source_id"]).cumcount()
    gdf["record_id"] = gdf["source"] + ":" + gdf["source_id"].astype(str) + "#" + seq.astype(str)

    adm0 = gpd.read_file(PATH_ADM0)
    adm0 = adm0.rename(columns=lambda c: c.lstrip("\ufeff"))[["NAM_0", "ISO_A3", "geometry"]]
    for col in ["NAM_0", "ISO_A3"]:
        adm0[col] = adm0[col].astype(str).str.lstrip("\ufeff")
    joined = gpd.sjoin(gdf, adm0, how="left", predicate="within").drop(columns="index_right")
    joined = joined[~joined["record_id"].duplicated(keep="first")]
    # Coastal points sit just outside the generalised ADM0 polygons; assign them to the nearest country within ~0.1 degree.
    missing = joined["NAM_0"].isna()
    if missing.any():
        near = gpd.sjoin_nearest(joined.loc[missing, ["record_id", "geometry"]].to_crs(3857),
                                 adm0.to_crs(3857), how="left", max_distance=11_000)
        near = near[~near["record_id"].duplicated(keep="first")].set_index("record_id")
        ids = joined.loc[missing, "record_id"]
        joined.loc[missing, "NAM_0"] = ids.map(near["NAM_0"]).values
        joined.loc[missing, "ISO_A3"] = ids.map(near["ISO_A3"]).values
    joined = joined.rename(columns={"NAM_0": "country", "ISO_A3": "iso3"})
    joined["in_target"] = joined["iso3"].isin(TARGET_ISO3)

    joined = flag_duplicates(joined.reset_index(drop=True))
    joined["reference_year"] = pd.to_numeric(joined["reference_year"], errors="coerce").astype("Int64")
    cols = ["record_id", "source", "source_id", "name", "country", "iso3", "in_target", "source_country",
            "commodity", "class", "status", "operator", "reference_year", "licence_group", "dup_group", "geometry"]
    out = joined[cols]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        OUT.unlink()
    out.to_file(OUT, layer="mines", driver="GPKG")

    print(f"wrote {len(out)} records to {OUT.relative_to(ROOT)}")
    print(out.groupby("source").size().to_string())
    print("class x source:\n" + out.pivot_table(index="class", columns="source", values="record_id",
                                                aggfunc="count", fill_value=0).to_string())
    print(f"possible duplicate groups: {out['dup_group'].nunique()} ({out['dup_group'].notna().sum()} records)")


if __name__ == "__main__":
    main()
