# KoBo form revision seen on 2026-12-21: what changed for the pipeline

Source: screenshots of the live form (Enketo). These cover the funding block, the intervention block and the
geography block only. Check the full XLSForm export (KoBo: Form → ⋯ → Download XLS) before changing code.

| Item | Current form | Pipeline today (clean.py, config.py) | Action |
|---|---|---|---|
| Total funding | "What is the total funding allocated to this project?" (USD, required) | `funding_total_usd` | Check the column name is unchanged |
| Corridor funding | Not visible in the screenshots | `funding_corridor_usd` ("Estimated funding within the Lobito Corridor"), used by every map and corridor metric | **Confirm it is still asked.** If it was removed, the corridor metrics have no input |
| Committed funding | NEW: "How much funding has the reporting organization committed to this project? (USD)". Optional: blank = unknown, 0 = none | not read | Add `committed_usd` and keep blank ≠ 0 |
| Disbursed funding | NEW: "How much of that funding has the reporting organization disbursed to date? (USD)". Cumulative to the submission date | not read | Add `disbursed_to_date_usd`, stored with the submission date. It is cumulative, so yearly flows need repeat submissions |
| Stage | Planned / Under Preparation / Approved / Under Implementation / Closed / Completed | `STAGE_ORDER = Under implementation, Approved, Preparation, Pre-Concept` | Decide the mapping (is Planned = Pre-Concept?). Add Closed / Completed. Update `STAGE_ORDER` and the stage metrics |
| Status (on track / delayed / not started) | Not visible | `status`, used by `activities_on_track` and others | Confirm it is still asked |
| Primary intervention | Analytics / Investment / Policy / Technical Assistance / Other | recoded via `activity_overrides.csv` | Analytics is a new choice: add it to the intervention mapping |
| Geographic coverage | National project / specific provinces | `scope` | Check the stored values |
| Angola provinces | The 2025 division: 21 provinces incl. Cuando, Cubango, Icolo e Bengo, Moxico Leste, and the correct spelling Lunda Norte | `PROVINCE_ALIASES` handles "Luanda Norte" and similar; ADM boundaries may be pre-2025 | Check every new province name against the WB ADM1 file. Old aliases may no longer be needed |
| Municipalities | No municipality question visible after the province question | `bridge_activity_municipality` → district allocation | **If municipalities were dropped,** every activity is allocated over all districts of its provinces. District funding, the gap ratio and the map then become much coarser |
| Contact name and e-mail | Asked | git-ignored raw data only | No change: must never reach data/public |

Questions affected (questions/questions.yaml): q_committed_disbursed and q_disbursement_rate (status
needs_pipeline), q_disbursed_in_year (needs_data), and q_by_stage (caveat about the stage mapping).
