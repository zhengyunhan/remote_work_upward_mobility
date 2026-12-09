#!/usr/bin/env Rscript
# Figure 4F-J: regional heterogeneity, US overall ATT weights only.
# 4F-I: previous-job MSA tech-employment-share quartiles (4 outcomes).
# 4J: previous-job MSA median-rent quartiles (cross-metro move only).
# No industry terciles, employment-size quartiles, or unused outcome x quartile combinations.
# IMPORTANT: MSA quartile construction preserves the original script's method:
# mean of each MSA's auxiliary variable across job-entry records, then ntile(..., 4).

suppressPackageStartupMessages({
  library(arrow)
  library(DBI)
  library(duckdb)
  library(fixest)
  library(readr)
  library(dplyr)
  library(tidyr)
  library(tibble)
})

source(file.path(Sys.getenv("PROJECT_ROOT", "."), "code/shared/model_runtime.R"))

# ------------------------- Paths -------------------------
# Retain the original output layout until you unify paths across the full pipeline.
# Main input is the new US modeling table in the rebuild directory.
base_dir <- Sys.getenv("STEP4_RESULTS_BASE", "./outputs")
prep_dir   <- file.path(base_dir, "PSM_result", "PSM_data")
out_root   <- file.path(base_dir, "region_heterogeneity_quartiles")
parquet_in <- Sys.getenv("STEP4_INPUT", "./work/derived/model_remote_entry_window3_US.parquet")
weights_in <- Sys.getenv("STEP4_WEIGHTS", "./work/derived/weights_US.parquet")
housing_csv <- Sys.getenv("STEP4_HOUSING", "./data/aux_data/sociodemographics/msa_socioeconomic.csv")
tech_csv    <- Sys.getenv("STEP4_TECH", "./data/aux_data/metro_nonmetro/msa_tech_employment_2020.csv")

for (path in c(parquet_in, weights_in, housing_csv, tech_csv)) {
  if (!file.exists(path)) stop("Input file not found: ", path)
}
dir.create(out_root, showWarnings = FALSE, recursive = TRUE)

# ------------------------- Selective DuckDB join -------------------------
# Only project columns needed for the current Figure 4 panels to reduce memory.
base_vars <- c(
  "row_id", "country", "eligible_sharp",
  "f_prob", "ethnicity_predicted", "prev_role_k50", "prev_seniority",
  "prev_wage", "prev_pagerank_z", "prev_parent_headcount",
  "prev_naics2", "prev_metro_area", "entry_year",
  "log_wage_growth", "promotion_at_entry", "cross_metro_move",
  "curr_parent_headcount", "curr_pagerank_z"
)

quote_id <- function(x) paste0('"', gsub('"', '""', x, fixed = TRUE), '"')
quote_str <- function(x) paste0("'", gsub("'", "''", x, fixed = TRUE), "'")

con <- DBI::dbConnect(duckdb::duckdb(), dbdir = ":memory:")
DBI::dbExecute(con, "SET threads=6")
DBI::dbExecute(con, "SET memory_limit='40GB'")
for (entry in list(list(file=housing_csv,keys=c("linkedin_msa_name","year")),
                   list(file=tech_csv,keys="linkedin_msa_name"))) {
  keys <- paste(vapply(entry$keys,quote_id,character(1)),collapse=",")
  dup <- DBI::dbGetQuery(con,sprintf("SELECT count(*) n FROM (SELECT %s FROM read_csv_auto(%s) GROUP BY %s HAVING count(*)>1)",keys,quote_str(entry$file),keys))$n
  if (dup != 0) stop("Auxiliary JOIN key duplicates: ",entry$file)
}

# Check schemas before starting the potentially expensive joined extraction.
parquet_cols <- DBI::dbGetQuery(con, sprintf(
  "DESCRIBE SELECT * FROM read_parquet(%s)", quote_str(parquet_in)
))$column_name
missing_cols <- setdiff(base_vars, parquet_cols)
if (length(missing_cols)) stop("Missing required columns in modeling Parquet: ", paste(missing_cols, collapse = ", "))

select_cols <- paste(paste0("b.", vapply(base_vars, quote_id, character(1))), collapse = ",\n    ")
merge_sql <- sprintf("\n  SELECT\n    %s,\n    h.rent_median,\n    t.msa_tech_prop\n  FROM read_parquet(%s) AS b\n  LEFT JOIN read_csv_auto(%s) AS h\n    ON b.prev_metro_area = h.linkedin_msa_name\n   AND b.entry_year = h.year\n  LEFT JOIN read_csv_auto(%s) AS t\n    ON b.prev_metro_area = t.linkedin_msa_name\n  WHERE b.country = 'United States'\n", select_cols, quote_str(parquet_in), quote_str(housing_csv), quote_str(tech_csv))

cat("[Step 1] Reading necessary columns and joining regional data ...\n")
df0 <- DBI::dbGetQuery(con, merge_sql)
expected_n <- DBI::dbGetQuery(con, sprintf("SELECT count(*) n FROM read_parquet(%s) WHERE country='United States'",quote_str(parquet_in)))$n
stopifnot(nrow(df0)==expected_n,!anyDuplicated(df0$row_id))
DBI::dbDisconnect(con, shutdown = TRUE)
cat("[Step 1] US modeling rows after auxiliary joins:", nrow(df0), "\n")

# ------------------------- Rebuild the existing MSA quartiles -------------------------
# This intentionally uses the ORIGINAL record-level MSA mean calculation.
# Computing the means directly from unique MSA/year records could change the
# rent quartile assignments and must be treated as a separate methodological change.
cat("[Step 2] Computing original-method MSA quartile assignments ...\n")
msa_quartiles <- df0 %>%
  group_by(prev_metro_area) %>%
  summarise(
    rent_median_msa   = mean(rent_median, na.rm = TRUE),
    msa_tech_prop_msa = mean(msa_tech_prop, na.rm = TRUE),
    .groups = "drop"
  ) %>%
  mutate(
    rent_quartile = factor(
      ntile(rent_median_msa, 4),
      levels = 1:4, labels = c("Q1_Rent", "Q2_Rent", "Q3_Rent", "Q4_Rent")
    ),
    tech_quartile = factor(
      ntile(msa_tech_prop_msa, 4),
      levels = 1:4, labels = c("Q1_Tech", "Q2_Tech", "Q3_Tech", "Q4_Tech")
    )
  ) %>%
  select(prev_metro_area, rent_quartile, tech_quartile)

# ------------------------- Prepare regression data -------------------------
cat("[Step 3] Loading US overall ATT weights ...\n")
w_us <- arrow::read_parquet(weights_in, col_select = c("row_id", "w"))
if (anyDuplicated(w_us$row_id)) stop("Duplicate row_id values in the US overall weight file")

dd <- df0 %>%
  left_join(msa_quartiles, by = "prev_metro_area") %>%
  mutate(
    row_id = as.numeric(row_id),
    log_prev_wage = log1p(prev_wage),
    log_prev_parent_headcount = log1p(prev_parent_headcount),
    prev_seniority = factor(
      prev_seniority, levels = 1:7,
      labels = c("1 Entry", "2 Junior", "3 Associate", "4 Manager",
                 "5 Director", "6 Executive", "7 SrExecutive"),
      ordered = TRUE
    ),
    ethnicity_predicted = factor(ethnicity_predicted),
    prev_role_k50       = factor(prev_role_k50),
    prev_naics2         = factor(prev_naics2),
    prev_metro_area     = factor(prev_metro_area),
    entry_year          = factor(entry_year)
  ) %>%
  inner_join(w_us, by = "row_id") %>%
  droplevels() %>%
  select(-country, -rent_median, -msa_tech_prop, -prev_wage, -prev_parent_headcount)
rm(df0, w_us)
gc(verbose = FALSE)
cat("[Step 3] US weighted sample size:", nrow(dd), "\n")
if (nrow(dd) == 0) stop("No matching row_id values between modeling data and US weights")

# ------------------------- Baseline regression -------------------------
CTRL_full <- c("f_prob", "log_prev_wage", "prev_pagerank_z", "log_prev_parent_headcount")
FE_terms <- c("prev_seniority", "ethnicity_predicted", "prev_role_k50",
              "prev_naics2", "prev_metro_area", "entry_year")
CLUSTER_full <- ~ prev_metro_area + entry_year

p_stars <- function(p) {
  out <- rep("", length(p))
  out[!is.na(p) & p < .10]  <- ""
  out[!is.na(p) & p < .05]  <- "*"
  out[!is.na(p) & p < .01]  <- "**"
  out[!is.na(p) & p < .001] <- "***"
  out
}

run_one <- function(data, outcome, quartile_col, quartile_prefix, log_headcount = FALSE) {
  lhs <- if (log_headcount) "log(curr_parent_headcount + 1)" else outcome
  needed <- unique(c("eligible_sharp", "w", CTRL_full, FE_terms, outcome))
  results <- list()

  for (lev in levels(data[[quartile_col]])) {
    step4_context("US", paste0(quartile_prefix,lev), outcome)
    balance_data <- data[data[[quartile_col]] == lev & !is.na(data[[quartile_col]]),,drop=FALSE]
    step4_balance(balance_data); rm(balance_data)
    subset_data <- data[data[[quartile_col]] == lev & !is.na(data[[quartile_col]]), , drop = FALSE] %>%
      select(all_of(needed)) %>%
      tidyr::drop_na()
    if (nrow(subset_data) < 50 || n_distinct(subset_data$eligible_sharp) < 2) {
      warning("Skipping ", outcome, " / ", quartile_col, " / ", lev, ": insufficient data")
      next
    }

    fml <- as.formula(paste0(
      lhs, " ~ eligible_sharp + ", paste(CTRL_full, collapse = " + "),
      " | ", paste(FE_terms, collapse = " + ")
    ))
    fit <- step4_fit(fml, data = subset_data, weights = ~ w, vcov = CLUSTER_full)
    results[[length(results)+1L]] <- step4_summary(fit) %>%
      mutate(scope="US",spec=paste0(quartile_prefix,lev))
    rm(fit,subset_data); gc()

  }

  if (!length(results)) stop("No models estimated for ", outcome, " / ", quartile_col)
  dplyr::bind_rows(results)
}

# ------------------------- Figure 4F-I: tech quartiles -------------------------
tech_outcomes <- tibble::tribble(
  ~outcome,                ~log_headcount,
  "log_wage_growth",       FALSE,  # Figure 4F
  "promotion_at_entry",    FALSE,  # Figure 4G
  "curr_pagerank_z",        FALSE,  # Figure 4H
  "curr_parent_headcount",  TRUE   # Figure 4I
)

cat("[Step 4] Tech-share quartiles (Figure 4F-I) ...\n")
for (i in seq_len(nrow(tech_outcomes))) {
  outcome <- tech_outcomes$outcome[i]
  result <- run_one(dd[!is.na(dd$tech_quartile), , drop = FALSE],
                    outcome, "tech_quartile", "msaTech_",
                    log_headcount = tech_outcomes$log_headcount[i])
  out_dir <- file.path(out_root, outcome)
  dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
  out_file <- file.path(out_dir, "hetero_msaTech_US.csv")
  readr::write_csv(result, out_file)
  cat("  Saved:", out_file, "\n")
}

# ------------------------- Figure 4J: rent quartiles -------------------------
cat("[Step 5] Rent quartiles (Figure 4J) ...\n")
result <- run_one(dd[!is.na(dd$rent_quartile), , drop = FALSE],
                  "cross_metro_move", "rent_quartile", "msaRent_")
out_dir <- file.path(out_root, "cross_metro_move")
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
out_file <- file.path(out_dir, "hetero_msaRent_US.csv")
readr::write_csv(result, out_file)
cat("  Saved:", out_file, "\n")

cat("[Done] US-only regional heterogeneity results saved under:", out_root, "\n")
