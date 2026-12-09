# Complete DDD input construction

No private frozen scope or empirical results archive is required. The data themselves must be obtained legally; this repository distributes rules and code only.

## External inputs

| Input | Role and acquisition |
|---|---|
| Full Revelio2610updated position histories | Dates, countries, native regions, wages/seniority, occupation codes and raw ultimate-parent IDs; obtained under the supplier license. Include full predecessor history, not only2015–24 rows. |
| Supplier v2 occupation hierarchy lookup | Maps role_k1500_v2 to K150/K50 and job_category. Obtain the matching supplier lookup, not an older names-only CSV or an inferred title map. |
| Dingel–Neiman occupations_workathome.csv | Public author-produced O*NET2010 rule-based teleworkable indicator; use `teleworkable`, not `teleworkable_manual`. Pinned commit and SHA256 are in config/ddd_external_inputs.json. Obtain under the upstream terms; no upstream data or GPL source is bundled here. |
| Official O*NET2010→2019 crosswalk CSV | All official antecedents; exact source URL, fields and SHA256 in config/ddd_external_inputs.json. This is an external official mapping, not inferred from Revelio. |

The final two files cannot be derived from Revelio alone: they are the publicly documented measurement instruments. The package consumes their fixed files and constructs the conservative mapping itself.

## Exact execution order

Run from the repository root. Configure licensed paths in config/pipeline.json and place the two verified external CSVs at the paths in config/ddd_inputs.json.

Create the output directories described by the configurations (or use equivalent project-local paths):

```sh
mkdir -p work/cache/ddd_spill work/cache/ddd_model_spill work/derived/ddd_inputs work/derived/ddd_models outputs/ddd_inputs/runtime outputs/ddd_models/runtime
```

Then:

```sh
# Skip only if these exact history exports already exist and were validated.
python run.py entries --config config/pipeline.json --stage history
python run.py ddd-cells --config config/ddd_inputs.json
python code/06_ddd_event_study/build_scope.py --config config/ddd_models.json --inputs-config config/ddd_inputs.json
python run.py ddd-prepare --config config/ddd_models.json
python run.py ddd --config config/ddd_models.json --task models
```

These commands describe a full reproduction, not a command to rerun into existing outputs. History-only preparation uses positions and the role lookup; it does not require COSMOS matching, baseline ATT, company mapping, headcount tables or PageRank. Run server-scale stages under resource monitoring and retain overwrite guards.

## Intermediate contracts

1. `job_entries.py:history()` builds deterministic full histories, then exports double-U.S.2015–24 transitions and U.S.2015–19 baseline job starts. Wage/promotion missingness is separate. These are `transitions_US_2015_2024.parquet` and `job_entries_US_2015_2019.parquet`.
2. `historical_cells.py:transition_sql()` aggregates origin native metro×previous K150×entry year with each outcome's own valid counts and sums. `baseline_cells_sql()` counts distinct positive raw-parent IDs by baseline metro×K150; no rcid fallback. A zero-valid-parent market is not treated as a zero-employer observation for model thinness.
3. `build_code_map()` uses only complete and unanimous DN classifications across official2010antecedents. Missing/conflicting codes remain missing. The historical module builds mapped-only K150 remoteability using2015–19 U.S. position frequencies, including nonmetro starts; it saves mapping coverage and preserves all150 K150.
4. The historical module writes `transition_outcomes_metro_k150_year.parquet`, `market_thickness_metro_k150.parquet`, `remoteability_k150.parquet`, plus `origin_metro_inventory.csv` and `remoteability_k150_coverage.csv` in outputs/ddd_inputs.
5. `build_scope.py` reads only those two small diagnostics: separates native metro/nonmetro label types (without guessing country or official MSA identity), sorts all150 K150, and records the8 with unrounded mapping coverage<0.5. It requires107/150/8 support and the exact frozen SHA256. It refuses changed scope or overwriting a different file. Geography identity comes from the double-U.S. source contract, not city-name matching.
6. `prepare_models.py` loads this scope, applies the fixed107metro restriction, reliable-parent thinness and approved exposure rules, and produces two outcome-specific model inputs and support manifests. No other private reference table is needed.
7. `ddd_event_study.R` estimates pooled DDD, all-year event study and the fixed drop8 DDD sensitivity. It excludes2020 only in pooled specifications, uses2019reference and the four-preyear joint test, with the original three FE structures, valid-transition weights and native metro/K150 clusters.

## Limits

Official geometry, Figure1 geography sidecars, individual ATT weights, company PageRank/size tables and paper coefficient archives are not DDD prerequisites. The scope checksum provides an exact reconstruction check for the frozen data release; a changed vendor snapshot must not be made to pass by changing classifications or thresholds. The repository has synthetic tests and a diagnostic-level scope verification, not a new independent full-RAW reproduction.
