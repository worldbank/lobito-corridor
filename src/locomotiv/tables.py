"""Gold tables - one per Power BI visual that can be rebuilt from the KoBo data.

Each function takes the tidy `activities` table and returns a small DataFrame.
Money is USD. Two money measures exist and the colleague's dashboard mixes them:
  funding_total_usd    'total funding allocated to this project'          (most visuals)
  funding_corridor_usd 'estimated funding within the Lobito Corridor'     (Annual Investment only)
"""
from __future__ import annotations
import pandas as pd
from . import config as cfg

COUNTRIES = ["Angola", "DRC", "Zambia"]


def _order(df, col, order):
    df[col] = pd.Categorical(df[col], categories=order + [x for x in df[col].unique() if x not in order], ordered=True)
    return df.sort_values(col).reset_index(drop=True)


# ---------------- Overview page -------------------------------------------------------
def kpi_overview(a: pd.DataFrame) -> pd.DataFrame:
    s = a.stage.value_counts()
    rows = [("Mapped Activities", len(a)),
            ("Under Implementation Activities", s.get("Under implementation", 0)),
            ("Approved Activities", s.get("Approved", 0)),
            ("Preparation Activities", s.get("Preparation", 0)),
            ("Pre-Concept Activities", s.get("Pre-Concept", 0)),
            ("Total Activities Funding (USD)", a.funding_total_usd.sum())]
    return pd.DataFrame(rows, columns=["kpi", "value"])


def funding_by_country(a):
    return (a.groupby("country").agg(funding_usd=("funding_total_usd", "sum"),
                                     activities=("activity_id", "nunique")).reset_index()
            .pipe(_order, "country", COUNTRIES))


def pipeline_maturity(a):
    return (a.groupby("stage").agg(funding_usd=("funding_total_usd", "sum"),
                                   activities=("activity_id", "nunique")).reset_index()
            .pipe(_order, "stage", cfg.STAGE_ORDER))


def funding_by_intervention(a):
    return (a.groupby("intervention_type").agg(funding_usd=("funding_total_usd", "sum"),
                                               activities=("activity_id", "nunique")).reset_index()
            .sort_values("funding_usd", ascending=False).reset_index(drop=True))


def status_of_activities(a):
    return (a.groupby("status").agg(activities=("activity_id", "nunique"),
                                    funding_usd=("funding_total_usd", "sum")).reset_index()
            .pipe(_order, "status", cfg.STATUS_ORDER))


# ---------------- Funding page ------------------------------------------------------
def funding_by_agency_country(a):
    t = a.pivot_table(index="funding_group", columns="country", values="funding_total_usd",
                      aggfunc="sum", fill_value=0).reindex(columns=COUNTRIES, fill_value=0)
    t["total"] = t.sum(axis=1)
    return t.reset_index().sort_values("total", ascending=False).reset_index(drop=True)


def annual_investment(a, start_max=None):
    """Annual Investment chart = CORRIDOR funding booked in each activity's START year, by funder group.
    `start_max` mimics the Start Date slicer (screenshot upper bound 2028-09-07)."""
    d = a if start_max is None else a[a.start_date <= pd.Timestamp(start_max)]
    t = d.pivot_table(index="start_year", columns="funding_group", values="funding_corridor_usd",
                      aggfunc="sum", fill_value=0)
    t["total"] = t.sum(axis=1)
    return t.reset_index()


# ---------------- Sector page ---------------------------------------------------------
def funding_by_sector(a):
    return (a.groupby("sector").agg(funding_usd=("funding_total_usd", "sum"),
                                    activities=("activity_id", "nunique")).reset_index()
            .sort_values("funding_usd", ascending=False).reset_index(drop=True))


def funding_by_year_country(a):
    return (a.pivot_table(index="start_year", columns="country", values="funding_total_usd",
                          aggfunc="sum", fill_value=0).reindex(columns=COUNTRIES, fill_value=0).reset_index())


def sector_country_matrix(a):
    return (a.pivot_table(index="country", columns="sector", values="funding_total_usd",
                          aggfunc="sum", fill_value=0).reindex(COUNTRIES).reset_index())


# ---------------- Activities page -------------------------------------------------------
def activity_timeline(a):
    cols = ["activity_id", "project_name", "country", "start_date", "end_date", "status", "stage",
            "intervention_type", "lead_agency_simplified", "funding_group", "sector", "funding_total_usd"]
    return a[cols].sort_values(["start_date", "project_name"]).reset_index(drop=True)


def build_gold(a: pd.DataFrame, start_max="2028-09-07") -> dict[str, pd.DataFrame]:
    return {
        "gold_kpi_overview": kpi_overview(a),
        "gold_funding_by_country": funding_by_country(a),
        "gold_pipeline_maturity": pipeline_maturity(a),
        "gold_funding_by_intervention": funding_by_intervention(a),
        "gold_status_of_activities": status_of_activities(a),
        "gold_funding_by_agency_country": funding_by_agency_country(a),
        "gold_annual_investment": annual_investment(a, start_max),
        "gold_funding_by_sector": funding_by_sector(a),
        "gold_funding_by_year_country": funding_by_year_country(a),
        "gold_sector_country_matrix": sector_country_matrix(a),
        "gold_activity_timeline": activity_timeline(a),
    }
