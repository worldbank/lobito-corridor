#!/usr/bin/env python
"""Build data/processed/adm2_base.parquet + rail_buffers.parquet (all ADM2 of AGO/COD/ZMB with railway variables),
check distances against geodesic calculations, and compare three selection rules with the colleague's 140 districts.

    uv sync --extra geo
    uv run python scripts/build_adm2_base.py [--refresh]      # --refresh re-reads the 500 MB WB file

Writes data/processed/adm2_selection_rules_vs_corridor140.csv (one row per district in either set, per rule).
"""
import argparse
import pandas as pd
from locomotiv import config as cfg, geo
from locomotiv.adm2 import load_corridor140_lookup

R = 100  # radius used for the comparison with the 140-unit layer


def rules(base: pd.DataFrame) -> dict[str, pd.Series]:
    return {
        f"polygon within {R} km (dist_to_rail_km <= {R})": base.dist_to_rail_km <= R,
        f"centroid within {R} km (dist_centroid_to_rail_km <= {R})": base.dist_centroid_to_rail_km <= R,
        f">= 50% of area within {R} km (share_area_within_{R}km >= 50)": base[f"share_area_within_{R}km"] >= 50,
        f"[existing network only] polygon within {R} km (dist_to_rail_existing_km <= {R})": base.dist_to_rail_existing_km <= R,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()

    base, bufs, lines = geo.build_adm2_base(a.refresh)
    stats = geo.write_outputs(base, bufs)
    line = lines["corridor"]
    print(f"adm2_base: {len(base)} districts -> {cfg.ADM2_BASE}")
    print(base.groupby("country").agg(districts=("adm2_code", "size"), provinces=("adm1_code", "nunique"),
                                      area_km2=("area_km2", "sum")).round(0).to_string())
    print(f"rail_buffers: radii {list(bufs['corridor'].radius_km)} km -> {cfg.RAIL_BUFFERS}, {cfg.RAIL_BUFFERS_EXISTING}")
    print("public simplification:", {k: (round(v, 3) if isinstance(v, float) else v) for k, v in stats.items()})
    for f in (cfg.ADM2_PUBLIC_GEOJSON, cfg.RAIL_BUFFERS_PUBLIC_GEOJSON, cfg.RAIL_BUFFERS_EXISTING_PUBLIC_GEOJSON):
        print(f"  {f.name}: {f.stat().st_size/1e6:.2f} MB")

    chk = geo.geodesic_check(base, line)
    print("\nProjected (azimuthal equidistant) vs geodesic distance between the same nearest points:")
    print(chk.round(3).to_string(index=False))
    print(f"largest absolute error: {chk.error_km.abs().max():.3f} km ({chk.error_pct.abs().max():.3f} %)")

    lc = load_corridor140_lookup()
    ref = set(lc.adm2_code)
    names = base.set_index("adm2_code")[["country", "adm1_name", "adm2_name", "dist_to_rail_km",
                                         "dist_centroid_to_rail_km", f"share_area_within_{R}km"]]
    print(f"\nColleague's layer: {len(ref)} districts; all present in adm2_base: {ref <= set(base.adm2_code)}")
    rows = []
    for rule, sel in rules(base).items():
        got = set(base.adm2_code[sel])
        only_rule, only_ref = sorted(got - ref), sorted(ref - got)
        jacc = len(got & ref) / len(got | ref)
        print(f"\n== {rule}: {len(got)} districts | in both {len(got & ref)} | only rule {len(only_rule)} "
              f"| only 140-layer {len(only_ref)} | Jaccard {jacc:.3f}")
        for label, codes in (("only in rule", only_rule), ("only in 140-layer", only_ref)):
            if codes:
                print(f"  {label}:")
                print(names.loc[codes].round(1).sort_values(["country", "adm1_name"]).to_string(header=False).replace("\n", "\n  ").join(["  ", ""]))
            rows += [{"rule": rule, "side": label, "adm2_code": c, **names.loc[c].to_dict()} for c in codes]
    out = cfg.OUT_DIR / "adm2_selection_rules_vs_corridor140.csv"
    pd.DataFrame(rows).to_csv(out, index=False, encoding="utf-8-sig")
    print(f"\ndifferences written to {out}")


if __name__ == "__main__":
    main()
