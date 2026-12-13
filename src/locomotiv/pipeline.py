"""Raw KoBo DataFrame -> every output table (used by run_pipeline.py and the tests)."""
from __future__ import annotations
import pandas as pd
from . import config as cfg, clean, tables, adm2


def run(raw: pd.DataFrame, snapshot_ids=None):
    overrides = pd.read_csv(cfg.OVERRIDES_CSV, dtype=str)
    t2s = pd.read_csv(cfg.TYPE_TO_SECTOR_CSV)
    ref = adm2.load_adm2_lookup(cfg.ADM2_SOURCE_GEOJSON)
    types_all = clean.selected_choices(raw, cfg.PROJECT_TYPE_PREFIX)
    act = clean.build_activities(raw, overrides, t2s, types_all)
    act = clean.filter_activities(act, cfg.INCLUDE_VALIDATION, snapshot_ids)
    bridges = clean.build_bridges(raw, act)
    gold = tables.build_gold(act)
    adm2_tbl, adm2_link, adm2_dq = adm2.allocate_adm2(
        act, bridges["bridge_activity_province"], bridges["bridge_activity_municipality"], ref)
    out = {"dim_activity": act, **bridges, **gold,
           "gold_adm2_funding_EXPERIMENTAL": adm2_tbl,
           "link_activity_adm2_EXPERIMENTAL": adm2_link,
           "dq_unmatched_geography": adm2_dq,
           "dq_activities_needing_review": act.loc[act.needs_review,
               ["activity_id", "project_name", "country", "sector", "funding_group",
                "intervention_type", "funding_total_usd", "review_flags"]]}
    return out, gold
