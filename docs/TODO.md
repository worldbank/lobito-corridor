# Parked items (decided not to build yet)

Recorded 2026-12-14. Each needs a decision, a data source or someone outside the team before it is built.

## Analysis design
- [ ] **User-selectable unit of analysis (ADM1 / ADM2 / ADM3).** The map and allocation work at ADM2 only.
- [ ] **Label district funding "indicative, equal split".** Allocation splits an activity's corridor funding equally over its
      matched districts (`adm2.allocate_adm2`); the map should say so wherever district funding is shown.
- [ ] **Show the number of activities touching each unit next to its funding.**
- [ ] **Population-weighted allocation** instead of the equal split. Needs team agreement before it is built.

## Data from the form owner
- [ ] Ask for **district-level funding** in the KoBo form (would replace the equal split).
- [ ] Ask for a corrected **Luanda-Norte** spelling (it is Lunda Norte; handled for now by `PROVINCE_ALIASES` in config.py).

## Place aliases (data/manual-inputs/place_aliases.csv)
- [ ] **Luchazes → Cangamba (AGO015007)** and **Alto - Zambeze → Cazombo (AGO022003)**: still `proposed`, not used.
      Both are pre-2024 municipalities that were split; the mapping covers the seat commune only.

## Layers
- [ ] **Traffic layer.** OpenStreetMap has no traffic volumes; source not yet identified.
- [ ] **GHS-SMOD urban layers** (degree of urbanisation). Tiles are in data/geospatial/GHS-SMOD/, not used yet.

## Mines: data-quality review (parked)
- [ ] **Placeholder locations counted as mines.** E.g. COD075 "Plants in former Katanga Province", "Mine at Malanje" (AGO046), "Facility at Lunda Norte". Exclude from district counts or flag as approximate?
- [ ] **Merged facilities with differing operator/status** (45 facilities globally). The first non-empty value is kept; consider joining the distinct values.
- [ ] **Angola coverage.** USGS 2021 has 8 mine-class records in Angola, all diamonds.
- [ ] **Offshore points outside every district** (AGO013, COD031): excluded from the overlay and the counts.
- [ ] **MRDS** is kept in scripts/consolidate_mines.py only (exploratory, not in the registry).

## Grid: data-quality review (parked)
- [ ] **Compare high-voltage km per country with official network lengths** (ZESCO for Zambia, SNEL for DRC, RNT for Angola). OSM coverage is incomplete, so OSM km is a lower bound.
- [ ] **Check parallel and duplicate ways.** Parallel circuits and duplicated ways may be counted twice in grid_km_transmission.
- [ ] **Unknown-voltage lines** (grid_km_unknown_voltage) are a draft for QA only; decide whether any are tagged or excluded.
