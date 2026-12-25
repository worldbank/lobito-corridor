"""LoCoMOTIV dashboard (Streamlit).

    uv sync --extra app            (add --extra geo if you also rebuild the geography)
    uv run streamlit run app/streamlit_app.py

Rules this file follows
* reads ONLY data/public/ (config.PUBLIC_DIR) - build it with scripts/build_public_bundle.py --approved-only;
  with LOCOMOTIV_SHOW_DRAFT=1 it also reads data/staging/ (draft layers, shown with a "Draft" badge). Never
  data/processed, data/raw-downloads or data/from-power-bi.
* map layers come from the registry (layers/layers.yaml): adding a layer needs no change here
* every number comes from MetricEngine / metrics/metrics.yaml; chart code only reshapes, orders and colours
* no geopandas at runtime: GeoJSON is read with json
"""
from __future__ import annotations
import base64
import functools
import html
import json
import math
from datetime import date
from pathlib import Path
import sys

import pandas as pd
import plotly.express as px
import pyarrow.parquet as pq
import pydeck as pdk
import streamlit as st

# Community Cloud does not install the project (no `uv sync`), so add src/ to the import path if needed.
try:
    import locomotiv  # noqa: F401
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from locomotiv import config as cfg, layers as L, overlays as OV
from locomotiv.formatting import fmt_int, fmt_usd, fmt_value
from locomotiv.metrics import MetricEngine
from pydeck.bindings.json_tools import serialize

DATA = cfg.PUBLIC_DIR                      # the only data folder this app reads ...
STAGING = cfg.STAGING_DIR                  # ... plus this one, and only when LOCOMOTIV_SHOW_DRAFT=1 (draft layers)
PAGES = ["Overview", "Funding", "Sector", "Activities", "Map", "Key Actions"]
TOTAL = "total_funding_usd"                # shown as "Total allocated funding"
CORRIDOR = "corridor_funding_usd"          # shown as "Corridor funding" (Annual Investment only)
MONEY_LABEL = {TOTAL: "Total allocated funding (USD)", CORRIDOR: "Corridor funding (USD)"}
FILTERS = [("country", "Country", "f_country"), ("province", "Province", "f_province"),
           ("funding_group", "Funding agency", "f_agency"), ("sector", "Sector", "f_sector"),
           ("status", "Status", "f_status")]
RULES = {"polygon": "any part of the district within R km",
         "centroid": "district centroid within R km",
         "area_share": "at least 50% of the district's area within R km"}
NETWORKS = {"corridor": "Corridor railway incl. proposed Zambia link", "existing": "Existing corridor railway only"}
COUNTRIES = ["Angola", "DRC", "Zambia"]

class CompactDeck(pdk.Deck):
    """pydeck pretty-prints its JSON (indent=2), which made the map spec ~19 MB instead of ~4 MB per rerun."""
    def to_json(self):
        return serialize(self, compact=True)


st.set_page_config(page_title="LoCoMOTIV - Lobito Corridor", layout="wide")


# ---- data & engine --------------------------------------------------------------------------------
def data_version() -> tuple:
    """Changes whenever metrics.yaml or a file in data/public/ changes, so a running server picks up a rebuilt
    bundle or new metric definitions on the next rerun instead of serving a stale cached engine."""
    files = [cfg.METRICS_SPEC, cfg.LAYERS_SPEC] + sorted(p for p in DATA.iterdir() if p.is_file())
    if L.show_draft() and STAGING.exists():
        files += sorted(p for p in STAGING.iterdir() if p.is_file())
    return tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in files)


@st.cache_resource(show_spinner="Loading data ...", max_entries=1)
def shared_engine(version: tuple) -> MetricEngine:
    # loaded once per data version, shared by all sessions; draft tables (data/staging) only with LOCOMOTIV_SHOW_DRAFT=1
    return MetricEngine.from_dir(DATA, extra_dirs=[STAGING] if L.show_draft() and STAGING.exists() else [])


def engine() -> MetricEngine:
    v = data_version()
    if st.session_state.get("engine_version") != v:   # one DuckDB cursor per browser session (and data version)
        st.session_state.engine = shared_engine(v).for_session()
        st.session_state.engine_version = v
    return st.session_state.engine


def geojson(name: str, folder=None) -> dict:
    p = (folder or DATA) / name
    return _geojson(str(p), p.stat().st_mtime_ns)


@st.cache_data(show_spinner=False, max_entries=12)
def _geojson(path: str, mtime_ns: int) -> dict:
    return json.loads(open(path, encoding="utf-8").read())


@st.cache_data(show_spinner=False, max_entries=4)
def _csv(path: str, mtime_ns: int) -> pd.DataFrame:
    return pd.read_csv(path, encoding="utf-8-sig")


def registry() -> dict:
    return _registry(cfg.LAYERS_SPEC.stat().st_mtime_ns)


@st.cache_data(show_spinner=False, max_entries=2)
def _registry(mtime_ns: int) -> dict:
    return L.load_registry()


def layer_values() -> pd.DataFrame:
    """District variables from the registry: public adm2_layers.csv (+ staging drafts with LOCOMOTIV_SHOW_DRAFT=1)."""
    frames = []
    for folder, name in ((DATA, L.DISTRICT_PUBLIC), (STAGING, L.DISTRICT_DRAFT)):
        p = folder / name
        if p.exists() and (folder == DATA or L.show_draft()):
            frames.append(_csv(str(p), p.stat().st_mtime_ns).set_index("adm2_code"))
    return pd.concat(frames, axis=1) if frames else pd.DataFrame()


def overlay_path(layer: dict):
    folder = DATA if layer["publishable"] else STAGING
    if not layer["publishable"] and not L.show_draft():
        return None
    p = folder / L.overlay_subdir(layer) / L.overlay_files(layer)[0]     # first file: GeoJSON, parquet or PNG
    return p if p.exists() else None


@functools.lru_cache(maxsize=4)
def surface_meta(path: str) -> dict:
    """Sidecar JSON of a travel-time surface (bounds, hour bins and colours)."""
    p = Path(path)
    return json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=4)
def surface_uri(path: str) -> str:
    return "data:image/png;base64," + base64.b64encode(Path(path).read_bytes()).decode("ascii")


APP_STATIC = Path(__file__).resolve().parent / "static"     # copied here by scripts/build_public_bundle.py


def image_source(path: str) -> str:
    """Image overlays load by URL from app/static (enableStaticServing); a data URI if that copy is missing."""
    name = Path(path).name
    if (APP_STATIC / name).exists():
        return f"app/static/{name}"
    return surface_uri(path)


def surface_layer(layer: dict) -> pdk.Layer:
    """PNG overlay (travel-time surface or building density) as a BitmapLayer; bounds (lon/lat) from its JSON sidecar."""
    path = str(overlay_path(layer))
    w, s, e, n = surface_meta(path)["bounds_lonlat"]
    # pdk.types.String keeps the URL literal; a bare string is parsed by deck.gl as an expression ("@@=...")
    return pdk.Layer("BitmapLayer", id=f"overlay_{layer['id']}", image=pdk.types.String(image_source(path)),
                     bounds=[w, s, e, n], opacity=0.6 if layer["builder"] == L.SURFACE_BUILDER else 0.7,
                     pickable=False)


def chips_html(items: list) -> str:
    return "".join(f"<span style='display:inline-block;width:14px;height:14px;background:{colour};"
                   f"border:1px solid #888;margin:0 4px 0 12px;vertical-align:middle'></span>{html.escape(label)}"
                   for label, colour in items)


def surface_legend(layer: dict):
    meta = surface_meta(str(overlay_path(layer)))
    chips = chips_html([(b["label"], b["colour"]) for b in meta["bins"]])
    if layer["builder"] == L.SURFACE_BUILDER:
        st.markdown(f"**{html.escape(layer['label'])}, hours to the nearest station:**{chips} "
                    f"<span style='margin-left:12px'>transparent = no data or not reachable</span>",
                    unsafe_allow_html=True)
    else:
        st.markdown(f"**{html.escape(layer['label'])}, buildings per km²:**{chips} "
                    f"<span style='margin-left:12px'>transparent = no buildings; {html.escape(layer['attribution'])}"
                    f"</span>", unsafe_allow_html=True)


# ---- point, tile and image overlays (data/public/overlays/*.parquet) ------------------------------------------
OV_KIND = {"acled_events": "acled", "ookla_tiles": "ookla", "pois": "poi", "opencellid_cells": "cell"}
POINT_BUILDERS = ("point_overlay", "tile_overlay")
IMAGE_BUILDERS = (L.SURFACE_BUILDER, "density_image")    # BitmapLayer: PNG + JSON sidecar
ACLED_DEFAULT_YEARS = 3


@st.cache_data(show_spinner=False, max_entries=4)
def _parquet(path: str, mtime_ns: int) -> pd.DataFrame:
    return pd.read_parquet(path)


@st.cache_data(show_spinner=False, max_entries=4)
def _snapshot(path: str, mtime_ns: int) -> str:
    """ACLED snapshot date, stored in the parquet metadata by scripts/build_overlays.py."""
    return (pq.read_metadata(path).metadata or {}).get(b"snapshot", b"").decode()


@st.cache_data(show_spinner=False, max_entries=32)
def overlay_records(kind: str, path: str, mtime_ns: int, iso3: tuple, sel: tuple, cap: int) -> tuple[pd.DataFrame, int]:
    """Filtered, capped records for one point or tile overlay: (rows sent, rows that match the filters)."""
    df = _parquet(path, mtime_ns)
    if kind == "acled":
        view, build = OV.acled_view(df, list(iso3), list(sel[2]), sel[0], sel[1]), OV.acled_points
    elif kind == "ookla":
        view, build = OV.ookla_view(df, list(iso3), list(sel[0])), OV.ookla_polygons
    elif kind == "poi":
        view, build = OV.poi_view(df, list(iso3), list(sel[0]), list(sel[1])), OV.poi_points
    else:
        view, build = OV.cell_view(df, list(iso3), list(sel[0])), OV.cell_points
    shown, total = OV.capped(view, cap)
    return build(shown), total


def overlay_controls(layer: dict) -> tuple:
    """Controls under a ticked point or tile overlay (sidebar). Returns the selection for overlay_records."""
    path = overlay_path(layer)
    k = layer["id"]
    p, mt = str(path), path.stat().st_mtime_ns
    kind = OV_KIND[k]
    if kind == "acled":
        df, snap = _parquet(p, mt), date.fromisoformat(_snapshot(p, mt))
        default_lo = snap.replace(year=snap.year - ACLED_DEFAULT_YEARS)
        rng = st.sidebar.date_input("Event dates", value=(default_lo, snap),
                                    min_value=date.fromisoformat(df["event_date"].min()), max_value=snap,
                                    key=f"ov_{k}_dates")
        start, end = rng if isinstance(rng, (tuple, list)) and len(rng) == 2 else (default_lo, snap)
        types = st.sidebar.multiselect("Event types", list(OV.ACLED_COLOURS), default=list(OV.ACLED_COLOURS),
                                       key=f"ov_{k}_types")
        return (start.isoformat(), end.isoformat(), tuple(types))
    if kind == "ookla":
        return (tuple(st.sidebar.multiselect("Network", OV.OOKLA_TYPES, default=OV.OOKLA_TYPES, key=f"ov_{k}_net")),)
    if kind == "poi":
        cats = st.sidebar.multiselect("Categories (at least one)", OV.POI_CATEGORIES, default=["health"],
                                      key=f"ov_{k}_cats")
        srcs = st.sidebar.multiselect("Source", ["OSM", "Overture"], default=["OSM", "Overture"], key=f"ov_{k}_src")
        if not cats:
            st.sidebar.warning("Choose at least one category to show these points.")
        return (tuple(cats), tuple(srcs))
    radios = st.sidebar.multiselect("Radio", list(OV.OPENCELLID_COLOURS), default=list(OV.OPENCELLID_COLOURS),
                                    format_func=lambda r: f"{r} ({OV.OPENCELLID_LABEL[r]})", key=f"ov_{k}_radio")
    return (tuple(radios),)


def point_layer(layer: dict, sel: tuple, iso3: tuple):
    """(pydeck layer, rows matching the filters, rows sent) for a ticked point or tile overlay; None if nothing to draw."""
    path = overlay_path(layer)
    if path is None or any(not s for s in sel):
        return None
    kind = OV_KIND[layer["id"]]
    recs, total = overlay_records(kind, str(path), path.stat().st_mtime_ns, iso3, sel, int(layer["inputs"]["cap"]))
    data, id_ = recs.to_dict("records"), f"overlay_{layer['id']}"
    if kind == "ookla":
        lay = pdk.Layer("PolygonLayer", data, id=id_, pickable=True, filled=True, stroked=False,
                        get_polygon="polygon", get_fill_color="color")
    elif kind == "acled":
        lay = pdk.Layer("ScatterplotLayer", data, id=id_, pickable=True, get_position="position",
                        get_fill_color="color", get_radius="radius", radius_units=PIXELS,
                        radius_min_pixels=3, radius_max_pixels=14)
    else:
        lay = pdk.Layer("ScatterplotLayer", data, id=id_, pickable=True, get_position="position",
                        get_fill_color="color", get_radius=4, radius_units=PIXELS,
                        radius_min_pixels=2, radius_max_pixels=8)
    return lay, total, len(recs)


def point_legend(layer: dict, sel: tuple):
    kind = OV_KIND[layer["id"]]
    if kind == "acled":
        chips = chips_html([(t, f"rgb({','.join(map(str, c))})") for t, c in OV.ACLED_COLOURS.items()])
        snap = _snapshot(str(overlay_path(layer)), overlay_path(layer).stat().st_mtime_ns)
        note = (f"Faded = approximate location (precision 2 or 3); radius grows with fatalities. "
                f"ACLED, acleddata.com, snapshot {snap}.")
    elif kind == "ookla":
        chips = chips_html([(f"{lab} Mbps" if lim != float("inf") else ">60 Mbps",
                             f"rgb({','.join(map(str, c))})") for lim, lab, c in OV.OOKLA_BINS])
        note = "Download speed. Crowd-sourced tests; shows where people test, not coverage."
    elif kind == "poi":
        chips = chips_html([(c, f"rgb({','.join(map(str, OV.POI_COLOURS[c]))})") for c in sel[0]])
        note = "Source: OpenStreetMap (Geofabrik, ODbL) and Overture Maps Foundation places (confidence >= 0.5)."
    else:
        chips = chips_html([(OV.OPENCELLID_LABEL[r], f"rgb({','.join(map(str, OV.OPENCELLID_COLOURS[r]))})")
                            for r in OV.OPENCELLID_COLOURS])
        note = ("Crowd-sourced cell records; DRC is mostly 2G records, which reflects who contributes data, "
                "not the network.")
    st.markdown(f"**{html.escape(layer['label'])}:**{chips} <span style='margin-left:12px'>"
                f"{html.escape(note)}</span>", unsafe_allow_html=True)



def buffer_feature(network: str, radius: int) -> dict:
    gj = geojson("rail_buffers.geojson" if network == "corridor" else "rail_buffers_existing.geojson")
    feats = [f for f in gj["features"] if int(f["properties"]["radius_km"]) == int(radius)]
    return {"type": "FeatureCollection", "features": feats}


# ---- helpers ----------------------------------------------------------------------------------------
def query(metrics, by=(), **kw) -> pd.DataFrame:
    """MetricEngine query with the sidebar filters applied."""
    ctx = st.session_state.ctx
    return engine().query(list(metrics), by=list(by), filters=ctx["filters"],
                          start_from=ctx["start_from"], start_to=ctx["start_to"], **kw)


def label(metric: str) -> str:
    return MONEY_LABEL.get(metric) or engine().metrics[metric]["label"]


def definitions(metrics: list[str], extra: str = "") -> None:
    with st.expander("How these numbers are defined"):
        for m in metrics:
            spec = engine().metrics[m]
            shown = MONEY_LABEL.get(m)
            st.markdown(f"**{shown or spec['label']}**" + (f"  (metrics.yaml: *{spec['label']}*)" if shown else "")
                        + f"  \n`{m}` - format: {spec.get('format', '-')}"
                        + (f"  \n{spec['note']}" if spec.get("note") else ""))
        st.markdown("Filters: an activity selected in several provinces is counted **once** (filters use EXISTS, "
                    "not a join). Start-date range filters on the activity's start date." + (f"  \n{extra}" if extra else ""))


def bar(df, x, y, title, color=None, orientation="v", order=None, money=True):
    fig = px.bar(df, x=x, y=y, color=color, title=title, orientation=orientation,
                 category_orders=order or {}, text_auto=False)
    fig.update_layout(margin=dict(l=10, r=10, t=40, b=10), legend_title_text="")
    if money:
        (fig.update_xaxes if orientation == "h" else fig.update_yaxes)(tickprefix="$", tickformat="~s")
    st.plotly_chart(fig, width="stretch")


# ---- sidebar ------------------------------------------------------------------------------------
def awaiting_validation_line() -> str | None:
    """'N activities ($X) awaiting validation, not shown' - 'Not set' submissions, counted on ALL data from the bundle's
    summary_validation_status table (aggregates only). Unfiltered by design; None if the table is absent."""
    try:
        r = engine().query(["activities_awaiting_validation", "funding_awaiting_validation_usd"]).iloc[0]
    except ValueError:                       # bundle built before summary_validation_status existed
        return None
    n = 0 if pd.isna(r.activities_awaiting_validation) else int(r.activities_awaiting_validation)
    if n == 0:
        return None
    return (f"{n} {'activity' if n == 1 else 'activities'} ({fmt_usd(r.funding_awaiting_validation_usd)}) "
            "awaiting validation, not shown")



def sidebar() -> str:
    q = engine()
    st.sidebar.title("LoCoMOTIV")
    page = st.sidebar.radio("Page", PAGES, key="page")
    statuses = q.distinct("validation_status")
    n_all = int(q.query(["mapped_activities"]).iloc[0, 0])
    if statuses == ["Approved"]:
        st.sidebar.info(f"{n_all} activities · approved submissions only")
    else:
        st.sidebar.warning(f"{n_all} activities · includes non-approved submissions ({', '.join(map(str, statuses))})")
    if L.show_draft():
        st.sidebar.error(f"**{L.DRAFT_BADGE}**: draft layers (LOCOMOTIV_SHOW_DRAFT=1) are loaded from data/staging/.")
    pending = awaiting_validation_line()
    if pending:
        st.sidebar.caption(pending)
    st.sidebar.subheader("Filters")
    filters = {}
    for dim, lab, key in FILTERS:
        sel = st.sidebar.multiselect(lab, q.distinct(dim), key=key)
        if sel:
            filters[dim] = sel
    bounds = q.query(["activity_start_date", "activity_end_date"]).iloc[0]
    lo, hi = date.fromisoformat(bounds.activity_start_date), date.fromisoformat(bounds.activity_end_date)
    rng = st.sidebar.date_input("Start date range", value=(lo, hi), min_value=lo, max_value=hi, key="f_dates")
    start_from = start_to = None
    if isinstance(rng, (tuple, list)) and len(rng) == 2:          # only filter when narrowed (keeps undated rows otherwise)
        start_from = rng[0] if rng[0] > lo else None
        start_to = rng[1] if rng[1] < hi else None
    st.session_state.ctx = {"filters": filters, "start_from": start_from, "start_to": start_to}
    n = int(query(["mapped_activities"]).iloc[0, 0])
    st.sidebar.caption(f"{n} of {n_all} activities match the filters.")
    return page


# ---- pages ----------------------------------------------------------------------------------------
def page_overview():
    st.header("Overview")
    kpi_metrics = ["mapped_activities", "activities_under_implementation", "activities_approved",
                   "activities_preparation", "activities_pre_concept", TOTAL]
    k = query(kpi_metrics).iloc[0]
    cols = st.columns(6)
    for c, (m, lab) in zip(cols, [("mapped_activities", "Mapped activities"),
                                  ("activities_under_implementation", "Under implementation"),
                                  ("activities_approved", "Approved"), ("activities_preparation", "Preparation"),
                                  ("activities_pre_concept", "Pre-concept"), (TOTAL, "Total allocated funding")]):
        c.metric(lab, fmt_value(k[m], engine().metrics[m].get("format")))
    a, b = st.columns(2)
    with a:
        bar(query([TOTAL], by=["country"]), "country", TOTAL, "Total allocated funding by country",
            order={"country": COUNTRIES})
    with b:
        bar(query([TOTAL, "mapped_activities"], by=["stage"]), "stage", TOTAL,
            "Pipeline maturity: total allocated funding by stage", order={"stage": cfg.STAGE_ORDER})
    a, b = st.columns(2)
    with a:
        bar(query(["mapped_activities"], by=["country"]), "country", "mapped_activities", "Activities by country",
            order={"country": COUNTRIES}, money=False)
    with b:
        df = query([TOTAL], by=["intervention_type"]).sort_values(TOTAL)
        bar(df, TOTAL, "intervention_type", "Total allocated funding by primary intervention", orientation="h")
    df = query(["mapped_activities"], by=["status"])
    fig = px.pie(df, names="status", values="mapped_activities", hole=0.5, title="Status of activities",
                 category_orders={"status": cfg.STATUS_ORDER})
    st.plotly_chart(fig, width="stretch")
    definitions(kpi_metrics + ["activities_awaiting_validation", "funding_awaiting_validation_usd"])


def page_funding():
    st.header("Funding")
    df = query([TOTAL], by=["funding_group", "country"])
    bar(df, "funding_group", TOTAL, "Total allocated funding by financing agency and country", color="country",
        order={"country": COUNTRIES})
    df = query([CORRIDOR], by=["start_year", "funding_group"]).dropna(subset=["start_year"])
    df["start_year"] = df.start_year.astype(int).astype(str)
    bar(df, "start_year", CORRIDOR, "Annual investment: CORRIDOR funding by start year and financing agency",
        color="funding_group")
    st.caption("Annual Investment uses **corridor funding** ('estimated funding within the Lobito Corridor'), booked "
               "in the activity's start year. The Aug-2026 Power BI report also limited start dates to <= 2028-09-07; "
               "use the sidebar start-date range to reproduce that.")
    definitions([TOTAL, CORRIDOR])


def page_sector():
    st.header("Sector")
    df = query([TOTAL], by=["sector"]).sort_values(TOTAL)
    bar(df, TOTAL, "sector", "Total allocated funding by sector", orientation="h")
    df = query([TOTAL], by=["start_year", "country"]).dropna(subset=["start_year"])
    df["start_year"] = df.start_year.astype(int).astype(str)
    bar(df, "start_year", TOTAL, "Total allocated funding by start year and country", color="country",
        order={"country": COUNTRIES})
    df = query([TOTAL], by=["sector", "country"])
    if len(df):
        grid = df.pivot(index="sector", columns="country", values=TOTAL)      # reshape only (one row per pair)
        grid = grid.reindex(columns=[c for c in COUNTRIES if c in grid.columns])
        fig = px.imshow(grid, aspect="auto", color_continuous_scale="Blues",
                        title="Sector x country: total allocated funding")
        fig.update_traces(text=[[fmt_usd(v) if not pd.isna(v) else "" for v in row] for row in grid.values],
                          texttemplate="%{text}", hovertemplate="%{y} / %{x}: %{text}<extra></extra>")
        st.plotly_chart(fig, width="stretch")
    definitions([TOTAL])


def page_activities():
    st.header("Activities")
    df = query(["activity_start_date", "activity_end_date", TOTAL],
               by=["activity", "project_name", "country", "status", "stage"])
    df["label"] = df.project_name.fillna("(no name)").str.slice(0, 60) + " [" + df.activity.astype(str) + "]"
    dated = df.dropna(subset=["activity_start_date", "activity_end_date"]).sort_values("activity_start_date")
    if len(dated):
        fig = px.timeline(dated, x_start="activity_start_date", x_end="activity_end_date", y="label", color="status",
                          category_orders={"status": cfg.STATUS_ORDER}, title="Activity timeline (start to expected end)",
                          hover_data={"country": True, "stage": True, TOTAL: ":$,.0f", "label": False})
        fig.update_yaxes(autorange="reversed", title="")
        fig.update_layout(height=max(400, 18 * len(dated)), margin=dict(l=10, r=10, t=40, b=10))
        st.plotly_chart(fig, width="stretch")
    if len(dated) < len(df):
        st.caption(f"{len(df) - len(dated)} activities without a start or end date are listed below but not drawn.")
    table = df.drop(columns=["label"]).rename(columns={
        "activity": "Activity ID", "project_name": "Activity", "country": "Country", "status": "Status",
        "stage": "Stage", "activity_start_date": "Start", "activity_end_date": "Expected end",
        TOTAL: MONEY_LABEL[TOTAL]})
    st.dataframe(table, width="stretch", hide_index=True,
                 column_config={MONEY_LABEL[TOTAL]: st.column_config.NumberColumn(format="$%,.0f")})
    definitions(["activity_start_date", "activity_end_date", TOTAL])


# ColorBrewer 5-class schemes, low -> high (hard-coded; the registry's `palette` key picks one). Presentation only.
PALETTES = {
    "Blues": ["#eff3ff", "#bdd7e7", "#6baed6", "#3182bd", "#08519c"],
    "OrRd": ["#fef0d9", "#fdcc8a", "#fc8d59", "#e34a33", "#b30000"],
    "YlOrBr": ["#ffffd4", "#fed98e", "#fe9929", "#d95f0e", "#993404"],
    "Greys": ["#f7f7f7", "#cccccc", "#969696", "#636363", "#252525"],
    "Purples": ["#f2f0f7", "#cbc9e2", "#9e9ac8", "#756bb1", "#54278f"],
    "YlGn": ["#ffffcc", "#c2e699", "#78c679", "#31a354", "#006837"],
}
RDBU = ["#ca0020", "#f4a582", "#f7f7f7", "#92c5de", "#0571b0"]    # diverging: red = under-funded, blue = above share
LOG_FLOOR = 0.6                    # colour scale starts at vmax ** 0.6 (log scale); smaller values get the lightest blue
NO_FUNDING = [235, 235, 235, 90]


def _rgb_of(hex_colour: str) -> list[int]:
    return [int(hex_colour[i:i + 2], 16) for i in (1, 3, 5)]


def ramp(t: float, stops: list[str]) -> list[int]:
    """RGB at position t (0..1) along fixed hex stops, linear between neighbouring stops."""
    pos = max(0.0, min(1.0, t)) * (len(stops) - 1)
    i = min(int(pos), len(stops) - 2)
    a, b, f = _rgb_of(stops[i]), _rgb_of(stops[i + 1]), pos - i
    return [round(a[k] + (b[k] - a[k]) * f) for k in range(3)]


def css_gradient(stops: list[str]) -> str:
    """CSS colour stops for a legend bar, evenly spaced."""
    n = len(stops) - 1
    return ", ".join(f"rgb({','.join(map(str, _rgb_of(h)))}) {100 * i / n:.0f}%" for i, h in enumerate(stops))


def _t(value: float, vmax: float) -> float:
    """Position 0..1 on the logarithmic colour scale."""
    t = math.log10(value) / math.log10(vmax) if vmax > 1 else 1
    return max(0.0, min(1.0, (t - LOG_FLOOR) / (1 - LOG_FLOOR)))


def _fill(value: float, vmax: float) -> list[int]:
    """Sequential colour on a log scale (presentation only)."""
    if not value or value <= 0:
        return NO_FUNDING
    return ramp(_t(value, vmax), PALETTES["Blues"]) + [190]


def legend(vmax: float) -> None:
    """Colour legend for the district fill: logarithmic, ticks are the values at 0, 1/3, 2/3 and 1 of the scale."""
    if vmax <= 1:
        return
    ticks = [vmax ** (LOG_FLOOR + (1 - LOG_FLOOR) * f) for f in (0, 1 / 3, 2 / 3, 1)]
    stops = css_gradient(PALETTES["Blues"])
    labels = "".join(f'<span>{"≤ " if i == 0 else ""}{fmt_usd(v)}</span>' for i, v in enumerate(ticks))
    grey = "rgb(235,235,235)"
    st.markdown(
        f'<div style="font-size:0.8rem;max-width:520px">'
        f'<b>Allocated corridor funding per district</b> (logarithmic colour scale)'
        f'<div style="height:12px;background:linear-gradient(to right, {stops});border:1px solid #ccc"></div>'
        f'<div style="display:flex;justify-content:space-between">{labels}</div>'
        f'<div><span style="display:inline-block;width:12px;height:12px;background:{grey};border:1px solid #ccc;'
        f'vertical-align:middle"></span> no allocated funding</div></div>', unsafe_allow_html=True)


# ---- map layers ------------------------------------------------------------------------------------------
# pydeck turns EVERY plain string argument into a JavaScript expression ("pixels" -> "@@=pixels"), which deck.gl
# evaluates to undefined and then treats as unit 0 = "common" units (~78 km per unit at this zoom): outlines were
# drawn tens to hundreds of km wide (the spikes / black blob). Literal strings must be wrapped in pdk.types.String.
PIXELS = pdk.types.String("pixels")
LINE_STYLE = {"line_width_units": PIXELS, "line_joint_rounded": True, "line_cap_rounded": True}
STYLE = {   # draw order = list order: fill + thin borders, buffer outline, selected outline, railway on top
    "districts": {"get_line_color": [110, 110, 110, 140], "get_line_width": 0.5,
                  "line_width_min_pixels": 0.5, "line_width_max_pixels": 1},
    "buffer":    {"get_line_color": [230, 120, 0, 255], "get_line_width": 2,
                  "line_width_min_pixels": 1.5, "line_width_max_pixels": 3},
    "selected":  {"get_line_color": [60, 60, 60, 200], "get_line_width": 1.5,       # dark grey, visible on red fills
                  "line_width_min_pixels": 1, "line_width_max_pixels": 2},
    "rail":      {"get_line_color": "properties.color", "get_line_width": 3,
                  "line_width_min_pixels": 2, "line_width_max_pixels": 4},
}


def fc(features: list) -> dict:
    return {"type": "FeatureCollection", "features": features}


def map_layers(districts: dict, selected: dict, buffer: dict, rail: dict, overlays: list = (), top: list = (),
               surface: list = ()) -> list:
    """The Map page's deck.gl layers, bottom to top. All GeoJsonLayer (Polygon/MultiPolygon/(Multi)LineString/
    Point) except the optional BitmapLayer surface. Order: districts (fill + thin borders), buffer outline, selected
    outline, overlays, railway, then top overlays (style draw_above_rail, e.g. stations). With a surface, the
    district fill sits below it and the district borders above it."""
    if surface:
        dist = [pdk.Layer("GeoJsonLayer", districts, id="districts", pickable=True, filled=True, stroked=False,
                          get_fill_color="properties.fill"),
                *surface,
                pdk.Layer("GeoJsonLayer", districts, id="district_outlines", filled=False, stroked=True,
                          **LINE_STYLE, **STYLE["districts"])]
    else:
        dist = [pdk.Layer("GeoJsonLayer", districts, id="districts", pickable=True, filled=True, stroked=True,
                          get_fill_color="properties.fill", **LINE_STYLE, **STYLE["districts"])]
    return [
        *dist,
        pdk.Layer("GeoJsonLayer", buffer, id="buffer", filled=False, stroked=True, **LINE_STYLE, **STYLE["buffer"]),
        pdk.Layer("GeoJsonLayer", selected, id="selected", filled=False, stroked=True, **LINE_STYLE, **STYLE["selected"]),
        *overlays,
        pdk.Layer("GeoJsonLayer", rail, id="rail", filled=False, stroked=True, **LINE_STYLE, **STYLE["rail"]),
        *top,
    ]


# Streamlit escapes each {placeholder} value, so features carry plain text in tip_title / tip_body only.
TOOLTIP = {"html": "<b>{tip_title}</b><div style='white-space:pre-line'>{tip_body}</div>",
           "style": {"fontSize": "12px"}}


def overlay_layer(layer: dict) -> pdk.Layer:
    """A registry overlay as a GeoJsonLayer; widths and radii in pixels (literal strings via pdk.types.String)."""
    st_ = layer.get("style", {})
    gj = geojson(overlay_path(layer).name, overlay_path(layer).parent)
    if "point_radius_px" in st_:
        labels = layer.get("tooltip_fields")
        cb = st_.get("color_by")                 # optional per-feature fill, looked up by a property value
        feats = []
        for f in gj["features"]:
            pr = f["properties"]
            name = str(pr.get("name") or "").strip() or "(no name)"
            body = []
            if labels:          # friendly labels, in registry order; only fields with a value
                rows = [(lab, pr.get(raw)) for raw, lab in labels.items()]
            else:               # no tooltip_fields: every field, raw names (as before)
                rows = [(k, v) for k, v in pr.items() if k not in ("name", "licence", "geometry")]
            body += [f"{k}: {v}" for k, v in rows if pd.notna(v) and v not in ("", "None", "nan")]
            props = {"tip_title": name + ("" if layer["publishable"] else "  [DRAFT]"), "tip_body": "\n".join(body)}
            if cb:
                props["fill"] = cb["colors"].get(str(pr.get(cb["field"])), cb["default"])
            feats.append({**f, "properties": props})
        w = st_.get("point_line_width_px", 1)
        outline = ({"stroked": True, "get_line_color": st_["point_line_color"], "get_line_width": w}
                   if "point_line_color" in st_ else {"stroked": False, "get_line_width": 1})
        return pdk.Layer("GeoJsonLayer", fc(feats), id=f"overlay_{layer['id']}", pickable=True, filled=True,
                         point_type=pdk.types.String("circle"),
                         get_fill_color="properties.fill" if cb else st_["point_color"],
                         get_point_radius=st_["point_radius_px"], point_radius_units=PIXELS,
                         point_radius_min_pixels=2, point_radius_max_pixels=8, **LINE_STYLE,
                         line_width_min_pixels=w if "point_line_color" in st_ else 1,
                         line_width_max_pixels=w if "point_line_color" in st_ else 1, **outline)
    w = st_.get("line_width_px", 1)
    return pdk.Layer("GeoJsonLayer", gj, id=f"overlay_{layer['id']}", pickable=False, filled=False, stroked=True,
                     get_line_color=st_.get("line_color", [90, 90, 90, 200]), get_line_width=w,
                     line_width_min_pixels=min(1, w), line_width_max_pixels=max(2, w), **LINE_STYLE)


class VarScale:
    """Colour scale for a registry district variable: linear or log, on the layer's palette; grey = no data/0."""
    def __init__(self, series: pd.Series, scale: str, palette: str = L.DEFAULT_PALETTE):
        v = pd.to_numeric(series, errors="coerce")
        self.scale = scale
        self.stops = PALETTES[palette]
        pos = v[v > 0] if scale == "log" else v.dropna()
        self.lo, self.hi = (float(pos.min()), float(pos.max())) if len(pos) else (0.0, 1.0)

    def t(self, x) -> float | None:
        if x is None or pd.isna(x) or (self.scale == "log" and x <= 0):
            return None
        if self.hi <= self.lo:
            return 1.0
        if self.scale == "log":
            return (math.log10(x) - math.log10(self.lo)) / (math.log10(self.hi) - math.log10(self.lo))
        return (x - self.lo) / (self.hi - self.lo)

    def colour(self, x) -> list[int]:
        t = self.t(x)
        return NO_FUNDING if t is None else ramp(t, self.stops) + [190]

    def value_at(self, t: float) -> float:
        if self.scale == "log":
            return 10 ** (math.log10(self.lo) + t * (math.log10(self.hi) - math.log10(self.lo)))
        return self.lo + t * (self.hi - self.lo)


def var_legend(layer: dict, scale: VarScale) -> None:
    """Legend for a registry variable: units, scale type, vintage and credit from the registry."""
    stops = css_gradient(scale.stops)
    labels = "".join(f"<span>{fmt_value(scale.value_at(f), layer['format'])}</span>" for f in (0, 1 / 3, 2 / 3, 1))
    zero = "zero or no data" if scale.scale == "log" else "no data"
    draft = "" if layer["publishable"] else f'<div style="color:#b00020"><b>{L.DRAFT_BADGE}</b></div>'
    st.markdown(
        f'<div style="font-size:0.8rem;max-width:560px">{draft}'
        f'<b>{html.escape(layer["label"])}</b> ({html.escape(layer["units"])}; {scale.scale} colour scale)'
        f'<div style="height:12px;background:linear-gradient(to right, {stops});border:1px solid #ccc"></div>'
        f'<div style="display:flex;justify-content:space-between">{labels}</div>'
        f'<div><span style="display:inline-block;width:12px;height:12px;background:rgb(235,235,235);'
        f'border:1px solid #ccc;vertical-align:middle"></span> {zero}</div>'
        f'<div style="color:#666">Vintage: {html.escape(layer["vintage"])} · {html.escape(layer["attribution"])} '
        f'({html.escape(layer["licence"])})</div></div>', unsafe_allow_html=True)


GAP_KPIS = ["gap_ratio", "funding_per_person_usd", "funding_shortfall_usd"]
GAP_SCOPES = {"region": "the selected region", "country": "each country"}
GAP_NOT_RATED = [170, 170, 170, 160]        # population below MIN_POP_GAP_RATIO
GAP_OUTSIDE = [255, 255, 255, 60]           # outside the selected region


def gap_colour(ratio: float) -> list[int]:
    """ColorBrewer RdBu on log2(ratio), centred on 1 and clipped at 0.25 and 4: red = under-funded, blue = above share."""
    x = max(-2.0, min(2.0, math.log2(ratio)))
    return ramp((x + 2) / 4, RDBU) + [190]


def gap_legend(scope: str) -> None:
    """Legend for the funding gap ratio: definition, comparison scope and the caveat."""
    stops = css_gradient(RDBU)
    labels = "".join(f"<span>{t}</span>" for t in ("0.25", "0.5", "1", "2", "4"))
    swatch = ('<span style="display:inline-block;width:12px;height:12px;background:rgb({c});border:1px solid #ccc;'
              'vertical-align:middle"></span> {t}')
    st.markdown(
        f'<div style="font-size:0.8rem;max-width:560px">'
        f'<b>Funding gap ratio</b> = district share of corridor funding ÷ district share of population, compared within '
        f'{GAP_SCOPES[scope]}. 1 = in line with population; red = under-funded; blue = above its population share.'
        f'<div style="height:12px;background:linear-gradient(to right, {stops});border:1px solid #ccc"></div>'
        f'<div style="display:flex;justify-content:space-between">{labels}</div>'
        f'<div>{swatch.format(c="235,235,235", t="no allocated funding")} &nbsp; '
        f'{swatch.format(c="170,170,170", t="not rated (population under 10,000)")} &nbsp; '
        f'{swatch.format(c="255,255,255", t="outside the selected region")}</div>'
        f'<div style="color:#666">(indicative: equal split of funding over districts; population: WorldPop 2025 R2025A, '
        f'alpha release)</div></div>', unsafe_allow_html=True)


REGION_KPIS = ["population_within_radius", "population_density_within_radius",
               "funding_per_1000_people_within_radius", "road_km_major_within_radius", "buildings_within_radius"]
ZONE_KPIS = ["population_in_zone", "road_km_major_in_zone", "buildings_in_zone"]
REGION_FILTER_NOTE = (
    "**Population, density, roads and funding per 1,000 people** are district-level: the Country and Province "
    "filters choose the districts; the other filters (sector, agency, status, dates) change only the funding in "
    "'funding per 1,000 people', never the population, area or roads. With the default rule the districts are those "
    "touching the zone, so their totals include the parts of those districts outside the zone; the exact totals "
    "inside the zone are shown in the tooltips.")
CAVEATS = {"funding_per_1000_people_within_radius": "Indicative: each activity's corridor funding is split equally "
                                                    "over its districts. Population: WorldPop 2025 R2025A (alpha release).",
           "population_within_radius": "WorldPop 2025 R2025A, an alpha release.",
           "population_density_within_radius": "WorldPop 2025 R2025A, an alpha release."}


def region_kpis(params: dict) -> None:
    """Second KPI row: district-level region totals (place filters select districts; activity filters only the funding)."""
    q = engine()
    have = [m for m in REGION_KPIS if m in q.metrics]
    try:
        r = query(have, metric_params=params).iloc[0]
    except ValueError as e:                            # e.g. adm2_layers.csv not in the bundle
        st.caption(f"Region population and roads not available: {e}")
        return
    zone = {}
    try:
        zone = query([m for m in ZONE_KPIS if m in q.metrics],
                     metric_params={k: params[k] for k in ("radius_km", "network")}).iloc[0].to_dict()
    except (ValueError, KeyError, IndexError):
        pass
    fmt = {"population_within_radius": fmt_int, "population_density_within_radius": lambda v: f"{v:,.1f} /km²",
           "funding_per_1000_people_within_radius": fmt_usd, "road_km_major_within_radius": lambda v: f"{v:,.0f} km",
           "buildings_within_radius": fmt_int}
    exact = {"population_within_radius": ("population_in_zone", lambda v: f"{v:,.0f} people"),
             "road_km_major_within_radius": ("road_km_major_in_zone", lambda v: f"{v:,.0f} km"),
             "buildings_within_radius": ("buildings_in_zone", lambda v: f"{v:,.0f} buildings")}
    cols = st.columns(len(have))
    for col, m in zip(cols, have):
        spec, v = q.metrics[m], r[m]
        help_ = f"**{spec['label']}**. {spec.get('note', '')}"
        if m in exact and exact[m][0] in zone:
            help_ += f"\n\nExact total inside the {params['radius_km']} km zone: {exact[m][1](zone[exact[m][0]])}."
        if m in CAVEATS:
            help_ += f"\n\n**Caveat:** {CAVEATS[m]}"
        col.metric(spec["label"].split(" (")[0], "-" if v is None or pd.isna(v) else fmt[m](v), help=help_)


def scenario_ok(layer: dict, network: str) -> bool:
    """Travel-time layers carry a scenario: 'existing' for the existing railway, 'with_proposed' for the corridor."""
    scenario = (layer.get("inputs") or {}).get("scenario")
    return scenario is None or scenario == ("existing" if network == "existing" else "with_proposed")


def travel_first(dvars: list[dict]) -> list[dict]:
    """Travel-time options first, with the 2 h population share at the top of them; other layers keep registry order."""
    travel = [l for l in dvars if (l.get("inputs") or {}).get("dataset") == "travel_time_lcstation"]
    travel.sort(key=lambda l: L.colour_key(l) != "pop_share_lcstation_2h")
    return travel + [l for l in dvars if l not in travel]


def unreachable(values: pd.DataFrame, layer: dict, code: str) -> bool:
    """True when no corridor station can be reached from the district's population (within the country)."""
    scen = (layer.get("inputs") or {}).get("scenario")
    col = f"pop_share_lcstation_unreach_{scen}"
    return scen is not None and col in values.columns and bool(values[col].get(code, 0) >= 1)


def page_map():
    st.header("Map: corridor funding allocated to districts")
    c1, c2, c3 = st.columns([1, 1.3, 1.3])
    radius = c1.select_slider("Radius (km)", options=sorted(cfg.RAIL_BUFFER_KM), value=100, key="m_radius")
    rule = c2.radio("Selection rule", list(RULES), format_func=lambda r: RULES[r].replace("R km", f"{radius} km"),
                    key="m_rule")
    network = c3.radio("Railway", list(NETWORKS), format_func=NETWORKS.get, key="m_network")
    st.caption("Railway = Lobito corridor lines (existing and proposed), not the full national networks.")
    params = {"radius_km": radius, "rule": rule, "network": network}
    q = engine()

    region = set(q.region_districts(params))
    tot = query(["corridor_funding_within_radius_usd", "activities_within_radius"], metric_params=params).iloc[0]
    alloc = query(["allocated_funding_usd", "mapped_activities"], by=["district"]).set_index("district")
    a, b, c = st.columns(3)
    a.metric(f"Corridor funding in the selected region", fmt_usd(tot.corridor_funding_within_radius_usd))
    b.metric("Activities with a district in the region", fmt_int(tot.activities_within_radius))
    c.metric("Districts in the region", fmt_int(len(region)))
    region_kpis(params)
    rule_line = st.empty()                               # filled once the colour variable is known

    # ---- Layers (sidebar): every option comes from the registry
    reg = registry()
    values = layer_values()
    dvars = travel_first([l for l in L.visible_layers(reg, "district_variable")
                          if l["id"] in values.columns and scenario_ok(l, network)])
    by_key = {L.colour_key(l): l for l in dvars}           # colour radio key -> this network's layer
    ovls = [l for l in L.visible_layers(reg, "overlay") if overlay_path(l) is not None and scenario_ok(l, network)]
    tag = lambda l: "" if l["publishable"] else "  [DRAFT]"
    st.sidebar.subheader("Colour districts by")
    # colour options grouped by theme; keys are base ids (no scenario suffix), so a choice survives the railway radio
    options = {"Funding": ["funding", "gap_ratio"]}
    for k in by_key:
        options.setdefault(by_key[k]["theme"], []).append(k)
    themes = [t for t in L.THEMES if t in options]
    current = st.session_state.get("l_colour", "funding")
    theme_now = by_key[current]["theme"] if current in by_key else "Funding"
    theme = st.sidebar.radio("Theme", themes, index=themes.index(theme_now), key="l_theme")
    choices = options[theme]
    if st.session_state.get("l_colour") not in choices:
        st.session_state["l_colour"] = choices[0]              # new theme: first option of that theme
    colour_by = st.sidebar.radio("Colour districts by", choices, key="l_colour", label_visibility="collapsed",
                                 format_func=lambda k: "Allocated corridor funding" if k == "funding"
                                 else "Funding gap ratio" if k == "gap_ratio"
                                 else by_key[k]["label"] + tag(by_key[k]))
    st.sidebar.caption("Hover over a district to see its key numbers (population, density, mines, road length) "
                       "whichever variable is coloured.")
    gap_on = colour_by == "gap_ratio"
    gap_scope = (st.sidebar.radio("Compare districts within", list(GAP_SCOPES), format_func=GAP_SCOPES.get,
                                  key="m_gap_scope") if gap_on else "region")
    st.sidebar.subheader("Overlays")
    shown_ovls, sel_by_id = [], {}
    for theme in L.THEMES:                                    # grouped by theme; a theme shows only if it has overlays
        group = [l for l in ovls if l["theme"] == theme]
        if not group:
            continue
        st.sidebar.markdown(f"**{theme}**")
        for l in group:
            if st.sidebar.checkbox(l["label"] + tag(l), value=l["default_visible"], key=f"l_ov_{l['id']}"):
                shown_ovls.append(l)
                if l["builder"] in POINT_BUILDERS:              # controls appear only when the overlay is ticked
                    sel_by_id[l["id"]] = overlay_controls(l)
    countries = st.session_state.ctx["filters"].get("country") or COUNTRIES
    iso3 = tuple(sorted(OV.ISO3[c] for c in countries))       # the country filter applies to every overlay
    var = None if colour_by in ("funding", "gap_ratio") else by_key[colour_by]
    fill_text = ("allocated corridor funding (all districts, independent of the radius)" if colour_by == "funding"
                 else "funding gap ratio (indicative; compared within " + GAP_SCOPES[gap_scope] + ")" if gap_on
                 else f"{var['label']}{tag(var)} (all districts, independent of the radius)")
    rule_line.markdown(f"**Active rule:** districts with {RULES[rule].replace('R km', f'{radius} km')} of the "
                       f"{NETWORKS[network][0].lower() + NETWORKS[network][1:]}. Dark grey outline = selected districts; "
                       f"fill = {fill_text}.")
    if (var is not None and not var["publishable"]) or any(not l["publishable"] for l in shown_ovls):
        st.error(f"**{L.DRAFT_BADGE}**")

    base = geojson("adm2_base.geojson")
    vmax = float(alloc.allocated_funding_usd.max()) if len(alloc) else 1.0
    gq = query(GAP_KPIS, by=["adm2_code"], metric_params={"radius_km": radius, "rule": rule, "network": network,
                                                          "gap_scope": gap_scope})
    gap = gq.set_index("adm2_code") if len(gq) else pd.DataFrame(columns=GAP_KPIS)

    def gap_value(col: str, code: str) -> float | None:
        if code not in gap.index or pd.isna(gap.at[code, col]):
            return None
        return float(gap.at[code, col])

    if var is not None:
        series = values[var["id"]]
        scale = VarScale(series, var["scale"], var.get("palette", L.DEFAULT_PALETTE))
    feats, selected, gap_rows = [], [], []
    # Registry variables shown in every district tooltip, plus the coloured one (once)
    tip_vars = [l for l in dvars if l.get("tooltip") or L.colour_key(l) == colour_by]
    for f in base["features"]:
        p = f["properties"]
        code = p["adm2_code"]
        v = float(alloc.allocated_funding_usd.get(code, 0.0)) if len(alloc) else 0.0
        n = int(alloc.mapped_activities.get(code, 0)) if len(alloc) else 0
        sel = code in region
        ratio = gap_value("gap_ratio", code) if sel else None
        dist = p["dist_to_rail_existing_km" if network == "existing" else "dist_to_rail_km"]
        body = [f"{p['adm1_name']}, {p['country']}"]
        for l in tip_vars:
            x = values[l["id"]].get(code)
            if unreachable(values, l, code):
                shown = "No corridor station reachable within the country"
            elif x is None or pd.isna(x):
                shown = "too few tests" if l["id"].startswith("ookla_") and l["id"].endswith("_mbps") else "no data"
            elif l["units"] == "min" and x > 1440:
                shown = f"{x / 1440:.1f} days"
            else:
                shown = " ".join(s for s in (fmt_value(x, l["format"]), l["units"]) if s)
            body.append(f"{l['label']}{tag(l)}: {shown}")
        body.append(f"Allocated corridor funding: {fmt_usd(v)}")
        body += [f"Activities (by municipality named in KoBo): {n}", f"Distance to rail: {dist:.0f} km",
                 f"In selected region: {'yes' if sel else 'no'}"]
        if sel:
            fpp, shortfall = gap_value("funding_per_person_usd", code), gap_value("funding_shortfall_usd", code)
            body += [f"Funding per person: {'no data' if fpp is None else fmt_usd(fpp)}",
                     f"Gap ratio: {'not rated' if ratio is None else f'{ratio:.2f}'}"
                     + (f" ({GAP_SCOPES[gap_scope]})" if ratio is not None else ""),
                     f"Funding shortfall: {'no data' if shortfall is None else fmt_usd(shortfall)}"]
        if gap_on:
            if not sel:
                fill = GAP_OUTSIDE
            elif v <= 0:
                fill = NO_FUNDING
            elif ratio is None:
                fill = GAP_NOT_RATED
            else:
                fill = gap_colour(ratio)
        elif var is not None:
            fill = scale.colour(series.get(code))
        else:
            fill = _fill(v, vmax)
        feats.append({"type": "Feature", "geometry": f["geometry"],
                      "properties": {"tip_title": p["adm2_name"], "tip_body": "\n".join(body), "fill": fill}})
        if sel:
            selected.append({"type": "Feature", "geometry": f["geometry"], "properties": {}})
        if sel and ratio is not None:
            gap_rows.append({"District": p["adm2_name"], "Province": p["adm1_name"], "Country": p["country"],
                             "Population": values["population"].get(code), "Funding (USD)": v,
                             "Funding per person (USD)": gap_value("funding_per_person_usd", code),
                             "Gap ratio": ratio, "Shortfall (USD)": gap_value("funding_shortfall_usd", code)})
    surfaces = [l for l in shown_ovls if l["builder"] in IMAGE_BUILDERS]
    overlay_layers, top_layers, point_info = [], [], []
    shown_ids = {l["id"] for l in shown_ovls}
    for l in (x for x in ovls if x["id"] in shown_ids):       # registry order keeps the draw stack stable
        if l["builder"] in IMAGE_BUILDERS:
            continue
        if l["builder"] in POINT_BUILDERS:
            built = point_layer(l, sel_by_id[l["id"]], iso3)
            if built is None:                                 # nothing to draw (e.g. no POI category ticked)
                continue
            lay, total, sent = built
            point_info.append((l, sel_by_id[l["id"]], total, sent))
        else:
            lay = overlay_layer(l)
        (top_layers if l.get("style", {}).get("draw_above_rail") else overlay_layers).append(lay)
    for l, _, total, sent in point_info:
        if sent < total:
            st.sidebar.caption(f"{l['label']}: Showing {fmt_int(sent)} of {fmt_int(total)}; narrow the filters.")
    layers = map_layers(fc(feats), fc(selected), buffer_feature(network, radius), rail_layer(network), overlay_layers,
                        top=top_layers, surface=[surface_layer(l) for l in surfaces])
    st.pydeck_chart(CompactDeck(layers=layers, map_provider="carto", map_style="light",
                             initial_view_state=pdk.ViewState(latitude=-11.5, longitude=22.5, zoom=4.3),
                             tooltip=TOOLTIP),
                    width="stretch")
    if gap_on:
        gap_legend(gap_scope)
    elif var is None:
        legend(vmax)
    else:
        var_legend(var, scale)
    for l in surfaces:
        surface_legend(l)
    for l, sel, _, _ in point_info:
        point_legend(l, sel)
    if gap_on and gap_rows:
        st.markdown("**Districts in the selected region, ranked by funding shortfall** (population share minus funding "
                    "share, USD; rated districts only)")
        t = pd.DataFrame(gap_rows).sort_values("Shortfall (USD)", ascending=False)
        st.dataframe(t, hide_index=True, width="stretch", column_config={
            "Population": st.column_config.NumberColumn(format="%.0f"),
            "Funding (USD)": st.column_config.NumberColumn(format="$%.0f"),
            "Funding per person (USD)": st.column_config.NumberColumn(format="$%.2f"),
            "Gap ratio": st.column_config.NumberColumn(format="%.2f"),
            "Shortfall (USD)": st.column_config.NumberColumn(format="$%.0f")})
    for l in shown_ovls:
        st.caption(f"Overlay: **{l['label']}**{tag(l)} - {L.credit_line(l)}.")
    st.caption("Dark grey outline: districts in the selected region. Orange outline: the matching railway buffer. Black line: existing corridor railway; orange line: proposed "
               "Zambia link (hidden when 'existing only' is selected). Railway (c) OpenStreetMap contributors, ODbL; "
               "districts: World Bank Global Administrative Divisions (simplified).")
    definitions(["corridor_funding_within_radius_usd", "activities_within_radius", "allocated_funding_usd"]
                + [m for m in REGION_KPIS + ["funding_in_selected_districts_usd"] + ZONE_KPIS if m in engine().metrics]
                + (GAP_KPIS if gap_on else []),
                extra="The allocation of funding to districts does not depend on the radius; the radius only selects "
                      "which districts are summed.  \n" + REGION_FILTER_NOTE)


def rail_layer(network: str) -> dict:
    gj = geojson("rail_line.geojson")
    feats = []
    for f in gj["features"]:
        status = f["properties"]["status"]
        if network == "existing" and status != "Existing":
            continue
        feats.append({**f, "properties": {**f["properties"],
                                          "color": [30, 30, 30, 255] if status == "Existing" else [230, 120, 0, 255]}})
    return {"type": "FeatureCollection", "features": feats}


def page_key_actions():
    st.header("Key Actions")
    st.info("Data source not yet identified. This page will list policy reforms / key actions once a source exists.")


# ---- main -----------------------------------------------------------------------------------------------
page = sidebar()
{"Overview": page_overview, "Funding": page_funding, "Sector": page_sector, "Activities": page_activities,
 "Map": page_map, "Key Actions": page_key_actions}[page]()

# ---- sidebar footer (last, so it sits below the page's own sidebar controls) ----------------------------
st.sidebar.divider()
st.sidebar.caption("Prototype for discussion. Not an official World Bank product. "
                   "Funding figures are self-reported and indicative.")
with st.sidebar.expander("Data sources and licences"):
    credits = DATA / "CREDITS.md"
    st.markdown(credits.read_text(encoding="utf-8") if credits.exists() else "Credits file not found.")
