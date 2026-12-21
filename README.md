# LoCoMOTIV data pipeline (KoBo -> tidy tables -> Power BI)

```
KoBo form --(export API)--> bronze CSV --> clean.py --> dim_activity + bridge_* (silver)
                                                    \-> tables.py -> gold_* (one per dashboard visual, = answer key)
                                                    \-> adm2.py   -> gold_adm2_funding_EXPERIMENTAL
data/manual-inputs/activity_overrides.csv  = hand-made classifications (sector, funder group, recoded intervention) keyed by KoBo _id
```

## Run locally (no network needed)
```
pip install -r requirements.txt
python run_pipeline.py --source csv --csv data/raw-downloads/manual_2026-11-18-21-51-19.csv \
       --snapshot data/from-power-bi/snapshot_ids_2026-08.csv --validate --review-workbook
python tests/test_pipeline.py
```
Without `--snapshot` you get the current 82 submissions. With it, the 80 activities behind your colleague's screenshots - and
`validation_vs_powerbi.csv` shows 73/73 checks matching (KPI cards, country/stage/intervention/status totals, funding by agency,
sector totals, the whole sector x country heatmap, annual investment 2024-2027).

## Live pull
Fill `.env` (see `.env.example`), then `python run_pipeline.py --source kobo --validate`. **Not tested** - no network where this was written.
On Databricks use `databricks/locomotiv_job.py`.

## The important design point: the manual classification layer
Four dashboard fields are **not in the KoBo data**; your colleague typed them in Excel: `Sector`, the funder group (`Funding(s) (groups)`),
the recoded primary intervention (the form's "Other" -> Investment / TA / Policy), and a cleaned project name.
They are seeded in `data/manual-inputs/activity_overrides.csv`. New submissions fall back to default rules and land in
`dq_activities_needing_review.csv` (today: 9 activities, including the 2 new submissions `869929462` and `887027345`).
Someone must own that file - or, better, add Sector and funder-group questions to the form so it disappears.

## Known gaps / things I could not verify
* Live KoBo export call and Databricks job are untested.
* Annual Investment's last bar (about $1.4bn, 2028/29) does not match: I get $2.4bn in 2028. The chart's axis labels are ambiguous, so I left it unchecked.
* ADM2 map layer **does not reproduce** your colleague's `FUNDING_1/FUNDING_2` (correlation ~0.8, totals $5.98bn vs my $7.9bn); their layer evidently used extra manual steps. Mine is documented and labelled EXPERIMENTAL.
* The `.pbip` you uploaded is only a pointer; the `LoCoMOTIV_ 1.Report` folder (DAX/model) was not included, so I rebuilt the logic from screenshots + workbook.
* Key Actions page (policy reforms) has no KoBo source here.
* Data issues surfaced: 4 projects with corridor funding > total funding; 3 submissions "On Hold/Not Approved" are in the dashboard; 82 vs 80 submissions.

## Phase 1 - metric layer (open-source clone)
```
metrics/metrics.yaml          every metric: SQL (for the app/tests) + DAX (for Power BI) + notes
src/locomotiv/metrics.py      MetricEngine: query(metrics, by=[...], filters={...}) on DuckDB (or sqlite3 fallback)
metrics/generate_dax.py       prints the Power BI measures from the yaml
scripts/build_public_bundle.py writes data/public/ (no contact data, no free text) - the only folder the app may read
tests/test_metrics.py         metric layer == gold tables == dashboard; multi-province filter counts an activity once
```
```
python run_pipeline.py --source csv --csv data/raw-downloads/<file>.csv --snapshot data/from-power-bi/snapshot_ids_2026-08.csv
python scripts/build_public_bundle.py [--approved-only]
python tests/test_metrics.py
python metrics/generate_dax.py
```
**Privacy:** `data/raw-downloads/` holds names and e-mails - it is git-ignored and must never be deployed or shared.
Tested here on the sqlite3 fallback only; DuckDB path is untested (no network to install it).
