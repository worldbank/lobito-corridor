# Geospatial analysis plan (Technical Note, Table 2.3)

## What the form can and cannot support
The KoBo form records **provinces (ADM1) and municipalities/territories (ADM2) by name, not coordinates**. So every analysis below is at
ADM2/ADM1 level ("is this district near the railway"), never "this project is 12 km from the railway". If point-level proximity matters,
add an optional site name / lat-long question in the next form revision (the note itself flags "Location of projects: Questionnaire?").
Also: choices in the form do not match the boundary file (e.g. `Luanda Sul` vs `Lunda Sul`, `Lubumbashi`, `Likasi`, `Milenge`, `Mushindamo` have no ADM2 match,
and ~half the provinces ticked - Kinshasa, Lusaka, Cabinda... - are outside the 140 corridor ADM2 units). `dq_unmatched_geography.csv` lists every case.
**Best fix: make the ADM1/ADM2 pcode the stored value of each choice in KoBo.** That removes name matching for good.

## Table 2.3, analysis by analysis
| Analysis | Inputs you have | Inputs still needed | Method | Effort |
|---|---|---|---|---|
| Distribution of investments | ADM2 polygons, funding | - | `gold_adm2_funding_EXPERIMENTAL` (equal split, see `adm2.py`) | done (experimental) |
| Sectoral concentration | + sector | - | same link table `link_activity_adm2_EXPERIMENTAL` grouped by sector | easy |
| Proximity to railway (10/25/50/100 km) | ADM2 polygons | railway alignment: `data/geospatial/lobito/LC_MergedRailways.geojson` | project to a metric CRS (e.g. UTM 34S/35S), distance polygon-to-line + % of ADM2 area inside each buffer; then flag activities by their ADM2s | easy once the line is available |
| Investment gaps | funding per ADM2 | population (WorldPop/GHSL raster), infrastructure layers | zonal sum of population per ADM2 -> funding per capita, activities per 100k; rank | medium |
| Accessibility | - | OSM/Overture roads, localities | travel distance/time from ADM2 centroid to nearest town/railway station; start with network distance, not time | medium-hard |
| Mining potential | - | mines/concessions (source is "???" in the note) | counts of mines per ADM2 + distance to rail + energy; **data source is the blocker** | blocked on data |
| Environmental risks | - | protected areas, flood/drought hazard | share of ADM2 overlapping each hazard; flag exposed funding | medium |
| Agricultural development | - | land cover, roads, markets | cropland share per ADM2 + access to roads | medium |

## Where to compute vs where to show
* **Compute in Python (geopandas/rasterstats), write results to Delta/CSV keyed by `adm2_code`.** Reproducible, versioned, runs in the same Databricks job, works for rasters. Power BI and ArcGIS then both just *display* the numbers.
* **Show in ArcGIS Online** for anything map-heavy (layers, buffers, swipe, popups). Your colleague's report already uses the ArcGIS Maps visual for the ADM2 choropleth.

## Sample ArcGIS Online map (30-minute version)
1. Add `data/geospatial/lobito/LOCOMOTIV_ADMIN2.geojson` (140 polygons; its `ADM2CD` field = `adm2_code` in the pipeline tables) to AGOL as a hosted feature layer. Drop its `Geometry` text attribute (a duplicate of the polygon, ~4 MB).
2. Add `data/processed/gold_adm2_funding_EXPERIMENTAL.csv` as a table and **join on `adm2_code`** (or update the layer's fields via ArcGIS API for Python once, then overwrite the layer each refresh).
3. Style by `funding_alloc_usd`; add the railway line and a 100 km buffer layer; popups from `activities_touching`.
4. Share with the organisation only. The technical note is marked *Official Use Only* - check data-classification rules before anything is public.

## Getting the AGOL map into Power BI - options (verify each in the World Bank tenant)
1. **ArcGIS Maps for Power BI visual** (already in use): add the hosted layer as a *reference layer*; keeps cross-filtering with Power BI slicers on the main layer. Depends on the Esri visual being enabled and licensed for the account.
2. **Link-out button** to an ArcGIS Experience Builder / Instant App: always works, no filter sync. Good first step.
3. **Iframe-style embedding:** report pages do not embed arbitrary web pages natively; options are an approved web-viewer custom visual or a *Web content* tile on a Power BI **dashboard** (not a report). Check what your admin permits.
4. **Reverse direction:** embed the Power BI report inside Experience Builder - then the map is the primary canvas.

My recommendation: do 2 now, 1 for the funding choropleth, and decide on 3/4 only after a user actually asks for cross-filtering between the two.
