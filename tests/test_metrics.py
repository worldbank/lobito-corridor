"""The metric layer must reproduce the gold tables (and therefore the dashboard) and filter correctly.

Self-contained: builds the 80-activity Aug-2026 snapshot into a temporary directory (same CSV
write/read round trip as run_pipeline.py) instead of reading data/processed/."""
import atexit, shutil, tempfile
from pathlib import Path
import pandas as pd
from locomotiv import config as cfg, extract, io_utils
from locomotiv.metrics import MetricEngine
from locomotiv.pipeline import run


def _build_snapshot_outputs() -> Path:
    d = Path(tempfile.mkdtemp(prefix="locomotiv_test_"))
    atexit.register(shutil.rmtree, d, ignore_errors=True)
    raw = extract.load_manual_csv(cfg.MANUAL_KOBO_CSV)
    snap = pd.read_csv(cfg.SNAPSHOT_IDS_CSV, dtype=str)["_id"].tolist()
    out, _ = run(raw, snap)
    io_utils.write_tables(out, d)
    return d


PROC = _build_snapshot_outputs()
q = MetricEngine.from_dir(PROC)


def gold(name):
    return pd.read_csv(PROC / f"{name}.csv", encoding="utf-8-sig")


def test_kpis_match_dashboard():
    r = q.query(["mapped_activities", "activities_under_implementation", "activities_approved",
                 "activities_preparation", "activities_pre_concept", "total_funding_usd",
                 "activities_on_track", "activities_not_started", "activities_delayed"]).iloc[0]
    assert (r.mapped_activities, r.activities_under_implementation, r.activities_approved,
            r.activities_preparation, r.activities_pre_concept) == (80, 45, 18, 14, 3)
    assert (r.activities_on_track, r.activities_not_started, r.activities_delayed) == (52, 23, 5)
    assert round(r.total_funding_usd / 1e9, 1) == 10.2


def test_breakdowns_equal_gold_tables():
    for by, gname in [("country", "gold_funding_by_country"), ("sector", "gold_funding_by_sector"),
                      ("stage", "gold_pipeline_maturity"), ("intervention_type", "gold_funding_by_intervention")]:
        a = q.query(["total_funding_usd"], by=[by]).set_index(by).total_funding_usd
        b = gold(gname).set_index(by).funding_usd
        pd.testing.assert_series_equal(a.sort_index(), b.sort_index(), check_names=False, check_dtype=False)


def test_annual_investment_uses_corridor_funding():
    a = q.query(["corridor_funding_usd"], by=["start_year"], start_to="2028-09-07").set_index("start_year").corridor_funding_usd
    b = gold("gold_annual_investment").set_index("start_year").total
    pd.testing.assert_series_equal(a.sort_index(), b.sort_index(), check_names=False, check_dtype=False)


def test_multi_province_filter_counts_each_activity_once():
    provs = ["Benguela", "Huambo", "Bié"]
    r = q.query(["mapped_activities", "total_funding_usd"], filters={"province": provs}).iloc[0]
    act = pd.read_csv(PROC / "dim_activity.csv", dtype={"activity_id": str})
    br = pd.read_csv(PROC / "bridge_activity_province.csv", dtype={"activity_id": str})
    ids = set(br[br.province_clean.isin(provs)].activity_id)
    assert r.mapped_activities == len(ids)
    assert abs(r.total_funding_usd - act[act.activity_id.isin(ids)].funding_total_usd.sum()) < 1


def test_filters_combine():
    r = q.query(["mapped_activities"], filters={"country": ["Angola"], "sector": ["Energy"]}).iloc[0, 0]
    act = pd.read_csv(PROC / "dim_activity.csv")
    assert r == ((act.country == "Angola") & (act.sector == "Energy")).sum()


def test_unknown_names_are_rejected():
    for bad in (lambda: q.query(["mapped_activities"], by=["country; DROP TABLE dim_activity"]),
                lambda: q.query(["nope"])):
        try:
            bad()
        except KeyError:
            continue
        raise AssertionError("expected KeyError")


def test_every_metric_has_sql_dax_label():
    for k, m in q.metrics.items():
        assert m.get("dax") and m.get("sql") and m.get("label"), k


if __name__ == "__main__":   # works without pytest
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
