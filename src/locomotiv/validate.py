"""Compare rebuilt tables with the numbers visible in the colleague's Power BI screenshots (Aug-2026 snapshot).

Tolerance reflects how the dashboard rounds (e.g. '$3.74bn', '$2.5bn').
"""
from __future__ import annotations
import pandas as pd

BN = 1e9
# (description, expected, tolerance, getter)
def checks(g: dict[str, pd.DataFrame]):
    kpi = g["gold_kpi_overview"].set_index("kpi").value
    cty = g["gold_funding_by_country"].set_index("country")
    pm = g["gold_pipeline_maturity"].set_index("stage")
    iv = g["gold_funding_by_intervention"].set_index("intervention_type")
    st = g["gold_status_of_activities"].set_index("status")
    ag = g["gold_funding_by_agency_country"].set_index("funding_group")
    sc = g["gold_funding_by_sector"].set_index("sector")
    mx = g["gold_sector_country_matrix"].set_index("country")
    an = g["gold_annual_investment"].set_index("start_year")
    out = [
        ("Overview card: mapped activities", 80, 0, kpi["Mapped Activities"]),
        ("Overview card: under implementation", 45, 0, kpi["Under Implementation Activities"]),
        ("Overview card: approved", 18, 0, kpi["Approved Activities"]),
        ("Overview card: preparation", 14, 0, kpi["Preparation Activities"]),
        ("Overview card: pre-concept", 3, 0, kpi["Pre-Concept Activities"]),
        ("Overview card: total funding $bn", 10.2, 0.05, kpi["Total Activities Funding (USD)"] / BN),
        ("Country ribbon Angola $bn", 3.74, 0.015, cty.funding_usd["Angola"] / BN),
        ("Country ribbon DRC $bn", 3.47, 0.015, cty.funding_usd["DRC"] / BN),
        ("Country ribbon Zambia $bn", 3.00, 0.015, cty.funding_usd["Zambia"] / BN),
        ("Pipeline: under implementation $bn", 4.3, 0.1, pm.funding_usd["Under implementation"] / BN),
        ("Pipeline: approved $bn", 2.2, 0.1, pm.funding_usd["Approved"] / BN),
        ("Pipeline: preparation $bn", 2.4, 0.1, pm.funding_usd["Preparation"] / BN),
        ("Pipeline: pre-concept $bn", 1.3, 0.1, pm.funding_usd["Pre-Concept"] / BN),
        ("Intervention: Investment $bn", 8.4, 0.1, iv.funding_usd["Investment"] / BN),
        ("Intervention: Technical Assistance $bn", 1.6, 0.1, iv.funding_usd["Technical Assistance"] / BN),
        ("Status: on track", 52, 0, st.activities["On track"]),
        ("Status: not yet started", 23, 0, st.activities["Not yet started"]),
        ("Status: delayed", 5, 0, st.activities["Delayed"]),
        ("Funding by agency: WBG total $bn", 5.5, 0.1, ag.total["WBG - World Bank Group"] / BN),
        ("Funding by agency: Other financiers total $bn", 3.3, 0.1, ag.total["Other Financiers"] / BN),
        ("Funding by agency: EC total $bn", 1.3, 0.1, ag.total["European Commission"] / BN),
        ("Funding by agency: WBG-Angola $bn", 2.5, 0.1, ag.Angola["WBG - World Bank Group"] / BN),
        ("Funding by agency: WBG-DRC $bn", 1.7, 0.1, ag.DRC["WBG - World Bank Group"] / BN),
        ("Funding by agency: Other-DRC $bn", 1.8, 0.1, ag.DRC["Other Financiers"] / BN),
        ("Sector: Energy $bn", 2.47, 0.015, sc.funding_usd["Energy"] / BN),
        ("Sector: Finance, Competitiveness & Innovation $bn", 1.88, 0.015, sc.funding_usd["Finance, Competitiveness and Innovation"] / BN),
        ("Sector: Agriculture and Food $bn", 1.39, 0.015, sc.funding_usd["Agriculture and Food"] / BN),
        ("Sector: Mining $bn", 1.28, 0.015, sc.funding_usd["Mining"] / BN),
        ("Sector: Governance $bn", 0.65, 0.015, sc.funding_usd["Governance"] / BN),
        ("Sector: Digital transformation $bn", 0.61, 0.015, sc.funding_usd["Digital transformation (connectivity & services)"] / BN),
        ("Annual investment 2026 total $bn (corridor funding)", 2.58, 0.03, an.total.get(2026, float("nan")) / BN),
        ("Annual investment 2027 total $bn", 1.25, 0.03, an.total.get(2027, float("nan")) / BN),
        ("Annual investment 2024 total $bn", 0.49, 0.03, an.total.get(2024, float("nan")) / BN),
        ("Annual investment 2025 total $bn", 0.55, 0.03, an.total.get(2025, float("nan")) / BN),
    ]
    return out


# Heatmap cell labels on the Sector page, as displayed ($ rounded to ONE significant figure). 0 = blank cell.
M, K = 1e6, 1e3
HEATMAP = {
    "Angola": {"Agriculture and Food": 1e9, "Energy": 500*M, "Environment, Natural Resources & the Blue Economy, Natural Resources, Blue Economy, Forestry": 30*M,
               "Finance, Competitiveness and Innovation": 900*M, "Governance": 300*M, "Health Care": 300*M, "Poverty and Equity": 60*M,
               "Railroad": 300*M, "Water": 200*M, "Digital transformation (connectivity & services)": 0, "Mining": 0, "Social Policy": 0, "Transport": 0},
    "DRC": {"Agriculture and Food": 20*M, "Digital transformation (connectivity & services)": 500*M, "Energy": 500*M,
            "Environment, Natural Resources & the Blue Economy, Natural Resources, Blue Economy, Forestry": 200*K,
            "Finance, Competitiveness and Innovation": 1e9, "Governance": 8*M, "Mining": 1e9, "Transport": 200*M,
            "Health Care": 0, "Poverty and Equity": 0, "Railroad": 0, "Social Policy": 0, "Water": 0},
    "Zambia": {"Agriculture and Food": 100*M, "Digital transformation (connectivity & services)": 100*M, "Energy": 1e9,
               "Environment, Natural Resources & the Blue Economy, Natural Resources, Blue Economy, Forestry": 100*M,
               "Finance, Competitiveness and Innovation": 50*M, "Governance": 400*M, "Mining": 20*M, "Railroad": 100*M,
               "Social Policy": 200*M, "Transport": 300*M, "Water": 200*M, "Health Care": 0, "Poverty and Equity": 0},
}


def _sig1(x: float) -> float:
    from math import floor, log10
    if x <= 0:
        return 0.0
    e = 10 ** floor(log10(x))
    return round(x / e) * e


def heatmap_rows(g):
    m = g["gold_sector_country_matrix"].set_index("country")
    rows = []
    for c, cells in HEATMAP.items():
        for sec, shown in cells.items():
            got = float(m.loc[c, sec]) if sec in m.columns else 0.0
            ok = (_sig1(got) == shown) if shown else (got < 1)
            rows.append({"check": f"Heatmap {c} x {sec[:28]}", "dashboard": shown / 1e9, "pipeline": round(got / 1e9, 4), "pass": ok})
    return rows


NEWER = "expected: data newer than snapshot"


def _rows(g: dict[str, pd.DataFrame]) -> list[dict]:
    rows = heatmap_rows(g)
    for name, exp, tol, got in checks(g):
        ok = abs(got - exp) <= tol + 1e-9
        rows.append({"check": name, "dashboard": exp, "pipeline": round(float(got), 3), "pass": ok})
    return rows


def run(g: dict[str, pd.DataFrame], snapshot_g: dict[str, pd.DataFrame] | None = None) -> pd.DataFrame:
    """Compare with the dashboard. With `snapshot_g` (the same data restricted to the snapshot's activity IDs),
    a failing check that PASSES on the snapshot subset is labelled NEWER: it differs only because submissions
    were added after the snapshot. Expected values are never changed; `pass` stays False for those checks."""
    res = pd.DataFrame(_rows(g))
    res["note"] = ""
    if snapshot_g is not None:
        snap = pd.DataFrame(_rows(snapshot_g)).set_index("check")
        res["pipeline_snapshot_ids"] = res.check.map(snap.pipeline)
        newer = ~res["pass"] & res.check.map(snap["pass"]).fillna(False).astype(bool)
        res.loc[newer, "note"] = NEWER
    return res


def summary(res: pd.DataFrame) -> str:
    n, ok = len(res), int(res["pass"].sum())
    newer = int((res.note == NEWER).sum())
    other = n - ok - newer
    s = f"{ok}/{n} checks match the dashboard"
    if newer or other:
        s += f"; {newer} differ only because the data is newer than the snapshot; {other} other differences"
    return s
