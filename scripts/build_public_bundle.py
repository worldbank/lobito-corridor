#!/usr/bin/env python
"""Write the ONLY data the open-source dashboard may read: data/public/.

* drops free-text and internal fields (comments, descriptions, uuid, review flags)
* optionally drops submissions that are not 'Approved' in KoBo  (--approved-only)
* adds the geography layer: adm2_base.geojson (simplified districts + railway variables), rail_buffers[_existing].geojson,
  dim_adm2.csv / adm2_rail_share.csv (district attributes for the metric layer) and link_activity_adm2.csv
  (restricted to the same activities as dim_activity). The GeoJSON files are prepared by
  scripts/build_adm2_base.py, so this script needs no geo extra. adm2_base.geojson is published WITHOUT the
  share_area_within_* properties (they are in adm2_rail_share.csv; the map does not need them).
* writes summary_validation_status.csv: activities and funding for the 'Approved' and 'Not set' validation statuses
  only, counted on ALL submissions before --approved-only (aggregates only: no ids, names or other activity details), so the app can say
  how many submissions are awaiting validation without seeing them
* adds the registry layers (layers/layers.yaml) that are `publishable: true`: their district variables as
  adm2_layers.csv (from data/processed/adm2_layers.parquet) and their overlays (data/processed/overlays/). Draft
  layers live in data/staging/, which this script NEVER reads (enforced below and by tests/test_layers.py).
* adds adm2_zone_totals.csv (exact totals inside each rail buffer, from scripts/build_layers.py) with the columns of
  publishable layers only.
* writes MANIFEST.json: every file this run wrote, with its size, sha256 and the registry layer ids it carries;
  files in the output folder that are NOT in the manifest (left over from older runs, e.g. adm2_boundaries.geojson)
  are listed as a warning only - nothing is deleted
* refuses to publish if any e-mail address is found in any table or GeoJSON it writes, and re-scans every file in
  the output folder at the end (this is the only automated check: phone numbers, personal names etc. are NOT detected)
Never point the app at data/raw-downloads/ - those files contain names and e-mail addresses.

    uv run python scripts/build_public_bundle.py [--approved-only]
"""
import argparse, hashlib, json, re, shutil
from pathlib import Path
import pandas as pd

from locomotiv import config as cfg, layers as L

DROP = ["uuid", "comments", "intervention_other_text", "review_flags", "needs_review", "project_name_raw"]
KEEP_TABLES = ["dim_activity", "bridge_activity_province", "bridge_activity_municipality",
               "bridge_activity_project_type", "bridge_activity_cofinancier", "link_activity_adm2"]
GEO_TABLES = ["dim_adm2", "adm2_rail_share"]                    # district-level, no activity data
GEO_FILES = {"adm2_base.geojson": cfg.ADM2_PUBLIC_GEOJSON, "rail_buffers.geojson": cfg.RAIL_BUFFERS_PUBLIC_GEOJSON,
             "rail_buffers_existing.geojson": cfg.RAIL_BUFFERS_EXISTING_PUBLIC_GEOJSON,
             "rail_line.geojson": cfg.RAIL_LINE_PUBLIC_GEOJSON}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
DROP_GEO_PROPS = {"adm2_base.geojson": re.compile(r"share_area_within_\d+km(_existing)?$")}
SUMMARY_COLS = ["validation_status", "activities", "total_funding_usd", "corridor_funding_usd"]
SUMMARY_STATUSES = ["Approved", "Not set"]   # decided: other statuses (On Hold, Not Approved) are small groups -> not published


def validation_summary(act: pd.DataFrame) -> pd.DataFrame:
    """Counts and funding per validation status, over ALL submissions (call before any filtering); only the
    SUMMARY_STATUSES rows are published."""
    v = act.assign(validation_status=act.validation_status.fillna("Not set"))
    out = (v.groupby("validation_status", dropna=False)
             .agg(activities=("activity_id", "nunique"), total_funding_usd=("funding_total_usd", "sum"),
                  corridor_funding_usd=("funding_corridor_usd", "sum"))
             .reset_index())
    out = out[out.validation_status.isin(SUMMARY_STATUSES)]
    return out[SUMMARY_COLS].sort_values("validation_status").reset_index(drop=True)


def _strip_props(name: str, txt: str) -> str:
    pat = DROP_GEO_PROPS.get(name)
    if not pat:
        return txt
    gj = json.loads(txt)
    for f in gj["features"]:
        f["properties"] = {k: v for k, v in f["properties"].items() if not pat.match(k)}
    return json.dumps(gj, ensure_ascii=False, separators=(",", ":"))


def _not_staging(path: Path) -> Path:
    """Refuse any input under data/staging/ (draft layers, licence pending)."""
    p = Path(path).resolve()
    if p == cfg.STAGING_DIR.resolve() or cfg.STAGING_DIR.resolve() in p.parents:
        raise SystemExit(f"refusing to publish from data/staging/: {path}")
    return Path(path)


def registry_layers(src: Path) -> tuple[pd.DataFrame | None, dict, list[dict]]:
    """Publishable district variables (adm2_code + columns), publishable overlay texts, and the layers included."""
    reg = L.load_registry()
    included, overlays = [], {}
    cols = [l for l in L.layers(reg, "district_variable", publishable=True)]
    table = None
    parquet = _not_staging(src / cfg.ADM2_LAYERS.name)
    if cols and parquet.exists():
        allv = pd.read_parquet(parquet)
        have = [l for l in cols if l["id"] in allv.columns]
        missing = [l["id"] for l in cols if l["id"] not in allv.columns]
        if missing:
            print(f"warning: layers not built yet (run scripts/build_layers.py): {missing}")
        table = allv[["adm2_code"] + [l["id"] for l in have]]
        included += have
    elif cols:
        print(f"warning: {parquet} missing: no district layers published (run scripts/build_layers.py)")
    for l in L.layers(reg, "overlay", publishable=True):
        names = L.overlay_files(l)
        files = [_not_staging(src / cfg.OVERLAY_DIR.name / n) for n in names]
        if not all(f.exists() for f in files):
            print(f"warning: overlay {l['id']} not built yet ({', '.join(names)} in {cfg.OVERLAY_DIR})")
            continue
        for n, f in zip(names, files):
            if n.endswith(".parquet"):
                _check_parquet(f)
            overlays[L.overlay_subdir(l) + n] = f.read_bytes() if n.endswith((".png", ".parquet")) else f.read_text(encoding="utf-8")
        included.append(l)
    return table, overlays, included


ZONE_PUBLIC = "adm2_zone_totals.csv"


def _check_parquet(f: Path) -> None:
    """Refuse a parquet overlay with an e-mail address in any text column (the bytes are not scanned as text)."""
    df = pd.read_parquet(f)
    text = df.select_dtypes(include=["object", "string"]).astype(str)
    if text.apply(lambda c: c.str.contains(EMAIL)).any().any():
        raise SystemExit(f"E-mail address found in {f.name}; refusing to publish")


def zone_totals_public(src: Path) -> tuple[pd.DataFrame | None, list[str]]:
    """Exact zone totals with the columns of publishable layers only (None if not built)."""
    f = _not_staging(src / cfg.ADM2_ZONE_TOTALS.name)
    if not f.exists():
        print(f"warning: {f} missing: no zone totals published (run scripts/build_layers.py)")
        return None, []
    reg = L.load_registry()
    pub = [i for i in (reg.get("zone_totals") or {}).get("layers", []) if L.by_id(reg)[i]["publishable"]]
    z = pd.read_parquet(f)
    pub = [i for i in pub if i in z.columns]
    return z[["adm2_code", "network", "radius_km"] + pub], pub


def build(src: Path = cfg.OUT_DIR, out: Path = cfg.PUBLIC_DIR, approved_only: bool = False) -> dict:
    """Write the public bundle from pipeline output `src` to `out`; returns {"activities": n, "files": n}."""
    _not_staging(src); _not_staging(out)
    out.mkdir(parents=True, exist_ok=True)
    act = pd.read_csv(src / "dim_activity.csv", dtype={"activity_id": str}, encoding="utf-8-sig")
    summary = validation_summary(act)                     # before --approved-only, by design
    if approved_only:
        act = act[act.validation_status == "Approved"]
    keep = set(act.activity_id)
    tables = {"dim_activity": act.drop(columns=[c for c in DROP if c in act.columns]),
              "summary_validation_status": summary}
    for t in KEEP_TABLES[1:]:
        b = pd.read_csv(src / f"{t}.csv", dtype={"activity_id": str}, encoding="utf-8-sig")
        tables[t] = b[b.activity_id.isin(keep)]

    for t in GEO_TABLES:
        tables[t] = pd.read_csv(src / f"{t}.csv", encoding="utf-8-sig")
    geo_text = {}
    for name, path in GEO_FILES.items():
        if not path.exists():
            raise SystemExit(f"{path} missing: run `uv run python scripts/build_adm2_base.py` first")
        geo_text[name] = _strip_props(name, path.read_text(encoding="utf-8"))
    layer_table, overlay_text, included = registry_layers(src)
    if layer_table is not None:
        tables[L.DISTRICT_PUBLIC.removesuffix(".csv")] = layer_table
    zone_table, zone_ids = zone_totals_public(src)
    if zone_table is not None:
        tables[ZONE_PUBLIC.removesuffix(".csv")] = zone_table
    geo_text.update(overlay_text)

    # scan everything BEFORE writing anything
    for name, df in tables.items():
        text = df.select_dtypes(include=["object", "string"]).astype(str)
        if text.apply(lambda c: c.str.contains(EMAIL)).any().any():
            raise SystemExit(f"E-mail address found in {name}; refusing to publish")
    for name, txt in geo_text.items():
        if isinstance(txt, str) and EMAIL.search(txt):
            raise SystemExit(f"E-mail address found in {name}; refusing to publish")

    written = []
    out.joinpath("overlays").mkdir(exist_ok=True)
    for name, df in tables.items():
        df.to_csv(out / f"{name}.csv", index=False, encoding="utf-8-sig"); written.append(f"{name}.csv")
    for name, txt in geo_text.items():
        if isinstance(txt, bytes):
            (out / name).write_bytes(txt)
        else:
            (out / name).write_text(txt, encoding="utf-8")
        written.append(name)
    written.append("CREDITS.md")
    (out / "CREDITS.md").write_text(
        "# Data credits\n* Activity data: LoCoMOTIV / KoBo tracker (aggregated, contact fields removed).\n"
        "* ADM2 boundaries: World Bank Global Administrative Divisions (WB GAD), simplified (see data/processed/SOURCES.md).\n"
        "* Railway line and buffers: derived from LC_MergedRailways (OpenStreetMap-based, (c) OpenStreetMap contributors, ODbL).\n"
        + "".join(f"* {L.credit_line(l)}.\n" for l in included), encoding="utf-8")

    layer_ids = {L.DISTRICT_PUBLIC: [l["id"] for l in included if l["kind"] == "district_variable"]}
    for l in included:
        if l["kind"] == "overlay":
            layer_ids.update({L.overlay_subdir(l) + f: [l["id"]] for f in L.overlay_files(l)})
    layer_ids[ZONE_PUBLIC] = zone_ids
    write_manifest(out, written, layer_ids)

    # final scan of every file now in the folder (including files this script did not write)
    bad = [f.name for f in sorted(out.iterdir()) if f.is_file() and EMAIL.search(f.read_text(encoding="utf-8", errors="ignore"))]
    if bad:
        raise SystemExit(f"E-mail address found in {bad} in {out}")
    unlisted = unlisted_files(out)
    for f in unlisted:
        print(f"warning: {f} is in {out} but not in {MANIFEST} (not written by this run; left in place)")
    return {"activities": len(act), "files": sum(1 for f in out.iterdir() if f.is_file()),
            "layers": [l["id"] for l in included], "unlisted": unlisted}


MANIFEST = "MANIFEST.json"
STATIC_DIR = cfg.ROOT / "app" / "static"


def write_manifest(out: Path, written: list[str], layer_ids: dict) -> dict:
    """MANIFEST.json: one entry per file written by this run (file, bytes, sha256, layer_ids)."""
    files = []
    for name in sorted(written):
        b = (out / name).read_bytes()
        files.append({"file": name, "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest(),
                      "layer_ids": layer_ids.get(name, [])})
    m = {"generated_by": "scripts/build_public_bundle.py", "files": files}
    (out / MANIFEST).write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")
    return m


def unlisted_files(out: Path) -> list[str]:
    """Files in `out` that the manifest does not list (warning only)."""
    f = out / MANIFEST
    listed = {e["file"] for e in json.loads(f.read_text(encoding="utf-8"))["files"]} if f.exists() else set()
    return sorted(p.name for p in out.iterdir() if p.is_file() and p.name not in listed | {MANIFEST})


def check_manifest(out: Path) -> list[str]:
    """Problems with files the manifest lists: missing, or size / sha256 differs."""
    m = json.loads((out / MANIFEST).read_text(encoding="utf-8"))
    bad = []
    for e in m["files"]:
        p = out / e["file"]
        if not p.exists():
            bad.append(f"{e['file']}: missing")
        elif p.stat().st_size != e["bytes"] or hashlib.sha256(p.read_bytes()).hexdigest() != e["sha256"]:
            bad.append(f"{e['file']}: changed since the bundle was built")
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, default=cfg.OUT_DIR)
    ap.add_argument("--out", type=Path, default=cfg.PUBLIC_DIR)
    ap.add_argument("--approved-only", action="store_true")
    a = ap.parse_args()
    r = build(a.src, a.out, a.approved_only)
    print(f"public bundle: {r['activities']} activities -> {a.out}  (e-mail scan clean: {r['files']} files)")
    print(f"registry layers published: {r['layers']}")
    STATIC_DIR.mkdir(parents=True, exist_ok=True)              # image overlays are served by URL (enableStaticServing)
    for png in sorted((a.out / "overlays").glob("*.png")):
        shutil.copyfile(png, STATIC_DIR / png.name)
    print(f"copied {len(list((a.out / 'overlays').glob('*.png')))} overlay PNG(s) to {STATIC_DIR}")


if __name__ == "__main__":
    main()
