# Power BI setup

## 1. Test locally (today)
Get Data > Text/CSV, or Folder pointing at `data/processed/`. Load: `dim_activity`, the four `bridge_*` tables,
and (optional) the `gold_*` tables for reconciliation. CSVs are UTF-8 with BOM so accents (Bié, Huíla, Maï Ndombe) survive.

```m
// Parameterised folder source - change one parameter to move from local test to SharePoint/OneDrive
let
  Source   = Csv.Document(File.Contents(DataFolder & "\dim_activity.csv"), [Delimiter=",", Encoding=65001, QuoteStyle=QuoteStyle.Csv]),
  Promoted = Table.PromoteHeaders(Source, [PromoteAllScalars=true]),
  Typed    = Table.TransformColumnTypes(Promoted, {{"funding_total_usd", type number}, {"funding_corridor_usd", type number},
                                                  {"start_date", type date}, {"end_date", type date}, {"start_year", Int64.Type}})
in Typed
```

## 2. Production (Databricks)
Get Data > Azure Databricks (or Databricks). Server hostname + HTTP path come from the SQL warehouse's *Connection details*.
Import mode + scheduled refresh is right for ~100 rows. Authenticate with an Entra ID / service principal rather than a personal token,
and ask your Power BI admin whether a gateway is needed for your workspace. Table names are identical to the CSV names, so the model does not change.

## 3. Model (this is what makes the slicers work)
`dim_activity` (one row per activity) is the only fact-like table. Relationships, all many-to-one **into** `dim_activity[activity_id]`,
filter direction bridge -> dim_activity (single):

| bridge table | slicer field | replaces slicer |
|---|---|---|
| bridge_activity_province | province_clean | Geographic Scope (Provinces) |
| bridge_activity_project_type | project_type | (new) |
| bridge_activity_cofinancier | cofinancier | (new) co-financier |
| bridge_activity_municipality | municipality | (new) |

Slicers for Country, Sector, Status, Financing Agency (`funding_group`), Primary Intervention (`intervention_type`) come straight from `dim_activity`.

**Prefer DAX measures over loading the `gold_*` tables into the report** - pre-aggregated tables ignore your slicers.
Use the gold tables as the *answer key* to check the measures:

```dax
Mapped Activities       = DISTINCTCOUNT ( dim_activity[activity_id] )
Total Funding (USD)     = SUM ( dim_activity[funding_total_usd] )
Corridor Funding (USD)  = SUM ( dim_activity[funding_corridor_usd] )
Delayed Activities      = CALCULATE ( [Mapped Activities], dim_activity[status] = "Delayed" )
Activities Not Started  = CALCULATE ( [Mapped Activities], dim_activity[status] = "Not yet started" )
On Track Activities     = CALCULATE ( [Mapped Activities], dim_activity[status] = "On track" )
```
Because the province filter is a set on `activity_id`, a multi-province activity is counted once, not once per province.

## 4. Things in the current report that should change
* **Two money measures are mixed.** Every visual uses *total allocated funding* except **Annual Investment**, which uses *corridor funding* by start year. Label them, or pick one.
* "Activities by Country" on the Overview page sums to 81 (30+18+33) while the card says 80 - it is reading a different table than the cards.
* Annual Investment books an activity's *entire* amount in its **start year** (it is not spread over the implementation period), so 2026 looks like a spike. A spread-over-duration measure is a one-line change in `tables.annual_investment` if you prefer.
* **Key Actions page** (policy reform matrix) is not KoBo data and is not covered by this pipeline - where does that table live?
