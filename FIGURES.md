# Figure inputs and external assets

Plotting consumers read locally generated summary tables; no plotting command matches advertisements, fits PS or estimates regressions.

| Figure | Numerical consumer and required summaries |
|---|---|
| Main1 | `posting_map_trend.py`: classified posting counts/share, frozen national quintile breaks and geography display sidecars. Author schematic and final ABC page assembly are external. |
| Main2 | `descriptive_plot.py`: quarterly unweighted means/SE/CI and recordwise log1p parent-size sidecar. Four main panels; cross-metro descriptive series separately. |
| Main3 | `compact_matrix.py`:50 overall/subgroup coefficients and95%CI from overall ATT models. |
| Main4 | `heterogeneity_event.py`:20quarter estimates and technology-employment quartile models, four outcomes; adjusted cross-metro/rent panels separately. |
| Main5 | `decomposition_plot.py`: access deciles/Wilson intervals, independently binned group wage means, six signed common-sample contributions. |
| SI2 | `calibration_plot.py`:56 COSMOS advertised-salary structural scores and common anchor; not modeled employee predictions. |
| SI3/4 | `coefficient_plots.py`: destination/previous industry tercile models using overall ATT weights. |
| SI10 | `heterogeneity_event.py`: yearly DDD triple interactions,2019reference and95%CI. |

Examples from locally produced tables:

```sh
python run.py figures --figure 3 --input plot_data.csv --out outputs/figure3
python run.py figures --figure 9d --input posted_structural_scores.csv --out outputs/figure_s2
```

See `code/08_figures/render.py --help` for the remaining aggregate-table interfaces. Data are not bundled. Binary-outcome display conversion is only to percentage points where specified; coefficients/p-values and model units are unchanged. No p≥0.05 result receives a significance mark.

## Figure1 and geographic SI dependencies

Exact final artwork requires the author's vector schematic, official geographic definitions/geometry, approved geographic-identity decisions and display sidecars. Obtain official county/CBSA definitions from the relevant Census/BLS releases and supplier-native geography mappings through authorized access. Supplier-native names alone do not identify ambiguous domestic or foreign cities. Official data availability does not automatically license redistribution of a supplier-derived crosswalk.

The map consumer preserves national quintiles, gray ambiguity/no-data rules and the accepted trend series. Final typography and three-panel vector composition are a separate presentation step. SI flowchart and maps/networks likewise require their original vector assets or explicitly authorized geometry/OD sidecars. Do not guess coordinates, apply moved Alaska/Hawaii display coordinates as true locations, or rebuild a network from a different sample.

These external artwork dependencies prevent exact all-figure rendering from this code-only tree. They do **not** prevent inspection of model formulas, summary calculations or numerical replication by an authorized data user. Providing clear asset contracts is sufficient for this code release scope; no replacement cartographic system or new figure is implied.

Source Data are a separate submission item and are not included in this repository.

## Numerical summary preparation

`python run.py figure-inputs --config config/figure_inputs.json` reuses the original numerical producer for quarterly descriptive means, OD counts and posting-map counts from the prepared main/monthly inputs. It never reads RAW or fits models. `figure2_helpers.statistic_spec()` retains recordwise log1p parent headcount before aggregation. A historical filename `Figure1A_metro_posting_counts.csv` supplies the current Figure1 map panel B; the old filename does not define the current panel letter. Approved map identity/display sidecars still determine where those counts can be shown, and are not replaced by this aggregate producer.

For Figure2, the same numerical producer exports `Figure2_log_size_sidecar.csv` by copying the log-size rows of the quarterly table; no separate aggregation is performed. Render with `python run.py figures --figure 2 --input outputs/figure_inputs/descriptives/Figure2_quarterly_descriptives.csv --size-sidecar outputs/figure_inputs/descriptives/Figure2_log_size_sidecar.csv --out outputs/figure2`.
