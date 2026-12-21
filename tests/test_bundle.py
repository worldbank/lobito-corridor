"""Public bundle: the validation-status summary and the published district layer.

Self-contained: builds the 80-activity Aug-2026 snapshot into a temp directory, then the bundle with
--approved-only into another temp directory. Needs the geography files from scripts/build_adm2_base.py."""
import importlib.util, json, shutil, tempfile
from pathlib import Path

import pandas as pd
import pytest

from locomotiv import config as cfg, extract, io_utils
from locomotiv.formatting import fmt_usd
from locomotiv.metrics import MetricEngine
from locomotiv.pipeline import run

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_public_bundle", ROOT / "scripts" / "build_public_bundle.py")
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)

if not all(p.exists() for p in bundle.GEO_FILES.values()):
    pytest.skip("geography files missing (run scripts/build_adm2_base.py)", allow_module_level=True)


@pytest.fixture(scope="module")
def dirs():
    tmp = Path(tempfile.mkdtemp(prefix="locomotiv_bundle_"))
    src, out = tmp / "processed", tmp / "public"
    raw = extract.load_manual_csv(cfg.MANUAL_KOBO_CSV)
    snap = pd.read_csv(cfg.SNAPSHOT_IDS_CSV, dtype=str)["_id"].tolist()
    tables, _ = run(raw, snap)
    io_utils.write_tables(tables, src)
    bundle.build(src, out, approved_only=True)
    yield src, out
    shutil.rmtree(tmp, ignore_errors=True)


def read(p):
    return pd.read_csv(p, dtype={"activity_id": str}, encoding="utf-8-sig")


def test_summary_counts_all_submissions_with_aggregates_only(dirs):
    src, out = dirs
    full, pub = read(src / "dim_activity.csv"), read(out / "dim_activity.csv")
    s = read(out / "summary_validation_status.csv")
    assert list(s.columns) == bundle.SUMMARY_COLS                      # no ids, names or other activity details
    assert sorted(s.validation_status) == sorted(bundle.SUMMARY_STATUSES) == ["Approved", "Not set"]   # decided
    by = s.set_index("validation_status")
    assert by.activities["Approved"] == len(pub) == 74                 # counted BEFORE --approved-only
    status = full.validation_status.fillna("Not set")
    for st_ in bundle.SUMMARY_STATUSES:
        grp = full[status == st_]
        assert by.activities[st_] == len(grp)
        assert abs(by.total_funding_usd[st_] - grp.funding_total_usd.sum()) < 1
        assert abs(by.corridor_funding_usd[st_] - grp.funding_corridor_usd.sum()) < 1


def test_awaiting_validation_metrics(dirs):
    src, out = dirs
    full = read(src / "dim_activity.csv")
    not_set = full[full.validation_status.fillna("Not set") == "Not set"]
    q = MetricEngine.from_dir(out)
    r = q.query(["activities_awaiting_validation", "funding_awaiting_validation_usd"]).iloc[0]
    assert r.activities_awaiting_validation == len(not_set) == 3        # On Hold / Not Approved not counted
    assert abs(r.funding_awaiting_validation_usd - not_set.funding_total_usd.sum()) < 1
    # without the bundle-only table (pipeline output) the metric explains itself instead of failing obscurely
    with pytest.raises(ValueError, match="summary_validation_status"):
        MetricEngine.from_dir(src).query(["activities_awaiting_validation"])


def test_district_layer_has_no_area_share_properties(dirs):
    _, out = dirs
    gj = json.loads((out / "adm2_base.geojson").read_text(encoding="utf-8"))
    props = set().union(*(f["properties"] for f in gj["features"]))
    assert not any(p.startswith("share_area_within_") for p in props)
    assert {"adm2_code", "adm2_name", "adm1_name", "country", "dist_to_rail_km", "dist_to_rail_existing_km"} <= props
    assert len(gj["features"]) == 661
    src_gj = json.loads(cfg.ADM2_PUBLIC_GEOJSON.read_text(encoding="utf-8"))
    assert [f["geometry"] for f in gj["features"]] == [f["geometry"] for f in src_gj["features"]]   # geometry untouched


def test_app_sidebar_shows_awaiting_line():
    """The live data/public/ bundle: sidebar line equals the metric layer's numbers."""
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    if not (cfg.PUBLIC_DIR / "summary_validation_status.csv").exists():
        pytest.skip("data/public has no summary_validation_status.csv yet")
    q = MetricEngine.from_dir(cfg.PUBLIC_DIR)
    r = q.query(["activities_awaiting_validation", "funding_awaiting_validation_usd"]).iloc[0]
    n = int(r.activities_awaiting_validation)
    want = f"{n} {'activity' if n == 1 else 'activities'} ({fmt_usd(r.funding_awaiting_validation_usd)}) awaiting validation, not shown"
    at = AppTest.from_file(str(ROOT / "app" / "streamlit_app.py"), default_timeout=120)
    at.run()
    assert not at.exception
    captions = [c.value for c in at.sidebar.caption]
    assert want in captions, captions
    # unfiltered by design: a filter does not change it
    at.multiselect(key="f_country").set_value(["Zambia"])
    at.run()
    assert want in [c.value for c in at.sidebar.caption]


# ---- MANIFEST.json ---------------------------------------------------------------------------------------
def test_manifest_lists_every_written_file_with_hash(dirs):
    import hashlib
    _, out = dirs
    m = json.loads((out / bundle.MANIFEST).read_text(encoding="utf-8"))
    names = [e["file"] for e in m["files"]]
    assert names == sorted(names) and len(names) == len(set(names))
    on_disk = sorted(p.name for p in out.iterdir() if p.is_file() and p.name != bundle.MANIFEST)
    assert names == on_disk                                  # fresh folder: everything is listed, nothing extra
    for e in m["files"]:
        b = (out / e["file"]).read_bytes()
        assert e["bytes"] == len(b) and e["sha256"] == hashlib.sha256(b).hexdigest()
    assert bundle.check_manifest(out) == []
    assert bundle.unlisted_files(out) == []


def test_manifest_layer_ids_match_registry(dirs):
    from locomotiv import layers as L
    _, out = dirs
    reg = L.load_registry()
    by_file = {e["file"]: e["layer_ids"] for e in json.loads((out / bundle.MANIFEST).read_text())["files"]}
    pub_dv = [l["id"] for l in L.layers(reg, "district_variable", publishable=True)]
    if L.DISTRICT_PUBLIC in by_file:
        assert by_file[L.DISTRICT_PUBLIC] == [c for c in read(out / L.DISTRICT_PUBLIC).columns if c != "adm2_code"]
        assert set(by_file[L.DISTRICT_PUBLIC]) <= set(pub_dv)
    drafts = {l["id"] for l in reg["layers"] if not l["publishable"]}
    assert not drafts & {i for ids in by_file.values() for i in ids}
    assert by_file["dim_activity.csv"] == []


def test_unlisted_files_are_warned_not_deleted(dirs, capsys):
    src, out = dirs
    tmp = Path(tempfile.mkdtemp(prefix="locomotiv_manifest_"))
    try:
        shutil.copytree(out, tmp / "public")
        stray = tmp / "public" / "adm2_reference.csv"
        stray.write_text("adm2_code\nX\n", encoding="utf-8")
        r = bundle.build(src, tmp / "public", approved_only=True)
        assert r["unlisted"] == ["adm2_reference.csv"]
        assert stray.exists()                                       # warning only: never deleted
        assert "adm2_reference.csv" in capsys.readouterr().out
        (tmp / "public" / "dim_activity.csv").write_text("changed", encoding="utf-8")
        assert bundle.check_manifest(tmp / "public") == ["dim_activity.csv: changed since the bundle was built"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
