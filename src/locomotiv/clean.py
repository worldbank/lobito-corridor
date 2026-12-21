"""Raw KoBo export -> tidy activity table + bridge tables for multi-select questions."""
from __future__ import annotations
import re
import pandas as pd
from . import config as cfg
from .config import C

_SUFFIX = re.compile(r"\.\d+$")

CHOICE_ALIASES = {  # same body spelled two ways in the form
    "DEF - U.S. International Development Finance Corporation (United States)":
        "DFC - U.S. International Development Finance Corporation (United States)",
    "BDEAC - Developement Bank of Central African States ( Central Africa/CEMAC)":
        "BDEAC - Development Bank of Central African States ( Central Africa/CEMAC)",
}


def selected_choices(raw: pd.DataFrame, prefix: str) -> pd.DataFrame:
    """Long table (activity_id, choice) from a select_multiple expanded into 0/1 columns.

    The export repeats choice columns when the same list is reused in several branches
    (e.g. 'Province/Bié', 'Province/Bié.1', 'Province/Bié.2'); suffixes are stripped and
    duplicates removed, so a choice counts once per activity.
    """
    pre = prefix + "/"
    cols = [c for c in raw.columns if c.startswith(pre)]
    out = []
    for c in cols:
        name = _SUFFIX.sub("", c[len(pre):]).strip()
        name = CHOICE_ALIASES.get(name, name)
        hit = raw.loc[raw[c].astype(str).str.strip() == "1", C["id"]]
        out.append(pd.DataFrame({"activity_id": hit.values, "choice": name}))
    if not out:
        return pd.DataFrame(columns=["activity_id", "choice"])
    return pd.concat(out, ignore_index=True).drop_duplicates()


def _coalesce(df: pd.DataFrame, cols: list[str]) -> pd.Series:
    s = pd.Series([pd.NA] * len(df), index=df.index, dtype="object")
    for c in cols:
        if c in df.columns:
            v = df[c].replace(r"^\s*$", pd.NA, regex=True)
            s = s.fillna(v)
    return s


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype(str).str.replace(",", "").str.strip(), errors="coerce")


def _default_funding_group(org: str) -> str:
    o = (org or "").lower()
    if "world bank" in o:
        return "WBG - World Bank Group"
    if "european commission" in o:
        return "European Commission"
    return "Other Financiers"


def build_activities(raw: pd.DataFrame, overrides: pd.DataFrame, type_to_sector: pd.DataFrame,
                     types_long: pd.DataFrame) -> pd.DataFrame:
    df = raw.copy()
    df[C["id"]] = df[C["id"]].astype(str).str.strip()
    if df[C["id"]].duplicated().any():
        raise ValueError("Duplicate _id in raw export")

    a = pd.DataFrame({"activity_id": df[C["id"]]})
    a["uuid"] = df[C["uuid"]]
    a["submitted_at"] = pd.to_datetime(df[C["submitted"]], errors="coerce")
    a["validation_status"] = df[C["validation"]].fillna("Not set")
    a["organization"] = df[C["org"]]
    a["country"] = df[C["country"]].map(cfg.COUNTRY_SHORT).fillna(df[C["country"]])
    a["country_full"] = a["country"].map(cfg.COUNTRY_FULL).fillna(a["country"])
    a["scope"] = df[C["scope"]]
    a["project_name_raw"] = _coalesce(df, C["name_cols"])
    a["project_code"] = df[C["project_id"]]
    a["intervention_raw"] = df[C["intervention"]]
    a["intervention_other_text"] = df[C["intervention_other"]]
    a["lead_agency"] = df[C["lead_agency"]]
    a["stage"] = df[C["stage"]]
    a["status"] = df[C["status"]]
    a["start_date"] = pd.to_datetime(df[C["start"]], errors="coerce")
    a["end_date"] = pd.to_datetime(df[C["end"]], errors="coerce")
    a["start_year"] = a["start_date"].dt.year
    a["end_year"] = a["end_date"].dt.year
    a["funding_total_usd"] = _num(df[C["funding_total"]])
    a["funding_corridor_usd"] = _num(df[C["funding_corridor"]])
    a["cofinanciers_text"] = df[C["cofinancier"]]
    a["comments"] = df[C["comments"]]

    # ---- manual classification layer (data/manual-inputs/activity_overrides.csv) -----------------
    ov = overrides.copy()
    ov = ov.apply(lambda c: c.str.strip() if pd.api.types.is_string_dtype(c) else c)  # source workbook has 'European Commission ' (trailing space)
    ov["_id"] = ov["_id"].astype(str)
    a = a.merge(ov.drop(columns=["source"], errors="ignore").rename(columns={"_id": "activity_id"}),
                on="activity_id", how="left")

    flags = {i: [] for i in a.activity_id}

    # sector
    t = types_long.groupby("activity_id")["choice"].agg(lambda x: sorted(set(x)))
    a["project_types"] = a.activity_id.map(t).map(lambda l: "; ".join(l) if isinstance(l, list) else None)
    a["n_project_types"] = a.activity_id.map(t).map(lambda l: len(l) if isinstance(l, list) else 0)
    tmap = dict(zip(type_to_sector.project_type, type_to_sector.default_sector))
    def default_sector(aid):
        l = t.get(aid, [])
        if len(l) == 1 and l[0] in tmap:
            return tmap[l[0]]
        return "Unclassified"
    miss = a["sector"].isna()
    a.loc[miss, "sector"] = a.loc[miss, "activity_id"].map(default_sector)
    for aid in a.loc[miss, "activity_id"]:
        flags[aid].append("sector assigned by default rule - needs review")

    # funding group
    miss = a["funding_group"].isna()
    a.loc[miss, "funding_group"] = a.loc[miss, "organization"].map(_default_funding_group)
    for aid in a.loc[miss, "activity_id"]:
        flags[aid].append("funding group assigned by default rule - needs review")

    # intervention type ('Other' in the form is recoded by hand from the free-text description)
    miss = a["intervention_type"].isna()
    a.loc[miss, "intervention_type"] = a.loc[miss, "intervention_raw"]
    for aid in a.loc[miss & (a["intervention_raw"] == "Other"), "activity_id"]:
        flags[aid].append("intervention is 'Other' and not recoded - needs review")

    a["lead_agency_simplified"] = a["lead_agency_simplified"].fillna(
        a["lead_agency"].where(a["lead_agency"].isin(["World Bank Group", "Government"]), "Other"))
    a["lead_agency_simplified"] = a["lead_agency_simplified"].replace({"Goverment": "Government"})

    a["project_name"] = a["project_display"].fillna(a["project_name_raw"])
    a = a.drop(columns=["project_display"])

    # basic data-quality flags
    for aid in a.loc[a.funding_total_usd.isna(), "activity_id"]:
        flags[aid].append("missing total funding")
    for aid in a.loc[a.start_date.isna(), "activity_id"]:
        flags[aid].append("missing start date")
    for aid in a.loc[a.end_date < a.start_date, "activity_id"]:
        flags[aid].append("end date before start date")
    for aid in a.loc[a.funding_corridor_usd > a.funding_total_usd, "activity_id"]:
        flags[aid].append("corridor funding exceeds total funding")
    for aid in a.loc[a.validation_status.isin(["Not Approved", "On Hold"]), "activity_id"]:
        flags[aid].append("KoBo validation status: not approved / on hold")

    a["review_flags"] = a.activity_id.map(lambda i: " | ".join(flags[i]) or None)
    a["needs_review"] = a["review_flags"].notna()
    return a


def filter_activities(a: pd.DataFrame, include_validation=None, snapshot_ids=None) -> pd.DataFrame:
    if snapshot_ids is not None:
        a = a[a.activity_id.isin(set(snapshot_ids))]
    if include_validation is not None:
        a = a[a.validation_status.isin(include_validation)]
    return a.reset_index(drop=True)


def build_bridges(raw: pd.DataFrame, activities: pd.DataFrame) -> dict[str, pd.DataFrame]:
    keep = set(activities.activity_id)
    def sel(prefix, col):
        d = selected_choices(raw, prefix)
        d = d[d.activity_id.isin(keep)].rename(columns={"choice": col})
        return d.merge(activities[["activity_id", "country"]], on="activity_id", how="left")
    prov = sel(cfg.PROVINCE_PREFIX, "province")
    prov["province_clean"] = prov.province.replace(cfg.PROVINCE_ALIASES)
    return {
        "bridge_activity_province": prov,
        "bridge_activity_municipality": sel(cfg.MUNICIPALITY_PREFIX, "municipality"),
        "bridge_activity_project_type": sel(cfg.PROJECT_TYPE_PREFIX, "project_type"),
        "bridge_activity_cofinancier": sel(cfg.COFINANCIER_PREFIX, "cofinancier"),
    }
