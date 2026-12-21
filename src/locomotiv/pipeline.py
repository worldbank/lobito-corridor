"""Raw KoBo DataFrame -> every output table (used by run_pipeline.py and the tests)."""
from __future__ import annotations
import pandas as pd
from . import config as cfg, clean, tables, adm2


def run(raw: pd.DataFrame, snapshot_ids=None):
    overrides = pd.read_csv(cfg.OVERRIDES_CSV, dtype=str)
    t2s = pd.read_csv(cfg.TYPE_TO_SECTOR_CSV)
    ref = adm2.load_adm2_lookup()          # config.ADM2_UNIVERSE
    types_all = clean.selected_choices(raw, cfg.PROJECT_TYPE_PREFIX)
    act = clean.build_activities(raw, overrides, t2s, types_all)
    act = clean.filter_activities(act, cfg.INCLUDE_VALIDATION, snapshot_ids)
    bridges = clean.build_bridges(raw, act)
    gold = tables.build_gold(act)
    adm2_tbl, adm2_link, adm2_dq = adm2.allocate_adm2(
        act, bridges["bridge_activity_province"], bridges["bridge_activity_municipality"], ref,
        aliases=adm2.load_place_aliases(), strict_aliases=cfg.ADM2_UNIVERSE == "all")
    out = {"dim_activity": act, **bridges, **gold,
           "gold_adm2_funding_EXPERIMENTAL": adm2_tbl,
           "link_activity_adm2_EXPERIMENTAL": adm2_link,
           "link_activity_adm2": adm2_link[["activity_id", "adm2_code", "funding_alloc_usd", "activity_share"]],
           "dim_adm2": adm2.with_place_labels(ref, bridges["bridge_activity_province"]),
           "adm2_rail_share": adm2.rail_share_long(ref),
           "dq_unmatched_geography": adm2_dq,
           "dq_activities_needing_review": act.loc[act.needs_review,
               ["activity_id", "project_name", "country", "sector", "funding_group",
                "intervention_type", "funding_total_usd", "review_flags"]]}
    return out, gold
