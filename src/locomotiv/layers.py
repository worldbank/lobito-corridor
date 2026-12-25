"""Layer registry (layers/layers.yaml): loading, validation and where each layer's output lives.

No geo dependencies: the Streamlit app and the bundle script import this. The builders that compute the layers
are in locomotiv.layer_build (needs the `geo` extra) and run from scripts/build_layers.py.

Where outputs go
* district_variable, publishable: data/processed/adm2_layers.parquet -> (bundle) data/public/adm2_layers.csv
* district_variable, draft:       data/processed/adm2_layers.parquet  + data/staging/adm2_layers_draft.csv
* overlay, publishable:           data/processed/overlays/overlay_<id>.geojson -> (bundle) data/public/
* overlay, draft:                 data/staging/overlay_<id>.geojson
data/staging/ is git-ignored, never copied to data/public/, and read by the app only with LOCOMOTIV_SHOW_DRAFT=1.
"""
from __future__ import annotations
import os
from pathlib import Path

import yaml

from . import config as cfg

BUILDERS = ("raster_zonal_sum", "travel_time_raster_zonal", "ratio_of_two_variables", "vector_length_by_class",
            "point_count", "nearest_point_distance", "nearest_class_distance", "vector_overlay", "travel_time_surface",
            "building_zonal", "processed_district_column", "point_overlay", "tile_overlay", "density_image")
THEMES = ("Funding", "People", "Access", "Infrastructure", "Risk", "Activity")   # district_variable `theme:` (app colour radio)
SURFACE_BUILDER = "travel_time_surface"        # overlay drawn as a PNG (scripts/build_travel_time_overlay.py)
# overlays built outside build_layers.py: scripts/build_overlays.py (parquet) and scripts/build_building_overlay.py (PNG)
OVERLAY_BUILDERS = ("point_overlay", "tile_overlay", "density_image")
OVERLAY_THEMES = THEMES   # overlay `theme:` groups the sidebar ticks
SURFACE_SCENARIOS = ("existing", "with_proposed")
KINDS = ("district_variable", "overlay")
SCALES = ("linear", "log")
FORMATS = ("integer", "decimal1", "decimal2", "usd", "percent")
PALETTES = ("Blues", "OrRd", "YlOrBr", "Greys", "Purples", "YlGn")   # ColorBrewer sequential; the app holds the hex stops
DEFAULT_PALETTE = "Blues"
REQUIRED = ("id", "label", "kind", "builder", "inputs", "units", "format", "scale", "description", "licence",
            "attribution", "vintage", "default_visible", "publishable")
DISTRICT_PUBLIC = "adm2_layers.csv"          # in data/public/
DISTRICT_DRAFT = "adm2_layers_draft.csv"     # in data/staging/
DRAFT_ENV = "LOCOMOTIV_SHOW_DRAFT"
DRAFT_BADGE = "Draft - licence pending, not for release"


def load_registry(path: Path = cfg.LAYERS_SPEC) -> dict:
    with open(path, encoding="utf-8") as f:
        reg = yaml.safe_load(f)
    errors = validate(reg)
    if errors:
        raise ValueError(f"{path}: " + "; ".join(errors))
    return reg


def _is_colour(c) -> bool:
    """[r, g, b] or [r, g, b, a] with integer values 0-255."""
    return (isinstance(c, list) and len(c) in (3, 4)
            and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in c))


def validate(reg: dict) -> list[str]:
    """Schema check: required keys, fixed builder list, kinds, scales, formats, unique ids, known datasets."""
    errs, seen = [], set()
    datasets = reg.get("datasets", {}) or {}
    for i, l in enumerate(reg.get("layers", []) or []):
        lid = l.get("id", f"#{i}")
        missing = [k for k in REQUIRED if k not in l]
        if missing:
            errs.append(f"{lid}: missing {missing}")
            continue
        if lid in seen:
            errs.append(f"{lid}: duplicate id")
        seen.add(lid)
        if l["builder"] not in BUILDERS:
            errs.append(f"{lid}: builder {l['builder']!r} not in {BUILDERS}")
        if l["kind"] not in KINDS:
            errs.append(f"{lid}: kind {l['kind']!r} not in {KINDS}")
        if l["scale"] not in SCALES:
            errs.append(f"{lid}: scale {l['scale']!r} not in {SCALES}")
        if l["format"] not in FORMATS:
            errs.append(f"{lid}: format {l['format']!r} not in {FORMATS}")
        if not isinstance(l["publishable"], bool) or not isinstance(l["default_visible"], bool):
            errs.append(f"{lid}: publishable/default_visible must be true or false")
        ds = (l["inputs"] or {}).get("dataset")
        if ds is not None and ds not in datasets:
            errs.append(f"{lid}: unknown dataset {ds!r}")
        if l["kind"] == "overlay" and l["builder"] not in ("vector_overlay", SURFACE_BUILDER, *OVERLAY_BUILDERS):
            errs.append(f"{lid}: overlays use the vector_overlay, travel_time_surface or point/tile/density builder")
        if l["kind"] == "overlay" and l["builder"] in OVERLAY_BUILDERS and not l.get("theme") in OVERLAY_THEMES:
            errs.append(f"{lid}: overlay needs theme in {OVERLAY_THEMES}")
        if l["kind"] == "overlay" and l.get("theme") is not None and l["theme"] not in OVERLAY_THEMES:
            errs.append(f"{lid}: theme {l['theme']!r} not in {OVERLAY_THEMES}")
        if l["builder"] == SURFACE_BUILDER and (l["kind"] != "overlay"
                                                or (l.get("inputs") or {}).get("scenario") not in SURFACE_SCENARIOS):
            errs.append(f"{lid}: travel_time_surface is an overlay with inputs.scenario in {SURFACE_SCENARIOS}")
        if "tooltip" in l and not isinstance(l["tooltip"], bool):
            errs.append(f"{lid}: tooltip must be true or false")
        if l.get("tooltip") and l["kind"] != "district_variable":
            errs.append(f"{lid}: tooltip applies to district_variable layers only")
        if l["kind"] == "district_variable" and l.get("theme") not in THEMES:
            errs.append(f"{lid}: district_variable needs theme in {THEMES}")
        tf = l.get("tooltip_fields")
        if tf is not None and (not isinstance(tf, dict) or not all(isinstance(v, str) for v in tf.values())):
            errs.append(f"{lid}: tooltip_fields must map raw field names to label strings")
        if tf is not None and l["kind"] != "overlay":
            errs.append(f"{lid}: tooltip_fields applies to overlay layers only")
        if "palette" in l and (l["kind"] != "district_variable" or l["palette"] not in PALETTES):
            errs.append(f"{lid}: palette must be one of {PALETTES} on a district_variable layer")
        if "draw_above_rail" in (l.get("style") or {}) and (l["kind"] != "overlay"
                                                             or not isinstance(l["style"]["draw_above_rail"], bool)):
            errs.append(f"{lid}: style.draw_above_rail must be true or false on an overlay")
        st = l.get("style") or {}
        point_keys = {"point_line_color", "point_line_width_px", "color_by"} & set(st)
        if point_keys and (l["kind"] != "overlay" or "point_color" not in st):
            errs.append(f"{lid}: {sorted(point_keys)} need an overlay with style.point_color")
        if "point_line_color" in st and not _is_colour(st["point_line_color"]):
            errs.append(f"{lid}: style.point_line_color must be [r, g, b] or [r, g, b, a] with values 0-255")
        if "point_line_width_px" in st and not (isinstance(st["point_line_width_px"], (int, float))
                                                 and not isinstance(st["point_line_width_px"], bool)
                                                 and st["point_line_width_px"] > 0):
            errs.append(f"{lid}: style.point_line_width_px must be a positive number")
        if "color_by" in st:
            cb = st["color_by"]
            ok = (isinstance(cb, dict) and isinstance(cb.get("field"), str) and isinstance(cb.get("colors"), dict)
                  and _is_colour(cb.get("default")) and all(_is_colour(c) for c in cb["colors"].values()))
            if not ok:
                errs.append(f"{lid}: style.color_by needs field (text), colors (value -> colour) and default; "
                            "each colour [r, g, b] or [r, g, b, a] with values 0-255")
    for name, ds in datasets.items():
        if "keep_outside" in ds and (ds.get("type") != "points_vector" or not isinstance(ds["keep_outside"], bool)):
            errs.append(f"dataset {name}: keep_outside must be true or false on a points_vector dataset")
        if ds.get("type") == "vector_single":
            if not isinstance(ds.get("path"), str) or "paths" in ds:
                errs.append(f"dataset {name}: vector_single needs one 'path' (and no 'paths')")
            if not ds.get("class_field") or not ds.get("id_field"):
                errs.append(f"dataset {name}: vector_single needs class_field and id_field")
        if "layer" in ds and (ds.get("type") != "points_vector" or not isinstance(ds["layer"], str) or not ds["layer"]):
            errs.append(f"dataset {name}: layer must be a non-empty string on a points_vector dataset")
        if "facilities" in ds:
            f = ds["facilities"]
            keys = ("type_field", "operator_field", "status_field")
            if ds.get("type") != "points_vector" or not isinstance(f, dict) or not all(f.get(k) for k in keys):
                errs.append(f"dataset {name}: facilities needs type_field, operator_field and status_field "
                            f"on a points_vector dataset")
    return errs


def layers(reg: dict, kind: str | None = None, publishable: bool | None = None) -> list[dict]:
    return [l for l in reg["layers"] if (kind is None or l["kind"] == kind)
            and (publishable is None or l["publishable"] == publishable)]


def by_id(reg: dict) -> dict[str, dict]:
    return {l["id"]: l for l in reg["layers"]}


def colour_key(layer: dict) -> str:
    """Colour-radio key: a travel-time layer's id without its railway-scenario suffix, so one choice serves both networks."""
    scen = (layer.get("inputs") or {}).get("scenario")
    return layer["id"][: -len(scen) - 1] if scen else layer["id"]


def overlay_file(layer: dict) -> str:
    return f"overlay_{layer['id']}.geojson"


def surface_files(layer: dict) -> tuple[str, str]:
    """(PNG, JSON sidecar) written by scripts/build_travel_time_overlay.py for a travel_time_surface overlay."""
    scen = layer["inputs"]["scenario"]
    return f"tt_lcstation_{scen}.png", f"tt_lcstation_{scen}.json"


def overlay_files(layer: dict) -> list[str]:
    """File names an overlay has in data/processed/overlays/ (the bundle copies them to the public bundle)."""
    b = layer["builder"]
    if b == SURFACE_BUILDER:
        return list(surface_files(layer))
    if b in ("point_overlay", "tile_overlay"):          # scripts/build_overlays.py
        return [f"{layer['inputs']['file']}.parquet"]
    if b == "density_image":                            # scripts/build_building_overlay.py
        return [f"{layer['inputs']['file']}.png", f"{layer['inputs']['file']}.json"]
    return [overlay_file(layer)]


def overlay_subdir(layer: dict) -> str:
    """Folder inside data/public/ for an overlay: vector overlays sit at the top level, the rest in overlays/."""
    return "" if layer["builder"] == "vector_overlay" else "overlays/"


def show_draft() -> bool:
    return os.environ.get(DRAFT_ENV, "") == "1"


def visible_layers(reg: dict, kind: str, draft: bool | None = None) -> list[dict]:
    """Layers the app may offer: publishable ones always, drafts only with LOCOMOTIV_SHOW_DRAFT=1."""
    draft = show_draft() if draft is None else draft
    return [l for l in layers(reg, kind) if l["publishable"] or draft]


def credit_line(layer: dict) -> str:
    return f"{layer['label']}: {layer['attribution']} ({layer['licence']}; {layer['vintage']})"
