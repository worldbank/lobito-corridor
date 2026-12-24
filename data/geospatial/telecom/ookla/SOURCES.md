# Sources: telecom/ookla

Collected layers only (no derived data). Rows are written by `notebooks/download_risk_activity_data.ipynb`
after each download. Large data files are kept outside the repo; this file is tracked.

| File | Dataset | URL | Release | Accessed (UTC) | Licence | Attribution | Size (MB) | Notes |
|---|---|---|---|---|---|---|---|---|
| ookla_fixed_*_aoi.parquet | Ookla fixed tiles (AOI subset) | https://ookla-open-data.s3.amazonaws.com/parquet/performance/type=fixed/year=2024/quarter=4/2024-10-01_performance_fixed_tiles.parquet | quarterly, 2019 Q4 to 2024 Q4 and 2026 Q3 | 2026-12-24 02:14 | CC BY-NC-SA 4.0 | Ookla Speedtest Open Data (CC BY-NC-SA 4.0) |  | Tile centres inside ADM0 of AGO, COD, ZMB; one file per type and quarter |
| ookla_mobile_*_aoi.parquet | Ookla mobile tiles (AOI subset) | https://ookla-open-data.s3.amazonaws.com/parquet/performance/type=mobile/year=2024/quarter=4/2024-10-01_performance_mobile_tiles.parquet | quarterly, 2019 Q4 to 2024 Q4 and 2026 Q3 | 2026-12-24 02:14 | CC BY-NC-SA 4.0 | Ookla Speedtest Open Data (CC BY-NC-SA 4.0) |  | Tile centres inside ADM0 of AGO, COD, ZMB; one file per type and quarter |
