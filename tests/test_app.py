"""Dashboard smoke tests (streamlit.testing.AppTest). Needs the `app` extra and a built data/public/.

    uv run pytest tests/test_app.py
"""
from __future__ import annotations
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from locomotiv import config as cfg  # noqa: E402
from locomotiv.formatting import fmt_value  # noqa: E402
from locomotiv.metrics import MetricEngine  # noqa: E402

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
