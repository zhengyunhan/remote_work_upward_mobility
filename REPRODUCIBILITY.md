# Reproduction workflow

The workflow uses Revelio Labs data (October 2026 snapshot). Run commands from the repository root. `python run.py --help` lists entry points. `--rscript /path/to/Rscript` selects R; `--dry-run` prints a command without executing it. Configuration templates use relative paths and local output roots. Create output/log/temp directories named by each configuration; the code preserves overwrite guards and outcome-specific exclusions.

## 1. Data and eligibility

With authorized supplier inputs, run:

```sh
python run.py postings --config config/pipeline.json
python run.py company-inputs --config config/pipeline.json
python run.py centrality --config config/pipeline.json
python run.py size --config config/pipeline.json
python run.py entries --config config/pipeline.json
```

The classified monthly key is `(rcid,role_k50,country,metro_area,year,month)`. Company display names are not matching keys. Shares use summed counts; salary averages use the original valid ads. Previous spells are constructed before the final destination-U.S./2020–2024 restriction. Identical dates are deterministically ordered; the selected posting month is the closest available within entry month and the preceding three calendar months. Episode joins use the four-field NULL-safe key.

The enterprise metrics use the global network and annual employment spell counts. Centrality is static over the 2020–2024 global network and standardized using the complete global reference sample SD before U.S./ATT restriction. Previous employer size is matched to previous spell end year. These measures can include information after destination entry. Open employment spells use 2026 as the headcount reference year.

## 2. ATT and main models

```sh
python run.py att --config config/main.json
python run.py main --config config/main.json
python run.py industry --config config/main.json
python run.py quarter --config config/main.json
python run.py area --config config/main.json
python run.py collect-results --source outputs --out outputs/main_reference.csv
```

ATT estimation applies two covariate-completeness screens, ordered seniority coding, log1p transforms, and a logistic propensity-score model. Treated weights are 1; control weights are PS/(1−PS), without trimming. Previous/current industry labels reuse overall weights. Set `STEP4_PART=overall` or `heterogeneity` if selecting a component. Area models additionally need the authorized `STEP4_HOUSING` and `STEP4_TECH` files.

Baseline controls are f_prob, log1p(previous wage), previous centrality and log1p(previous parent size). FE are previous seniority, ethnicity, previous K50, previous NAICS2, previous area and entry year. The recorded fixest SSC uses two-way previous-area/year clustering and t(minimum clusters−1), hence t(4) with five years. Binary outcomes remain 0–1 in model output. Quarter interactions are not separate quarter regressions.

The weighting sample requires nonmissing previous and destination industry.
Only previous industry enters the propensity score and baseline industry fixed
effects. See `first_stage/missingness_US.csv` for exclusions in the order
applied and `first_stage/sample_flow_US.csv` for group counts. Each main
outcome subsequently uses its own complete cases and estimator sample.

Gender-specific fits omit f_prob, previous-wage tercile fits omit the log
previous-wage control, and seniority-specific fits omit the corresponding
previous-seniority fixed effect. These fits retain the overall ATT weights.

## 3. Supplementary models

- Employer controls: `prepare-employer-controls --config config/employer_controls.json`, then `employer-controls --config config/employer_controls.json --branch 5A`, `5B` or `5C`. These retain the original entity rcid, common actual sample and baseline weights. Size changes require two nonmissing parent-size joins before fallback. Fixed-ID assignments can meet this condition.
- Within-person models use the staged commands below. Nearest absolute-month pairing, ties and control reuse are preserved. Pair FE/year controls/pair clustering use no ATT weights.
- Occupation: `occupation --config config/occupation.json` carries the M0–M3 comparison. The current paper's main occupation sensitivity is M1: complete baseline plus destination K50 FE. Previous K50 is retained. M3 uses the reference-summary inputs specified in the occupation configuration.
- Posted salary: `posted-salary-input`, then `posted-salary`, with `--config config/posted_salary.json`. Engineer uses `engineer-salary-input` and `posted-salary --config config/engineer_salary.json`. Destination log observed salary and previous modeled wage are distinct measures. Treatment month and salary month remain separate; no subgroup PS is estimated.
- Calibration: `modeled-calibration`/`modeled-promotion --config config/within_worker.json` use employee modeled wages. `cosmos-input`, `cosmos-calibration`, `cosmos-map`, `cosmos-models --config config/cosmos_calibration.json` use observed advertised salaries. The two calibrations use different populations, structural scores, and their respective common anchors. COSMOS preparation requires an authorized narrow RAW read if its reusable cache is unavailable.
- Matching: `matching-input --config config/threshold08.json --action threshold08`; the strict80/0 and mincell5/mincell10 configurations use `--action c3`. Each restricted sample needs its own `att` then `main` run. Window6 uses `--action preflight6`, then `--action window6`; full unmatched career history is required, not merely the window3 matched sample.
- Period exclusion: `period-exclusion --config config/december_exclusion.json` excludes destination-entry Dec2020–Mar2021, followed by a new ATT/main fit with that config. This is a period-exclusion sensitivity analysis; previous-spell matches outside that period can still use December 2020 postings.
- Alternative covariance: `covariance_helpers.R` and `dk_bandwidth.py` implement the existing score-based covariance calculations. DK bandwidths are6/12/18/24months, with60monthly scores, Bartlett weights and the recorded finite-sample rule. The procedure uses saved monthly influence-score summaries and model reference inputs.

Run the named workflow stages with `python run.py`. They require licensed or locally generated inputs.

### Within-worker inputs

Start with the matched job-entry table, ATT weight file, and fresh output
paths. The two pairing steps share a DuckDB cache. The paired models use no
ATT weights. The last command prepares the separate weight-matched inputs
used for calibration and the occupation comparison.

```sh
python run.py within-inputs --config config/within_worker.json --action pairs_all
python run.py within-inputs --config config/within_worker.json --action pairs_same
python run.py within-inputs --config config/within_worker.json --action pair_inputs
python run.py within-worker --config config/within_worker.json
python run.py within-worker-same-occupation --config config/within_worker.json
python run.py within-inputs --config config/within_worker.json --action ipw_input
```

### Archived comparison inputs

- The occupation comparison reads the five reference CSVs in `legacy_files` from `config/occupation.json` to check M3 estimates. M0 reuses the baseline outputs after checking membership and weight hashes.
- The COSMOS mapping stage reads `9C/model_validation.json` under the configured diagnostic directory. When the comparison checks permit reuse, the model stage also reads `9C/new_regressions.csv`, the adjusted-model audit table and the two modeled-salary summaries. The output identifies reused fits.
- The separate DK bandwidth diagnostic requires the monthly score files, covariance inputs, `inference_comparison.csv`, `inference_review.md` and `independent_validation.json` listed in `dk_bandwidth.py`. Run it with `python code/05_robustness/dk_bandwidth.py --source SOURCE_DIR --out NEW_DIR` after obtaining those inputs.

The historical comparison files are external dependencies for these paths.
A fresh checkout alone cannot complete these checks. Do not substitute
empty files or set verification flags by hand.

## 4. DDD/event study

```sh
python run.py ddd-cells --config config/ddd_inputs.json
python code/06_ddd_event_study/build_scope.py --config config/ddd_models.json --inputs-config config/ddd_inputs.json
python run.py ddd-prepare --config config/ddd_models.json
python run.py ddd --config config/ddd_models.json --task models
```

The geographic/occupation scope `inputs/aux/ddd_scope.json` is generated locally from the historical-stage diagnostic inventories by `build_scope.py`, then checked against the fixed canonical SHA256 before loading. See [DDD_REPRODUCTION.md](DDD_REPRODUCTION.md) for the complete input chain and external-source URLs/checksums.

Use double-U.S.2015–2024 histories, origin native metro×previous K150×entry year cells, and outcome-specific valid transition-count weights. The107 native labels are not independent official MSAs. Remoteability is mapped-only DN with the conservative SOC/O*NET crosswalk and2015–2019 U.S. frequencies. Thinness is−log1p(distinct reliable raw-parent employers) in2015–2019; no rcid fallback or zero-filled missing parent markets.

The pooled model excludes 2020 and includes both Post×R×Thin and Post×Thin. FE are metro×K150, metro×year and K150×year; cluster by native metro and K150. Event reference is 2019, with all 2015–2024 years and a joint four-preyear test. The fixed eight low-coverage occupations are excluded in the specified DDD sensitivity. No baseline ATT/COSMOS restriction applies.

## 5. Gelbach and distributional summaries

```sh
python run.py availability --config config/gelbach.json
python run.py gelbach --config config/gelbach.json
python run.py wage-deciles --config config/gelbach.json
python run.py access-deciles --config config/access_deciles.json
```

Gelbach retains a common actual sample and the original six channels. `report_coefficients.py` applies t(4) coefficient inference to saved output; contribution products have no separate significance stars. Percentages divide by the common-sample reduced coefficient.

For Figure 5, run `wage-deciles` (B) before `access-deciles` (A) on the
same input snapshot. The `base_out` for A must match the `out` for B,
by default `outputs/gelbach`. A reads `figure5B_validation.json` to
check that its number of entries with observed wage growth equals B's N.

Panel A reports the unweighted share of remote-eligible entries among
matched U.S. job entries in 2020–2024 with a finite previous wage and a
known binary eligibility classification. Panel B also requires observed
log wage growth. Each panel computes its own previous-wage quantiles
with `pandas.qcut(q=10, duplicates="drop")`. A uses Wilson intervals.
B uses unweighted means with intervals of ±1.96 standard errors. Neither
interval adjusts for repeated workers.

The earlier Panel A generation script was unavailable when the current
implementation was prepared. Internal count, cutpoint and interval checks
do not establish numerical agreement with the earlier output. An external
comparison requires the archived table or the relevant Source Data.

## 6. Resource and reproduction limits

Full supplier processing is a server-scale task: roughly 256 GB system RAM, six threads and multi-terabyte spill space were available for the empirical rebuild. Configure memory and spill limits for the available machine. Run long jobs in tmux and monitor memory and disk availability.

Retain the input snapshot, auxiliary dataset versions, stage manifests, and numerical reference inputs for each run.

## 7. Synthetic checks

The README example exercises data preparation and main-model interfaces. Additional tests cover the DDD design, calibration, and figure consumers:

```sh
PROJECT_ROOT="$PWD" "${RSCRIPT:-Rscript}" tests/smoke_ddd.R --fixture work/smoke_ddd
PROJECT_ROOT="$PWD" "${RSCRIPT:-Rscript}" tests/smoke_calibration.R
python tests/smoke_figures.py
python tests/test_scope_builder.py
python tests/test_release_checks.py
```

Run these after the README's synthetic example in a fresh work directory. Synthetic outputs illustrate the implementation and are not the paper's estimates.
