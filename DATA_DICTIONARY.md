# Input data contracts and constructed variables

All licensed input tables are excluded from the candidate. A schema is not redistribution permission.

| Input | Required content/types | Provenance and unit |
|---|---|---|
| Position spells | user_id, position_id, rcid, ultimate_parent_rcid: integer-like; start/end dates; country/state/metro; role_k50/K150; onet_code; seniority 1–7; salary/startsalary/total_compensation | Revelio licensed person-position spells; enddate may be NULL; (user_id,startdate,enddate,position_id) uniquely identifies an episode |
| Profiles | user_id, f_prob (numeric), ethnicity_predicted | Licensed person-level predictions, not self-reported gender/ethnicity |
| Company lookup | rcid, parent mapping, NAICS, year_founded, display names | Licensed entity mapping; rcid and display company labels are not one-to-one aggregation keys |
| COSMOS | job_id, rcid, role_k50, country/state/metro, posting date, work arrangement, salary, predicted-salary indicator, seniority | Licensed advertisement records; work-arrangement unknown is not fully on-site |
| Occupational lookup | role hierarchy, job_category, O*NET/SOC mapping | Exact supplier classification/version required; not interchangeable by field-name alone |
| Geographic and regional lookup | approved native-label identity, state/official keys, geometries; county/rent/tech inputs | Separate official sources and approved display rules; no majority-state guessing |
| DN/crosswalk | rule-based remoteability, O*NET2010→2019 conservative mappings | Obtain original materials/versions under their terms; not current COSMOS shares |

## Main table and weights

| Variable | Type / construction |
|---|---|
| row_id | Constructed unique rebuild identifier; no compatibility with old weights; never public observation-level export |
| startdate/enddate, prev_* spell fields | Adjacent spells from one deterministic full-history order; do not infer residential moves |
| entry_month, entry_year | Destination job start month/year; filter current country US and year2020–24 after predecessor linkage |
| treat_month | Nearest available matched posting month among entry month plus previous3 calendar months |
| remote_share_single | Matched classified remote+hybrid advertising count / classified total_posts; company label not a matching key |
| eligible_sharp | baseline share≥0.5 treated, lower share control; preserve original zero/missing-denominator handling |
| posts_in_treat_month | Advertising count in the actually selected matching cell, not a pooled window count |
| entry_wage / prev_wage | Original approved salary→startsalary→total_compensation precedence; require positive wages for log growth |
| log_wage_growth | log(current modeled wage)−log(previous modeled wage); not observed salary change |
| promotion_at_entry | Current recorded seven-level seniority exceeds previous; no alternate calibrated score in this field |
| cross_metro_move | Comparison of native previous/current area strings; not relocation/commute distance |
| curr/prev_parent_headcount | Parent annual headcount: current entry year / previous spell end year; missing treated as original fallback, not actual observed size |
| size_pair_observed | Both parent sizes genuinely observed before fallback; used for approved size-change analysis |
| curr/prev_pagerank_z | Static global2020–24 employer flow PageRank, same global reference and sample-SD standardization; not z-scored within US/year/ATT sample |
| raw/mapped/resolved parent IDs | Preserve source and fallback mapping separately; resolve missing raw parent with approved mapping, not arbitrary entity fallback |
| curr/prev_size_bucket | Consistent entity-level headcount buckets for calibrated seniority, distinct from parent-level outcome size |
| naics2 / prev_naics2 | Current/previous industry; destination completeness is required at ATT entry but baseline industry FE is previous industry |
| job_category | Current occupation category; Engineer subgroup is destination job_category=='Engineer' |
| f_prob, ethnicity_predicted | Supplier probabilistic/predicted controls; inferred gender split follows formal code |
| PS / w | Constructed on exact eligible sample; treated w=1, control PS/(1−PS); no automatic trimming; row_id one-to-one |
| industry labels | Approved previous/current industry terciles; shared overall ATT, no within-industry refits |

For exact selected field names use each script's `req_vars`, SQL projections and checked config contracts. NULL-safe episode joins, original missingness/filter order and outcome-specific regression samples are part of the method.

## Supplementary contracts

Posted salary sidecar: row_id one-to-one, salary match month distinct from treat_month, mean observed positive finite nonpredicted salary in a matching monthly cell, destination log salary outcome. Does not change treatment or PS.

9D calibration: grouped sufficient statistics mean_log_salary, sum_log_salary and n_ads from valid observed ads; seven seniorities×eight entity-size buckets; occupation/metro/year FE; advertised salary scale exp(posted_score), not a full individual wage prediction. 9C uses employee modeled wages and a different calibration population. Both use their approved anchor logic and same-sample outcome comparisons.

DDD: outcome-specific n_valid and mean outcome at origin native metro×previous K150×entry_year; historical both-US transitions2015–24. Baseline thickness and mapped-only remoteability use2015–19. Unmapped/conflict is missing, never assigned zero. Raw-parent coverage limitation retained. No individual ATT weights.

Gelbach: annual classified remote/hybrid share by country/metro/NAICS2; occupation wage-rank change uses the same destination-year rank map at both ends. Six channels share actual effective sample. Contribution=beta_k*pi_k, reported percent=100*contribution/common-sample reduced coefficient. Component p-values are not contribution tests.

Record-level contracts, rankings, geography/OD summaries, sparse cells and taxonomy exports may require separate license review. This package includes no real observations for any contract.

## Frozen DDD scope input

`inputs/aux/ddd_scope.json` is an externally supplied authorized design contract containing `metros` (107 native supplier labels), `all_k150` (150 K150 labels), and `low_coverage_k150` (8 records with `previous_k150` and their frozen baseline `mapping_coverage`). It must match the canonical JSON SHA256 stored in config/ddd_models.json (UTF8, sorted object keys, compact separators). The file is not bundled because it includes supplier categories and measured coverage. Generate it with code/06_ddd_event_study/build_scope.py from origin_metro_inventory.csv and remoteability_k150_coverage.csv produced by historical_cells.py; do not select a replacement scope from regression results. These lists only restore the exact original scope and do not add data to the public repository.
