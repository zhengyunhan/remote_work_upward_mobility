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
  library(DBI)
  library(duckdb)
})

set.seed(42)

# Step9 path/config adaptation and instrumentation; scientific caller definitions retained.
cfg <- jsonlite::fromJSON(Sys.getenv("STEP9_CONFIG"))
source(file.path(cfg$root,"code/shared/supplement_runtime.R"))
Sys.setenv(STEP9_WEIGHTS=cfg$weights)


# =========================================================
# Paths
# =========================================================
base_dir <- Sys.getenv("REMOTE_MODELING_BASE_DIR", unset = "./outputs")
psm_dir  <- file.path(base_dir, "PSM_result")
prep_dir <- file.path(psm_dir, "PSM_data")

parquet_in <- cfg$ipw_input

# Calibration output (cell mean wage space)
adj_root <- cfg$adj_out
calib_dir <- file.path(adj_root, "calibration")
cell_csv  <- file.path(calib_dir, "calibrated_cell_mean_log_wage_US_excludeFE.csv")

# Output root for adjusted_promotion modeling
out_root <- file.path(adj_root, "modeling")
dir.create(out_root, showWarnings = FALSE, recursive = TRUE)

out_csv_overall_bin  <- file.path(out_root, "overall_US_adjusted_promotion_binary.csv")
out_csv_overall_cont <- file.path(out_root, "overall_US_adjusted_promotion_continuous.csv")
out_csv_diag_missing <- file.path(out_root, "diagnostics_US_adjusted_promotion_missing_cells.csv")
out_csv_diag_summary <- file.path(out_root, "diagnostics_US_adjusted_promotion_summary.csv")

# =========================================================
# Helpers
# =========================================================
ts <- function() format(Sys.time(), "%Y-%m-%d %H:%M:%S")
logi <- function(...) { cat(sprintf("[%s] ", ts()), sprintf(...), "\n", sep=""); flush.console() }

# Convert original numeric seniority levels or labelled levels to 1:7.
parse_seniority_num <- function(x) {
  x <- trimws(as.character(x))
  out <- suppressWarnings(as.integer(x))
  labelled <- is.na(out) & grepl("^[1-7][[:space:]]", x)
  out[labelled] <- as.integer(substr(x[labelled], 1, 1))
  out[!is.na(out) & !(out %in% 1:7)] <- NA_integer_
  out
}

# Try to find a column name among candidates
pick_first_existing <- function(nms, candidates) {
  hit <- candidates[candidates %in% nms]
  if (length(hit) == 0) return(NA_character_)
  hit[[1]]
}

# If prev size bucket not in data, derive from prev_parent_headcount to match your buckets
bucketize_headcount <- function(x) {
  # Return labels consistent with curr_size_bucket labels you showed
  # (1-10, 11-50, 51-200, 201-500, 501-1,000, 1,001-5,000, 5,001-10,000, 10,001+)
  out <- rep(NA_character_, length(x))
  out[!is.na(x) & x >= 1    & x <= 10]    <- "1-10"
  out[!is.na(x) & x >= 11   & x <= 50]    <- "11-50"
  out[!is.na(x) & x >= 51   & x <= 200]   <- "51-200"
  out[!is.na(x) & x >= 201  & x <= 500]   <- "201-500"
  out[!is.na(x) & x >= 501  & x <= 1000]  <- "501-1,000"
  out[!is.na(x) & x >= 1001 & x <= 5000]  <- "1,001-5,000"
  out[!is.na(x) & x >= 5001 & x <= 10000] <- "5,001-10,000"
  out[!is.na(x) & x >= 10001]             <- "10,001+"
  out
}

# =========================================================
# Step 0: Read calibration wage space (cell means)
# =========================================================
logi("[Step 0] Reading calibration wage-space cell means: %s", cell_csv)
meta_file <- file.path(calib_dir, "calibration_prediction_notes_excludeFE.txt")
if (!file.exists(cell_csv) || !file.exists(meta_file) ||
    !any(grepl("structural_FE_subtracted_common_anchor_v1", readLines(meta_file, warn = FALSE), fixed = TRUE))) {
  stop("Corrected structural calibration not found/verified. Run 1_calibrate_wage_space.R first. Expected: ", cell_csv)
}

cell_mean <- readr::read_csv(cell_csv, show_col_types = FALSE) %>%
  transmute(
    entry_seniority = as.character(job_seniority),
    curr_size_bucket = as.character(curr_size_bucket),
    cell_score = mean_pred_log_wage_exclFE,
    cell_N = N
  )

stopifnot(all(c("entry_seniority", "curr_size_bucket", "cell_score") %in% names(cell_mean)))
if (anyDuplicated(cell_mean[c("entry_seniority", "curr_size_bucket")])) {
  stop("Calibration contains duplicate seniority x size keys: ", cell_csv)
}
if (any(!is.finite(cell_mean$cell_score))) stop("Calibration contains non-finite scores: ", cell_csv)
logi("  -> Loaded %s cells", nrow(cell_mean))

# =========================================================
# Step 1: DuckDB read minimal columns needed for modeling
# =========================================================
logi("[Step 1] Reading base parquet via DuckDB (minimal columns for modeling) ...")

need_vars <- c(
  # join + treatment + weights
  "row_id", "eligible_sharp",

  # baseline controls
  "f_prob", "prev_wage", "prev_pagerank_z", "prev_parent_headcount",

  # FE terms
  "prev_seniority", "ethnicity_predicted", "prev_role_k50", "prev_naics2", "prev_metro_area", "entry_year",

  # to map current job onto wage space cell
  "curr_size_bucket"  # actual destination seniority is selected below
)

# candidates for explicit entry seniority col (if it exists, we prefer it)
seniority_candidates <- c("curr_seniority", "entry_seniority", "seniority", "seniority_level")

# candidates for previous size bucket col (if it exists, we use it; else bucketize prev_parent_headcount)
prev_size_candidates <- c("prev_size_bucket", "prev_parent_size_bucket", "prev_firm_size_bucket")

con <- dbConnect(duckdb::duckdb(), dbdir = ":memory:")
dbExecute(con, "PRAGMA threads=6")
dbExecute(con, sprintf("PRAGMA memory_limit='%s';", Sys.getenv("DUCKDB_MEMORY_LIMIT", unset = "32GB")))

cols_df <- dbGetQuery(con, sprintf("DESCRIBE SELECT * FROM read_parquet('%s') LIMIT 1;", parquet_in))
all_names <- cols_df[[if ("column_name" %in% names(cols_df)) "column_name" else "name"]]

sen_col <- "seniority"
stopifnot(all(c("seniority","curr_size_bucket","prev_size_bucket") %in% all_names))
prev_size_col <- "prev_size_bucket"
if (is.na(sen_col)) {
  stop("No real destination seniority column found (expected one of: ",
       paste(seniority_candidates, collapse = ", "),
       "). Refusing prev_seniority + binary promotion approximation.")
}

logi("  -> Detected entry-seniority column: %s", sen_col)
logi("  -> Detected prev-size-bucket column: %s", ifelse(is.na(prev_size_col), "(none)", prev_size_col))

select_vars <- unique(c(need_vars, sen_col))
if (!is.na(prev_size_col)) select_vars <- unique(c(select_vars, prev_size_col))

col_list <- paste(sprintf("m.%s", select_vars), collapse = ", ")
qry <- sprintf("SELECT %s FROM read_parquet('%s') AS m", col_list, parquet_in)

df0 <- dbGetQuery(con, qry)
dbDisconnect(con, shutdown = TRUE)

stopifnot(all(c("row_id","eligible_sharp","prev_seniority","entry_year","curr_size_bucket") %in% names(df0)))
logi("  -> Loaded rows: %s; cols: %s", nrow(df0), ncol(df0))

# =========================================================
# Step 2: Join PSM weights (US overall only)
# =========================================================
logi("[Step 2] Reading PSM weights (US overall only) ...")
w_file <- cfg$weights
stopifnot(file.exists(w_file))

w_us <- arrow::read_parquet(w_file,col_select=c("row_id","w")) %>%
  select(row_id, w)

if (anyDuplicated(w_us$row_id)) stop("Non-unique row_id in PSM weight file: ", w_file)
if (anyDuplicated(df0$row_id)) stop("Non-unique row_id in base parquet: ", parquet_in)

dd <- df0 %>%
  inner_join(w_us, by = "row_id")

logi("  -> After joining weights (US): %s rows", nrow(dd))
stopifnot(nrow(dd)==nrow(w_us));rm(df0,w_us);gc()

# =========================================================
# Step 3: Build entry_seniority + prev_size_bucket + controls + FE factors
# =========================================================
logi("[Step 3] Constructing entry_seniority, prev_size_bucket, controls, FE factors ...")

# Use actual destination seniority. Binary promotion flags cannot recover
# demotions or transitions spanning several seniority levels.
dd <- dd %>% mutate(entry_seniority_raw = .data[[sen_col]])

# Prev size bucket: use existing if present; else derive from prev_parent_headcount
if (!is.na(prev_size_col) && prev_size_col %in% names(dd)) {
  dd <- dd %>% mutate(prev_size_bucket = as.character(.data[[prev_size_col]]))
} else {
  stopifnot("prev_parent_headcount" %in% names(dd))
  stop("Entity prev_size_bucket is required; parent fallback is not authorized")
  logi("  [Check] No prev size bucket: derived from PREVIOUS PARENT headcount. Verify current size bucket uses the same parent-level convention.")
}

# Normalize variables used in baseline controls / FE
dd <- dd %>%
  mutate(
    # controls
    log_prev_wag = log1p(prev_wage),
    log_prev_parent_headcount = log1p(prev_parent_headcount),

    # seniority factors (prev + entry)
    prev_seniority = factor(
      parse_seniority_num(prev_seniority),
      levels = 1:7,
      labels = c("1 Entry","2 Junior","3 Associate","4 Manager","5 Director","6 Executive","7 SrExecutive"),
      ordered = TRUE
    ),
    entry_seniority_num = parse_seniority_num(entry_seniority_raw),
    entry_seniority = factor(
      entry_seniority_num,
      levels = 1:7,
      labels = c("1 Entry","2 Junior","3 Associate","4 Manager","5 Director","6 Executive","7 SrExecutive"),
      ordered = TRUE
    ),

    # FE
    ethnicity_predicted = factor(ethnicity_predicted),
    prev_role_k50   = factor(prev_role_k50),
    prev_naics2     = factor(prev_naics2),
    prev_metro_area = factor(prev_metro_area),
    entry_year      = factor(entry_year),

    # size buckets as character for safe joining
    curr_size_bucket = as.character(curr_size_bucket)
  ) %>%
  droplevels()

# =========================================================
# Step 4: Map (entry_seniority × size_bucket) to calibrated scores
# =========================================================
logi("[Step 4] Mapping to calibrated wage-space scores ...")

# current score
dd <- dd %>%
  mutate(
    entry_seniority_chr = as.character(entry_seniority),
    prev_seniority_chr  = as.character(prev_seniority)
  ) %>%
  left_join(
    cell_mean %>% rename(adj_entry_score = cell_score),
    by = c("entry_seniority_chr" = "entry_seniority",
           "curr_size_bucket"    = "curr_size_bucket")
  ) %>%
  left_join(
    cell_mean %>% rename(adj_prev_score = cell_score),
    by = c("prev_seniority_chr" = "entry_seniority",
           "prev_size_bucket"   = "curr_size_bucket")
  )

# diagnostics: how many missing mappings?
diag <- dd %>%
  summarise(
    n_total = n(),
    miss_entry_score = sum(is.na(adj_entry_score)),
    miss_prev_score  = sum(is.na(adj_prev_score)),
    miss_both        = sum(is.na(adj_entry_score) | is.na(adj_prev_score))
  )

logi("  -> Missing mapping: entry_score=%s, prev_score=%s, either=%s (out of %s)",
     diag$miss_entry_score, diag$miss_prev_score, diag$miss_both, diag$n_total)
readr::write_csv(diag, out_csv_diag_summary)

# Save a small diagnostics table about which cells are missing most often (optional)
missing_cells <- dd %>%
  mutate(miss_type = case_when(
    is.na(adj_entry_score) & is.na(adj_prev_score) ~ "both_missing",
    is.na(adj_entry_score) ~ "entry_missing",
    is.na(adj_prev_score)  ~ "prev_missing",
    TRUE ~ "ok"
  )) %>%
  filter(miss_type != "ok") %>%
  count(miss_type, entry_seniority_chr, curr_size_bucket, prev_seniority_chr, prev_size_bucket, sort = TRUE) %>%
  slice_head(n = 200)

readr::write_csv(missing_cells, out_csv_diag_missing)
logi("  [Saved] missing-cell diagnostics -> %s", out_csv_diag_missing)

# Construct adjusted promotion outcomes
dd <- dd %>%
  mutate(
    adj_score_change = adj_entry_score - adj_prev_score,
    adj_promo = ifelse(!is.na(adj_score_change), as.integer(adj_score_change > 0), NA_integer_)
  )

# =========================================================
# Step 5: Run overall modeling (binary + continuous)
# Use the SAME controls/FE/cluster structure as baseline
# =========================================================
logi("[Step 5] Running overall regressions ...")

CTRL_full <- c("f_prob", "log_prev_wag", "prev_pagerank_z", "log_prev_parent_headcount")
FE_terms  <- c("prev_seniority","ethnicity_predicted","prev_role_k50","prev_naics2","prev_metro_area","entry_year")
CLUSTER_full <- "~ prev_metro_area + entry_year"

p_stars <- function(p) {
  out <- ""
  if (is.na(p)) return(out)
  if (p < 0.001) return("***")
  if (p < 0.01)  return("**")
  if (p < 0.05)  return("*")
  if (p < 0.1)   return("")
  out
}

fe_part <- paste(FE_terms, collapse = " + ")

run_one <- function(yvar, data_in) {
  vars_needed <- unique(c(yvar, "eligible_sharp", "w", CTRL_full, FE_terms))
  dd_clean <- data_in %>% select(any_of(vars_needed)) %>% tidyr::drop_na()

  if (nrow(dd_clean) < 100 || length(unique(dd_clean$eligible_sharp)) < 2) {
    return(tibble(
      outcome = yvar, coef_eligible = NA_real_, se_eligible = NA_real_,
      p_value = NA_real_, p_stars = "", ci_low_95 = NA_real_, ci_high_95 = NA_real_,
      N = nrow(dd_clean), adj_r2 = NA_real_
    ))
  }

  fml <- as.formula(paste0(
    yvar, " ~ eligible_sharp + ", paste(CTRL_full, collapse = " + "),
    " | ", fe_part
  ))

  step9_stage("adjusted_feols",outcome=yvar,n=nrow(dd_clean))
  fit <- step9_fit(function() feols(fml, data=dd_clean,weights=~w,vcov=as.formula(CLUSTER_full),mem.clean=TRUE,nthreads=6))
  step9_record(fit,dd_clean,yvar,fml,CLUSTER_full)

  ct <- coeftable(fit)
  est <- as.numeric(coef(fit)["eligible_sharp"])
  se  <- as.numeric(ct["eligible_sharp","Std. Error"])
  p   <- as.numeric(ct["eligible_sharp","Pr(>|t|)"])
  ci  <- confint(fit, "eligible_sharp", level = 0.95)
  ar2 <- suppressWarnings(as.numeric(fitstat(fit, "ar2")))

  tibble(
    outcome = yvar,
    coef_eligible = est,
    se_eligible   = se,
    p_value       = p,
    p_stars       = p_stars(p),
    ci_low_95     = as.numeric(ci[1]),
    ci_high_95    = as.numeric(ci[2]),
    N             = as.numeric(nobs(fit)),
    adj_r2        = ar2
  )
}

# 5a) Binary adjusted promotion
res_bin <- run_one("adj_promo", dd) %>% mutate(spec = "overall_US_adjusted_promotion_binary")
readr::write_csv(res_bin, out_csv_overall_bin)
logi("  [Saved] overall binary -> %s", out_csv_overall_bin)

# 5b) Continuous adjusted score change
res_cont <- run_one("adj_score_change", dd) %>% mutate(spec = "overall_US_adjusted_promotion_continuous")
readr::write_csv(res_cont, out_csv_overall_cont)
logi("  [Saved] overall continuous -> %s", out_csv_overall_cont)

logi("[Done] Adjusted-promotion modeling outputs saved under: %s", out_root)

jsonlite::write_json(list(score_path=normalizePath(cell_csv),score_md5=unname(tools::md5sum(cell_csv)),
 method="structural_FE_subtracted_common_anchor_v1",seniority_source=sen_col,
 current_bucket="curr_size_bucket (entity)",previous_bucket=prev_size_col,
 mapped_rows=nrow(dd),missing_current=sum(is.na(dd$adj_entry_score)),missing_previous=sum(is.na(dd$adj_prev_score)),
 missing_either=sum(is.na(dd$adj_score_change)),finite_pairs=sum(is.finite(dd$adj_score_change)),
 sum_current_score=sum(dd$adj_entry_score,na.rm=TRUE),sum_previous_score=sum(dd$adj_prev_score,na.rm=TRUE),
 sum_change=sum(dd$adj_score_change,na.rm=TRUE),positive_change=sum(dd$adj_promo==1,na.rm=TRUE)),
 file.path(out_root,"score_consumption.json"),auto_unbox=TRUE,pretty=TRUE,digits=16)
