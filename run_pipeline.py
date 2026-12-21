#!/usr/bin/env python
"""LoCoMOTIV pipeline: KoBo -> tidy tables -> Power BI-ready files.

Local test with the manual CSV (no network needed):
    uv run python run_pipeline.py --source csv --csv data/raw-downloads/manual_2026-11-18-21-51-19.csv \
        --snapshot data/from-power-bi/snapshot_ids_2026-08.csv --validate
Live pull (needs .env):
    uv run python run_pipeline.py --source kobo --validate
"""
import argparse
from pathlib import Path
import pandas as pd

from locomotiv import config as cfg, extract, validate, io_utils
from locomotiv.pipeline import run  # noqa: F401  (re-exported: `from run_pipeline import run` still works)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["csv", "kobo"], default="csv")
    ap.add_argument("--csv", type=Path)
    ap.add_argument("--snapshot", type=Path, help="CSV with an _id column: restrict to these activities")
    ap.add_argument("--out", type=Path, default=cfg.OUT_DIR)
    ap.add_argument("--format", choices=["csv", "parquet"], default="csv")
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--review-workbook", action="store_true")
    args = ap.parse_args()

    if args.source == "csv":
        if not args.csv:
            ap.error("--csv is required with --source csv")
        raw = extract.load_manual_csv(args.csv)
    else:
        url, uid, token = extract.settings_from_env()
        raw = extract.kobo_export_csv(url, uid, token)
        print("raw archived at", extract.archive_raw(raw))
    snap = pd.read_csv(args.snapshot, dtype=str)["_id"].tolist() if args.snapshot else None

    out, gold = run(raw, snap)
    io_utils.write_tables(out, args.out, args.format)
    if args.review_workbook:
        io_utils.write_review_workbook({k: v for k, v in out.items() if not k.startswith("link_")},
                                       args.out / "review_workbook.xlsx")
    print(f"{len(out['dim_activity'])} activities -> {len(out)} tables in {args.out}")

    if args.validate:
        snap_gold = None
        if snap is None and cfg.SNAPSHOT_IDS_CSV.exists():   # full data: also run on the snapshot's IDs to label
            _, snap_gold = run(raw, pd.read_csv(cfg.SNAPSHOT_IDS_CSV, dtype=str)["_id"].tolist())  # in memory only
        res = validate.run(gold, snap_gold)
        res.to_csv(args.out / "validation_vs_powerbi.csv", index=False)
        print(res.to_string(index=False))
        print("\n" + validate.summary(res))


if __name__ == "__main__":
    main()
