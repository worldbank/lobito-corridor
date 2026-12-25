"""Dashboard smoke tests (streamlit.testing.AppTest). Needs the `app` extra and a built data/public/.

    uv run pytest tests/test_app.py
"""
from __future__ import annotations
import json
from pathlib import Path

import pandas as pd
import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from locomotiv import config as cfg, layers as L  # noqa: E402
from locomotiv.formatting import fmt_value  # noqa: E402
from locomotiv.metrics import MetricEngine  # noqa: E402

REG = L.load_registry()


def corridor_scenario(layers):
    """The app's default network is 'corridor', which shows only the with_proposed travel-time scenario."""
    return [l for l in layers if (l.get("inputs") or {}).get("scenario") in (None, "with_proposed")]


def pick_colour(at, key: str, theme: str):
    """Colour options are grouped by theme: choose the theme first, then the option."""
    at.sidebar.radio(key="l_theme").set_value(theme)
    at.run()
    at.sidebar.radio(key="l_colour").set_value(key)
    at.run()

APP = str(Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py")
PAGES = ["Overview", "Funding", "Sector", "Activities", "Map", "Key Actions"]
KPIS = [("Mapped activities", "mapped_activities"), ("Under implementation", "activities_under_implementation"),
        ("Approved", "activities_approved"), ("Preparation", "activities_preparation"),
        ("Pre-concept", "activities_pre_concept"), ("Total allocated funding", "total_funding_usd")]

if not (cfg.PUBLIC_DIR / "dim_activity.csv").exists():
    pytest.skip("data/public not built (run scripts/build_public_bundle.py --approved-only)", allow_module_level=True)


def run(page="Overview", **widgets) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()
    at.sidebar.radio(key="page").set_value(page)
    for key, value in widgets.items():
        at.multiselect(key=key).set_value(value) if key.startswith("f_") else None
    at.run()
    assert not at.exception, [e.message for e in at.exception]
    return at


@pytest.mark.parametrize("page", PAGES)
def test_page_loads(page):
    at = run(page)
    assert at.header[0].value.startswith(page.split()[0])
    if page != "Key Actions":
        assert any(e.label == "How these numbers are defined" for e in at.expander)


def test_map_controls():
    at = run("Map")
    for radius in sorted(cfg.RAIL_BUFFER_KM):
        for rule in ("polygon", "centroid", "area_share"):
            for network in ("corridor", "existing"):
                at.select_slider(key="m_radius").set_value(radius)
                at.radio(key="m_rule").set_value(rule)
                at.radio(key="m_network").set_value(network)
                at.run()
                assert not at.exception, (radius, rule, network, [e.message for e in at.exception])


def _deck_layers(at):
    return json.loads(at.get("deck_gl_json_chart")[0].proto.json)["layers"]


def test_map_tooltip_is_html_and_surface_image_is_literal():
    at = run("Map")
    at.sidebar.checkbox(key="l_ov_travel_time_surface_with_proposed").check()
    at.run()
    assert not at.exception, [e.message for e in at.exception]
    tooltip = json.loads(at.get("deck_gl_json_chart")[0].proto.tooltip)
    assert "html" in tooltip and "text" not in tooltip
    assert tooltip["html"] == "<b>{tip_title}</b><div style='white-space:pre-line'>{tip_body}</div>"
    feats = next(l for l in _deck_layers(at) if l["id"] == "districts")["data"]["features"]
    for f in feats:
        assert set(f["properties"]) >= {"tip_title", "tip_body"}
        assert all(v == "" or ("<" not in v and "&" not in v) for v in (f["properties"]["tip_title"],
                                                                         f["properties"]["tip_body"]))
    bitmaps = [l for l in _deck_layers(at) if l.get("@@type") == "BitmapLayer"]
    assert bitmaps, "travel-time surface overlay should be drawn"
    for layer in bitmaps:
        img = layer["image"]  # static URL when app/static has the PNG, data URI fallback otherwise
        assert img.startswith("app/static/") or img.startswith("data:image/png;base64,"), img[:30]
        assert layer.get("pickable") is False


def test_colour_is_radio_not_selectbox():
    at = run("Map")
    assert not any(s.key == "l_colour" for s in at.sidebar.selectbox)
    themes = list(at.sidebar.radio(key="l_theme").options)
    assert {"Funding", "People", "Access", "Infrastructure", "Activity"} <= set(themes)
    assert set(themes) <= {"Funding", "People", "Access", "Infrastructure", "Risk", "Activity"}
    seen = []
    for t in themes:
        at.sidebar.radio(key="l_theme").set_value(t)
        at.run()
        seen += list(at.sidebar.radio(key="l_colour").options)
    dvars = corridor_scenario(L.layers(REG, "district_variable", publishable=True))
    assert len(seen) == 2 + len(dvars)
    assert "Allocated corridor funding" in seen and "Funding gap ratio" in seen
    at.sidebar.radio(key="l_theme").set_value("Access")
    at.run()
    assert at.sidebar.radio(key="l_colour").options[0] == L.by_id(REG)["pop_share_lcstation_2h_with_proposed"]["label"]
    pick_colour(at, "population", "People")
    assert not at.exception
    assert any(s.value == "Colour districts by" for s in at.sidebar.subheader)
    assert any(s.value == "Overlays" for s in at.sidebar.subheader)


def test_colour_choice_survives_railway_switch_and_travel_tooltip():
    at = run("Map")
    pick_colour(at, "tt_lcstation_min", "Access")

    at.run()
    assert not at.exception, [e.message for e in at.exception]
    assert at.sidebar.radio(key="l_colour").value == "tt_lcstation_min"    # same base id, other scenario
    districts = next(l for l in _deck_layers(at) if l["id"] == "districts")
    tips = [f["properties"]["tip_body"] for f in districts["data"]["features"]]
    assert any("No corridor station reachable within the country" in t for t in tips)   # Cabinda
    assert any(" days" in t for t in tips)                              # minutes over 1,440 shown in days
    at = run("Map")
    districts = next(l for l in _deck_layers(at) if l["id"] == "districts")
    tip = next(f["properties"]["tip_body"] for f in districts["data"]["features"]
               if f["properties"]["tip_title"] == "Kitwe")
    by_id = L.by_id(REG)
    for layer_id in ("population", "population_density", "mines_count_usgs2021"):
        assert by_id[layer_id]["label"] in tip, layer_id
    assert "Activities (by municipality named in KoBo): " in tip
    assert "In selected region:" in tip and "Distance to rail:" in tip


def test_mine_points_have_friendly_tooltip_and_sit_above_districts():
    at = run("Map")
    at.sidebar.checkbox(key="l_ov_mines_usgs2021").check()
    at.run()
    ids = [l["id"] for l in _deck_layers(at)]
    assert ids.index("districts") < ids.index("overlay_mines_usgs2021") < ids.index("rail")
    props = next(l for l in _deck_layers(at) if l["id"] == "overlay_mines_usgs2021")["data"]["features"][0]["properties"]
    assert props["tip_title"] and "FeatureUID" not in props["tip_body"] and "LocOpStat" not in props["tip_body"]
    assert "Class:" in props["tip_body"] or "Commodity:" in props["tip_body"]


def test_station_symbols_stroked_and_coloured_by_status():
    at = run("Map")
    layer = next(l for l in _deck_layers(at) if l["id"] == "overlay_rail_stations")
    assert layer["stroked"] is True and layer["getLineColor"] == [20, 20, 20, 255]
    fill = {}
    for f in layer["data"]["features"]:
        for status in ("Existing", "Proposed"):
            if f"Status: {status}" in f["properties"]["tip_body"]:
                fill.setdefault(status, f["properties"]["fill"])
    assert fill == {"Existing": [255, 255, 255, 255], "Proposed": [230, 120, 0, 255]}


def test_station_overlay_draws_above_rail_with_name_tooltip():
    at = run("Map")
    layers = _deck_layers(at)
    ids = [l["id"] for l in layers]
    assert ids.index("rail") < ids.index("overlay_rail_stations")
    feats = next(l for l in layers if l["id"] == "overlay_rail_stations")["data"]["features"]
    tips = [f["properties"]["tip_title"] for f in feats]
    name = next(f["properties"]["name"] for f in json.loads(
        (cfg.PUBLIC_DIR / "overlay_rail_stations.geojson").read_text(encoding="utf-8"))["features"]
        if (f["properties"].get("name") or "").strip())
    assert name in tips
    assert "(no name)" in tips                                      # blank names get a fallback label


@pytest.mark.parametrize("filters", [
    {},
    {"country": ["Angola"]},
    {"country": ["Zambia"], "sector": None},          # sector filled in below from the data
    {"province": None},                                # two provinces: multi-province activities count once
])
def test_overview_matches_metric_layer(filters):
    q = MetricEngine.from_dir(cfg.PUBLIC_DIR)
    if "sector" in filters:
        filters["sector"] = q.distinct("sector")[:2]
    if "province" in filters:
        filters["province"] = q.distinct("province")[:2]
    keys = {"country": "f_country", "sector": "f_sector", "province": "f_province"}
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()
    for dim, values in filters.items():
        at.multiselect(key=keys[dim]).set_value(values)
    at.run()
    assert not at.exception
    expected = q.query([m for _, m in KPIS], filters=filters or None).iloc[0]
    shown = {m.label: m.value for m in at.metric}
    for lab, m in KPIS:
        assert shown[lab] == fmt_value(expected[m], q.metrics[m].get("format")), (filters, lab)


@pytest.mark.parametrize("filters,radius", [({}, 100), ({"country": ["Zambia"]}, 200),
                                            ({"country": ["DRC"], "sector": None}, 50)])
def test_map_region_kpis_match_metric_layer(filters, radius):
    """Map page, second KPI row: district-level region metrics with the sidebar filters (place filters select
    districts, the sector filter changes only funding per 1,000 people)."""
    q = MetricEngine.from_dir(cfg.PUBLIC_DIR)
    if "sector" in filters:
        filters["sector"] = q.distinct("sector")[:1]
    keys = {"country": "f_country", "sector": "f_sector"}
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()
    at.sidebar.radio(key="page").set_value("Map")
    for dim, values in filters.items():
        at.multiselect(key=keys[dim]).set_value(values)
    at.run()                                             # the Map page's widgets exist only after this run
    at.select_slider(key="m_radius").set_value(radius)
    at.run()
    assert not at.exception, [e.message for e in at.exception]
    exp = q.query(["population_within_radius", "population_density_within_radius",
                   "funding_per_1000_people_within_radius", "road_km_major_within_radius"],
                  filters=filters or None, metric_params={"radius_km": radius}).iloc[0]
    shown = {m.label: m for m in at.metric}
    assert shown["Population, districts touching the zone"].value == fmt_value(exp.population_within_radius, "integer")
    assert shown["Population density, districts touching the zone"].value == f"{exp.population_density_within_radius:,.1f} /km²"
    assert shown["Corridor funding per 1,000 people, districts touching the zone"].value == \
        fmt_value(exp.funding_per_1000_people_within_radius, "usd")
    assert shown["Major roads, districts touching the zone"].value == f"{exp.road_km_major_within_radius:,.0f} km"
    for lab in ("Population, districts touching the zone", "Corridor funding per 1,000 people, districts touching the zone"):
        assert "Caveat" in shown[lab].proto.help
    assert "equally" in shown["Corridor funding per 1,000 people, districts touching the zone"].proto.help
    assert "alpha" in shown["Population, districts touching the zone"].proto.help


def test_gap_ratio_scope_radio_and_ranked_table():
    at = run("Map")
    assert not any(r.key == "m_gap_scope" for r in at.sidebar.radio)      # only when the gap ratio is coloured
    pick_colour(at, "gap_ratio", "Funding")
    assert not at.exception, [e.message for e in at.exception]
    scope = at.sidebar.radio(key="m_gap_scope")
    assert list(scope.options) == ["the selected region", "each country"]
    table = at.dataframe[0].value
    assert list(table.columns)[:3] == ["District", "Province", "Country"]
    assert len(table) > 0 and table["Shortfall (USD)"].is_monotonic_decreasing
    assert table["Gap ratio"].notna().all()
    scope.set_value("country")
    at.run()
    assert not at.exception


def test_district_tooltip_has_gap_lines_for_region_districts():
    at = run("Map")
    districts = next(l for l in _deck_layers(at) if l["id"] == "districts")
    tips = [f["properties"]["tip_body"] for f in districts["data"]["features"]
            if "In selected region: yes" in f["properties"]["tip_body"]]
    assert tips and all("Gap ratio: " in t and "Funding per person: " in t for t in tips)


POINT_OVERLAYS = ["acled_events", "pois", "opencellid_cells"]
TILE_OVERLAYS = ["ookla_tiles"]


@pytest.mark.parametrize("layer_id", POINT_OVERLAYS + TILE_OVERLAYS + ["building_density_500m"])
def test_overlay_ticks_with_default_filters(layer_id):
    at = run("Map")
    at.sidebar.checkbox(key=f"l_ov_{layer_id}").check()
    at.run()
    assert not at.exception, [e.message for e in at.exception]


def test_overlay_tooltips_are_plain_text():
    from locomotiv import overlays as OV
    for raw in ("a <b> & c", "x > y", "Tom & Jerry <3"):
        out = OV.sanitise(raw)
        assert "<" not in out and "&" not in out and ">" not in out, raw


def test_overlay_coordinates_inside_aoi_and_rounded():
    import pandas as pd
    lon0, lat0, lon1, lat1 = 11.0, -18.5, 35.0, 6.0   # generous AOI box
    for name in ("acled_events", "pois", "opencellid_cells", "ookla_tiles"):
        df = pd.read_parquet(cfg.PUBLIC_DIR / "overlays" / f"{name}.parquet", columns=["lon", "lat"])
        assert df["lon"].between(lon0, lon1).all() and df["lat"].between(lat0, lat1).all(), name
        assert (df["lon"].round(5) == df["lon"]).all() and (df["lat"].round(5) == df["lat"]).all(), name


def test_overlay_caps_respected():
    from locomotiv import overlays as OV
    big = pd.DataFrame({"x": range(50000)})
    sent, matched = OV.capped(big, 40000)
    assert len(sent) == 40000 and matched == 50000
    small, matched = OV.capped(big.head(10), 40000)
    assert len(small) == 10 and matched == 10
