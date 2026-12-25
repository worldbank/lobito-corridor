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


def pick_colour(at, key: str, theme: str):
    """Colour options are grouped by theme: choose the theme first, then the option."""
    at.sidebar.radio(key="l_theme").set_value(theme)
    at.run()
    at.sidebar.radio(key="l_colour").set_value(key)
    at.run()


def corridor_scenario(layers):
    """The app's default network is 'corridor', which shows only the with_proposed travel-time scenario."""
    return [l for l in layers if (l.get("inputs") or {}).get("scenario") in (None, "with_proposed")]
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
    removed = {"mines_count", "mines_count_usgs2004", "mines_count_csv", "processing_plants_count",
               "mining_sites_count", "nearest_mine_km", "mines"}
    assert not removed & {l["id"] for l in REG["layers"]}           # draft mine layers removed (raw files kept)
    mines = [l for l in REG["layers"] if l["id"].startswith("mines")]
    assert {l["id"] for l in mines} == {"mines_count_usgs2021", "mines_usgs2021"}
    assert all(l["publishable"] for l in mines)
    assert all("not a current mining register" in l["description"].lower() for l in mines)
    assert "alpha" in L.by_id(REG)["population"]["description"].lower()
    assert "R2024B" in L.by_id(REG)["population"]["notes"]


def test_publishable_layers_use_no_unconfirmed_licence():
    for l in L.layers(REG, publishable=True):
        ds = (l.get("inputs") or {}).get("dataset")
        if ds is None:
            continue
        licence = REG["datasets"][ds].get("licence", "").lower()
        assert "non-commercial" not in licence and "unknown" not in licence, (l["id"], ds)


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


def test_palette_validated():
    import copy
    bad = copy.deepcopy(REG)
    next(l for l in bad["layers"] if l["id"] == "population")["palette"] = "Rainbow"
    assert any("palette" in e for e in L.validate(bad))
    bad = copy.deepcopy(REG)
    next(l for l in bad["layers"] if l["id"] == "mines_usgs2021")["palette"] = "Blues"   # overlays have no palette
    assert any("palette" in e for e in L.validate(bad))


def test_station_flags_validated():
    import copy
    assert L.validate(copy.deepcopy(REG)) == []
    bad = copy.deepcopy(REG)
    bad["datasets"]["rail_stations"]["keep_outside"] = "yes"                    # must be a boolean on points_vector
    assert any("keep_outside" in e for e in L.validate(bad))
    bad = copy.deepcopy(REG)
    next(l for l in bad["layers"] if l["id"] == "rail_stations")["style"]["draw_above_rail"] = "yes"
    assert any("draw_above_rail" in e for e in L.validate(bad))
    bad = copy.deepcopy(REG)
    next(l for l in bad["layers"] if l["id"] == "population")["style"] = {"draw_above_rail": True}   # overlays only
    assert any("draw_above_rail" in e for e in L.validate(bad))


def test_station_symbol_style_validated():
    import copy
    def station_style(reg):
        return next(l for l in reg["layers"] if l["id"] == "rail_stations")["style"]
    bad = copy.deepcopy(REG)
    station_style(bad)["point_line_color"] = [300, 0, 0]                 # channel out of range
    assert any("point_line_color" in e for e in L.validate(bad))
    bad = copy.deepcopy(REG)
    station_style(bad)["color_by"] = {"field": "Status", "colors": {"Proposed": [230, 120, 0, 255]}}  # no default
    assert any("color_by" in e for e in L.validate(bad))


def test_station_overlay_ids_unique_and_kept_outside_districts():
    gj = json.loads((cfg.PUBLIC_DIR / "overlay_rail_stations.geojson").read_text(encoding="utf-8"))
    props = [f["properties"] for f in gj["features"]]
    ids = [p["source_id"] for p in props]
    assert len(ids) == len(set(ids))
    assert any(p.get("adm2_code") is None for p in props)          # keep_outside: points outside every district stay
    inside = next(p for p in props if p.get("adm2_code"))
    dist = pd.read_csv(cfg.PUBLIC_DIR / "adm2_layers.csv", dtype={"adm2_code": str})
    assert float(dist.loc[dist.adm2_code == inside["adm2_code"], "nearest_station_km"].iloc[0]) == 0


def test_app_palettes_match_registry():
    import ast
    tree = ast.parse(Path(APP).read_text())
    table = next(n.value for n in tree.body
                 if isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "PALETTES" for t in n.targets))
    assert set(ast.literal_eval(table)) == set(L.PALETTES)


def test_population_legend_uses_orrd(monkeypatch):
    at = _map(monkeypatch, draft=False)
    pick_colour(at, "population", "People")
    assert not at.exception, [e.message for e in at.exception]
    html = " ".join(m.value for m in at.markdown)
    assert "rgb(254,240,217)" in html and "rgb(179,0,0)" in html   # OrRd light and dark ends
    assert "rgb(247,251,255)" not in html                           # Blues light end not used for population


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


def test_vector_single_dataset_validated():
    import copy
    ok = copy.deepcopy(REG)
    assert ok["datasets"]["power_lines"]["type"] == "vector_single"
    assert L.validate(ok) == []
    bad = copy.deepcopy(REG)
    bad["datasets"]["power_lines"]["paths"] = {"AGO": "x"}          # one file, not per-country paths
    assert any("vector_single" in e for e in L.validate(bad))
    bad = copy.deepcopy(REG)
    del bad["datasets"]["power_substations"]["class_field"]
    assert any("class_field" in e for e in L.validate(bad))


def test_voltage_rules_select_lines(tmp_path):
    import geopandas as gpd
    from shapely.geometry import LineString, box
    from locomotiv.layer_build import Ctx, vector_length_by_class
    lines = gpd.GeoDataFrame(
        {"id": ["a", "b", "c", "d"], "class": ["power_line", "power_line", "power_line", "minor_line"],
         "voltage_v": [220000.0, 33000.0, None, 66000.0]},
        geometry=[LineString([(0.1, 0.5), (0.9, 0.5)]), LineString([(0.1, 0.2), (0.9, 0.2)]),
                  LineString([(0.1, 0.8), (0.9, 0.8)]), LineString([(0.1, 0.35), (0.9, 0.35)])], crs=4326)
    path = tmp_path / "lines.gpkg"
    lines.to_file(path, driver="GPKG")
    reg = {"datasets": {"lines": {"type": "vector_single", "path": str(path), "id_field": "id", "class_field": "class"}}}
    ctx = Ctx(reg=reg, base=gpd.GeoDataFrame({"adm2_code": ["X1"]}, geometry=[box(0, 0, 1, 1)], crs=4326))
    inputs = {"dataset": "lines", "classes": ["power_line", "minor_line"], "voltage_field": "voltage_v"}
    high = vector_length_by_class({"id": "hv", "inputs": {**inputs, "min_voltage": 66000}}, ctx)["X1"]
    unknown = vector_length_by_class({"id": "unk", "inputs": {**inputs, "unknown_voltage": True}}, ctx)["X1"]
    one_line_km = 0.8 * 111.3                                   # 0.8 degrees of longitude, approximately
    assert high == pytest.approx(2 * one_line_km, rel=0.02)     # 220 kV and 66 kV kept; 33 kV dropped
    assert unknown == pytest.approx(one_line_km, rel=0.02)      # only the untagged line


def test_facilities_key_validated():
    import copy
    bad = copy.deepcopy(REG)
    del bad["datasets"]["mines_usgs2021"]["facilities"]["status_field"]
    assert any("facilities" in e for e in L.validate(bad))


def test_facility_merge_gives_unique_stable_ids():
    import geopandas as gpd
    from locomotiv.layer_build import collapse_facilities
    ds = {"id_field": "FeatureUID", "name_field": "FeatureNam", "commodity_field": "DsgAttr02",
          "facilities": {"type_field": "FeatureTyp", "operator_field": "OperateNam", "status_field": "LocOpStat"}}
    rows = [  # (uid, name, type, commodity, operator, status, lat, lon)
        ("U1", "Mine A", "Mines and Quarries", "Copper", "Op X", "Active", -12.0, 27.0),
        ("U1", "Mine A", "Mines and Quarries", "Cobalt", "Op X", "Active", -12.0, 27.0),   # same facility, 2nd commodity
        ("U1", "Mine A", "Mines and Quarries", "Copper", "Op X", "Active", -12.0, 27.0),   # exact duplicate
        ("U1", "Mine A", "Mines and Quarries", "Copper", "Op X", "Active", -11.0, 26.0),   # same name, other site
        ("U1", "Mine A", "Mineral Processing Plants", "Copper", "Op X", "Active", -12.0, 27.0),  # same site, other type
        ("U2", "Plant B", "Mineral Processing Plants", "Zinc", None, "Active", -12.5, 27.5),
    ]
    df = pd.DataFrame(rows, columns=["FeatureUID", "FeatureNam", "FeatureTyp", "DsgAttr02",
                                     "OperateNam", "LocOpStat", "lat", "lon"])
    g = gpd.GeoDataFrame(df.drop(columns=["lat", "lon"]),
                         geometry=gpd.points_from_xy(df["lon"], df["lat"]), crs=4326)
    out = collapse_facilities(g, ds, log=lambda *_: None)
    assert len(out) == 4                                           # 6 rows: 1 exact duplicate, 1 merge
    assert out["source_id"].is_unique                              # same site, two types: two ids
    assert set(out["DsgAttr02"]) == {"Copper, Cobalt", "Copper", "Zinc"}
    shuffled = collapse_facilities(g.sample(frac=1, random_state=1).reset_index(drop=True), ds, log=lambda *_: None)
    assert sorted(shuffled["source_id"]) == sorted(out["source_id"])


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
    # Travel-time means are NaN where no population can reach a station (e.g. Cabinda, cut off by the
    # no-border-crossing rule, so its share unreachable is 1.0).
    allowed_nan = (layer["builder"] == "ratio_of_two_variables"
                   or layer["builder"] == "travel_time_raster_zonal" and layer["inputs"].get("stat") == "mean_min"
                   or layer["id"].endswith("_down_mbps"))          # Ookla speeds are blank below 20 tests
    assert t[layer["id"]].notna().all() or allowed_nan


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


SURFACE_BUILDERS = (L.SURFACE_BUILDER, "density_image")


@pytest.mark.parametrize("draft", [False, True])
def test_app_loads_every_layer(monkeypatch, draft):
    at = _map(monkeypatch, draft)
    layers = corridor_scenario(L.visible_layers(REG, "district_variable", draft))
    values = {"funding": "Funding", "gap_ratio": "Funding", **{L.colour_key(l): l["theme"] for l in layers}}
    overlays = corridor_scenario(L.visible_layers(REG, "overlay", draft))
    for v, theme in values.items():
        pick_colour(at, v, theme)
        for l in overlays:
            at.sidebar.checkbox(key=f"l_ov_{l['id']}").check()
        at.run()
        assert not at.exception, (v, [e.message for e in at.exception])
        spec = json.loads(at.get("deck_gl_json_chart")[0].proto.json)
        ids = [l["id"] for l in spec["layers"]]
        surf = [i for i in ids if i.startswith(("overlay_travel_time_surface", "overlay_building_density"))]
        n = len(surf)
        if surf:   # districts fill, surface bitmaps, district outlines, then buffer and selected
            assert ids[:1 + n] == ["districts"] + surf and ids[1 + n:3 + n] == ["district_outlines", "buffer"]
            assert ids[3 + n] == "selected"
        else:
            assert ids[:3] == ["districts", "buffer", "selected"]
        above = [l["id"] for l in overlays if l.get("style", {}).get("draw_above_rail")]
        below = [l["id"] for l in overlays if l["id"] not in above and l["builder"] not in SURFACE_BUILDERS]
        assert [i for i in ids if i.startswith("overlay_") and i not in surf] == [f"overlay_{i}" for i in below + above]
        assert ids[ids.index("rail") + 1:] == [f"overlay_{i}" for i in above]
        legend = " ".join(m.value for m in at.markdown)
        if v == "gap_ratio":
            assert "Funding gap ratio" in legend and "indicative: equal split of funding over districts" in legend
        elif v != "funding":
            layer = next(l for l in corridor_scenario(L.visible_layers(REG, "district_variable", draft))
                         if L.colour_key(l) == v)
            assert layer["units"] in legend and layer["vintage"] in legend and f"{layer['scale']} colour scale" in legend
            assert layer["label"] in spec["layers"][0]["data"]["features"][0]["properties"]["tip_body"]


def test_app_hides_drafts_without_env(monkeypatch):
    at = _map(monkeypatch, draft=False)
    keys = {c.key for c in at.sidebar.checkbox}
    for l in L.layers(REG, publishable=False):
        assert f"l_ov_{l['id']}" not in keys
    assert not any(L.DRAFT_BADGE in e.value for e in at.sidebar.error)


def test_app_shows_draft_badge_with_env(monkeypatch, tmp_path):
    """No draft layer lives in the registry: inject one for this test only, with its own staging folder."""
    st = pytest.importorskip("streamlit")
    draft_layer = {**L.by_id(REG)["population"], "id": "test_draft_var", "label": "Test draft variable",
                   "inputs": {}, "tooltip": False, "publishable": False, "default_visible": False}
    reg = {**REG, "layers": [*REG["layers"], draft_layer]}
    codes = pd.read_csv(cfg.PUBLIC_DIR / "adm2_layers.csv", encoding="utf-8-sig")["adm2_code"]
    pd.DataFrame({"adm2_code": codes, "test_draft_var": range(len(codes))}).to_csv(
        tmp_path / "adm2_layers_draft.csv", index=False, encoding="utf-8-sig")
    monkeypatch.setattr(L, "load_registry", lambda *a, **k: reg)
    monkeypatch.setattr(cfg, "STAGING_DIR", tmp_path)
    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = _map(monkeypatch, draft=True)
        assert any(L.DRAFT_BADGE in e.value for e in at.sidebar.error)
        pick_colour(at, "test_draft_var", "People")
        assert any(L.DRAFT_BADGE in e.value for e in at.error)          # badge on the map page too
        assert any(L.DRAFT_BADGE in m.value for m in at.markdown)       # and in the legend
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_travel_time_surfaces_exist_and_fall_inside_study_countries():
    adm0 = json.loads((ROOT / "data/geospatial/admin/WB_GAD_ADM0_LOBITO.geojson").read_text(encoding="utf-8"))
    xs, ys = [], []
    for f in adm0["features"]:
        stack = [f["geometry"]["coordinates"]]
        while stack:
            c = stack.pop()
            if isinstance(c[0], (int, float)):
                xs.append(c[0]); ys.append(c[1])
            else:
                stack.extend(c)
    west, south, east, north = min(xs), min(ys), max(xs), max(ys)
    surfaces = [l for l in L.layers(REG, "overlay") if l["builder"] == L.SURFACE_BUILDER]
    assert len(surfaces) == 2
    for l in surfaces:
        png, meta_name = L.surface_files(l)
        assert (ROOT / "data/public/overlays" / png).exists()
        meta = json.loads((ROOT / "data/public/overlays" / meta_name).read_text(encoding="utf-8"))
        w, s, e, n = meta["bounds_lonlat"]
        assert west - 0.5 <= w < e <= east + 0.5 and south - 0.5 <= s < n <= north + 0.5, l["id"]
