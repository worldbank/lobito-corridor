# GRUFS usage notes

Findings from reviewing the GRUFS (Global high-Resolution Updatable Friction Surface) package, compared with
our `MCP_Geometric` travel-time method on Malawi. Paths are relative to the package root unless noted.

## 1. Encoding

> `README.txt:199`: "Divide values by 10,000,000 to recover friction in minutes per meter"
>
> `README.txt:313`: "The scale factor is 10,000,000"
>
> `README.txt:317`: `friction_min_per_meter = raster_value / 10000000`

- Scale: stored value / 10,000,000 = minutes per metre (scale 1e-7).
- Offset: not stated in the README.
- Nodata: not stated in the README. Tile metadata gives nodata 2147483647.
- dtype: only "scaled integer" (`README.txt:197`). Tile metadata gives int32.
- Applies to both GRUFS_ft and GRUFS_mx. The README covers both.
- The tile metadata has scale 1.0, so the 1e-7 factor is not in the file. It must be applied explicitly.

## 2. Lookup tables (Mixed speeds, km/h, `Country_Roads_OIDkey.csv`)

| Class | Malawi | Angola | DRC | Zambia | Global default |
|---|---|---|---|---|---|
| motorway | not listed (falls back to 105) | 80 | not listed | not listed | 105 |
| trunk | 100 | 60 | 90 | 80 | 80 |
| primary | 60 | 40 | 75 | 60 | 65 |
| secondary | 30 | 50 | 30 | 60 | 60 |
| tertiary | 20 | 50 | 50 | 60 | 55 |
| unclassified | 40 (unpaved 26) | 40 (unpaved 26) | 50 (unpaved 33) | 40 (unpaved 26) | 55 |
| track | 30 | 50 | 30 | 40 | 20 |

- Off-road walking: default 4 km/h × LandCover `SpeedMultiplier` × slope multiplier.
- Water penalty: 0.025 × default speed. Paths and footways: 4 km/h.
- Conversion: km/h = 0.06 / (min per m).

## 3. Authors' method

Production (`Production_Code/Production_Code/GRUFS_Complete_20260601_reverse_resume_affinity_patch.py`):

> `cellSize` and `snapRaster` are both the GLAD land-cover raster (lines ~118, 231–233, 602–608, 683–706).
> No resampling or aggregation of the friction surface is done.

- Land cover value = 1 / (speed × multiplier × 1000/60) × 1e7 (lines 294–312).
- Road value = minutes-per-metre × 1e7 (lines 323–348).
- Water `TimeMin` is rasterised at the snap cell size (lines 540–582).
- Mixed = `Con(IsNull(road), ft, road)`, then `Int(x + 0.5)` (lines 753–794).

Validation (`Validation/Validation/scripts/GRUFS_mxValidation_wChecks_Ver2_valid.py`):

> `ras = Raster(clip)/1e7` (line 121)
>
> `DistanceAccumulation(in_source_data=src_fc, in_cost_raster=raster, distance_method="GEODESIC")` (lines 132–136)

- Destination read with `GetCellValue` on lon/lat, without snapping (~line 143). At most 10 points per 2°×2° tile.
- No resample, aggregate or coarsening step was found (search: resampl|aggregat|coarse|tile).
- Reference times are Google **driving** and GFS motorised times.

## 4. Validation pairs

Source: `Validation/…/ArcPyOutput_mx/temp_mx_deduped.csv` (49,668 rows, 1,075 ZERO_RESULTS), joined with
`temp_gfs_mx_deduped.csv` on (tile_id, src_id, dst_id). Endpoints tagged by country with
`data/geospatial/admin/WB_GAD_ADM0.geojson`. Extract (derived, not committed):
`data/processed/grufs_validation/od_pairs_mwi_ago_cod_zmb.csv`.

Same-country pairs with a Google result:

| Country | n | Median GRUFS/Google | Median GFS/Google | GRUFS/Google <25 km | 25–75 km | >75 km |
|---|---|---|---|---|---|---|
| Malawi | 62 | 0.67 | 0.64 | 0.64 (n=7) | 0.67 (n=23) | 0.69 (n=32) |
| DRC | 152 | 0.87 | 0.64 | 0.85 (n=10) | 0.76 (n=43) | 0.91 (n=99) |
| Zambia | 47 | 0.81 | 0.83 | 0.71 (n=7) | 0.77 (n=11) | 0.85 (n=29) |
| Angola | 3 | 1.62 | 1.09 | n/a | n/a | n/a |

Angola has only 3 pairs, so its ratio is not meaningful. The Google times are driving-based.

## 5. Our implementation vs the authors (Malawi, 20 pairs)

Method: tiles warped to UTM 36S (EPSG:32736); friction = raw × 1e-7; cost = friction × cell size;
`MCP_Geometric(fully_connected=True)`; endpoints snapped to the nearest passable cell (all snaps 0 m);
crop = endpoints ± 20 km. Results in `data/processed/grufs_validation/mwi_our_vs_authors.csv` (derived).

| Resolution | Median diff vs authors | Mean | Max | Min |
|---|---|---|---|---|
| 30 m (nearest) | +49% | +128% | +1503% | |
| 100 m (min) | −10% | −2% | +188% | −34% |

- The 30 m overshoot comes from resampling the native ~27.6 m grid to UTM 30 m with nearest sampling. This breaks thin road cells.
  Bilinear is much worse (pair 1679-1694: 14.1 min vs 7.1 authors; pair 1657-1818: 6539 min vs 117.5).
- `min` at 50–100 m matches the authors best.
- Worst pair at 30 m: 1657-1818 (1883 min vs 117.5 min). See section 8 for its cause.

## 6. Notebook defaults (`notebooks/travel_time_test_malawi.ipynb`)

- `GRUFS_SCALE = 1e-7`, citing `README.txt:313/317`.
- `Resampling.min` for GRUFS (the q1 note is in Section 3). MAP is kept on its native grid, sampled with `Resampling.nearest`.
- `grep_docs` pattern includes `resampl|aggregat`.
- The `-2` notebook was consolidated into this file (outputs cleared).

## 8. Follow-up: outlier, 50 m test, Lilongwe–Blantyre

**Outlier 1657-1818** (100 m/min, min resampling; authors 117.5 min; straight line 61.9 km):

| Crop buffer | Our minutes | Path km |
|---|---|---|
| 20 km | 338.7 | 82.9 |
| 50 km | 103.5 | 152.6 |
| 100 km | 102.6 | 153.1 |

- **Cause: crop buffer.** At 20 km the cropped raster loses the fast road route, so the path detours off-road.
  At 50 km or more the road route is kept.
- Ruled out: nodata and water. There are 0 nodata cells on the authors' straight line (2,846 samples) and 0 nodata
  cells in a 1 km corridor around our path. Snap distance is 0 m at both ends for every buffer.

**Bias with the 50 km buffer (all 20 Malawi pairs, versus the authors):**

| Resolution | Median diff | Max diff | Min diff |
|---|---|---|---|
| 100 m/min (min) | −11.7% | +0.3% | −33.6% |
| 50 m/min (min) | −6.6% | +0.6% | −32.3% |

- Use a crop buffer of at least 50 km. The 20 km buffer in Section 5 overstates the error.
- At 100 m, our method gives fewer minutes than the authors for 19 of 20 pairs. The exception is 1656-1816 → 1842 (+0.3%).
  50 m is closer to the authors than 100 m. Largest gap: 1634-1868 → 1921 (−33.6% at 100 m).
- Results: `data/processed/grufs_validation/mwi_our_vs_authors_buf50.csv` (derived, not committed).

**Lilongwe → Blantyre** (`min` resampling, 100 m):

- GRUFS: 195 min, path 320 km, median speed 100 km/h, 0.0 km off-road, 0 gaps.
- MAP: 228 min (path 310 km).
- The q1 gap result (86 gaps, 11 km walked) was not rerun here. The `min` path has no gaps.

## 7. Recommendations

**(a) Malawi tests**
- Use `Resampling.min` at 50–100 m, with GRUFS_SCALE = 1e-7.
- Compare against the authors' GRUFS minutes, not against Google (driving-based, so not a walking comparison).
- Keep the 1657-1818 pair as a known outlier until its cause is found.

**(b) Lobito corridor**
- Resolution: 100 m with `min` (or 50 m if memory allows). Do not use 30 m nearest.
- Scale: 1e-7 (README), applied explicitly.
- Expected error vs the authors' 30 m geodesic method: about −10% median at 100 m min (wide tails; check outliers).
- Verify endpoint snapping and road connectivity on each corridor OD pair before reporting times.

## Open items

- Whether production applies the same default (105 km/h) for Malawi motorways, which have no row in the lookup table.
- Whether `Joined_Country_Roads.csv` (used by production) joins to the shipped `Country_Roads_OIDkey.csv` on the same key.
- Actual nodata value, and whether nodata covers water (production uses a penalty value for water).
