"""Map overlays: filters, caps, colours and plain-text tooltips for the point and tile overlays (no Streamlit here).

The app reads data/public/overlays/*.parquet (built by scripts/build_overlays.py), filters them by the country
filter and the overlay's own controls, caps the rows sent to the browser, and turns them into pydeck records.
"""
from __future__ import annotations

import re

import pandas as pd

ISO3 = {"Angola": "AGO", "DRC": "COD", "Zambia": "ZMB"}          # the app's country filter -> ISO3 in the files

ACLED_COLOURS = {                                                  # six event types
    "Battles": [215, 48, 39],
    "Violence against civilians": [118, 42, 131],
    "Explosions/Remote violence": [244, 109, 67],
    "Riots": [254, 192, 70],
    "Protests": [69, 117, 180],
    "Strategic developments": [120, 120, 120],
}
ACLED_ALPHA_APPROX = 89                                            # about 35% opacity for geo_precision 2 or 3
OOKLA_BINS = [(5, "under 5", [215, 25, 28]), (15, "5-15", [253, 174, 97]), (30, "15-30", [255, 255, 191]),
              (60, "30-60", [166, 217, 106]), (float("inf"), "over 60", [26, 150, 65])]   # Mbps download
OPENCELLID_COLOURS = {"GSM": [228, 26, 28], "UMTS": [55, 126, 184], "LTE": [77, 175, 74], "NR": [152, 78, 163]}
OPENCELLID_LABEL = {"GSM": "2G", "UMTS": "3G", "LTE": "4G", "NR": "5G"}
POI_COLOURS = {"health": [227, 26, 28], "education": [31, 120, 180], "markets_retail": [255, 127, 0],
               "finance": [106, 61, 154], "fuel": [255, 215, 0], "lodging": [51, 160, 44], "government": [166, 86, 40]}
POI_CATEGORIES = list(POI_COLOURS)
OOKLA_TYPES = ["mobile", "fixed"]


def sanitise(value) -> str:
    """Plain text for tooltips: the tooltip is an HTML template, so '&', '<' and '>' are replaced."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    s = str(value)
    return s.replace("&", " and ").replace("<", "under ").replace(">", "over ").strip()


def wkt_polygon(wkt: str) -> list[list[float]]:
    """Ring of [lon, lat] pairs from a WKT POLYGON string (the tiles are stored as 4 corners)."""
    nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", wkt)]
    return [[nums[i], nums[i + 1]] for i in range(0, len(nums) - 1, 2)]


def capped(df: pd.DataFrame, cap: int) -> tuple[pd.DataFrame, int]:
    """(rows to send, rows that match the filters)."""
    return df.head(cap), len(df)


def acled_view(df: pd.DataFrame, iso3: list[str], types: list[str], start: str, end: str) -> pd.DataFrame:
    """ACLED rows for the country, event type and date window (ISO dates), newest first."""
    m = df["iso3"].isin(iso3) & df["event_type"].isin(types) & (df["event_date"] >= start) & (df["event_date"] <= end)
    return df.loc[m].sort_values("event_date", ascending=False)


def acled_points(df: pd.DataFrame) -> pd.DataFrame:
    """Records for a ScatterplotLayer: position, colour (alpha drops for approximate locations), radius, tooltip."""
    out = []
    for r in df.itertuples(index=False):
        colour = list(ACLED_COLOURS.get(r.event_type, [120, 120, 120]))
        approx = r.geo_precision in (2, 3)
        colour = colour + [ACLED_ALPHA_APPROX if approx else 230]
        body = [f"Date: {sanitise(r.event_date)}",
                f"Type: {sanitise(r.event_type)} / {sanitise(r.sub_event_type)}",
                f"Fatalities: {int(r.fatalities)}",
                f"Location: {sanitise(r.location)}",
                f"District: {sanitise(r.admin2)}",
                (f"approximate location (precision {int(r.geo_precision)})" if approx
                 else f"Precision: {int(r.geo_precision)}")]
        out.append({"position": [float(r.lon), float(r.lat)], "color": colour,
                    "radius": 3 + 2 * float(r.fatalities) ** 0.5,
                    "tip_title": f"ACLED {sanitise(r.event_type)}", "tip_body": "\n".join(body)})
    return pd.DataFrame(out, columns=["position", "color", "radius", "tip_title", "tip_body"])


def ookla_view(df: pd.DataFrame, iso3: list[str], types: list[str]) -> pd.DataFrame:
    return df[df["iso3"].isin(iso3) & df["type"].isin(types)]


def ookla_polygons(df: pd.DataFrame) -> pd.DataFrame:
    """Records for a PolygonLayer: ring, colour by download bin, tooltip."""
    out = []
    for r in df.itertuples(index=False):
        mbps = r.avg_d_kbps / 1000
        colour = next(c for lim, _, c in OOKLA_BINS if mbps < lim)
        body = [f"Radio: {sanitise(r.type)}",
                f"Download: {mbps:.1f} Mbps",
                f"Upload: {r.avg_u_kbps / 1000:.1f} Mbps",
                f"Latency: {int(r.avg_lat_ms)} ms",
                f"Tests: {int(r.tests)}, devices: {int(r.devices)}"]
        out.append({"polygon": wkt_polygon(r.tile), "color": colour + [160],
                    "tip_title": "Speed tests (Ookla, 2026 Q3)", "tip_body": "\n".join(body)})
    return pd.DataFrame(out, columns=["polygon", "color", "tip_title", "tip_body"])


def poi_view(df: pd.DataFrame, iso3: list[str], categories: list[str], sources: list[str]) -> pd.DataFrame:
    return df[df["iso3"].isin(iso3) & df["category"].isin(categories) & df["source"].isin(sources)]


def poi_points(df: pd.DataFrame) -> pd.DataFrame:
    out = []
    for r in df.itertuples(index=False):
        name = sanitise(r.name) or "(no name)"
        sub = f" / {sanitise(r.subcategory)}" if sanitise(r.subcategory) else ""
        body = [f"Category: {sanitise(r.category)}{sub}", f"Source: {sanitise(r.source)}"]
        out.append({"position": [float(r.lon), float(r.lat)], "color": POI_COLOURS[r.category] + [220],
                    "tip_title": name, "tip_body": "\n".join(body)})
    return pd.DataFrame(out, columns=["position", "color", "tip_title", "tip_body"])


def cell_view(df: pd.DataFrame, iso3: list[str], radios: list[str]) -> pd.DataFrame:
    return df[df["iso3"].isin(iso3) & df["radio"].isin(radios)]


def cell_points(df: pd.DataFrame) -> pd.DataFrame:
    out = []
    for r in df.itertuples(index=False):
        body = [f"Radio: {r.radio} ({OPENCELLID_LABEL.get(r.radio, '')})",
                f"Operator code: {int(r.net)}",
                f"Range: {int(r.range_m)} m",
                f"Samples: {int(r.samples)}",
                f"Last updated: {sanitise(r.updated)}"]
        out.append({"position": [float(r.lon), float(r.lat)], "color": OPENCELLID_COLOURS[r.radio] + [220],
                    "tip_title": "Cell record (OpenCelliD)", "tip_body": "\n".join(body)})
    return pd.DataFrame(out, columns=["position", "color", "tip_title", "tip_body"])
