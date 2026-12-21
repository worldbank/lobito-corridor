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


def test_funding_within_radius():
    link = pd.read_csv(PROC / "link_activity_adm2.csv", dtype={"activity_id": str})
    dim = pd.read_csv(PROC / "dim_adm2.csv")
    act = pd.read_csv(PROC / "dim_activity.csv", dtype={"activity_id": str})
    m = "corridor_funding_within_radius_usd"
    def direct(r, ids=None):
        l = link.merge(dim[["adm2_code", "dist_to_rail_km"]], on="adm2_code")
        l = l[l.dist_to_rail_km <= r]
        return l[l.activity_id.isin(ids)].funding_alloc_usd.sum() if ids is not None else l.funding_alloc_usd.sum()
    got = {r: q.query([m], metric_params={"radius_km": r}).iloc[0, 0] for r in (0, 50, 100, 200, 1e9)}
    for r, v in got.items():
        assert abs(v - direct(r)) < 1, (r, v, direct(r))
    assert got[0] <= got[50] <= got[100] <= got[200] <= got[1e9]
    assert abs(got[1e9] - link.funding_alloc_usd.sum()) < 1                      # radius never changes the allocation
    assert abs(q.query([m]).iloc[0, 0] - got[100]) < 1                            # yaml default = 100 km
    # select-parameter and filter-parameter binding order, plus a group-by
    r = q.query([m, "mapped_activities"], by=["country"], filters={"sector": ["Energy"]},
                metric_params={"radius_km": 50}).set_index("country")
    for c, row in r.iterrows():
        ids = set(act[(act.country == c) & (act.sector == "Energy")].activity_id)
        assert abs(row[m] - direct(50, ids)) < 1 and row.mapped_activities == len(ids)
    try:
        q.query([m], metric_params={"radius": 5})
    except KeyError:
        pass
    else:
        raise AssertionError("unknown metric parameter must be rejected")


def test_radius_rules_and_networks():
    link = pd.read_csv(PROC / "link_activity_adm2.csv", dtype={"activity_id": str})
    dim = pd.read_csv(PROC / "dim_adm2.csv")
    m = "corridor_funding_within_radius_usd"
    for net, s in (("corridor", ""), ("existing", "_existing")):
        for rule, r in (("polygon", 75), ("centroid", 120), ("area_share", 100)):
            if rule == "polygon":
                sel = dim[f"dist_to_rail{s}_km"] <= r
            elif rule == "centroid":
                sel = dim[f"dist_centroid_to_rail{s}_km"] <= r
            else:
                sel = dim[f"share_area_within_{r}km{s}"] >= 50
            want = link[link.adm2_code.isin(dim.adm2_code[sel])].funding_alloc_usd.sum()
            got = q.query([m], metric_params={"radius_km": r, "rule": rule, "network": net}).iloc[0, 0]
            assert abs(got - want) < 1, (net, rule, got, want)
    for bad in ({"rule": "nearest"}, {"network": "all"}, {"rule": "area_share", "radius_km": 60}):   # 60 is not on the precomputed ladder (25..300 step 25)
        try:
            q.query([m], metric_params=bad)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {bad}")


def test_radius_metric_refuses_corridor140():
    old = cfg.ADM2_UNIVERSE
    try:
        cfg.ADM2_UNIVERSE = "corridor140"
        d = Path(tempfile.mkdtemp(prefix="locomotiv_test140_"))
        atexit.register(shutil.rmtree, d, ignore_errors=True)
        raw = extract.load_manual_csv(cfg.MANUAL_KOBO_CSV)
        out, _ = run(raw, pd.read_csv(cfg.SNAPSHOT_IDS_CSV, dtype=str)["_id"].tolist())
        io_utils.write_tables(out, d)
    finally:
        cfg.ADM2_UNIVERSE = old
    q140 = MetricEngine.from_dir(d)
    assert q140.query(["mapped_activities"]).iloc[0, 0] == 80          # everything else still works
    try:
        q140.query(["corridor_funding_within_radius_usd"])
    except ValueError as e:
        assert "corridor140" in str(e) and "ADM2_UNIVERSE" in str(e), e
    else:
        raise AssertionError("radius metric must refuse the corridor140 universe")


if __name__ == "__main__":   # works without pytest
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
