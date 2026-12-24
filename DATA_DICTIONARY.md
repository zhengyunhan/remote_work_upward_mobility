# Data dictionary

Inputs combine Revelio Labs data (October 2026 snapshot) with occupational and geographic datasets. Tables below describe the required input fields and constructed analysis variables.

| Input | Required content/types | Provenance and unit |
|---|---|---|
| Position spells | user_id, position_id, rcid, ultimate_parent_rcid: integer-like; start/end dates; country/state/metro; role_k50/K150; onet_code; seniority 1–7; salary/startsalary/total_compensation | Revelio licensed person-position spells; enddate may be NULL; (user_id,startdate,enddate,position_id) uniquely identifies an episode |
| Profiles | user_id, f_prob (numeric), ethnicity_predicted | Licensed person-level predictions, not self-reported gender/ethnicity |
| Company lookup | rcid, parent mapping, NAICS, year_founded, display names | Licensed entity mapping; rcid and display company labels are not one-to-one aggregation keys |
| COSMOS | job_id, rcid, role_k50, country/state/metro, posting date, work arrangement, salary, predicted-salary indicator, seniority | Licensed advertisement records; work-arrangement unknown is not fully on-site |
| Occupational lookup | role hierarchy, job_category, O*NET/SOC mapping | Exact supplier classification/version required; not interchangeable by field-name alone |
| Geographic and regional lookup | verified native-label identity, state/official keys, geometries; county/rent/tech inputs | Separate official sources and geographic display rules; ambiguous labels require country/state identification |
| DN/crosswalk | rule-based remoteability, O*NET2010→2019 conservative mappings | Obtain original materials/versions under their terms; not current COSMOS shares |

## Main table and weights

| Variable | Type / construction |
|---|---|
| row_id | Unique job-entry identifier generated during preparation and used to join ATT weights |
| startdate/enddate, prev_* spell fields | Adjacent spells from one deterministic full-history order; do not infer residential moves |
| entry_month, entry_year | Destination job start month/year; filter current country US and year2020–24 after predecessor linkage |
| treat_month | Nearest available matched posting month among entry month plus previous3 calendar months |
| remote_share_single | Matched classified remote+hybrid advertising count / classified total_posts; company label not a matching key |
| eligible_sharp | baseline share≥0.5 treated, lower share control; preserve original zero/missing-denominator handling |
| posts_in_treat_month | Advertising count in the actually selected matching cell, not a pooled window count |
| entry_wage / prev_wage | Salary→startsalary→total_compensation precedence; require positive wages for log growth |
| log_wage_growth | log(current modeled wage)−log(previous modeled wage); not observed salary change |
| promotion_at_entry | Current recorded seven-level seniority exceeds previous; no alternate calibrated score in this field |
| cross_metro_move | Comparison of native previous/current area strings; not relocation/commute distance |
| curr/prev_parent_headcount | Annual parent headcount for the entry year and previous spell end year, respectively. Missing joins are filled with 1. The seven fixed IDs follow the separate rule below. |
| size_pair_observed | Both parent-year joins returned nonmissing headcounts before fallback. Values assigned by the fixed-ID rule can satisfy this condition. The size-change model requires this flag. |
| curr/prev_pagerank_z | Global 2020–2024 employer-flow PageRank. The job-entry table standardizes raw values using the global mean and sample SD before U.S. and ATT restrictions. |
| raw/mapped/resolved parent IDs | Preserve source and fallback mapping separately; resolve missing raw parent with the company mapping, not arbitrary entity fallback |
| curr/prev_size_bucket | Consistent entity-level headcount buckets for calibrated seniority, distinct from parent-level outcome size |
| naics2 / prev_naics2 | Destination and previous industry. Both must be observed for ATT weighting. The propensity score and baseline industry fixed effects use previous industry. |
| job_category | Current occupation category; Engineer subgroup is destination job_category=='Engineer' |
| f_prob, ethnicity_predicted | Supplier probabilistic/predicted controls; inferred gender split follows formal code |
| PS / w | Constructed on exact eligible sample; treated w=1, control PS/(1−PS); no automatic trimming; row_id one-to-one |
| industry labels | Previous/current industry terciles; shared overall ATT, no within-industry refits |

For exact selected field names use each script's `req_vars`, SQL projections and checked config contracts. NULL-safe episode joins, original missingness/filter order and outcome-specific regression samples are part of the method.

## Supplementary contracts

The posted-salary sidecar has one row per row_id. Monthly cells average nonmissing salaries from advertisements flagged as nonpredicted. The matching step checks that cell means are finite and selects the latest positive cell mean within the matching window. The salary month may differ from treat_month. This outcome uses the log of that mean and leaves treatment and propensity scores unchanged.

Advertised-salary calibration: grouped sufficient statistics mean_log_salary, sum_log_salary and n_ads from valid observed ads; seven seniorities×eight entity-size buckets; occupation/metro/year FE; advertised salary scale exp(posted_score), not a full individual wage prediction. Modeled-salary calibration uses employee modeled wages and a different calibration population. Both use their specified anchor logic and same-sample outcome comparisons.

DDD: outcome-specific n_valid and mean outcome at origin native metro×previous K150×entry_year; historical both-US transitions2015–24. Baseline thickness and mapped-only remoteability use2015–19. Unmapped/conflict is missing, never assigned zero. Raw-parent coverage limitation retained. No individual ATT weights.

Gelbach: annual classified remote/hybrid share by country/metro/NAICS2; occupation wage-rank change uses the same destination-year rank map at both ends. Six channels share actual effective sample. Contribution=beta_k*pi_k, reported percent=100*contribution/common-sample reduced coefficient. Component p-values are not contribution tests.

## Frozen DDD scope input

`inputs/aux/ddd_scope.json` is generated by `code/06_ddd_event_study/build_scope.py` from `origin_metro_inventory.csv` and `remoteability_k150_coverage.csv`, produced by `historical_cells.py`. It contains `metros` (107 native supplier labels), `all_k150` (150 K150 labels), and `low_coverage_k150` (eight records with `previous_k150` and baseline `mapping_coverage`).

The generated file must match `scope_sha256` in `config/ddd_models.json`, using canonical JSON (UTF-8, sorted object keys, compact separators). This check fixes the geographic and occupational scope for the data snapshot. See [DDD_REPRODUCTION.md](DDD_REPRODUCTION.md) for construction steps and external sources.

## Employer size and network construction

Annual employer size counts distinct workers. For the seven fixed IDs in
`LEGACY_BLOCK_IDS` ([company_pipeline.py](code/shared/company_pipeline.py)),
[employer_size.py](code/01_data_preparation/employer_size.py) assigns a headcount
of one to matching employer-year rows at the parent and entity levels. This
assignment precedes the job-entry join. An unmatched size record also yields
one in the job-entry table but has a false observation flag.

For the flow network, the fixed IDs and exact parent-name matches after
trimming and lowercasing form a single exclusion set. The network builder
removes these nodes before ordering spells, so the surrounding employers can
become adjacent. It assigns zero raw PageRank to the excluded nodes before
standardization. The separate exclusion of ID 92793476 removes incident edges
after sequencing and does not create new edges. ID 98784324 is recorded in
the network manifest and does not override the selection rules. See
[employer_centrality.py](code/01_data_preparation/employer_centrality.py).
These rules modify employer measures. Their effect on estimation samples
also depends on the completeness requirements for each analysis.
