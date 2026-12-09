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

source(file.path(Sys.getenv("PROJECT_ROOT", "."), "code/shared/model_runtime.R"))

set.seed(42)

# =========================================================
# Paths
# =========================================================
base_dir <- Sys.getenv("STEP4_RESULTS_BASE", "./outputs")
psm_dir  <- file.path(base_dir, "PSM_result")
prep_dir <- file.path(psm_dir, "PSM_data")
out_root <- file.path(base_dir, "PSM_effects")
dir.create(out_root, showWarnings = FALSE, recursive = TRUE)

parquet_in <- Sys.getenv("STEP4_INPUT", "./work/derived/model_remote_entry_window3_US.parquet")

# =========================================================
# Progress helpers
# =========================================================
ts <- function() format(Sys.time(), "%Y-%m-%d %H:%M:%S")
logi <- function(...) { cat(sprintf("[%s] ", ts()), sprintf(...), "\n", sep=""); flush.console() }
tic <- function() proc.time()[["elapsed"]]
toc <- function(t0) proc.time()[["elapsed"]] - t0

# =========================================================
# Load + rebuild the analysis base
# =========================================================
need_vars <- c(
  "row_id",
  "eligible_sharp","f_prob","ethnicity_predicted","prev_role_k50","prev_seniority",
  "prev_wage","prev_pagerank_z","prev_parent_headcount",
  "curr_parent_headcount","curr_pagerank_z",
  "prev_naics2","naics2","prev_metro_area","entry_year","country","job_category",
  "log_wage_growth","time_to_hire_days","promotion_at_entry",
  "cross_metro_move"
)
logi("[Step 1] Reading base parquet: %s", parquet_in)
stopifnot(file.exists(parquet_in))
t0 <- tic()
df0 <- arrow::read_parquet(parquet_in, col_select = all_of(need_vars))
logi("[Step 1] Done reading parquet. n=%s cols=%s (%.1fs)", nrow(df0), ncol(df0), toc(t0))

stopifnot(all(need_vars %in% names(df0)))

logi("[Step 1b] Building df_use (no global drop_na; local drop in each regression)")
t0 <- tic()
df_use <- df0 %>%
  select(all_of(need_vars)) %>%
  mutate(
    prev_seniority_num = suppressWarnings(as.integer(prev_seniority)),

    managerial_role = ifelse(!is.na(prev_seniority_num) & prev_seniority_num >= 4 & prev_seniority_num <= 7,
                             "Managerial","NonManagerial"),
    managerial_role = factor(managerial_role, levels = c("NonManagerial","Managerial")),

    engineer_role   = ifelse(job_category == "Engineer","Engineer","NonEngineer"),
    engineer_role   = factor(engineer_role, levels = c("NonEngineer","Engineer")),

    # log(1+x) controls
    log_prev_wag = log1p(prev_wage),
    log_prev_parent_headcount = log1p(prev_parent_headcount),

    # FE terms
    prev_seniority    = factor(prev_seniority,
                               levels = 1:7,
                               labels = c("1 Entry","2 Junior","3 Associate",
                                          "4 Manager","5 Director","6 Executive","7 SrExecutive"),
                               ordered = TRUE),
    prev_naics2       = factor(prev_naics2),
    naics2            = factor(naics2),
    ethnicity_predicted = factor(ethnicity_predicted),
    prev_role_k50     = factor(prev_role_k50),
    prev_metro_area   = factor(prev_metro_area),
    entry_year        = factor(entry_year)
  ) %>%
  droplevels()
logi("[Step 1b] Done df_use (%.1fs)", toc(t0))

# =========================================================
# Read OVERALL weights (US)
# =========================================================
logi("[Step 2] Reading OVERALL PSM weights (US only) ...")
f_us <- Sys.getenv("STEP4_WEIGHTS", "./work/derived/weights_US.parquet")
stopifnot(file.exists(f_us))

t0 <- tic()
d_us <- arrow::read_parquet(f_us, col_select = c("row_id", "w"))
logi("[Step 2] Loaded OVERALL US weights (%.1fs)", toc(t0))

w_us <- d_us %>%
  select(any_of(c("row_id", "w"))) %>%
  filter(!is.na(row_id), !is.na(w))

stopifnot(all(c("row_id","w") %in% names(w_us)))

# =========================================================
# Read tercile ASSIGNMENTS (NOT weights) for scoping
# =========================================================
logi("[Step 2a] Reading narrow tercile ASSIGNMENT table (for row_id -> tercile labels only) ...")

labels_in <- Sys.getenv("STEP4_LABELS", "./work/derived/industry_labels_US.parquet")
stopifnot(file.exists(labels_in), !anyNA(w_us$row_id), !anyDuplicated(w_us$row_id))
industry_labels <- arrow::read_parquet(labels_in, col_select = c(
  "row_id", "ind_remote_tercile_prev", "ind_remote_tercile_curr"))
stopifnot(!anyNA(industry_labels$row_id), !anyDuplicated(industry_labels$row_id))

# Helper: normalize tercile codes to "L","M","H"
normalize_tercile <- function(x) {
  if (is.null(x)) return(rep(NA_character_, 0))
  if (is.factor(x)) x <- as.character(x)
  if (is.numeric(x)) {
    out <- ifelse(x == 1, "L", ifelse(x == 2, "M", ifelse(x == 3, "H", NA_character_)))
    return(out)
  }
  x2 <- toupper(trimws(as.character(x)))
  x2 <- ifelse(x2 %in% c("LOW","LO","L"), "L", x2)
  x2 <- ifelse(x2 %in% c("MID","MED","MIDDLE","M"), "M", x2)
  x2 <- ifelse(x2 %in% c("HIGH","HI","H"), "H", x2)
  x2 <- ifelse(x2 == "1", "L", ifelse(x2 == "2", "M", ifelse(x2 == "3", "H", x2)))
  ifelse(x2 %in% c("L","M","H"), x2, NA_character_)
}

# Build row_id -> tercile lookup tables (prev & curr)
make_assign <- function(dd, which = c("prev","curr")) {
  which <- match.arg(which)
  col <- if (which == "prev") "ind_remote_tercile_prev" else "ind_remote_tercile_curr"
  stopifnot("row_id" %in% names(dd))
  if (!(col %in% names(dd))) {
    stop(sprintf("Assignment column '%s' not found in %s file.", col, which))
  }
  dd %>%
    transmute(
      row_id = .data[["row_id"]],
      tercile = normalize_tercile(.data[[col]])
    ) %>%
    filter(!is.na(row_id), !is.na(tercile)) %>%
    distinct(row_id, .keep_all = TRUE)
}

a_prev <- make_assign(industry_labels, "prev")
a_curr <- make_assign(industry_labels, "curr")
rm(industry_labels)
logi("[Step 2a] Assignment rows: prev=%s, curr=%s", nrow(a_prev), nrow(a_curr))

# =========================================================
# Build scoped datasets using:
#   - overall weights w_us (always)
#   - tercile membership from a_prev / a_curr
# =========================================================
make_scope_data <- function(scope_key) {
  if (scope_key %in% c("US_byPrevNAICS2_indTercile_L","US_byPrevNAICS2_indTercile_M","US_byPrevNAICS2_indTercile_H")) {
    target <- sub("US_byPrevNAICS2_indTercile_", "", scope_key)
    ids <- a_prev %>% filter(tercile == target) %>% select(row_id)
  } else if (scope_key %in% c("US_byNAICS2_indTercile_L","US_byNAICS2_indTercile_M","US_byNAICS2_indTercile_H")) {
    target <- sub("US_byNAICS2_indTercile_", "", scope_key)
    ids <- a_curr %>% filter(tercile == target) %>% select(row_id)
  } else {
    stop(sprintf("Unknown scope_key: %s", scope_key))
  }

  df_use %>%
    inner_join(ids, by = "row_id") %>%
    inner_join(w_us, by = "row_id") %>%
    droplevels()
}

scopes <- c(
  "US_byPrevNAICS2_indTercile_L","US_byPrevNAICS2_indTercile_M","US_byPrevNAICS2_indTercile_H",
  "US_byNAICS2_indTercile_L","US_byNAICS2_indTercile_M","US_byNAICS2_indTercile_H"
)

# One industry scope at a time; never retain six full data frames.
stopifnot(!anyDuplicated(df_use$row_id), !anyDuplicated(w_us$row_id))
rm(df0, d_us); gc()

# =========================================================
# Helpers / constants
# =========================================================
CTRL_full <- c("f_prob","log_prev_wag","prev_pagerank_z","log_prev_parent_headcount")
CLUSTER_full <- "~ prev_metro_area + entry_year"

p_stars <- function(p) {
  out <- rep("", length(p))
  # No display mark for p >= 0.05.
  out[!is.na(p) & p < 0.05]  <- "*"
  out[!is.na(p) & p < 0.01]  <- "**"
  out[!is.na(p) & p < 0.001] <- "***"
  out
}

lhs_vector <- function(dd, outcome, log_headcount = FALSE) {
  if (log_headcount) return(log(dd$curr_parent_headcount + 1))
  dd[[outcome]]
}

has_variation <- function(x) {
  x <- x[is.finite(x) & !is.na(x)]
  if (length(x) < 2) return(FALSE)
  stats::var(x) > 0
}

build_formula <- function(outcome, rhs_ctrl, drop_FE = NULL,
                          log_headcount = FALSE) {
  fe_terms <- c("prev_seniority","ethnicity_predicted","prev_role_k50",
                "prev_naics2","prev_metro_area","entry_year")
  if (!is.null(drop_FE)) fe_terms <- setdiff(fe_terms, drop_FE)
  fe_part <- paste(fe_terms, collapse = " + ")

  lhs <- outcome
  if (log_headcount) lhs <- "log(curr_parent_headcount + 1)"

  as.formula(paste0(lhs, " ~ eligible_sharp + ",
                    paste(rhs_ctrl, collapse = " + "),
                    " | ", fe_part))
}

run_model_once <- function(dd, outcome, rhs_ctrl, drop_FE = NULL,
                           is_binary = FALSE, log_headcount = FALSE,
                           return_fit = FALSE) {
  step4_run_model(dd, outcome, rhs_ctrl, drop_FE, is_binary, log_headcount, return_fit)
}

# =========================================================
# CSV outputs to support later LaTeX (NO tex)
#   IMPORTANT: renamed to avoid collision with other scripts
# =========================================================
dict_overall <- tibble::tribble(
  ~term, ~term_label,
  "eligible_sharp", "Remote-eligible",
  "f_prob", "Prob. female",
  "log_prev_wag", "log(Previous wage + 1)",
  "prev_pagerank_z", "Previous employer prestige (z)",
  "log_prev_parent_headcount", "log(Previous employer headcount + 1)"
)

write_multiscope_support_csvs <- function(outcome, fits_named, out_dir_outcome) {
  fits_named <- fits_named[vapply(fits_named, function(x) inherits(x, "fixest"), logical(1))]
  if (length(fits_named) == 0) {
    logi("[Step 4] No valid fixest fits for outcome=%s; skip multiscope-support CSVs.", outcome)
    return(invisible(NULL))
  }

  keep_terms <- dict_overall$term

  coef_long <- bind_rows(lapply(names(fits_named), function(sc) {
    fit <- fits_named[[sc]]
    ct  <- as.data.frame(coeftable(fit))
    ct$term <- rownames(ct)
    rownames(ct) <- NULL

    ct %>%
      transmute(
        outcome = outcome,
        scope   = sc,
        term,
        estimate  = .data[["Estimate"]],
        std_error = .data[["Std. Error"]],
        p_value   = .data[["Pr(>|t|)"]]
      ) %>%
      filter(term %in% keep_terms) %>%
      left_join(dict_overall, by = "term")
  }))

  # ---- RENAMED outputs to avoid collisions ----
  out_coef_csv <- file.path(
    out_dir_outcome,
    sprintf("SI_main_multiscope_%s_tercileOverallW_coef_long.csv", outcome)
  )
  write_csv(coef_long, out_coef_csv)

  stats_df <- bind_rows(lapply(names(fits_named), function(sc) {
    fit <- fits_named[[sc]]
    tibble(
      outcome = outcome,
      scope   = sc,
      N       = as.numeric(nobs(fit)),
      adj_r2  = suppressWarnings(as.numeric(fitstat(fit, "ar2")))
    )
  }))

  out_stats_csv <- file.path(
    out_dir_outcome,
    sprintf("SI_main_multiscope_%s_tercileOverallW_model_stats.csv", outcome)
  )
  write_csv(stats_df, out_stats_csv)

  spec_info <- tibble(
    outcome = outcome,
    controls = paste(CTRL_full, collapse = " + "),
    fixed_effects = "prev_role_k50 + prev_seniority + ethnicity_predicted + prev_naics2 + prev_metro_area + entry_year",
    weights = "IPW (ATT), OVERALL US weights (pre-computed)",
    cluster = CLUSTER_full
  )

  out_spec_csv <- file.path(
    out_dir_outcome,
    sprintf("SI_main_multiscope_%s_tercileOverallW_spec_info.csv", outcome)
  )
  write_csv(spec_info, out_spec_csv)

  logi("[Step 4] Saved multiscope-support CSVs (NO tex):")
  logi("  - %s", out_coef_csv)
  logi("  - %s", out_stats_csv)
  logi("  - %s", out_spec_csv)

  invisible(list(coef=out_coef_csv, stats=out_stats_csv, spec=out_spec_csv))
}

# =========================================================
# Master runner (overall only; no hetero in this script)
# =========================================================
run_effects_for_outcome <- function(scope_key, dd_scope, outcome,
                                    is_binary = FALSE,
                                    log_headcount = FALSE) {

  out_dir_outcome <- file.path(out_root, outcome)
  dir.create(out_dir_outcome, recursive = TRUE, showWarnings = FALSE)
  logi("  -> Running %s | outcome=%s ...", scope_key, outcome)

  step4_context(scope_key, "overall", outcome)
  pack_overall <- run_model_once(dd_scope, outcome, CTRL_full, NULL,
                                 is_binary = is_binary,
                                 log_headcount = log_headcount,
                                 return_fit = TRUE)

  res_overall <- pack_overall$summary %>%
    mutate(scope = scope_key, spec = "overall")

  write_csv(res_overall, file.path(out_dir_outcome, sprintf("overall_%s.csv", scope_key)))

  pack_overall$fit
}

# =========================================================
# Outcomes
# =========================================================
outcomes <- tribble(
  ~outcome,               ~is_binary, ~log_headcount,
  "log_wage_growth",      FALSE,     FALSE,
  "promotion_at_entry",   TRUE,     FALSE,
  "cross_metro_move",     TRUE,     FALSE,
  "curr_parent_headcount",FALSE,     TRUE,
  "curr_pagerank_z",      FALSE,     FALSE
)

# =========================================================
# Run (terciles using OVERALL weights)
# =========================================================
logi("[Step 3] Running models (terciles; OVERALL weights) ...")

for (i in 1:nrow(outcomes)) {
  oc <- outcomes$outcome[i]
  logi("===============================================")
  logi("[Outcome] %s", oc)
  logi("===============================================")

  fits_named <- list()

  for (sc in scopes) {
    dd_sc <- make_scope_data(sc)
    if (nrow(dd_sc) < 50 || length(unique(dd_sc$eligible_sharp)) < 2) {
      logi("  [Skip] %s: insufficient data.", sc)
      next
    }

    fit_overall <- run_effects_for_outcome(
      scope_key = sc,
      dd_scope  = dd_sc,
      outcome   = oc,
      is_binary = outcomes$is_binary[i],
      log_headcount = outcomes$log_headcount[i]
    )

    fits_named[[sc]] <- fit_overall
  }

  logi("[Step 4] Writing multiscope-support CSVs ...")
  out_dir_outcome <- file.path(out_root, oc)
  dir.create(out_dir_outcome, recursive = TRUE, showWarnings = FALSE)
  write_multiscope_support_csvs(oc, fits_named, out_dir_outcome)
  rm(fits_named, dd_sc, fit_overall); gc()
}

logi("[Done] Results saved under: %s", out_root)
