# DDD and event-study input construction

The historical analysis combines licensed position histories with occupational remoteability measures. This guide describes the inputs, intermediate tables, and execution order.

## External inputs

| Input | Role and source |
|---|---|
| Revelio Labs data (October 2026 snapshot): full position histories | Dates, countries, native regions, wages, seniority, occupation codes, and raw ultimate-parent IDs. Include predecessor histories beyond the 2015–2024 analysis period. |
| Supplier v2 occupation hierarchy lookup | Maps `role_k1500_v2` to K150, K50, and `job_category`; use the lookup corresponding to the position data. |
| Dingel–Neiman `occupations_workathome.csv` | O*NET 2010 rule-based remoteability, using `teleworkable`. The source commit, URL, and SHA256 are specified in `config/ddd_external_inputs.json`. |
| Official O*NET 2010→2019 crosswalk | Antecedent mappings for conservative SOC harmonization. Source URL, fields, and SHA256 are specified in `config/ddd_external_inputs.json`. |

## Execution order

Run from the repository root. Configure licensed paths in `config/pipeline.json` and place the external CSVs at the paths in `config/ddd_inputs.json`.

Create the working and output directories specified in `config/ddd_inputs.json` and `config/ddd_models.json` before running the scripts:

```sh
mkdir -p \
  work/cache/ddd_spill work/cache/ddd_model_spill \
  work/derived/ddd_inputs work/derived/ddd_models \
  outputs/ddd_inputs/runtime outputs/ddd_models/runtime
```

Then run:

```sh
python run.py entries --config config/pipeline.json --stage history
python run.py ddd-cells --config config/ddd_inputs.json
python code/06_ddd_event_study/build_scope.py --config config/ddd_models.json --inputs-config config/ddd_inputs.json
python run.py ddd-prepare --config config/ddd_models.json
python run.py ddd --config config/ddd_models.json --task models
```

The history stage can be skipped when its matching exports are already available. It uses positions and the occupation lookup, independently of COSMOS matching and baseline ATT weighting. Use fresh output directories and monitor server resources during full-data preparation.

## Intermediate tables

1. `job_entries.py:history()` constructs deterministic career histories and exports `transitions_US_2015_2024.parquet` (double-U.S. transitions) and `job_entries_US_2015_2019.parquet` (U.S. baseline starts). Wage and promotion validity are handled separately.
2. `historical_cells.py:transition_sql()` aggregates outcomes at origin native metro × previous K150 × entry year using outcome-specific valid counts and sums. `baseline_cells_sql()` counts distinct positive raw-parent IDs by metro × K150. Missing parents are not replaced by entity IDs, and markets without valid parents do not receive zero-valued thickness.
3. `build_code_map()` retains complete, unanimous Dingel–Neiman classifications across official 2010 antecedents. Unmapped or conflicting codes remain missing. K150 remoteability is weighted by 2015–2019 U.S. position frequencies, including nonmetro starts, and normalized over mapped records.
4. The historical stage writes `transition_outcomes_metro_k150_year.parquet`, `market_thickness_metro_k150.parquet`, and `remoteability_k150.parquet`, along with `origin_metro_inventory.csv` and `remoteability_k150_coverage.csv` in `outputs/ddd_inputs`.
5. `build_scope.py` uses those two diagnostic CSVs to separate native metro/nonmetro labels, sort the 150 K150 categories, and identify the eight categories with unrounded mapping coverage below 0.5. The 107/150/8 counts and canonical scope SHA256 must match the configuration. Country identity comes from the double-U.S. source records, rather than city-name matching.
6. `prepare_models.py` applies the fixed metro scope and constructs outcome-specific model inputs, sample-support tables, and input manifests. Thinness is `-log1p(n_distinct_positive_native_parent_employers_2015_2019)`.
7. `ddd_event_study.R` estimates pooled DDD, annual event studies, and the sensitivity excluding the eight low-coverage occupations. Pooled models exclude 2020; event studies use 2019 as the reference and jointly test the four 2015–2018 coefficients. Models retain metro×K150, metro×year, and K150×year FE, valid-transition weights, and native-metro/K150 two-way clustering.

## Reproducibility notes

The 107 native metropolitan-area labels are supplier-defined and are not 107 independent official MSAs. The scope checksum identifies the design for the specified data snapshot. Data from another snapshot may produce a different scope and will not satisfy that check.

Synthetic design tests and scope-construction checks are available; an independent full-data reproduction has not been performed. See [REPRODUCIBILITY.md](REPRODUCIBILITY.md) for the wider analysis workflow.

## Reading the stage outputs

The historical tables contain candidate exposures and report the pending
crosswalk and missingness review in `mapping_review_status`. The historical
stage does not estimate a model. The preparation stage enforces geographic
scope, exposure consistency and the low-coverage rule. The model stage
records completed fits and independent validation separately. Estimation
alone cannot establish independent validation. The optional R check plot
requires a separately verified `final_validation.json` with a passing status.
