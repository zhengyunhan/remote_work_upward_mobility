# Remote-eligible job transitions reveal alternative pathways to upward career mobility

Analysis code for the October 2026 data version of the study. The repository is **code-only**: it does not distribute Revelio Labs data, person-level derivatives, propensity scores, ATT weights, fitted models, research-result archives or Source Data. The old `data.zip` is not an input to this code.

## Data access

Obtain the licensed Revelio Labs position histories, user attributes, company mappings and COSMOS job postings directly under an appropriate agreement. Obtain occupational crosswalks, Dingel–Neiman remoteability inputs and geographic/regional auxiliary resources separately. See [DATA_DICTIONARY.md](DATA_DICTIONARY.md) for field contracts. No right to redistribute these data is granted by the software license.

## Structure

1. `code/01_data_preparation`: employer metrics, deterministic career histories and previous-job linkage.
2. `code/02_remote_eligibility`: classified posting monthlies and descriptive summaries.
3. `code/03_att_weighting`: propensity-score estimation, ATT weighting and balance.
4. `code/04_main_models`: five outcome-specific FE models and heterogeneity.
5. `code/05_robustness`: employer/occupation FE, matching restrictions, salary calibration and pairs.
6. `code/06_ddd_event_study`: independent historical market–occupation design.
7. `code/07_gelbach`: common-sample decomposition and previous-wage deciles.
8. `code/08_figures`: consumers of numerical summaries; no estimation is triggered by plotting.

## Environment

Python 3.12 and R 4.5.3 with fixest 0.14.2 are the recorded analysis environment. See `environment/README.md` for dependencies and installation limitations. Set `RSCRIPT` to the intended Rscript binary if it is not first on PATH.

## Synthetic example

From the repository root in the configured environment, run these commands once in a fresh work directory:

```sh
python run.py synthetic --out work/synthetic --rows 12000
python run.py smoke-data
python run.py smoke-models work/synthetic/main_missing.parquet
PROJECT_ROOT="$PWD" "${RSCRIPT:-Rscript}" tests/smoke_ddd.R --fixture work/smoke_ddd
PROJECT_ROOT="$PWD" "${RSCRIPT:-Rscript}" tests/smoke_calibration.R
python tests/smoke_figures.py
```

All generated observations and estimates are synthetic. They are not the paper's data or estimates. Generated files are ignored by Git and must not be committed.

## Licensed-data entry points

Configure paths in `config/` and prepare the data contracts before running analysis. Examples:

```sh
python run.py att --config config/main.json --check-inputs
python run.py main --config config/main.json --dry-run
python run.py att --config config/main.json
python run.py main --config config/main.json
```

The first command checks paths and main Parquet field names without reading rows. It should fail with an explanatory message when licensed inputs are absent. `--dry-run` prints the intended invocation without estimating anything. Full preparation and supplementary commands are documented in [REPRODUCIBILITY.md](REPRODUCIBILITY.md).

## Interpretation and validation

The primary estimates are ATT-weighted conditional associations. They are not presented as causal effects. Individual outcomes retain their own valid samples. DDD/event-study models use a separate historical sample and outcome-count weights, not baseline ATT weights.

Syntax, synthetic numerical tests, production-specification comparisons and checks against frozen summaries are different validation levels. A new full-data independent reproduction has not been performed. The synthetic tests are runnable without licensed observations; a full empirical rerun requires licensed inputs and substantial computing resources.

## Figures

[FIGURES.md](FIGURES.md) identifies numerical plotting inputs and external illustration/cartographic dependencies. Exact final illustration assembly and licensed map/network assets are not supplied. Their absence does not change the underlying model formulas or numerical tables, but prevents an out-of-the-box copy of every final figure.

## License

Software is released under the MIT License, copyright 2026 Zheng Yunhan. Third-party software and external data retain their own licenses. Source Data are handled separately from this repository.
