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


def test_newer_data_label_keeps_expected_values():
    """Full export vs the snapshot: failing checks that pass on the snapshot's IDs get the NEWER label;
    `pass` and the expected (dashboard) values are unchanged."""
    raw = extract.load_manual_csv(RAW)
    snap = pd.read_csv(SNAP, dtype=str)["_id"].tolist()
    _, gold = run(raw)
    _, gold_snap = run(raw, snap)
    plain, labelled = validate.run(gold), validate.run(gold, gold_snap)
    pd.testing.assert_frame_equal(plain[["check", "dashboard", "pipeline", "pass"]],
                                  labelled[["check", "dashboard", "pipeline", "pass"]])
    newer = labelled.note == validate.NEWER
    assert newer.any() and not (newer & labelled["pass"]).any()
    assert (labelled.loc[newer, "pipeline_snapshot_ids"] != labelled.loc[newer, "pipeline"]).all()


if __name__ == "__main__":
    test_snapshot_reproduces_dashboard(); test_full_export_has_unique_ids_and_flags_new_records()
    test_newer_data_label_keeps_expected_values(); print("ok")
