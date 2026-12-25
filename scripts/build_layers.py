#!/usr/bin/env python
"""Build every layer in the registry (layers/layers.yaml). Needs the `geo` extra and data/processed/adm2_base.parquet.

    uv run python scripts/build_layers.py [--only id1,id2] [--skip-zones]

Writes
* data/processed/adm2_layers.parquet           one row per adm2_code, one column per district_variable (all layers)
* data/processed/adm2_zone_totals.parquet      exact totals inside each rail buffer, per district piece (zone_totals)
* data/processed/overlays/overlay_<id>.geojson publishable overlays (the bundle copies them to data/public/)
* data/staging/adm2_layers_draft.csv           draft (publishable: false) district variables
* data/staging/overlay_<id>.geojson            draft overlays
* data/staging/LICENCE_<dataset>.txt           licence texts of draft sources, verbatim
* data/processed/adm2_layers_report.txt, *_pairs.csv     build report and QA tables
* SOURCES.md blocks in data/processed/ and data/staging/
"""
import argparse, json, shutil, time
from datetime import date

import geopandas as gpd
import pandas as pd

from locomotiv import config as cfg, layers as L
from locomotiv.layer_build import BUILDER_FUNCS, Ctx, order, zone_totals

START, END = "<!-- layers:start -->", "<!-- layers:end -->"


def write_block(path, text):
    """Replace (or append) the layers block in a SOURCES.md, keeping everything else."""
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if START in old:
        old = old[:old.index(START)].rstrip() + "\n" + old[old.index(END) + len(END):].lstrip()
    path.write_text(old.rstrip() + f"\n\n{START}\n{text.strip()}\n{END}\n", encoding="utf-8")


def sources_md(layers, title):
    rows = "\n".join(f"| `{l['id']}` | {l['kind']} | {l['builder']} | {l['units']} | {l['licence']} | {l['attribution']} | {l['vintage']} |"
                     for l in layers)
    return (f"## {title} (scripts/build_layers.py, {date.today()})\n\n"
            "| Layer | Kind | Builder | Units | Licence | Attribution | Vintage |\n|---|---|---|---|---|---|---|\n" + rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="comma-separated layer ids (their inputs are built too)")
    ap.add_argument("--skip-zones", action="store_true", help="do not rebuild adm2_zone_totals (also skipped with --only)")
    a = ap.parse_args()
    reg = L.load_registry()
    base = gpd.read_parquet(cfg.ADM2_BASE)[["adm2_code", "adm2_name", "iso3", "area_km2", "geometry"]]
    ctx = Ctx(reg=reg, base=base)
    todo = order(reg)
    if a.only:
        keep = set(a.only.split(","))
        todo = [l for l in todo if l["id"] in keep or any(l["id"] == v for k in keep
                for v in L.by_id(reg)[k]["inputs"].values() if isinstance(v, str))]

    overlays = {}
    for l in todo:
        t = time.time()
        if l["builder"] == L.SURFACE_BUILDER or l["builder"] in L.OVERLAY_BUILDERS:   # PNG surfaces and point/tile/density overlays: own scripts
            continue
        ctx.log(f"[{l['id']}] {l['builder']}{'' if l['publishable'] else '  (DRAFT)'}")
        res = BUILDER_FUNCS[l["builder"]](l, ctx)
        (overlays if l["kind"] == "overlay" else ctx.columns)[l["id"]] = res
        ctx.log(f"  ({time.time() - t:.0f} s)")

    # ---- district variables
    if ctx.columns:
        new = pd.DataFrame(ctx.columns).rename_axis("adm2_code").reset_index()
        if a.only and cfg.ADM2_LAYERS.exists():                   # partial rebuild: keep the other columns
            old = pd.read_parquet(cfg.ADM2_LAYERS)
            new = old.drop(columns=[c for c in new.columns if c != "adm2_code" and c in old.columns]).merge(new, on="adm2_code")
        new.to_parquet(cfg.ADM2_LAYERS, index=False)
        ctx.log(f"wrote {cfg.ADM2_LAYERS.relative_to(cfg.ROOT)}: {len(new)} districts x {len(new.columns) - 1} variables")
        draft = [l["id"] for l in L.layers(reg, "district_variable", publishable=False) if l["id"] in new.columns]
        if draft:
            cfg.STAGING_DIR.mkdir(parents=True, exist_ok=True)
            new[["adm2_code"] + draft].to_csv(cfg.STAGING_DIR / L.DISTRICT_DRAFT, index=False, encoding="utf-8-sig")
            ctx.log(f"wrote data/staging/{L.DISTRICT_DRAFT}: {draft}")

    # ---- exact totals inside the rail buffers
    if not a.skip_zones and not a.only:
        t = time.time()
        ctx.log("[zone_totals] district pieces inside each rail buffer")
        zt = zone_totals(ctx)
        zt.to_parquet(cfg.ADM2_ZONE_TOTALS, index=False)
        ctx.log(f"wrote {cfg.ADM2_ZONE_TOTALS.relative_to(cfg.ROOT)}: {len(zt)} rows ({time.time() - t:.0f} s)")

    # ---- overlays
    for lid, g in overlays.items():
        l = L.by_id(reg)[lid]
        folder = cfg.OVERLAY_DIR if l["publishable"] else cfg.STAGING_DIR
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / L.overlay_file(l)
        path.write_text(json.dumps(g.to_geo_dict(drop_id=True), separators=(",", ":"), ensure_ascii=False,
                                   default=str), encoding="utf-8")
        ctx.log(f"wrote {path.relative_to(cfg.ROOT)} ({path.stat().st_size / 1e6:.2f} MB)")

    # ---- QA tables, licence texts, SOURCES.md
    for name, t in ctx.qa.items():
        if isinstance(t, pd.DataFrame):
            t.to_csv(cfg.OUT_DIR / f"{name}.csv", index=False, encoding="utf-8-sig")
            if name.startswith("mines"):
                t.to_csv(cfg.STAGING_DIR / f"{name}.csv", index=False, encoding="utf-8-sig")
    drafts = L.layers(reg, publishable=False)
    for dsname in {l["inputs"].get("dataset") for l in drafts} - {None}:
        ds = reg["datasets"][dsname]
        for src in [ds] + [reg["datasets"][s] for s in ds.get("sources", [])]:
            for f in src.get("licence_files", []):
                p = cfg.ROOT / f
                shutil.copyfile(p, cfg.STAGING_DIR / f"LICENCE_{p.parent.name.replace(' ', '_')}_{p.name.replace(' ', '_')}")
    write_block(cfg.OUT_DIR / "SOURCES.md", sources_md(reg["layers"], "Layers"))
    if drafts:
        write_block(cfg.STAGING_DIR / "SOURCES.md",
                    "# data/staging - DRAFT layers, licence pending, NOT FOR RELEASE\n\nNever copied to data/public/. "
                    "Shown by the app only with LOCOMOTIV_SHOW_DRAFT=1.\n\n" + sources_md(drafts, "Draft layers")
                    + "\n\nLicence texts as received: LICENCE_*.txt in this folder.")
    (cfg.OUT_DIR / "adm2_layers_report.txt").write_text("\n".join(ctx.report) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
