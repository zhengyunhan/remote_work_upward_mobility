#!/usr/bin/env Rscript

suppressPackageStartupMessages({
  library(fixest)
  library(readr)
  library(dplyr)
  library(tidyr)
  library(arrow)
  library(stringr)
  library(tibble)
  library(purrr)
  library(forcats)
})

set.seed(42)

# Step9 path/config adaptation and instrumentation; scientific caller definitions retained.
cfg <- jsonlite::fromJSON(Sys.getenv("STEP9_CONFIG"))
source(file.path(cfg$root,"code/shared/supplement_runtime.R"))
Sys.setenv(STEP9_WEIGHTS=cfg$weights)


# =========================
# Paths
# =========================
parquet_in <- cfg$pair_input

base_dir_ind <- cfg$pair_same_out
match_dir    <- file.path(base_dir_ind, "matched_remote_vs_onsite_same_role")
match_file   <- cfg$pairs_same

out_root     <- file.path(base_dir_ind, "effects_remote_vs_onsite_same_role")
dir.create(out_root, showWarnings = FALSE, recursive = TRUE)

# Overall summary CSV (machine-friendly; includes fit stats)
overall_summary_csv <- file.path(out_root, "overall_pairFE_entryYearFE_summary.csv")
sample_note_txt     <- file.path(out_root, "matched_pairs_sample_sizes.txt")

# Optional: keep / skip heterogeneity runs
RUN_HETEROGENEITY <- FALSE  # set FALSE if you only want overall

# =========================
# 1) Read base data
#    NOTE: EXCLUDE time_to_hire_days and distance_km completely
# =========================
cat("[Step 1] Reading base parquet ...\n")
df0 <- arrow::read_parquet(parquet_in, col_select = c(
  "row_id",
  "entry_year",
  "entry_month",
  "eligible_sharp",
  # heterogeneity variables (based on remote episode)
  "f_prob",
  "prev_wage",
  "prev_seniority",
  "job_category",
  # outcomes kept (NO time_to_hire_days, NO distance_km)
  "log_wage_growth",
  "promotion_at_entry",
  "cross_metro_move",
  "curr_parent_headcount",
  "curr_pagerank_z"
))

need_vars <- c(
  "row_id",
  "entry_year",
  "entry_month",
  "eligible_sharp",
  # heterogeneity variables (based on remote episode)
  "f_prob",
  "prev_wage",
  "prev_seniority",
  "job_category",
  # outcomes kept (NO time_to_hire_days, NO distance_km)
  "log_wage_growth",
  "promotion_at_entry",
  "cross_metro_move",
  "curr_parent_headcount",
  "curr_pagerank_z"
)

stopifnot(all(need_vars %in% names(df0)))

df_base <- df0 %>% select(all_of(need_vars))
cat("Base data rows:", nrow(df_base), "\n")

# =========================
# 2) Read matched pairs
# =========================
cat("[Step 2] Reading matched pairs ...\n")
matched <- arrow::read_parquet(match_file) %>% tibble::as_tibble()
cat("Matched pairs (rows in matched table):", nrow(matched), "\n")

needed_match_cols <- c("pid", "row_id_onsite", "row_id_remote")
if (!all(needed_match_cols %in% names(matched))) {
  stop("Matched file is missing one of: pid, row_id_onsite, row_id_remote.")
}

# Give each raw pair a stable id
matched <- matched %>% mutate(pair_id_raw = dplyr::row_number())

# =========================
# 3) Long format: 2 rows per pair (RAW, before filtering)
# =========================
cat("[Step 3] Building long episode-level data (raw pairs) ...\n")
long_all_raw <- bind_rows(
  matched %>% transmute(pair_id_raw, user_id = pid, row_id = row_id_onsite, is_remote = 0L, episode = "Onsite"),
  matched %>% transmute(pair_id_raw, user_id = pid, row_id = row_id_remote, is_remote = 1L, episode = "Remote")
)
cat("Long data rows (raw; should be 2 × #raw pairs):", nrow(long_all_raw), "\n")

# =========================
# 4) Merge back to base data on row_id
# =========================
cat("[Step 4] Merging with base data on row_id ...\n")
df_long_raw <- long_all_raw %>% left_join(df_base, by = "row_id")

# Diagnostics: how many long rows did not find base data?
n_long_raw        <- nrow(df_long_raw)
n_missing_in_base <- sum(is.na(df_long_raw$entry_year))  # entry_year comes from base; NA means merge miss
cat("Merged long data rows (raw):", n_long_raw, "\n")
cat("Long rows NOT found in base by row_id:", format(n_missing_in_base, big.mark=","), "\n")

# =========================
# 4.1) Keep COMPLETE pairs only (both onsite+remote must be present in base)
# =========================
cat("[Step 4.1] Filtering to complete pairs only ...\n")

pair_status <- df_long_raw %>%
  mutate(found_in_base = !is.na(entry_year)) %>%
  group_by(pair_id_raw) %>%
  summarise(
    has_onsite = any(is_remote == 0L & found_in_base),
    has_remote = any(is_remote == 1L & found_in_base),
    .groups = "drop"
  ) %>%
  mutate(complete_pair = has_onsite & has_remote)

complete_pairs <- pair_status %>% filter(complete_pair) %>% pull(pair_id_raw)

# Filter long data: keep only rows that (a) are in complete pairs AND (b) actually merged to base
df_long <- df_long_raw %>%
  filter(pair_id_raw %in% complete_pairs) %>%
  filter(!is.na(entry_year))

# Re-index pair_id to be consecutive after filtering (cleaner FE + output)
df_long <- df_long %>%
  mutate(pair_id = dense_rank(pair_id_raw)) %>%
  select(-pair_id_raw)

cat("Complete pairs kept:", format(dplyr::n_distinct(df_long$pair_id), big.mark=","), "\n")
cat("Job-entry observations kept (should be 2 × complete pairs):", format(nrow(df_long), big.mark=","), "\n")
cat("Unique individuals in complete-pair sample:", format(dplyr::n_distinct(df_long$user_id), big.mark=","), "\n")

# Entry-year FE factor
df_long <- df_long %>% mutate(entry_year_f = factor(entry_year))

# =========================
# 4.6) Pair-level heterogeneity vars (remote side)
#     NOTE: built AFTER filtering to complete pairs
# =========================
cat("[Step 4.6] Building pair-level heterogeneity variables from remote episodes ...\n")

pair_het <- df_long %>%
  filter(is_remote == 1L) %>%
  group_by(pair_id) %>%
  slice(1L) %>%
  ungroup() %>%
  mutate(
    prev_seniority_num = suppressWarnings(as.integer(prev_seniority)),
    managerial_role = case_when(
      !is.na(prev_seniority_num) & prev_seniority_num >= 4 & prev_seniority_num <= 7 ~ "Managerial",
      !is.na(prev_seniority_num)                                                    ~ "NonManagerial",
      TRUE                                                                          ~ NA_character_
    ),
    managerial_role = factor(managerial_role, levels = c("NonManagerial","Managerial")),
    engineer_role   = case_when(
      is.na(job_category)        ~ NA_character_,
      job_category == "Engineer" ~ "Engineer",
      TRUE                       ~ "NonEngineer"
    ),
    engineer_role   = factor(engineer_role, levels = c("NonEngineer","Engineer"))
  ) %>%
  mutate(
    wage_tercile = ifelse(is.na(prev_wage), NA_integer_, ntile(prev_wage, 3L)),
    wage_tercile = factor(wage_tercile, levels = 1:3, labels = c("L","M","H"))
  )

pair_groups <- pair_het %>% select(pair_id, managerial_role, engineer_role, wage_tercile)
df_long <- df_long %>% left_join(pair_groups, by = "pair_id")

# =========================
# Helpers
# =========================
p_stars <- function(p) {
  ifelse(is.na(p), "",
         ifelse(p < 0.001, "***",
                ifelse(p < 0.01, "**",
                       ifelse(p < 0.05, "*",
                              ifelse(p < 0.1, "", "")))))
}

has_variation <- function(x) {
  x <- x[is.finite(x) & !is.na(x)]
  if (length(x) < 2) return(FALSE)
  stats::var(x) > 0
}

safe_fitstat <- function(fit, stat) {
  out <- suppressWarnings(tryCatch(fixest::fitstat(fit, stat), error = function(e) NA_real_))
  if (length(out) == 0) return(NA_real_)
  as.numeric(out[1])
}

# =========================
# Core model runner
# Pair FE + entry-year FE; cluster at pair_id
# IMPORTANT: model is run on complete-pair df_long, but outcome-specific NA drop still applies.
# =========================
run_pair_FE_model <- function(dd, outcome,
                              log_headcount = FALSE,
                              ctrl_vars = NULL) {

  out_var <- outcome
  if (log_headcount) out_var <- "curr_parent_headcount"

  vars_needed <- unique(c("pair_id", "is_remote", out_var, ctrl_vars))
  dd_clean <- dd %>%
    select(all_of(vars_needed)) %>%
    tidyr::drop_na()

  # Outcome-specific usable sample sizes
  n_pairs <- dplyr::n_distinct(dd_clean$pair_id)
  n_obs   <- nrow(dd_clean)

  if (n_obs < 4 || length(unique(dd_clean$is_remote)) < 2) {
    return(tibble(
      coef_is_remote = NA_real_,
      se_is_remote   = NA_real_,
      p_value        = NA_real_,
      p_stars        = "",
      ci_low_95      = NA_real_,
      ci_high_95     = NA_real_,
      r2            = NA_real_,
      ar2           = NA_real_,
      wr2           = NA_real_,
      rmse          = NA_real_,
      n_obs         = n_obs,
      n_pairs       = n_pairs,
      y_mean        = NA_real_,
      y_sd          = NA_real_,
      fe_pair       = TRUE,
      fe_entry_year = TRUE,
      cluster_var   = "pair_id"
    ))
  }

  if (log_headcount) {
    dd_clean <- dd_clean %>% mutate(y_var = log(curr_parent_headcount + 1))
  } else {
    dd_clean <- dd_clean %>% mutate(y_var = .data[[out_var]])
  }

  if (!has_variation(dd_clean$y_var)) {
    return(tibble(
      coef_is_remote = NA_real_,
      se_is_remote   = NA_real_,
      p_value        = NA_real_,
      p_stars        = "",
      ci_low_95      = NA_real_,
      ci_high_95     = NA_real_,
      r2            = NA_real_,
      ar2           = NA_real_,
      wr2           = NA_real_,
      rmse          = NA_real_,
      n_obs         = nrow(dd_clean),
      n_pairs       = dplyr::n_distinct(dd_clean$pair_id),
      y_mean        = mean(dd_clean$y_var, na.rm = TRUE),
      y_sd          = stats::sd(dd_clean$y_var, na.rm = TRUE),
      fe_pair       = TRUE,
      fe_entry_year = TRUE,
      cluster_var   = "pair_id"
    ))
  }

  if (is.null(ctrl_vars) || length(ctrl_vars) == 0) {
    fml <- y_var ~ is_remote | pair_id
  } else {
    rhs <- paste(c("is_remote", ctrl_vars), collapse = " + ")
    fml <- as.formula(paste0("y_var ~ ", rhs, " | pair_id"))
  }

  step9_stage("feols_pair",outcome=outcome,n=nrow(dd_clean))
  fit <- step9_fit(function() feols(fml, data = dd_clean, cluster = ~ pair_id,mem.clean=TRUE,nthreads=6))
  step9_record(fit,dd_clean,outcome,fml,"~pair_id",treat="is_remote",weight=NULL,pair="pair_id",
    users=dd$user_id[match(dd_clean$pair_id,dd$pair_id)])

  ct   <- coeftable(fit)
  est  <- as.numeric(unname(coef(fit)["is_remote"]))
  se   <- as.numeric(unname(ct["is_remote", "Std. Error"]))
  pval <- as.numeric(unname(ct["is_remote", "Pr(>|t|)"]))

  ci95   <- confint(fit, "is_remote", level = 0.95)
  ci_low <- as.numeric(ci95[1, 1, drop = TRUE])
  ci_hi  <- as.numeric(ci95[1, 2, drop = TRUE])

  tibble(
    coef_is_remote = est,
    se_is_remote   = se,
    p_value        = pval,
    p_stars        = p_stars(pval),
    ci_low_95      = ci_low,
    ci_high_95     = ci_hi,
    r2             = safe_fitstat(fit, "r2"),
    ar2            = safe_fitstat(fit, "ar2"),
    wr2            = safe_fitstat(fit, "wr2"),
    rmse           = safe_fitstat(fit, "rmse"),
    n_obs          = as.integer(nobs(fit)),
    n_pairs        = dplyr::n_distinct(dd_clean$pair_id[fixest::obs(fit)]),
    y_mean         = mean(dd_clean$y_var, na.rm = TRUE),
    y_sd           = stats::sd(dd_clean$y_var, na.rm = TRUE),
    fe_pair        = TRUE,
    fe_entry_year  = TRUE,
    cluster_var    = "pair_id"
  )
}

# =========================
# Outcomes (EXCLUDE time_to_hire_days, distance_km)
# =========================
outcomes <- tribble(
  ~outcome,               ~log_headcount, ~label,
  "log_wage_growth",       FALSE,          "Wage growth at entry (log)",
  "promotion_at_entry",    FALSE,          "Promotion at entry (indicator)",
  "cross_metro_move",      FALSE,          "Cross-metropolitan job change (indicator)",
  "curr_parent_headcount", TRUE,           "Employer size at entry (log headcount)",
  "curr_pagerank_z",       FALSE,          "Employer prestige at entry (PageRank z)"
)

TIME_CTRL_VARS <- c("entry_year_f")

# =========================
# Sample-size note for SI paragraph placeholders (COMPLETE PAIRS BASE)
# =========================
n_pairs_total <- dplyr::n_distinct(df_long$pair_id)
n_obs_total   <- nrow(df_long)
n_ids_total   <- dplyr::n_distinct(df_long$user_id)

writeLines(c(
  "Within-individual matched-pairs: COMPLETE pairs only (both onsite+remote found in base data).",
  sprintf("  Complete matched pairs: %s", format(n_pairs_total, big.mark=",")),
  sprintf("  Job-entry observations (2 × pairs): %s", format(n_obs_total, big.mark=",")),
  sprintf("  Unique individuals: %s", format(n_ids_total, big.mark=",")),
  "",
  "Note: outcome-specific regressions may use fewer pairs/observations due to missingness in the outcome variable."
), sample_note_txt)
cat("[Info] Wrote sample-size note:", sample_note_txt, "\n")

# =========================
# Run models: save per-outcome CSVs + overall summary CSV
# =========================
cat("[Step 5] Estimating remote effects with pair FE + entry-year FE (complete pairs base) ...\n")

overall_results_all <- list()

for (i in 1:nrow(outcomes)) {
  oc      <- outcomes$outcome[i]
  log_hc  <- outcomes$log_headcount[i]
  lbl     <- outcomes$label[i]

  out_dir <- file.path(out_root, oc)
  dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)

  cat(sprintf("\n===== Outcome: %s (log_headcount=%s) =====\n", oc, log_hc))

  res_overall <- run_pair_FE_model(
    df_long, oc,
    log_headcount = log_hc,
    ctrl_vars     = TIME_CTRL_VARS
  ) %>%
    mutate(
      spec          = "overall",
      outcome       = oc,
      outcome_label = lbl,
      log_headcount = log_hc,
      time_ctrl     = paste(TIME_CTRL_VARS, collapse = "+")
    )

  readr::write_csv(res_overall, file.path(out_dir, "overall_pairFE_entryYearFE.csv"))
  overall_results_all[[length(overall_results_all) + 1L]] <- res_overall

  if (!RUN_HETEROGENEITY) next

  # Gender
  cat("  -> Heterogeneity: gender\n")
  df_pair_gender <- df_long %>%
    distinct(pair_id, f_prob) %>%
    mutate(female_ind = ifelse(is.na(f_prob), NA_integer_, as.integer(f_prob >= 0.5))) %>%
    filter(!is.na(female_ind))

  res_gender <- list()
  for (g in c(0L, 1L)) {
    pairs_g <- df_pair_gender %>% filter(female_ind == g) %>% pull(pair_id)
    dd_g <- df_long %>% filter(pair_id %in% pairs_g)
    if (dplyr::n_distinct(dd_g$pair_id) < 50 || length(unique(dd_g$is_remote)) < 2) next

    rg <- run_pair_FE_model(dd_g, oc, log_headcount = log_hc, ctrl_vars = TIME_CTRL_VARS) %>%
      mutate(spec = paste0("gender_", ifelse(g == 1L, "Female","Male")),
             outcome = oc, outcome_label = lbl, log_headcount = log_hc,
             time_ctrl = paste(TIME_CTRL_VARS, collapse = "+"))
    res_gender[[length(res_gender) + 1L]] <- rg
  }
  if (length(res_gender) > 0) {
    readr::write_csv(bind_rows(res_gender), file.path(out_dir, "hetero_gender_pairFE_entryYearFE.csv"))
  }

  # Managerial
  cat("  -> Heterogeneity: managerial vs non-managerial\n")
  df_pair_mgr <- df_long %>% distinct(pair_id, managerial_role) %>% filter(!is.na(managerial_role))

  res_mgr <- list()
  for (grp in levels(df_pair_mgr$managerial_role)) {
    pairs_g <- df_pair_mgr %>% filter(managerial_role == grp) %>% pull(pair_id)
    dd_m <- df_long %>% filter(pair_id %in% pairs_g)
    if (dplyr::n_distinct(dd_m$pair_id) < 50 || length(unique(dd_m$is_remote)) < 2) next

    rmgr <- run_pair_FE_model(dd_m, oc, log_headcount = log_hc, ctrl_vars = TIME_CTRL_VARS) %>%
      mutate(spec = paste0("managerialRole_", grp),
             outcome = oc, outcome_label = lbl, log_headcount = log_hc,
             time_ctrl = paste(TIME_CTRL_VARS, collapse = "+"))
    res_mgr[[length(res_mgr) + 1L]] <- rmgr
  }
  if (length(res_mgr) > 0) {
    readr::write_csv(bind_rows(res_mgr), file.path(out_dir, "hetero_managerialRole_pairFE_entryYearFE.csv"))
  }

  # Wage terciles
  cat("  -> Heterogeneity: wage terciles\n")
  df_pair_w <- df_long %>% distinct(pair_id, wage_tercile) %>% filter(!is.na(wage_tercile))

  res_wage <- list()
  for (wt in c("L","M","H")) {
    pairs_g <- df_pair_w %>% filter(wage_tercile == wt) %>% pull(pair_id)
    dd_w <- df_long %>% filter(pair_id %in% pairs_g)
    if (dplyr::n_distinct(dd_w$pair_id) < 50 || length(unique(dd_w$is_remote)) < 2) next

    rw <- run_pair_FE_model(dd_w, oc, log_headcount = log_hc, ctrl_vars = TIME_CTRL_VARS) %>%
      mutate(spec = paste0("wageTercile_", wt),
             outcome = oc, outcome_label = lbl, log_headcount = log_hc,
             time_ctrl = paste(TIME_CTRL_VARS, collapse = "+"))
    res_wage[[length(res_wage) + 1L]] <- rw
  }
  if (length(res_wage) > 0) {
    readr::write_csv(bind_rows(res_wage), file.path(out_dir, "hetero_wageTerciles_pairFE_entryYearFE.csv"))
  }

  # Engineer
  cat("  -> Heterogeneity: engineer vs non-engineer\n")
  df_pair_eng <- df_long %>% distinct(pair_id, engineer_role) %>% filter(!is.na(engineer_role))

  res_eng <- list()
  for (grp in levels(df_pair_eng$engineer_role)) {
    pairs_g <- df_pair_eng %>% filter(engineer_role == grp) %>% pull(pair_id)
    dd_e <- df_long %>% filter(pair_id %in% pairs_g)
    if (dplyr::n_distinct(dd_e$pair_id) < 50 || length(unique(dd_e$is_remote)) < 2) next

    reng <- run_pair_FE_model(dd_e, oc, log_headcount = log_hc, ctrl_vars = TIME_CTRL_VARS) %>%
      mutate(spec = paste0("engineerRole_", grp),
             outcome = oc, outcome_label = lbl, log_headcount = log_hc,
             time_ctrl = paste(TIME_CTRL_VARS, collapse = "+"))
    res_eng[[length(res_eng) + 1L]] <- reng
  }
  if (length(res_eng) > 0) {
    readr::write_csv(bind_rows(res_eng), file.path(out_dir, "hetero_engineerRole_pairFE_entryYearFE.csv"))
  }
}

# =========================
# Write overall summary CSV (one row per outcome)
# =========================
overall_all <- bind_rows(overall_results_all) %>%
  select(
    outcome, outcome_label, spec,
    coef_is_remote, se_is_remote, p_value, p_stars,
    ci_low_95, ci_high_95,
    r2, ar2, wr2, rmse,
    y_mean, y_sd,
    n_obs, n_pairs,
    fe_pair, fe_entry_year, time_ctrl, cluster_var,
    log_headcount
  )

readr::write_csv(overall_all, overall_summary_csv)

cat("\n[Done] Results saved under: ", out_root, "\n")
cat("  -> Overall summary CSV:", overall_summary_csv, "\n")
cat("  -> Sample-size note:", sample_note_txt, "\n")
