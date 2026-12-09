# Remote-eligible job transitions reveal alternative pathways to upward career mobility

## Research overview

This repository contains the analysis code accompanying the study *Remote-eligible job transitions reveal alternative pathways to upward career mobility*. It includes scripts for data preparation, statistical analyses, robustness checks, and figure generation.

The main analysis examines U.S. job entries in 2020–2024 using ATT weighting and fixed-effects regressions. Supplementary analyses include employer and occupation controls, salary calibration, within-individual comparisons, market–occupation triple differences, event studies, and Gelbach decomposition.

## Code structure

| Directory | Contents |
|---|---|
| `code/01_data_preparation` | Employer measures, job-entry events, and previous-job linkage |
| `code/02_remote_eligibility` | Monthly posting summaries and remote-eligibility matching inputs |
| `code/03_att_weighting` | Propensity scores, ATT weights, and covariate balance |
| `code/04_main_models` | Main outcomes and heterogeneity analyses |
| `code/05_robustness` | Alternative specifications and supplementary analyses |
| `code/06_ddd_event_study` | Historical market–occupation triple differences and event studies |
| `code/07_gelbach` | Gelbach decomposition and wage-decile summaries |
| `code/08_figures` | Figures generated from numerical summary tables |

## Data access

The study uses licensed Revelio Labs data (October 2026 snapshot). Researchers must obtain access from Revelio Labs and acquire the occupational and geographic datasets needed for their analysis. See [DATA_DICTIONARY.md](DATA_DICTIONARY.md) for variables, formats, and sources.

## Requirements

The recorded analysis environment uses Python 3.12.3 and R 4.5.3, including fixest 0.14.2. See [environment/README.md](environment/README.md) for pinned dependencies and installation instructions. Set `RSCRIPT` to the intended Rscript executable if it is not on your PATH.

## Usage

Run commands from the repository root. The following example uses synthetic data:

```sh
python run.py synthetic --out work/synthetic --rows 12000
python run.py smoke-data
python run.py smoke-models work/synthetic/main_missing.parquet
```

For licensed-data analyses, configure input and output paths under `config/`:

```sh
python run.py att --config config/main.json --check-inputs
python run.py main --config config/main.json --dry-run
python run.py att --config config/main.json
python run.py main --config config/main.json
```

`--check-inputs` checks required files and fields; `--dry-run` displays the command without executing it. Use a fresh output directory for each run. See [REPRODUCIBILITY.md](REPRODUCIBILITY.md) for the full execution order and supplementary commands.

## Reproducibility

Static checks and synthetic tests have been run in the recorded analysis environment. An independent full-data reproduction has not been performed. Empirical reproduction requires licensed inputs and server-scale resources; synthetic examples illustrate the workflow rather than reproduce the paper's estimates.

See [DDD_REPRODUCTION.md](DDD_REPRODUCTION.md) for historical-sample construction and [FIGURES.md](FIGURES.md) for figure inputs and external artwork requirements.

## License

The code is licensed under the [MIT License](LICENSE), copyright 2026 Yunhan Zheng. External datasets and third-party software retain their own licenses.
