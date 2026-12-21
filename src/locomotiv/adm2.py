"""EXPERIMENTAL: allocate activity funding to ADM2 units for the map.

Method (documented so it can be challenged):
  1. An activity's units = ADM2 units whose name matches a selected municipality/territory;
     if none matched, all ADM2 units inside its selected provinces (ADM1).
     The set of ADM2 units is config.ADM2_UNIVERSE: "all" (every district of AGO/COD/ZMB, adm2_base) or
     "corridor140" (the colleague's fixed layer - old behaviour). The allocation never depends on a radius:
     distance to the railway only filters the result afterwards (see metrics.yaml).
  2. The activity's corridor funding is split EQUALLY across its units; each unit also gets
     1 'activity_count' per activity touching it (and a fractional count that sums to 1).
Limitations: equal split is a convention, not evidence of where money is spent; selections that match no
unit of the chosen universe are dropped and reported in dq_unmatched_geography.
This does NOT reproduce the colleague's FUNDING_1/FUNDING_2 layer (see README, 'Known gaps').
"""
from __future__ import annotations
import json, re, unicodedata
from pathlib import Path
import pandas as pd
from . import config as cfg


def load_adm2_lookup(universe: str | None = None) -> pd.DataFrame:
    """ADM2 lookup for allocate_adm2: at least adm1_name, adm2_name, adm2_code (+ country, codes, lat/lon,
    and for "all" the railway variables). universe defaults to config.ADM2_UNIVERSE."""
    universe = universe or cfg.ADM2_UNIVERSE
    if universe == "all":
        return load_adm2_base_attributes()
    if universe == "corridor140":
        return load_corridor140_lookup()
    raise ValueError(f"ADM2_UNIVERSE must be 'all' or 'corridor140', not {universe!r}")


def load_adm2_base_attributes() -> pd.DataFrame:
    """Non-geometry columns of adm2_base.parquet (plain pandas/pyarrow - no geo extra needed once built)."""
    if not cfg.ADM2_BASE.exists():
        try:
            from . import geo
        except ImportError as e:
            raise RuntimeError(f"{cfg.ADM2_BASE} is missing and the geo extra is not installed: "
                               "run `uv sync --extra geo` then `uv run python scripts/build_adm2_base.py`") from e
        base, bufs, _ = geo.build_adm2_base()
        geo.write_outputs(base, bufs)
    import pyarrow.parquet as pq
    cols = [c for c in pq.read_schema(cfg.ADM2_BASE).names if c != "geometry"]
    return pd.read_parquet(cfg.ADM2_BASE, columns=cols)


def load_corridor140_lookup(path: str | Path = cfg.ADM2_SOURCE_GEOJSON, fields: dict = cfg.ADM2_FIELDS) -> pd.DataFrame:
    """ADM2 lookup (country, adm1_name, adm1_code, adm2_name, adm2_code, lat, lon) from the
    boundary file's feature attributes - one row per feature, in file order."""
    with open(path, encoding="utf-8") as f:
        feats = json.load(f)["features"]
    missing = {v for v in fields.values() if v not in feats[0]["properties"]}
    if missing:
        raise KeyError(f"{path} lacks properties {sorted(missing)}")
    ref = pd.DataFrame([{k: ft["properties"][v] for k, v in fields.items()} for ft in feats])
    if ref.adm2_code.duplicated().any():
        raise ValueError(f"Duplicate adm2_code in {path}")
    return ref


def load_place_aliases(path: str | Path = cfg.PLACE_ALIASES_CSV) -> dict[tuple[str, str], list[str]]:
    """{(normalised form value, country): [adm2_code, ...]} from rows with status == 'approved' only."""
    if not Path(path).exists():
        return {}
    a = pd.read_csv(path, dtype=str).fillna("")
    a = a[a.status.str.strip().str.lower() == "approved"]
    out: dict[tuple[str, str], list[str]] = {}
    for r in a.itertuples():
        out.setdefault((_k(r.form_value), r.country.strip()), []).append(r.adm2_code.strip())
    return out


def _k(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z]", "", s)


def allocate_adm2(activities: pd.DataFrame, prov: pd.DataFrame, mun: pd.DataFrame,
                  ref: pd.DataFrame, amount_col: str = "funding_corridor_usd", aliases: dict | None = None,
                  strict_aliases: bool = True):
    """aliases: approved place aliases (load_place_aliases); used only when the name itself matches nothing.
    strict_aliases: an approved alias pointing to a code missing from `ref` is an error (typo) - turn off for
    the 140-unit universe, where codes outside the corridor layer are legitimately absent."""
    aliases = aliases or {}
    unknown = {c for codes in aliases.values() for c in codes} - set(ref.adm2_code)
    if unknown and strict_aliases:
        raise ValueError(f"approved place aliases point to adm2_code(s) not in the ADM2 lookup: {sorted(unknown)}")
    ctry = activities.set_index("activity_id")["country"]
    ref = ref.copy()
    ref["k1"] = ref.adm1_name.map(_k)
    ref["k2"] = ref.adm2_name.map(_k)
    amt = activities.set_index("activity_id")[amount_col]
    rows, unmatched = [], []
    for aid in activities.activity_id:
        units = set()
        for m in mun.loc[mun.activity_id == aid, "municipality"]:
            u = ref.loc[ref.k2 == _k(m), "adm2_code"]
            if not len(u) and (_k(m), ctry[aid]) in aliases:
                u = ref.loc[ref.adm2_code.isin(aliases[(_k(m), ctry[aid])]), "adm2_code"]
            (units.update(u) if len(u) else unmatched.append((aid, "municipality", m)))
        if not units:
            for p in prov.loc[prov.activity_id == aid, "province_clean"]:
                u = ref.loc[ref.k1 == _k(p), "adm2_code"]
                (units.update(u) if len(u) else unmatched.append((aid, "province", p)))
        for u in sorted(units):           # sorted: set order of strings changes between runs
            rows.append((aid, u, amt[aid] / len(units), 1 / len(units)))
    link = pd.DataFrame(rows, columns=["activity_id", "adm2_code", "funding_alloc_usd", "activity_share"])
    link = link.merge(activities[["activity_id", "country", "sector", "stage", "status",
                                  "intervention_type", "funding_group"]], on="activity_id")
    agg = (link.groupby("adm2_code")
           .agg(funding_alloc_usd=("funding_alloc_usd", "sum"),
                activities_touching=("activity_id", "nunique"),
                activity_share=("activity_share", "sum")).reset_index())
    out = ref.drop(columns=["k1", "k2"]).merge(agg, on="adm2_code", how="left").fillna(
        {"funding_alloc_usd": 0, "activities_touching": 0, "activity_share": 0})
    dq = pd.DataFrame(unmatched, columns=["activity_id", "level", "selected_value"]).drop_duplicates()
    return out, link, dq


def with_place_labels(ref: pd.DataFrame, prov: pd.DataFrame) -> pd.DataFrame:
    """Add the dashboard's spelling of each district's country and province, so the sidebar's country / province
    filters and group-bys can select districts (district-grain metrics in metrics.yaml):
    country_label  = config.COUNTRY_SHORT of the WB country name (Angola, DRC, Zambia)
    province_label = the province_clean value of the activity data that matches the ADM1 name (same matching as
                     allocate_adm2: accents, case and punctuation ignored), else the ADM1 name itself."""
    out = ref.copy()
    out["country_label"] = out.country.map(cfg.COUNTRY_SHORT).fillna(out.country)
    spell = {}
    for v in sorted(prov.province_clean.dropna().unique()):
        spell.setdefault(_k(v), v)
    out["province_label"] = [spell.get(_k(n), n) for n in out.adm1_name]
    return out

def rail_share_long(ref: pd.DataFrame) -> pd.DataFrame:
    """share_area_within_{R}km[_existing] columns -> (adm2_code, network, radius_km, share_area_pct).
    Empty (same columns) when the lookup has no railway variables (ADM2_UNIVERSE = "corridor140")."""
    rows = []
    for c in ref.columns:
        m = re.fullmatch(r"share_area_within_(\d+)km(_existing)?", c)
        if m:
            rows.append(pd.DataFrame({"adm2_code": ref.adm2_code, "network": "existing" if m.group(2) else "corridor",
                                      "radius_km": int(m.group(1)), "share_area_pct": ref[c]}))
    cols = ["adm2_code", "network", "radius_km", "share_area_pct"]
    return pd.concat(rows, ignore_index=True)[cols] if rows else pd.DataFrame(columns=cols)
