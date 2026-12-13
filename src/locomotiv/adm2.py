"""EXPERIMENTAL: allocate activity funding to ADM2 units for the map.

Method (documented so it can be challenged):
  1. An activity's units = ADM2 units whose name matches a selected municipality/territory;
     if none matched, all corridor ADM2 units inside its selected provinces (ADM1).
  2. The activity's corridor funding is split EQUALLY across its units; each unit also gets
     1 'activity_count' per activity touching it (and a fractional count that sums to 1).
Limitations: equal split is a convention, not evidence of where money is spent; selections outside
the 140 corridor ADM2 units (e.g. Kinshasa, Lusaka) are dropped and reported in dq_unmatched_geography.
This does NOT reproduce the colleague's FUNDING_1/FUNDING_2 layer (see README, 'Known gaps').
"""
from __future__ import annotations
import json, re, unicodedata
from pathlib import Path
import pandas as pd
from . import config as cfg


def load_adm2_lookup(path: str | Path = cfg.ADM2_SOURCE_GEOJSON, fields: dict = cfg.ADM2_FIELDS) -> pd.DataFrame:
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


def _k(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z]", "", s)


def allocate_adm2(activities: pd.DataFrame, prov: pd.DataFrame, mun: pd.DataFrame,
                  ref: pd.DataFrame, amount_col: str = "funding_corridor_usd"):
    ref = ref.copy()
    ref["k1"] = ref.adm1_name.map(_k)
    ref["k2"] = ref.adm2_name.map(_k)
    amt = activities.set_index("activity_id")[amount_col]
    rows, unmatched = [], []
    for aid in activities.activity_id:
        units = set()
        for m in mun.loc[mun.activity_id == aid, "municipality"]:
            u = ref.loc[ref.k2 == _k(m), "adm2_code"]
            (units.update(u) if len(u) else unmatched.append((aid, "municipality", m)))
        if not units:
            for p in prov.loc[prov.activity_id == aid, "province_clean"]:
                u = ref.loc[ref.k1 == _k(p), "adm2_code"]
                (units.update(u) if len(u) else unmatched.append((aid, "province", p)))
        for u in units:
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
