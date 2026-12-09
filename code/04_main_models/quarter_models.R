#!/usr/bin/env Rscript
# Figure 4A-E: quarter-specific remote-eligibility associations, US overall sample only.
# Uses pre-computed US overall ATT-IPW weights; no industry or worker-subgroup regressions.
# The coefficient for each quarter comes from eligible_sharp:entry_quarter (not monthly estimates).

suppressPackageStartupMessages({
  library(arrow)
  library(dplyr)
  library(tidyr)
  library(readr)
  library(fixest)
  library(lubridate)
  library(tibble)
})

source(file.path(Sys.getenv("PROJECT_ROOT", "."), "code/shared/model_runtime.R"))

# ------------------------- Paths -------------------------
# Existing directory layout is retained for now; update paths when migrating the full pipeline.
base_dir <- Sys.getenv("STEP4_RESULTS_BASE", "./outputs")
prep_dir   <- file.path(base_dir, "PSM_result", "PSM_data")
out_root   <- file.path(base_dir, "PSM_quarter_effects")
parquet_in <- Sys.getenv("STEP4_INPUT", "./work/derived/model_remote_entry_window3_US.parquet")
weights_in <- Sys.getenv("STEP4_WEIGHTS", "./work/derived/weights_US.parquet")

dir.create(out_root, showWarnings = FALSE, recursive = TRUE)
stopifnot(file.exists(parquet_in), file.exists(weights_in))

# ------------------------- US modeling data -------------------------
# Read only the columns required for the five outcomes and baseline regressions.
need_vars <- c(
  "row_id", "country", "eligible_sharp", "entry_month", "entry_year",
  "f_prob", "ethnicity_predicted", "prev_role_k50", "prev_seniority",
  "prev_wage", "prev_pagerank_z", "prev_parent_headcount",
  "prev_naics2", "prev_metro_area",
  "log_wage_growth", "promotion_at_entry", "cross_metro_move",
  "curr_parent_headcount", "curr_pagerank_z"
)

cat("[Step 1] Loading required columns from US modeling data ...\n")
df_use <- arrow::read_parquet(parquet_in, col_select = need_vars) %>%
  filter(country == "United States") %>%
  mutate(
    # Newly constructed row_id values are sequential and safely representable as doubles.
    row_id = as.numeric(row_id),
    log_prev_wage = log1p(prev_wage),
    log_prev_parent_headcount = log1p(prev_parent_headcount),
    prev_seniority = factor(
      prev_seniority,
      levels = 1:7,
      labels = c("1 Entry", "2 Junior", "3 Associate", "4 Manager",
                 "5 Director", "6 Executive", "7 SrExecutive"),
      ordered = TRUE
    ),
    ethnicity_predicted = factor(ethnicity_predicted),
    prev_role_k50       = factor(prev_role_k50),
    prev_naics2         = factor(prev_naics2),
    prev_metro_area     = factor(prev_metro_area),
    entry_year          = factor(entry_year),
    entry_month         = as.Date(entry_month),
    entry_quarter       = factor(paste0(lubridate::year(entry_month),
                                        "-Q", lubridate::quarter(entry_month)))
  ) %>%
  droplevels() %>%
  select(-country, -entry_month, -prev_wage, -prev_parent_headcount)

cat("[Step 1] US job entries:", nrow(df_use), "\n")

# ------------------------- Overall ATT weights -------------------------
cat("[Step 2] Loading US overall ATT weights ...\n")
w_us <- arrow::read_parquet(weights_in, col_select = c("row_id", "w"))
if (anyDuplicated(w_us$row_id)) stop("Duplicate row_id in overall ATT weights.")

dd <- df_use %>% inner_join(w_us, by = "row_id") %>% droplevels()
rm(df_use, w_us)
gc(verbose = FALSE)
cat("[Step 2] Entries with ATT weights:", nrow(dd), "\n")
if (nrow(dd) == 0) stop("No matched row_id values between modeling data and weights.")

# ------------------------- Baseline specification -------------------------
CTRL_full <- c("f_prob", "log_prev_wage", "prev_pagerank_z", "log_prev_parent_headcount")
FE_terms <- c("prev_seniority", "ethnicity_predicted", "prev_role_k50",
              "prev_naics2", "prev_metro_area", "entry_year")
CLUSTER_full <- ~ prev_metro_area + entry_year

p_stars <- function(p) {
  out <- rep("", length(p))
  out[!is.na(p) & p < 0.10]  <- ""
  out[!is.na(p) & p < 0.05]  <- "*"
  out[!is.na(p) & p < 0.01]  <- "**"
  out[!is.na(p) & p < 0.001] <- "***"
  out
}

run_quarter_model <- function(data, outcome, log_headcount = FALSE) {
  step4_context("US", "quarter_interactions", outcome)
  raw_outcome <- outcome
  lhs <- if (log_headcount) "log(curr_parent_headcount + 1)" else outcome

  vars_needed <- unique(c("eligible_sharp", "w", "entry_quarter", CTRL_full,
                          FE_terms, raw_outcome))
  dd_clean <- data %>% select(all_of(vars_needed)) %>% tidyr::drop_na()

  if (nrow(dd_clean) < 2 || dplyr::n_distinct(dd_clean$eligible_sharp) < 2) {
    stop("Insufficient eligible observations for outcome: ", outcome)
  }

  # Same specification as original: quarter-specific treatment interactions,
  # pre-entry controls, six FE terms and two-way clustered SE.
  fml <- as.formula(paste0(
    lhs, " ~ ", paste(CTRL_full, collapse = " + "),
    " + eligible_sharp:entry_quarter | ", paste(FE_terms, collapse = " + ")
  ))
  fit <- step4_fit(fml, data = dd_clean, weights = ~ w, vcov = CLUSTER_full)
  used <- fixest::obs(fit)
  qcounts <- dd_clean[used,] %>% group_by(entry_quarter) %>%
    summarise(n = n(), n_treated = sum(eligible_sharp==1), n_control = sum(eligible_sharp==0), .groups="drop") %>%
    mutate(outcome=outcome)
  stopifnot(sum(qcounts$n)==nobs(fit))
  step4_audit(qcounts, "quarter_counts")
  ct <- fixest::coeftable(fit)

  int_rows <- rownames(ct)[grepl(
    "eligible_sharp:entry_quarter|entry_quarter:eligible_sharp", rownames(ct)
  )]
  if (length(int_rows) == 0) {
    stop("No quarter-specific treatment coefficients found for: ", outcome)
  }

  output <- lapply(int_rows, function(term) {
    quarter_label <- sub(".*entry_quarter", "", term)
    quarter_label <- trimws(gsub("[:]|eligible_sharp", "", quarter_label))
    ci <- stats::confint(fit, parm = term, level = 0.95)
    est <- as.numeric(ct[term, "Estimate"])
    se  <- as.numeric(ct[term, "Std. Error"])
    p   <- as.numeric(ct[term, "Pr(>|t|)"])

    tibble::tibble(
      quarter       = quarter_label,
      coef_eligible = est,
      se_eligible   = se,
      ci_low_95     = as.numeric(ci[1, 1]),
      ci_high_95    = as.numeric(ci[1, 2]),
      p_value       = p,
      p_stars       = p_stars(p),
      adj_r2        = as.numeric(fixest::fitstat(fit, "ar2")),
      n             = as.numeric(stats::nobs(fit))  # full outcome-specific regression N
    )
  })

  dplyr::bind_rows(output) %>% arrange(quarter) %>%
    mutate(n_treated=fit$step4_info$n_treated,n_control=fit$step4_info$n_control,
           n_complete_case=fit$step4_info$n_complete_case,n_removed_by_estimator=fit$step4_info$n_removed_by_estimator,
           n_year_clusters=fit$step4_info$n_year_clusters,n_metro_clusters=fit$step4_info$n_metro_clusters)
}

# ------------------------- Five Figure 4 outcomes -------------------------
# Employer size is modeled as log(1 + headcount), as in the submitted specification.
outcomes <- tibble::tribble(
  ~outcome,               ~log_headcount,
  "log_wage_growth",       FALSE,
  "promotion_at_entry",    FALSE,
  "cross_metro_move",      FALSE,
  "curr_parent_headcount", TRUE,
  "curr_pagerank_z",       FALSE
)

cat("[Step 3] Estimating quarter-specific coefficients for US overall only ...\n")
for (i in seq_len(nrow(outcomes))) {
  outcome <- outcomes$outcome[i]
  cat("  -", outcome, "\n")
  result <- run_quarter_model(dd, outcome,
                              log_headcount = outcomes$log_headcount[i]) %>%
    mutate(scope = "US", spec = "overall")

  out_dir <- file.path(out_root, outcome)
  dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)
  readr::write_csv(result, file.path(out_dir, "overall_US.csv"))
}

cat("[Done] US overall quarterly results saved under:", out_root, "\n")
