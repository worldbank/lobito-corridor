"""Layer registry (layers/layers.yaml): schema, every entry resolves to data, the app loads every layer,
drafts stay out of data/public/, and no public file contains an e-mail address."""
from __future__ import annotations
import importlib.util, json, re, shutil, tempfile
from pathlib import Path

import pandas as pd
import pytest

from locomotiv import config as cfg, layers as L

ROOT = Path(__file__).resolve().parents[1]
APP = str(ROOT / "app" / "streamlit_app.py")
REG = L.load_registry()
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
DV = L.layers(REG, "district_variable")
OV = L.layers(REG, "overlay")


def _bundle_module():
    spec = importlib.util.spec_from_file_location("build_public_bundle", ROOT / "scripts" / "build_public_bundle.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ---- registry ------------------------------------------------------------------------------------------
def test_registry_schema():
    assert L.validate(REG) == []
    assert tuple(REG["builders"]) == L.BUILDERS                     # the fixed list, documented in the yaml
    assert {l["builder"] for l in REG["layers"]} <= set(L.BUILDERS)
    usgs2021 = {"mines_count_usgs2021", "mines_usgs2021"}           # publishable: USGS 2021 release, public domain
    mines = [l for l in REG["layers"] if (l["id"].startswith("mines") or l["id"] == "nearest_mine_km")
             and l["id"] not in usgs2021]
    assert mines and not any(l["publishable"] for l in mines)        # licences not confirmed
    assert all("not a current register" in l["label"] or l["id"] == "nearest_mine_km" for l in mines)
    assert "alpha" in L.by_id(REG)["population"]["description"].lower()
    assert "R2024B" in L.by_id(REG)["population"]["notes"]


def test_tooltip_fields_validated():
    import copy
    def layer(reg, lid):
        return next(l for l in reg["layers"] if l["id"] == lid)
    ok = copy.deepcopy(REG)
    assert L.validate(ok) == []
    bad = copy.deepcopy(REG)
    layer(bad, "mines_usgs2021")["tooltip_fields"]["commodity"] = 3            # labels must be strings
    assert any("tooltip_fields" in e for e in L.validate(bad))
    bad = copy.deepcopy(REG)
    layer(bad, "population")["tooltip"] = "yes"                                 # must be a boolean
    assert any("tooltip must be" in e for e in L.validate(bad))
    bad = copy.deepcopy(REG)
    layer(bad, "mines_usgs2021")["tooltip"] = True                              # overlays cannot use tooltip
    assert any("district_variable" in e for e in L.validate(bad))


def test_layer_key_validated_on_points_vector_only():
    import copy
    ok = copy.deepcopy(REG)
    assert ok["datasets"]["mines_usgs2021"]["layer"] == "AFR_Mineral_Facilities"
    assert L.validate(ok) == []
    bad = copy.deepcopy(REG)
    bad["datasets"]["mines_usgs2021"]["layer"] = ""                 # must be a non-empty string
    assert L.validate(bad) != []
    bad = copy.deepcopy(REG)
    bad["datasets"]["tmp_polygons"] = {"type": "polygons_vector", "path": "x", "layer": "y"}
    assert any("layer" in e for e in L.validate(bad))              # only points_vector may set it


def test_registry_inputs_exist():
    for name, ds in REG["datasets"].items():
        paths = list((ds.get("paths") or {}).values()) + ([ds["path"]] if "path" in ds else [])
        for p in paths + ds.get("licence_files", []):
            if not (ROOT / p).exists():
                pytest.skip(f"source data not on this machine: {p}")


@pytest.mark.parametrize("layer", DV, ids=[l["id"] for l in DV])
def test_district_variable_resolves(layer):
    f = (cfg.PUBLIC_DIR / L.DISTRICT_PUBLIC) if layer["publishable"] else (cfg.STAGING_DIR / L.DISTRICT_DRAFT)
    if not f.exists():
        pytest.skip(f"{f} not built")
    t = pd.read_csv(f, encoding="utf-8-sig")
    assert layer["id"] in t.columns, f"{layer['id']} missing from {f}"
    assert len(t) == t.adm2_code.nunique() == 661
    assert t[layer["id"]].notna().all() or layer["builder"] == "ratio_of_two_variables"


@pytest.mark.parametrize("layer", OV, ids=[l["id"] for l in OV])
def test_overlay_resolves(layer):
    f = (cfg.PUBLIC_DIR if layer["publishable"] else cfg.STAGING_DIR) / L.overlay_file(layer)
    if not f.exists():
        pytest.skip(f"{f} not built")
    gj = json.loads(f.read_text(encoding="utf-8"))
    assert gj["type"] == "FeatureCollection" and gj["features"]
    if layer["publishable"]:
        assert f.stat().st_size <= layer["inputs"].get("max_mb", 5) * 1e6


# ---- publication ---------------------------------------------------------------------------------------
def test_public_folder_has_no_drafts_and_no_emails():
    pub = [f for f in cfg.PUBLIC_DIR.iterdir() if f.is_file()]
    for f in pub:
        assert not EMAIL.search(f.read_text(encoding="utf-8", errors="ignore")), f.name
    draft_ids = {l["id"] for l in L.layers(REG, publishable=False)}
    names = {f.name for f in pub}
    assert not names & {L.overlay_file(l) for l in L.layers(REG, "overlay", publishable=False)}
    assert L.DISTRICT_DRAFT not in names
    if (cfg.PUBLIC_DIR / L.DISTRICT_PUBLIC).exists():
        cols = set(pd.read_csv(cfg.PUBLIC_DIR / L.DISTRICT_PUBLIC, nrows=1, encoding="utf-8-sig").columns)
        assert not cols & draft_ids, cols & draft_ids


def test_bundle_never_copies_staging(tmp_path):
    """Run the bundle into a temp folder from a temp copy of the pipeline output; nothing from staging appears,
    and the bundle refuses to read from data/staging/ at all."""
    if not cfg.ADM2_LAYERS.exists():
        pytest.skip("run scripts/build_layers.py first")
    bundle = _bundle_module()
    src, out = tmp_path / "processed", tmp_path / "public"
    shutil.copytree(cfg.OUT_DIR, src, ignore=shutil.ignore_patterns("cache", "*.parquet.tmp"))
    bundle.build(src, out, approved_only=True)
    staged = {f.name for f in cfg.STAGING_DIR.iterdir()} if cfg.STAGING_DIR.exists() else set()
    written = {f.name for f in out.iterdir()}
    assert not written & staged, written & staged
    cols = set(pd.read_csv(out / L.DISTRICT_PUBLIC, nrows=1, encoding="utf-8-sig").columns)
    assert cols == {"adm2_code"} | {l["id"] for l in L.layers(REG, "district_variable", publishable=True)}
    with pytest.raises(SystemExit, match="staging"):
        bundle.build(cfg.STAGING_DIR, out, approved_only=True)
    with pytest.raises(SystemExit, match="staging"):
        bundle.build(src, cfg.STAGING_DIR / "x", approved_only=True)
    assert "staging" not in "".join(str(p) for p in bundle.GEO_FILES.values())


# ---- app -----------------------------------------------------------------------------------------------
def _map(monkeypatch, draft: bool):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv(L.DRAFT_ENV, "1" if draft else "0")
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()
    at.sidebar.radio(key="page").set_value("Map")
    at.run()
    assert not at.exception, [e.message for e in at.exception]
    return at


@pytest.mark.parametrize("draft", [False, True])
def test_app_loads_every_layer(monkeypatch, draft):
    at = _map(monkeypatch, draft)
    values = ["funding"] + [l["id"] for l in L.visible_layers(REG, "district_variable", draft)]
    assert len(at.sidebar.radio(key="l_colour").options) == len(values)
    for v in values:
        at.sidebar.radio(key="l_colour").set_value(v)
        for l in L.visible_layers(REG, "overlay", draft):
            at.sidebar.checkbox(key=f"l_ov_{l['id']}").check()
        at.run()
        assert not at.exception, (v, [e.message for e in at.exception])
        spec = json.loads(at.get("deck_gl_json_chart")[0].proto.json)
        ids = [l["id"] for l in spec["layers"]]
        assert ids[-1] == "rail" and ids[:3] == ["districts", "buffer", "selected"]
        assert [i for i in ids if i.startswith("overlay_")] == [f"overlay_{l['id']}" for l in L.visible_layers(REG, "overlay", draft)]
        if v != "funding":
            layer = L.by_id(REG)[v]
            legend = " ".join(m.value for m in at.markdown)
            assert layer["units"] in legend and layer["vintage"] in legend and f"{layer['scale']} colour scale" in legend
            assert layer["label"] in spec["layers"][0]["data"]["features"][0]["properties"]["tip"]


def test_app_hides_drafts_without_env(monkeypatch):
    at = _map(monkeypatch, draft=False)
    keys = {c.key for c in at.sidebar.checkbox}
    for l in L.layers(REG, publishable=False):
        assert f"l_ov_{l['id']}" not in keys
    assert not any(L.DRAFT_BADGE in e.value for e in at.sidebar.error)


def test_app_shows_draft_badge_with_env(monkeypatch):
    at = _map(monkeypatch, draft=True)
    assert any(L.DRAFT_BADGE in e.value for e in at.sidebar.error)
    draft = [l for l in L.layers(REG, "district_variable", publishable=False)][0]
    at.sidebar.radio(key="l_colour").set_value(draft["id"])
    at.run()
    assert any(L.DRAFT_BADGE in e.value for e in at.error)              # badge on the map page too
    assert any(L.DRAFT_BADGE in m.value for m in at.markdown)           # and in the legend
