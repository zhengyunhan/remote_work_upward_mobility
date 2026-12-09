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

Baseline controls are f_prob, log1p(previous wage), previous centrality and log1p(previous parent size). FE are previous seniority, ethnicity, previous K50, previous NAICS2, previous area and entry year. The recorded fixest SSC uses two-way previous-area/year clustering and t(minimum clusters−1), hence t(4) with five years. Binary outcomes remain0–1 in model output. Quarter interactions are not separate quarter regressions.

## 3. Supplementary models

- Employer controls: `prepare-employer-controls --config config/employer_controls.json`, then `employer-controls --config config/employer_controls.json --branch 5A`, `5B` or `5C`. These retain the original entity rcid, common actual sample and baseline weights. Size changes require genuinely observed size pairs.
- Within-person: `within-inputs --config config/within_worker.json`, then `within-worker` and `within-worker-same-occupation` with that config. Nearest absolute-month pairing, ties and control reuse are preserved. Pair FE/year controls/pair clustering use no ATT weights.
- Occupation: `occupation --config config/occupation.json` carries the M0–M3 comparison. The current paper's main occupation sensitivity is M1: complete baseline plus destination K50 FE. Previous K50 is retained. M3 uses the reference-summary inputs specified in the occupation configuration.
- Posted salary: `posted-salary-input`, then `posted-salary`, with `--config config/posted_salary.json`. Engineer uses `engineer-salary-input` and `posted-salary --config config/engineer_salary.json`. Destination log observed salary and previous modeled wage are distinct measures. Treatment month and salary month remain separate; no subgroup PS is estimated.
- Calibration: `modeled-calibration`/`modeled-promotion --config config/within_worker.json` use employee modeled wages. `cosmos-input`, `cosmos-calibration`, `cosmos-map`, `cosmos-models --config config/cosmos_calibration.json` use observed advertised salaries. The two calibrations use different populations, structural scores, and their respective common anchors. COSMOS preparation requires an authorized narrow RAW read if its reusable cache is unavailable.
- Matching: `matching-input --config config/threshold08.json --action threshold08`; the strict80/0 and mincell5/mincell10 configurations use `--action c3`. Each restricted sample needs its own `att` then `main` run. Window6 uses `--action preflight6`, then `--action window6`; full unmatched career history is required, not merely the window3 matched sample.
- Period exclusion: `period-exclusion --config config/december_exclusion.json` excludes destination-entry Dec2020–Mar2021, followed by a new ATT/main fit with that config. This is a period-exclusion sensitivity analysis; previous-spell matches outside that period can still use December 2020 postings.
- Alternative covariance: `covariance_helpers.R` and `dk_bandwidth.py` implement the existing score-based covariance calculations. DK bandwidths are6/12/18/24months, with60monthly scores, Bartlett weights and the recorded finite-sample rule. The procedure uses saved monthly influence-score summaries and model reference inputs.

Prefix the named entry points above with `python run.py`. All require licensed or locally generated inputs; they are not automatically executed by the synthetic example.

## 4. DDD/event study

```sh
python run.py ddd-cells --config config/ddd_inputs.json
python code/06_ddd_event_study/build_scope.py --config config/ddd_models.json --inputs-config config/ddd_inputs.json
python run.py ddd-prepare --config config/ddd_models.json
python run.py ddd --config config/ddd_models.json --task models
```

The geographic/occupation scope `inputs/aux/ddd_scope.json` is generated locally from the historical-stage diagnostic inventories by `build_scope.py`, then checked against the fixed canonical SHA256 before loading. See [DDD_REPRODUCTION.md](DDD_REPRODUCTION.md) for the complete input chain and external-source URLs/checksums.

Use double-U.S.2015–2024 histories, origin native metro×previous K150×entry year cells, and outcome-specific valid transition-count weights. The107 native labels are not independent official MSAs. Remoteability is mapped-only DN with the conservative SOC/O*NET crosswalk and2015–2019 U.S. frequencies. Thinness is−log1p(distinct reliable raw-parent employers) in2015–2019; no rcid fallback or zero-filled missing parent markets.

The pooled model excludes2020 and includes both Post×R×Thin and Post×Thin. FE are metro×K150, metro×year and K150×year; cluster by native metro and K150. Event reference is2019, with all2015–2024 years and a joint four-preyear test. The fixed eight low-coverage occupations are excluded in the specified DDD sensitivity. No baseline ATT/COSMOS restriction applies.

## 5. Gelbach and distributional summaries

```sh
python run.py availability --config config/gelbach.json
python run.py gelbach --config config/gelbach.json
python run.py access-deciles --config config/access_deciles.json
python run.py wage-deciles --config config/gelbach.json
```

Gelbach retains a common actual sample and the original six channels. `report_coefficients.py` applies t(4) coefficient inference to saved output; contribution products have no separate significance stars. Percentages divide by the common-sample reduced coefficient.

Access uses all eligible matched entries with valid previous wages. Wage-growth summaries additionally require the outcome. Both use their own `pandas.qcut(q=10,duplicates="drop")` bins. Access uses Wilson intervals; group wage means use mean±1.96SE. These are unweighted descriptive statistics, without worker-clustered intervals.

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
```

Run these after the README's synthetic example in a fresh work directory. Synthetic outputs illustrate the implementation and are not the paper's estimates.
