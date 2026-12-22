"""District-level region metrics (metrics.yaml, grain: district) and exact zone totals.

Semantics under test (decided 2026-12-14):
* geographic filters (country, province) choose the districts used for population, density and road km;
* activity filters (sector, agency, status, dates, ...) change only the funding numerator;
* grouping by country or province gives each group's own region totals; grouping by an activity dimension raises;
* funding per 1,000 people = filtered funding / population of the selected places (activity filters ignored).

Every expected value is recomputed here in pandas, with the region selection re-implemented independently of the
SQL fragment `in_region`, so a wrong predicate, join or filter routing shows up as a mismatch."""
from __future__ import annotations

import pandas as pd
import pytest

from locomotiv import config as cfg
from locomotiv.metrics import MetricEngine, funding_gap

PUB = cfg.PUBLIC_DIR
if not (PUB / "adm2_layers.csv").exists() or not (PUB / "dim_adm2.csv").exists():
    pytest.skip("data/public not built with layers", allow_module_level=True)

RADII = [25, 100, 175, 300]
RULES = ["polygon", "centroid", "area_share"]
NETWORKS = ["corridor", "existing"]
CASES = [(r, rule, net) for r in RADII for rule in RULES for net in NETWORKS]
SUMS = {"population_within_radius": "population", "road_km_major_within_radius": "road_km_major",
        "road_km_all_within_radius": "road_km_all"}
GEO = list(SUMS) + ["population_density_within_radius"]
ZONE = {"population_in_zone": "population", "road_km_major_in_zone": "road_km_major", "road_km_all_in_zone": "road_km_all"}


def _csv(name, folder=PUB):
    return pd.read_csv(folder / f"{name}.csv", encoding="utf-8-sig", dtype={"activity_id": str})


@pytest.fixture(scope="module")
def q():
    return MetricEngine.from_dir(PUB)


@pytest.fixture(scope="module")
def data():
    d = {"dim": _csv("dim_adm2"), "lay": _csv("adm2_layers"), "share": _csv("adm2_rail_share"),
         "link": _csv("link_activity_adm2"), "act": _csv("dim_activity")}
    if (PUB / "adm2_zone_totals.csv").exists():
        d["zone"] = _csv("adm2_zone_totals")
    return d


# ---- independent pandas implementation ------------------------------------------------------------------
def region(data, radius, rule, network, min_share=50) -> set:
    d = data["dim"]
    sfx = "_existing" if network == "existing" else ""
    if rule == "polygon":
        return set(d.adm2_code[d[f"dist_to_rail{sfx}_km"] <= radius])
    if rule == "centroid":
        return set(d.adm2_code[d[f"dist_centroid_to_rail{sfx}_km"] <= radius])
    s = data["share"]
    s = s[(s.network == network) & (s.radius_km == radius) & (s.share_area_pct >= min_share)]
    return set(s.adm2_code)


def places(data, country=None, province=None) -> set:
    d = data["dim"]
    if country:
        d = d[d.country_label.isin(country)]
    if province:
        d = d[d.province_label.isin(province)]
    return set(d.adm2_code)


def activities(data, sector=None, start_from=None) -> set:
    a = data["act"]
    if sector:
        a = a[a.sector.isin(sector)]
    if start_from:
        a = a[pd.to_datetime(a.start_date) >= pd.Timestamp(start_from)]
    return set(a.activity_id)


def expected(data, codes, acts=None):
    lay = data["lay"][data["lay"].adm2_code.isin(codes)]
    dim = data["dim"][data["dim"].adm2_code.isin(codes)]
    acts = set(data["act"].activity_id) if acts is None else acts
    link = data["link"][data["link"].activity_id.isin(acts) & data["link"].adm2_code.isin(codes)]
    out = {m: lay[c].sum() for m, c in SUMS.items()}
    out["funding"] = link.funding_alloc_usd.sum()
    out["area"] = dim.area_km2.sum()
    out["population_density_within_radius"] = out["population_within_radius"] / out["area"]
    out["funding_per_1000"] = 1000 * out["funding"] / out["population_within_radius"]
    return out


def p_(radius=100, rule="polygon", network="corridor"):
    return {"radius_km": radius, "rule": rule, "network": network}


def top_sector(data):
    return data["act"].sector.value_counts().index[0]


# ---- no filters ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("radius,rule,network", CASES)
def test_sums_equal_pandas(q, data, radius, rule, network):
    got = q.query(list(SUMS), metric_params=p_(radius, rule, network)).iloc[0]
    exp = expected(data, region(data, radius, rule, network))
    for m in SUMS:
        assert got[m] == pytest.approx(exp[m], rel=1e-9, abs=1e-6), m


@pytest.mark.parametrize("radius,rule,network", CASES)
def test_ratios_are_ratios_of_sums(q, data, radius, rule, network):
    p = p_(radius, rule, network)
    got = q.query(["funding_per_1000_people_within_radius", "population_density_within_radius",
                   "funding_in_selected_districts_usd", "population_within_radius"], metric_params=p).iloc[0]
    exp = expected(data, region(data, radius, rule, network))
    assert got.funding_per_1000_people_within_radius == pytest.approx(exp["funding_per_1000"], rel=1e-9)
    assert got.population_density_within_radius == pytest.approx(exp["population_density_within_radius"], rel=1e-9)
    assert got.funding_per_1000_people_within_radius == pytest.approx(
        1000 * got.funding_in_selected_districts_usd / got.population_within_radius, rel=1e-9)
    # without place filters, the district-level numerator equals the activity-level radius metric
    act = q.query(["corridor_funding_within_radius_usd"], metric_params=p).iloc[0, 0]
    assert got.funding_in_selected_districts_usd == pytest.approx(act, rel=1e-9)


def test_ratio_is_not_mean_of_district_ratios(q, data):
    lay = data["lay"][data["lay"].adm2_code.isin(region(data, 100, "polygon", "corridor"))]
    got = q.query(["population_density_within_radius"], metric_params=p_()).iloc[0, 0]
    assert got != pytest.approx(lay.population_density.mean(), rel=1e-3)


@pytest.mark.parametrize("rule", ["polygon", "centroid"])
@pytest.mark.parametrize("network", NETWORKS)
def test_no_limit_equals_totals(q, data, rule, network):
    got = q.query(GEO + ["funding_in_selected_districts_usd"], metric_params=p_(1e9, rule, network)).iloc[0]
    for m, c in SUMS.items():
        assert got[m] == pytest.approx(data["lay"][c].sum(), rel=1e-9), m
    assert got.population_density_within_radius == pytest.approx(
        data["lay"].population.sum() / data["dim"].area_km2.sum(), rel=1e-9)
    link = data["link"][data["link"].activity_id.isin(data["act"].activity_id)]
    assert got.funding_in_selected_districts_usd == pytest.approx(link.funding_alloc_usd.sum(), rel=1e-9)


# ---- geographic filters choose the districts ----------------------------------------------------------------
@pytest.mark.parametrize("country", [["Zambia"], ["DRC"], ["Angola", "DRC"]])
@pytest.mark.parametrize("radius", [50, 200])
def test_country_filter_restricts_districts(q, data, country, radius):
    got = q.query(GEO + ["funding_per_1000_people_within_radius"], filters={"country": country},
                  metric_params=p_(radius)).iloc[0]
    exp = expected(data, region(data, radius, "polygon", "corridor") & places(data, country=country))
    for m in GEO:
        assert got[m] == pytest.approx(exp[m], rel=1e-9), m
    assert got.funding_per_1000_people_within_radius == pytest.approx(exp["funding_per_1000"], rel=1e-9)
    full = q.query(["population_within_radius"], metric_params=p_(radius)).iloc[0, 0]
    assert got.population_within_radius < full


def test_province_filter_restricts_districts(q, data):
    prov = ["Benguela", "Copperbelt", "Lualaba"]
    assert set(prov) <= set(data["dim"].province_label)
    for f in ({"province": prov}, {"province": prov, "country": ["Zambia"]}):
        got = q.query(GEO, filters=f, metric_params=p_(100)).iloc[0]
        exp = expected(data, region(data, 100, "polygon", "corridor") & places(data, f.get("country"), f["province"]))
        for m in GEO:
            assert got[m] == pytest.approx(exp[m], rel=1e-9), (m, f)


# ---- activity filters change only the funding numerator ----------------------------------------------------
def test_activity_filters_leave_geography_unchanged(q, data):
    base = q.query(GEO + ["funding_in_selected_districts_usd"], metric_params=p_()).iloc[0]
    sector = [top_sector(data)]
    start = sorted(data["act"].start_date.dropna())[len(data["act"]) // 2]
    for kw in ({"filters": {"sector": sector}}, {"start_from": start},
               {"filters": {"funding_group": [data["act"].funding_group.dropna().iloc[0]]}},
               {"filters": {"status": [data["act"].status.dropna().iloc[0]]}}):
        got = q.query(GEO + ["funding_in_selected_districts_usd"], metric_params=p_(), **kw).iloc[0]
        for m in GEO:
            assert got[m] == pytest.approx(base[m], rel=1e-12), (m, kw)   # summation order may differ
        assert got.funding_in_selected_districts_usd < base.funding_in_selected_districts_usd, kw


def test_funding_per_1000_filtered_funding_over_place_population(q, data):
    sector, country = [top_sector(data)], ["Zambia"]
    got = q.query(["funding_per_1000_people_within_radius", "funding_in_selected_districts_usd", "population_within_radius"],
                  filters={"country": country, "sector": sector}, metric_params=p_(150)).iloc[0]
    codes = region(data, 150, "polygon", "corridor") & places(data, country=country)
    exp = expected(data, codes, acts=activities(data, sector=sector))
    assert got.funding_in_selected_districts_usd == pytest.approx(exp["funding"], rel=1e-9)
    assert got.population_within_radius == pytest.approx(expected(data, codes)["population_within_radius"], rel=1e-9)
    assert got.funding_per_1000_people_within_radius == pytest.approx(exp["funding_per_1000"], rel=1e-9)


def test_numerator_keeps_districts_in_place_not_activities_of_place(q, data):
    """Country filter: the district-level numerator counts funding allocated to the country's districts (any
    activity); the activity-level metric counts the country's activities (all their districts)."""
    codes = region(data, 300, "polygon", "corridor") & places(data, country=["Zambia"])
    got = q.query(["funding_in_selected_districts_usd"], filters={"country": ["Zambia"]}, metric_params=p_(300)).iloc[0, 0]
    assert got == pytest.approx(expected(data, codes)["funding"], rel=1e-9)


# ---- group-by -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("dim,col", [("country", "country_label"), ("province", "province_label")])
def test_group_by_place_gives_each_group_its_totals(q, data, dim, col):
    sector = [top_sector(data)]
    got = q.query(GEO + ["funding_per_1000_people_within_radius"], by=[dim], filters={"sector": sector},
                  metric_params=p_(100)).set_index(dim)
    reg = region(data, 100, "polygon", "corridor")
    acts = activities(data, sector=sector)
    assert set(got.index) == set(data["dim"][col])
    for g, row in got.iterrows():
        codes = reg & set(data["dim"].adm2_code[data["dim"][col] == g])
        exp, exp_f = expected(data, codes), expected(data, codes, acts=acts)
        assert row.population_within_radius == pytest.approx(exp["population_within_radius"], rel=1e-9, abs=1e-6), g
        assert row.road_km_all_within_radius == pytest.approx(exp["road_km_all_within_radius"], rel=1e-9, abs=1e-6), g
        if exp["population_within_radius"] > 0:
            assert row.funding_per_1000_people_within_radius == pytest.approx(exp_f["funding_per_1000"], rel=1e-9), g
        else:
            assert pd.isna(row.funding_per_1000_people_within_radius), g
    total = q.query(["population_within_radius"], metric_params=p_(100)).iloc[0, 0]
    assert got.population_within_radius.sum() == pytest.approx(total, rel=1e-9)


@pytest.mark.parametrize("by", [["sector"], ["funding_group"], ["status"], ["country", "sector"], ["district"]])
def test_group_by_activity_dimension_raises(q, by):
    with pytest.raises(ValueError, match="can be grouped only by place"):
        q.query(["population_within_radius"], by=by, metric_params=p_())


def test_mixing_grains_raises(q):
    with pytest.raises(ValueError, match="Cannot mix activity-level and district-level"):
        q.query(["population_within_radius", "total_funding_usd"])


# ---- exact zone totals ------------------------------------------------------------------------------------
def _zone(data):
    if "zone" not in data:
        pytest.skip("adm2_zone_totals.csv not in data/public")
    return data["zone"]


@pytest.mark.parametrize("radius", [25, 50, 100, 200, 300])
@pytest.mark.parametrize("network", NETWORKS)
def test_zone_totals_equal_pandas_and_bounded_by_districts(q, data, radius, network):
    z = _zone(data)
    z = z[(z.network == network) & (z.radius_km == radius)]
    got = q.query(list(ZONE), metric_params={"radius_km": radius, "network": network}).iloc[0]
    touching = q.query(list(SUMS), metric_params=p_(radius, "polygon", network)).iloc[0]
    for (m, c), md in zip(ZONE.items(), SUMS):
        assert got[m] == pytest.approx(z[c].sum(), rel=1e-9, abs=1e-6), m
        assert 0 < got[m] <= touching[md] * (1 + 1e-9), m         # the zone lies inside the districts touching it
    assert set(z.adm2_code) <= region(data, radius, "polygon", network)


def test_zone_totals_follow_place_filters_only(q, data):
    z = _zone(data)
    z = z[(z.network == "corridor") & (z.radius_km == 100)]
    codes = places(data, country=["DRC"])
    got = q.query(list(ZONE), filters={"country": ["DRC"], "sector": [top_sector(data)]},
                  metric_params={"radius_km": 100}).iloc[0]
    for m, c in ZONE.items():
        assert got[m] == pytest.approx(z[z.adm2_code.isin(codes)][c].sum(), rel=1e-9, abs=1e-6), m
    by = q.query(["population_in_zone"], by=["country"], metric_params={"radius_km": 100}).set_index("country")
    assert by.population_in_zone.sum() == pytest.approx(z.population.sum(), rel=1e-9)


def test_zone_radius_must_be_on_ladder(q, data):
    _zone(data)
    with pytest.raises(ValueError, match="RAIL_BUFFER_KM"):
        q.query(["population_in_zone"], metric_params={"radius_km": 60})


# ---- mines (USGS 2021, publishable) ---------------------------------------------------------------------
def test_mines_metric_matches_public_table(q):
    mines, dim = _csv("adm2_layers"), _csv("dim_adm2")
    for r in RADII:
        codes = set(dim.adm2_code[dim.dist_to_rail_km <= r])
        got = q.query(["mines_within_radius"], metric_params={"radius_km": r}).iloc[0, 0]
        assert got == mines[mines.adm2_code.isin(codes)].mines_count_usgs2021.sum()
    zm = set(dim.adm2_code[dim.country_label == "Zambia"])
    got = q.query(["mines_within_radius"], filters={"country": ["Zambia"]}, metric_params={"radius_km": 1e9}).iloc[0, 0]
    assert got == mines[mines.adm2_code.isin(zm)].mines_count_usgs2021.sum()


# ---- funding gap ratio (district rows from MetricEngine.district_table, ratio in metrics.funding_gap) -------------
def test_district_table_matches_pandas_region_and_funding(q):
    dim, link, act = _csv("dim_adm2"), _csv("link_activity_adm2"), _csv("dim_activity")
    sector = act.sector.dropna().sort_values().iloc[0]
    rows = q.district_table(filters={"sector": [sector]}, metric_params={"radius_km": 100})
    inside = dim[dim.dist_to_rail_km <= 100].set_index("adm2_code")
    assert set(rows.adm2_code) == set(inside.index)
    ok = set(act.activity_id[act.sector == sector])
    f = link[link.activity_id.isin(ok)].groupby("adm2_code").funding_alloc_usd.sum()
    got = rows.set_index("adm2_code")
    assert got.funding.reindex(inside.index).fillna(0).values == pytest.approx(f.reindex(inside.index).fillna(0).values)
    assert got.population.values == pytest.approx(
        _csv("adm2_layers").set_index("adm2_code").population.reindex(got.index).values)


def test_district_table_totals_equal_registry_metrics(q):
    f = {"sector": [_csv("dim_activity").sector.dropna().sort_values().iloc[0]]}
    params = {"radius_km": 175, "rule": "centroid"}
    d = q.district_table(filters=f, metric_params=params)
    reg = q.query(["population_within_radius", "funding_in_selected_districts_usd"], filters=f,
                  metric_params=params).iloc[0]
    assert d.population.sum() == pytest.approx(reg.population_within_radius, rel=1e-9)
    assert d.funding.sum() == pytest.approx(reg.funding_in_selected_districts_usd, rel=1e-9)


@pytest.mark.parametrize("scope", ["region", "country"])
def test_gap_ratio_population_weighted_mean_is_one(q, scope):
    d = q.district_table(metric_params={"radius_km": 100})
    pos = funding_gap(d, scope=scope).query("population > 0")
    groups = pos.groupby("country") if scope == "country" else [(None, pos)]
    for _, grp in groups:
        assert (grp.population * grp.gap_ratio_raw).sum() / grp.population.sum() == pytest.approx(1.0, rel=1e-9)


def test_gap_ratio_not_rated_below_threshold_but_counted_in_totals(q):
    d = q.district_table(metric_params={"radius_km": 100})
    g = funding_gap(d)
    assert (g.rated == (g.population >= cfg.MIN_POP_GAP_RATIO)).all()
    assert g.loc[~g.rated, "gap_ratio"].isna().all()
    assert g.loc[g.rated, "gap_ratio"].equals(g.loc[g.rated, "gap_ratio_raw"])
    # the unrated (small) districts still enter the totals: the region ratio sums over every district
    assert (~g.rated).any()  # the test is only meaningful if some district is below the threshold
    assert g.shortfall_usd.sum() == pytest.approx(0.0, abs=1e-6)



@pytest.mark.parametrize("radius", [100, 175])
@pytest.mark.parametrize("scope", ["region", "country"])
@pytest.mark.parametrize("with_sector", [False, True])
def test_registry_gap_metrics_by_district_equal_funding_gap(q, data, radius, scope, with_sector):
    filters = {"sector": [top_sector(data)]} if with_sector else None
    ref = funding_gap(q.district_table(filters=filters, metric_params={"radius_km": radius}), scope=scope)
    ref = ref.set_index("adm2_code")
    reg = q.query(["gap_ratio", "funding_per_person_usd", "funding_shortfall_usd"], by=["adm2_code"],
                  filters=filters, metric_params={"radius_km": radius, "gap_scope": scope}).set_index("adm2_code")
    got = reg.loc[ref.index]
    for col, ref_col in [("gap_ratio", "gap_ratio"), ("funding_per_person_usd", "funding_per_person"),
                         ("funding_shortfall_usd", "shortfall_usd")]:
        assert got[col].astype(float).values == pytest.approx(ref[ref_col].astype(float).values,
                                                              rel=1e-9, abs=1e-9, nan_ok=True), col


@pytest.mark.parametrize("metric", ["gap_ratio", "funding_per_person_usd", "funding_shortfall_usd"])
def test_gap_metrics_require_grouping_by_district(q, metric):
    with pytest.raises(ValueError, match="must be grouped by"):
        q.query([metric], by=[], metric_params={"radius_km": 100})
