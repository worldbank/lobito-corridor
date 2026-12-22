"""Map page: the deck.gl spec actually sent to the browser, and the public geometry it draws.

Regression for the "spikes / black blob" bug: pydeck serialised line_width_units="pixels" as the expression
"@@=pixels", deck.gl fell back to 'common' units and drew every outline tens to hundreds of km wide."""
from __future__ import annotations
import json
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from locomotiv import config as cfg  # noqa: E402
from locomotiv.metrics import MetricEngine  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py")
ORDER = ["districts", "buffer", "selected", "rail", "overlay_rail_stations"]          # bottom to top (registry overlays, when ticked,
                                                             # go between "selected" and "rail": tests/test_layers.py)
LITERAL_PROPS = {"lineWidthUnits", "pointRadiusUnits", "pointType", "id", "@@type"}           # must reach deck.gl as plain strings

if not (cfg.PUBLIC_DIR / "adm2_base.geojson").exists():
    pytest.skip("data/public not built", allow_module_level=True)


def load(name):
    return json.loads((cfg.PUBLIC_DIR / name).read_text(encoding="utf-8"))


def map_spec(radius=100, rule="polygon", network="corridor") -> dict:
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()
    at.sidebar.radio(key="page").set_value("Map")
    at.run()
    at.select_slider(key="m_radius").set_value(radius)
    at.radio(key="m_rule").set_value(rule)
    at.radio(key="m_network").set_value(network)
    at.run()
    assert not at.exception, [e.message for e in at.exception]
    return json.loads(at.get("deck_gl_json_chart")[0].proto.json)


@pytest.fixture(scope="module")
def spec():
    return map_spec()


def test_layer_widths_in_pixels(spec):
    layers = spec["layers"]
    assert [l["id"] for l in layers] == ORDER
    for l in layers:
        assert l["@@type"] == "GeoJsonLayer"
        assert l["lineWidthUnits"] == "pixels", l["id"]                      # literal, not "@@=pixels"
        assert l["lineJointRounded"] is True and l["lineCapRounded"] is True, l["id"]
        assert 0 < l["lineWidthMinPixels"] <= l["getLineWidth"] <= l["lineWidthMaxPixels"] <= 5, l["id"]
        for k in LITERAL_PROPS & l.keys():
            assert not str(l[k]).startswith("@@="), (l["id"], k, l[k])
        for k, v in l.items():                                               # only accessors may be expressions
            if isinstance(v, str) and v.startswith("@@="):
                assert k.startswith("get"), (l["id"], k, v)


@pytest.mark.parametrize("radius,rule,network", [(100, "polygon", "corridor"), (25, "centroid", "existing"),
                                                 (300, "area_share", "corridor")])
def test_feature_counts_match_files(radius, rule, network):
    s = {l["id"]: l for l in map_spec(radius, rule, network)["layers"]}
    n = lambda lid: len(s[lid]["data"]["features"])
    assert n("districts") == len(load("adm2_base.geojson")["features"])
    buffers = load("rail_buffers.geojson" if network == "corridor" else "rail_buffers_existing.geojson")["features"]
    assert n("buffer") == sum(1 for f in buffers if int(f["properties"]["radius_km"]) == radius) == 1
    rail = load("rail_line.geojson")["features"]
    assert n("rail") == sum(1 for f in rail if network == "corridor" or f["properties"]["status"] == "Existing")
    region = MetricEngine.from_dir(cfg.PUBLIC_DIR).region_districts({"radius_km": radius, "rule": rule, "network": network})
    assert n("selected") == len(region) > 0


@pytest.mark.parametrize("name,types", [
    ("adm2_base.geojson", {"Polygon", "MultiPolygon"}),
    ("rail_buffers.geojson", {"Polygon", "MultiPolygon"}),
    ("rail_buffers_existing.geojson", {"Polygon", "MultiPolygon"}),
    ("rail_line.geojson", {"LineString", "MultiLineString"}),
])
def test_public_geometry_valid(name, types):
    shapely = pytest.importorskip("shapely")
    from shapely.geometry import shape
    feats = load(name)["features"]
    assert feats
    for f in feats:
        g = shape(f["geometry"])
        assert g.geom_type in types, (name, g.geom_type)
        assert not g.is_empty and g.is_valid, (name, f["properties"], shapely.is_valid_reason(g))
        polys = list(getattr(g, "geoms", [g])) if "Polygon" in g.geom_type else []
        for p in polys:
            for ring in (p.exterior, *p.interiors):
                assert len(ring.coords) >= 4, (name, f["properties"])
        lon, lat = zip(*shapely.get_coordinates(g))
        assert 5 <= min(lon) and max(lon) <= 35 and -20 <= min(lat) and max(lat) <= 6, name     # AGO/COD/ZMB
