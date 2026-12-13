"""Run with:  python -m pytest -q   (or: python tests/test_pipeline.py)
Regression test: the Aug-2026 snapshot must keep reproducing the colleague's dashboard numbers."""
import pandas as pd
from locomotiv import config as cfg, extract, validate
from locomotiv.pipeline import run

RAW = cfg.MANUAL_KOBO_CSV
SNAP = cfg.SNAPSHOT_IDS_CSV


def test_snapshot_reproduces_dashboard():
    raw = extract.load_manual_csv(RAW)
    snap = pd.read_csv(SNAP, dtype=str)["_id"].tolist()
    _, gold = run(raw, snap)
    res = validate.run(gold)
    assert res["pass"].all(), res[~res["pass"]].to_string()


def test_full_export_has_unique_ids_and_flags_new_records():
    raw = extract.load_manual_csv(RAW)
    out, _ = run(raw)
    act = out["dim_activity"]
    assert act.activity_id.is_unique and len(act) == 82
    assert {"869929462", "887027345"} <= set(out["dq_activities_needing_review"].activity_id)


if __name__ == "__main__":
    test_snapshot_reproduces_dashboard(); test_full_export_has_unique_ids_and_flags_new_records(); print("ok")
