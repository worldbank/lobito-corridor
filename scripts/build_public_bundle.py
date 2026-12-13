#!/usr/bin/env python
"""Write the ONLY data the open-source dashboard may read: data/public/.

* drops free-text and internal fields (comments, descriptions, uuid, review flags)
* optionally drops submissions that are not 'Approved' in KoBo  (--approved-only)
* refuses to finish if any e-mail address is still present in a text column
  (this is the only automated check: phone numbers, personal names etc. are NOT detected)
Never point the app at data/raw-downloads/ - those files contain names and e-mail addresses.

    uv run python scripts/build_public_bundle.py [--approved-only]
"""
import argparse, re
from pathlib import Path
import pandas as pd

from locomotiv import config as cfg

DROP = ["uuid", "comments", "intervention_other_text", "review_flags", "needs_review", "project_name_raw"]
KEEP_TABLES = ["dim_activity", "bridge_activity_province", "bridge_activity_municipality",
               "bridge_activity_project_type", "bridge_activity_cofinancier"]
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, default=cfg.OUT_DIR)
    ap.add_argument("--out", type=Path, default=cfg.PUBLIC_DIR)
    ap.add_argument("--approved-only", action="store_true")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)

    act = pd.read_csv(a.src / "dim_activity.csv", dtype={"activity_id": str}, encoding="utf-8-sig")
    if a.approved_only:
        act = act[act.validation_status == "Approved"]
    keep = set(act.activity_id)
    tables = {"dim_activity": act.drop(columns=[c for c in DROP if c in act.columns])}
    for t in KEEP_TABLES[1:]:
        b = pd.read_csv(a.src / f"{t}.csv", dtype={"activity_id": str}, encoding="utf-8-sig")
        tables[t] = b[b.activity_id.isin(keep)]

    for name, df in tables.items():
        text = df.select_dtypes(include=["object", "string"]).astype(str)
        hits = text.apply(lambda c: c.str.contains(EMAIL)).any().any()
        if hits:
            raise SystemExit(f"E-mail address found in {name}; refusing to publish")
        df.to_csv(a.out / f"{name}.csv", index=False, encoding="utf-8-sig")
    (a.out / "CREDITS.md").write_text(
        "# Data credits\n* Activity data: LoCoMOTIV / KoBo tracker (aggregated, contact fields removed).\n"
        "* ADM2 boundaries: WBG boundaries (see technical note).\n"
        "* Add here: OpenStreetMap contributors (ODbL), WorldPop (CC BY 4.0), etc. once those layers are used.\n", encoding="utf-8")
    print(f"public bundle: {len(act)} activities -> {a.out}")


if __name__ == "__main__":
    main()
