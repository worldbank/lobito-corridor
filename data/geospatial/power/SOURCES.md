# Sources: power

Collected layers only (no derived data). Rows are written by `notebooks/download_geospatial_data.ipynb`
after each download. Large data files are git-ignored; this file is tracked.

| File | Dataset | URL | Downloaded (UTC) | Licence | Attribution | CRS | Size | Notes |
|---|---|---|---|---|---|---|---|---|
| `overture_2026-11-18.0/power_*.gpkg` | Overture Maps power lines and substations, release 2026-11-18.0 (OSM-derived) | s3://overturemaps-us-west-2/release/2026-11-18.0/theme=base/type=infrastructure/* | 2026-12-21 23:50 | ODbL 1.0 (OpenStreetMap-derived records, via Overture Maps; see the sources column) | © OpenStreetMap contributors (ODbL); Overture Maps Foundation | EPSG:4326 | 3.6 MB | bbox lon 10..32, lat -19..6; not clipped to countries; voltage_v missing on some features; power plants not downloaded |
