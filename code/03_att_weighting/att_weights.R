#!/usr/bin/env Rscript
# Estimate overall ATT weights for the U.S. analysis sample.
suppressPackageStartupMessages({
  library(WeightIt); library(cobalt); library(pROC); library(readr)
  library(dplyr); library(ggplot2); library(tidyr); library(arrow)
  library(tibble); library(stringr); library(jsonlite)
})
set.seed(42)
ipw_source_files <- Filter(Negate(is.null), lapply(sys.frames(), function(f) f$ofile))
ipw_code_dir <- if (length(ipw_source_files)) dirname(normalizePath(tail(ipw_source_files, 1L)[[1L]])) else {
  file_arg <- grep("^--file=", commandArgs(), value = TRUE)[1L]
  dirname(normalizePath(sub("^--file=", "", file_arg)))
}
source(file.path(ipw_code_dir, "ipw_block_glm.R"))

# Completeness screen. Both industry codes must be observed at this stage.
# Only previous industry enters the propensity score formula below.
covars <- c(
  "f_prob","ethnicity_predicted","prev_role_k50","prev_seniority",
  "prev_wage","prev_pagerank_z","prev_parent_headcount","prev_naics2",
  "naics2","prev_metro_area","entry_year","country"
)

req_vars <- c(
  "row_id",
  "country",
  "eligible_sharp",
  "f_prob","ethnicity_predicted","prev_role_k50",
  "prev_seniority","prev_wage","prev_pagerank_z","prev_parent_headcount",
  "prev_naics2","prev_metro_area","entry_year",
  "time_to_hire_days","log_wage_growth",
  "promotion_at_entry","cross_metro_move",
  "curr_parent_headcount","curr_pagerank_z","naics2"
)
ipw_input_columns <- unique(c(req_vars, covars))

prepare_ipw_sample <- function(df) {
df_use <- df %>%
  # Keep the original row key and outcome columns for downstream models.
  select(
    row_id,
    log_wage_growth,
    time_to_hire_days,
    promotion_at_entry,
    cross_metro_move,
    curr_parent_headcount,
    curr_pagerank_z,
    eligible_sharp,
    all_of(covars)
  ) %>%
  tidyr::drop_na(eligible_sharp, all_of(covars)) %>%
  mutate(
    ethnicity_predicted = factor(ethnicity_predicted),
    prev_role_k50       = factor(prev_role_k50),
    prev_seniority      = factor(prev_seniority),
    prev_naics2         = factor(prev_naics2),
    prev_metro_area     = factor(prev_metro_area),
    entry_year          = factor(entry_year)
  )


d0 <- df_use %>%
  select(all_of(req_vars)) %>%
  tidyr::drop_na(
    eligible_sharp, f_prob, ethnicity_predicted, prev_role_k50,
    prev_seniority, prev_wage, prev_pagerank_z, prev_parent_headcount,
    prev_naics2, prev_metro_area, entry_year
  ) %>%
  mutate(
    # ---------------------------------------------------------
    # Retain the raw measures and compute log(1 + x) covariates.
    # ---------------------------------------------------------
    log_prev_wage             = log(prev_wage + 1),
    log_prev_parent_headcount = log(prev_parent_headcount + 1),

    prev_seniority = factor(
      prev_seniority,
      levels = 1:7,
      labels = c("1 Entry","2 Junior","3 Associate","4 Manager","5 Director","6 Executive","7 SrExecutive"),
      ordered = TRUE
    ),
    prev_naics2 = factor(prev_naics2),
    ethnicity_predicted = factor(ethnicity_predicted),
    prev_role_k50 = factor(prev_role_k50),
    prev_metro_area = factor(prev_metro_area),
    entry_year = factor(entry_year)
  ) %>%
  droplevels()


  counts <- bind_rows(
    tibble(stage = "drop_na_1_original_covars", n = nrow(df_use),
           treated = sum(df_use$eligible_sharp == 1), control = sum(df_use$eligible_sharp == 0)),
    tibble(stage = "drop_na_2_and_original_transforms", n = nrow(d0),
           treated = sum(d0$eligible_sharp == 1), control = sum(d0$eligible_sharp == 0)))
  list(data = d0, counts = counts)
}
ps_formula <- eligible_sharp ~
  f_prob + ethnicity_predicted + prev_role_k50 + prev_seniority +
  log_prev_wage + prev_pagerank_z + log_prev_parent_headcount +
  prev_naics2 + entry_year

pretty_var <- function(x) {
  x <- gsub("^prev_role_k50_",               "Previous role: ",                    x)
  x <- gsub("^ethnicity_predicted_",         "Ethnicity: ",                        x)
  x <- gsub("^prev_naics2_",                 "NAICS-2: ",                          x)
  x <- gsub("^prev_metro_area_",             "Previous metro area: ",              x)
  x <- gsub("^prev_seniority_",              "Previous seniority: ",               x)
  x <- gsub("^entry_year_",                  "Entry year: ",                       x)
  x <- gsub("^prev_pagerank_z$",             "Previous PageRank (z)",              x)
  x <- gsub("^log_prev_parent_headcount$",   "Log(1 + prev parent headcount)",     x)
  x <- gsub("^log_prev_wage$",               "Log(1 + previous wage)",             x)
  x <- gsub("^prev_parent_headcount$",       "Prev parent headcount (raw)",        x)
  x <- gsub("^prev_wage$",                   "Previous wage (raw)",                x)
  x <- gsub("^f_prob$",                      "Probability of being female",        x)
  x <- gsub("^prop.score$",                  "Propensity score",                   x)
  x <- gsub("_", " ", x); x
}

# Export balance statistics and the covariate balance plot.
save_balance_and_love <- function(wobj, dd, scope_label, out_dir, pretty_var_fun) {
  # Balance table
# Balance in covariate blocks avoids a full n-by-all-levels matrix.
  # Cobalt itself still computes every SMD with the original settings.
  balance_blocks <- lapply(seq_along(wobj$covs), function(j) {
    v <- names(wobj$covs)[j]
    ipw_stage("overall_balance_covariate", variable = v, completed = j - 1L,
              total = ncol(wobj$covs))
    cobalt::bal.tab(wobj$covs[v], treat = dd$eligible_sharp, weights = wobj$weights,
                   estimand = "ATT",
                   distance = if (j == 1L) data.frame(prop.score = wobj$ps) else NULL,
                   un = TRUE, stats = "mean.diffs", abs = TRUE,
                   s.d.denom = "treated", binary = "std", m.threshold = .1)
  })
  bt <- balance_blocks[[1L]]
  bt$Balance <- do.call(rbind, lapply(balance_blocks, function(z) z$Balance))
  rm(balance_blocks)

  bal_df <- tibble::as_tibble(bt$Balance, rownames = "covariate")

  # ESS
  w <- wobj$weights
  g1 <- dd$eligible_sharp == 1
  ess_overall <- (sum(w)^2) / sum(w^2)
  ess_treated <- (sum(w[g1])^2) / sum(w[g1]^2)
  ess_control <- (sum(w[!g1])^2) / sum(w[!g1]^2)

  # SMD summary
  max_abs_smd_un  <- max(bal_df$Diff.Un,  na.rm = TRUE)
  max_abs_smd_adj <- max(bal_df$Diff.Adj, na.rm = TRUE)
  all_balanced    <- max_abs_smd_adj <= 0.1

  # Include the summary row in the balance table.
  summary_row <- tibble(
    covariate       = ".summary",
    Diff.Un         = NA_real_, Diff.Adj = NA_real_,
    V.Ratio.Un      = NA_real_, V.Ratio.Adj = NA_real_,
    max_abs_smd_un  = max_abs_smd_un,
    max_abs_smd_adj = max_abs_smd_adj,
    all_balanced    = all_balanced,
    ess_overall     = ess_overall,
    ess_treated     = ess_treated,
    ess_control     = ess_control,
    n_obs           = nrow(dd)
  )
  readr::write_csv(
    bind_rows(summary_row, bal_df),
    file.path(out_dir, "first_stage", sprintf("balance_%s.csv", scope_label))
  )

  # Love plot
p <- love.plot(
  bt,
  stats = "mean.diffs",
  abs = TRUE,
  thresholds = c(m = .1),
  s.d.denom = "treated",
  binary = "std",
  var.order = "unadjusted",
  line = TRUE,
  sample.names = c("Unweighted","Weighted"),
  title = sprintf("Covariate Balance — %s", scope_label)
)+
    theme_minimal(base_size = 16) +
    theme(
      legend.position="none",
      axis.text.y = element_text(size=11, hjust=1),
      axis.text.x = element_text(size=12),
      panel.grid.minor = element_blank(),
      panel.grid.major.y = element_blank(),
      plot.title = element_text(face="bold", size=18, hjust=0.5)
    ) +
    labs(x = "Absolute Standardized Mean Difference", y = NULL) +
    scale_y_discrete(labels = pretty_var_fun)

  n_vars <- nrow(bal_df); h_in <- max(8, 0.22 * n_vars)
  ggsave(
    file.path(out_dir, "love_plots", sprintf("love_%s.png", scope_label)),
    p, width = 8.5, height = h_in, dpi = 600
  )
  ggsave(
    file.path(out_dir, "love_plots", sprintf("love_%s.tiff", scope_label)),
    p, width = 8.5, height = h_in, dpi = 600, compression = "lzw"
  )

  list(
    ess_overall = ess_overall, ess_treated = ess_treated, ess_control = ess_control,
    max_abs_smd_un = max_abs_smd_un, max_abs_smd_adj = max_abs_smd_adj,
    all_balanced = all_balanced
  )
}

ipw_stage <- function(stage, ...) {
  value <- c(list(stage = stage, stage_updated_at = format(Sys.time(), tz = "UTC", usetz = TRUE)), list(...))
  cat(sprintf("[%s] %s\n", value$stage_updated_at, stage)); flush.console()
  path <- Sys.getenv("IPW_STAGE_FILE")
  if (nzchar(path)) {
    jsonlite::write_json(value, paste0(path, ".tmp"), auto_unbox = TRUE, pretty = TRUE)
    if (!file.rename(paste0(path, ".tmp"), path)) stop("Cannot publish stage status")
  }
}

industry_remote_table <- function(d0) {
  # Original definition: unweighted treatment frequency in the cleaned d0,
  # ranked across industries, including the original <= boundary/tie rules.
  d0 %>% group_by(naics2) %>%
    summarise(remote_intensity = mean(eligible_sharp, na.rm = TRUE),
              n_in_industry = n(), .groups = "drop") %>%
    mutate(pr = percent_rank(remote_intensity),
           ind_remote_tercile = case_when(pr <= 1/3 ~ "L", pr <= 2/3 ~ "M", TRUE ~ "H"),
           ind_remote_tercile = factor(ind_remote_tercile, levels = c("L", "M", "H"))) %>%
    select(-pr)
}

industry_assignments <- function(d0, mapping) {
  stopifnot(!anyDuplicated(mapping$naics2), !anyDuplicated(d0$row_id))
  d0 %>% select(row_id, prev_naics2, naics2) %>%
    left_join(mapping %>% rename(ind_remote_tercile_prev = ind_remote_tercile,
                                remote_intensity_prev = remote_intensity,
                                n_in_industry_prev = n_in_industry),
              by = c("prev_naics2" = "naics2"), relationship = "many-to-one") %>%
    left_join(mapping %>% rename(ind_remote_tercile_curr = ind_remote_tercile,
                                remote_intensity_curr = remote_intensity,
                                n_in_industry_curr = n_in_industry),
              by = "naics2", relationship = "many-to-one")
}

fit_overall_att <- function(d0) {
  fit <- fit_ipw_block_glm(d0, ps_formula,
                          block_rows = as.integer(Sys.getenv("IPW_BLOCK_ROWS", "100000")))
  ps <- fit$fitted.values
  w <- ifelse(d0$eligible_sharp == 1, 1, ps / (1 - ps))
  # Cobalt input uses the original covariates/treatment; no second PS fit.
  structure(list(weights = w, ps = ps, obj = fit, treat = d0$eligible_sharp,
                 covs = d0[all.vars(ps_formula)[-1L]], estimand = "ATT", focal = 1,
                 s.weights = rep(1, nrow(d0)), formula = ps_formula, method = "glm"),
            class = "weightit")
}

ipw_distribution <- function(d0) {
  bind_rows(lapply(c(0L, 1L), function(g) {
    x <- d0[d0$eligible_sharp == g, c("ps", "w")]
    bind_rows(lapply(c("ps", "w"), function(v) {
      a <- x[[v]]; probs <- c(0, .001, .01, .05, .25, .5, .75, .95, .99, .999, 1)
      tibble(group = if (g == 1) "treated" else "control", variable = v,
             probability = probs, quantile = as.numeric(quantile(a, probs)),
             n = length(a), mean = mean(a), sd = sd(a), sum = sum(a),
             ess = sum(x$w)^2 / sum(x$w^2))
    }))
  }))
}

run_ipw <- function() {
  root <- Sys.getenv("PROJECT_ROOT", ".")
  input <- Sys.getenv("IPW_INPUT", file.path(root, "work/derived/model_remote_entry_window3_US.parquet"))
  out_dir <- Sys.getenv("IPW_OUT_DIR", file.path(root, "outputs/PSM_result"))
  weights_out <- Sys.getenv("IPW_WEIGHTS_OUT", file.path(root, "work/derived/weights_US.parquet"))
  labels_out <- Sys.getenv("IPW_LABELS_OUT", file.path(root, "work/derived/industry_labels_US.parquet"))
  prep_dir <- file.path(out_dir, "PSM_data")
  for (p in c(file.path(prep_dir, "d0_US_clean.rds"), weights_out, labels_out)) {
    if (file.exists(p)) stop("Refusing to overwrite existing IPW output: ", p)
    dir.create(dirname(p), recursive = TRUE, showWarnings = FALSE)
  }
  for (d in c("first_stage", "love_plots")) dir.create(file.path(out_dir, d), recursive = TRUE, showWarnings = FALSE)
  ipw_stage("read_projected_main")
  df <- arrow::read_parquet(input, col_select = all_of(ipw_input_columns))
  stopifnot(!anyNA(df$row_id), !anyDuplicated(df$row_id), all(df$country == "United States"))
  counts <- list(tibble(stage = "Step2_main", n = nrow(df),
                        treated = sum(df$eligible_sharp == 1), control = sum(df$eligible_sharp == 0)))
  remaining <- rep(TRUE, nrow(df))
  missing_flow <- bind_rows(lapply(c("eligible_sharp", covars), function(v) {
    missing <- is.na(df[[v]])
    n_before <- sum(remaining)
    lost <- sum(remaining & missing)
    remaining <<- remaining & !missing
    tibble(variable = v, missing_in_main = sum(missing), before = n_before,
           newly_excluded_in_covars_order = lost, remaining = sum(remaining))
  }))
  write_csv(missing_flow, file.path(out_dir, "first_stage/missingness_US.csv"))
  rm(remaining, missing_flow)
  prep <- prepare_ipw_sample(df)
  counts <- bind_rows(counts, prep$counts)
  write_csv(counts, file.path(out_dir, "first_stage/sample_flow_US.csv"))
  d0 <- prep$data
  rm(df, prep); gc()
  # Do not silently add a post-transform sample restriction or let WeightIt
  # impute a newly introduced NA. Report unexpected inputs instead.
  stopifnot(!anyNA(d0[, all.vars(ps_formula)]),
            all(is.finite(d0$log_prev_wage)), all(is.finite(d0$log_prev_parent_headcount)))
  ipw_stage("fit_overall_ATT_glm", n = nrow(d0))
  wobj <- fit_overall_att(d0)
  fit <- wobj$obj
  if (!isTRUE(fit$converged)) stop("Overall propensity model did not converge")
  fit_summary <- list(converged = fit$converged, iterations = fit$iter,
                      rank = fit$rank, coefficients = fit$coefficients,
                      solver = fit$solver, block_rows = fit$block_rows, control = fit$control,
                      deviance = fit$deviance, df_residual = fit$df.residual,
                      contrasts = getOption("contrasts"), formula = deparse(ps_formula))
  write_csv(fit$iteration_history, file.path(out_dir, "first_stage/irls_iterations_US.csv"))
  d0$w <- as.numeric(wobj$weights); d0$ps <- as.numeric(wobj$ps)
  wobj$obj <- NULL; rm(fit); gc()
  stopifnot(all(is.finite(d0$w)), all(d0$w >= 0), all(is.finite(d0$ps)),
            all(d0$ps >= 0 & d0$ps <= 1),
            all(d0$w[d0$eligible_sharp == 1] == 1))
  g0 <- d0$eligible_sharp == 0
  stopifnot(isTRUE(all.equal(d0$w[g0], d0$ps[g0] / (1 - d0$ps[g0]), tolerance = 1e-12)))
  ipw_stage("save_sample_weights_and_industry_labels", n = nrow(d0))
  saveRDS(d0, file.path(prep_dir, "d0_US_clean.rds"), compress = FALSE)
  arrow::write_parquet(d0 %>% select(row_id, w, ps), weights_out)
  mapping <- industry_remote_table(d0)
  assignments <- industry_assignments(d0, mapping)
  stopifnot(nrow(assignments) == nrow(d0), !anyDuplicated(assignments$row_id))
  arrow::write_parquet(assignments, labels_out)
  write_csv(mapping, file.path(prep_dir, "industry_remote_intensity_by_naics2.csv"))
  label_summary <- assignments %>% count(ind_remote_tercile_prev, ind_remote_tercile_curr, .drop = FALSE)
  write_csv(label_summary, file.path(out_dir, "first_stage/industry_label_counts_US.csv"))
  rm(assignments); gc()
  ipw_stage("overall_balance_and_love_plot", n = nrow(d0))
  us_stats <- save_balance_and_love(wobj, d0, "US", out_dir, pretty_var)
  rm(wobj); gc()
  ipw_stage("propensity_overlap_and_weight_diagnostics", n = nrow(d0))
  write_csv(ipw_distribution(d0), file.path(out_dir, "first_stage/ps_weight_distribution_US.csv"))
  r1 <- range(d0$ps[d0$eligible_sharp == 1]); r0 <- range(d0$ps[g0])
  lower <- max(r1[1], r0[1]); upper <- min(r1[2], r0[2])
  overlap <- list(treated_range = r1, control_range = r0, common_support = c(lower, upper),
                 treated_outside_control_range = sum(!g0 & (d0$ps < r0[1] | d0$ps > r0[2])),
                 control_outside_treated_range = sum(g0 & (d0$ps < r1[1] | d0$ps > r1[2])),
                 control_w_gt_10 = sum(g0 & d0$w > 10), control_w_gt_100 = sum(g0 & d0$w > 100),
                 ps_below_001 = sum(d0$ps < .001), ps_above_099 = sum(d0$ps > .99))
  auc_val <- as.numeric(pROC::auc(d0$eligible_sharp, d0$ps, levels = c(0, 1), direction = "<", quiet = TRUE))
  brier <- mean((d0$eligible_sharp - d0$ps)^2)
  brier_w <- sum(d0$w * (d0$eligible_sharp - d0$ps)^2) / sum(d0$w)
  write_csv(as_tibble(c(list(scope = "US_overall", auc = auc_val, brier = brier,
                            brier_weighted = brier_w), us_stats, list(n_obs = nrow(d0)))),
            file.path(out_dir, "first_stage/first_stage_fit_summary_US.csv"))
  jsonlite::write_json(c(list(input = input, outputs = list(sample = file.path(prep_dir, "d0_US_clean.rds"),
                        weights = weights_out, labels = labels_out), n = nrow(d0),
                        treated = sum(!g0), control = sum(g0), fit = fit_summary,
                        overlap = overlap, balance = us_stats,
                        factor_levels = lapply(d0[vapply(d0, is.factor, logical(1))], levels),
                        analysis = "overall ATT; no tercile PS fits; no trimming/winsorization")),
                      file.path(out_dir, "first_stage/ipw_manifest.json"), auto_unbox = TRUE, pretty = TRUE, digits = 16)
  writeLines(capture.output(sessionInfo()), file.path(out_dir, "first_stage/R_sessionInfo.txt"))
  ipw_stage("complete", n = nrow(d0))
}

if (sys.nframe() == 0L) run_ipw()
