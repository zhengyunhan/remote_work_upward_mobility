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
  library(broom)
})

set.seed(42)

# Step9 path/config adaptation and instrumentation; scientific caller definitions retained.
cfg <- jsonlite::fromJSON(Sys.getenv("STEP9_CONFIG"))
source(file.path(cfg$root,"code/shared/supplement_runtime.R"))
Sys.setenv(STEP9_WEIGHTS=cfg$weights)


# =========================
# Paths
# =========================
base_dir <- Sys.getenv("REMOTE_MODELING_BASE_DIR", unset = "./outputs")
psm_dir  <- file.path(base_dir, "PSM_result")
prep_dir <- file.path(psm_dir, "PSM_data")

parquet_in <- cfg$ipw_input

# Shared output root for calibration, modeling and SI. Override for a new server.
adj_root <- cfg$adj_out
out_dir <- file.path(adj_root, "calibration")
dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)

# Canonical output filenames (consumed by 2_modeling_adjusted_promotion.R and heatmap)
out_rds_fit   <- file.path(out_dir, "calibration_log_wage_fit_overall_US.rds")
out_csv_cell  <- file.path(out_dir, "calibrated_cell_mean_log_wage_US_excludeFE.csv")
out_csv_pred  <- file.path(out_dir, "calibrated_predicted_log_wage_US_sample_excludeFE.csv.gz")
out_csv_coefs <- file.path(out_dir, "calibration_model_coefs_US.csv")
out_txt_meta  <- file.path(out_dir, "calibration_prediction_notes_excludeFE.txt")

# =========================
# Helpers
# =========================
ts <- function() format(Sys.time(), "%Y-%m-%d %H:%M:%S")
logi <- function(...) { cat(sprintf("[%s] ", ts()), sprintf(...), "\n", sep=""); flush.console() }

pick_first_existing <- function(nms, candidates) {
  hit <- candidates[candidates %in% nms]
  if (length(hit) == 0) return(NA_character_)
  hit[[1]]
}

# =========================================================
# IMPORTANT: predict() helper that EXCLUDES fixed effects
# =========================================================
# In fixest, `fixef = FALSE` returns FULL predictions (including FE).
# `fixef = TRUE` returns the contribution of each fixed effect separately.
# Subtraction yields X %*% beta, as required by Supplementary Section S5.1.
predict_excluding_fe <- function(fit, newdata) {
  pred_full <- as.numeric(predict(fit, newdata = newdata))
  pred_fe <- predict(fit, newdata = newdata, fixef = TRUE)
  stopifnot(is.data.frame(pred_fe), length(pred_full) == nrow(newdata))
  structural <- pred_full - rowSums(pred_fe)
  if (any(!is.finite(structural))) {
    stop("Missing or non-finite structural predictions: inspect FE support/estimation sample.")
  }
  structural
}

# Keep the source's 1:7 seniority codes; do not infer promotion steps.
parse_seniority_num <- function(x) {
  x <- trimws(as.character(x))
  out <- suppressWarnings(as.integer(x))
  labelled <- is.na(out) & grepl("^[1-7][[:space:]]", x)
  out[labelled] <- as.integer(substr(x[labelled], 1, 1))
  out[!is.na(out) & !(out %in% 1:7)] <- NA_integer_
  out
}

# =========================
# Step 1: DuckDB read minimal columns
# =========================
logi("[Step 1] Reading base parquet via DuckDB (minimal columns) ...")

need_vars <- c(
  "row_id",
  "entry_wage",
  "curr_size_bucket",
  "role_k50",
  "metro_area",
  "entry_year"  # actual destination seniority is selected below
)

# Candidate names for "job seniority" at the new job record
seniority_candidates <- c("curr_seniority", "entry_seniority", "seniority", "seniority_level")

con <- dbConnect(duckdb::duckdb(), dbdir = ":memory:")
dbExecute(con, "PRAGMA threads=6")
dbExecute(con, sprintf("PRAGMA memory_limit='%s';", Sys.getenv("DUCKDB_MEMORY_LIMIT", unset = "32GB")))

cols_df <- dbGetQuery(con, sprintf("DESCRIBE SELECT * FROM read_parquet('%s') LIMIT 1;", parquet_in))
all_names <- cols_df[[if ("column_name" %in% names(cols_df)) "column_name" else "name"]]

sen_col <- "seniority"
stopifnot(all(c("seniority","curr_size_bucket","prev_size_bucket") %in% all_names))
if (is.na(sen_col)) {
  stop("No real destination seniority column found (expected one of: ",
       paste(seniority_candidates, collapse = ", "),
       "). Refusing prev_seniority + binary promotion approximation.")
}
logi("[Step 1] Detected job-seniority column: %s", sen_col)

select_vars <- unique(c(need_vars, sen_col))

col_list <- paste(sprintf("m.%s", select_vars), collapse = ", ")
qry <- sprintf("
  SELECT %s
  FROM read_parquet('%s') AS m
", col_list, parquet_in)

df0 <- dbGetQuery(con, qry)
dbDisconnect(con, shutdown = TRUE)

stopifnot(all(c("row_id","entry_wage","curr_size_bucket","role_k50","metro_area","entry_year") %in% names(df0)))
logi("  -> Loaded rows: %s; cols: %s", nrow(df0), ncol(df0))

# =========================
# Step 2: Join PSM weights (overall US only)
# =========================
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

# =========================
# Step 3: Construct job seniority (robust)
# =========================
logi("[Step 3] Constructing job seniority ...")

# The source must contain the actual destination seniority. An up/down move
# cannot be reconstructed reliably from a binary "promotion_at_entry" flag.
dd <- dd %>% mutate(job_seniority_raw = .data[[sen_col]])

# Normalize types / factors
dd <- dd %>%
  mutate(
    log_wage = ifelse(!is.na(entry_wage) & entry_wage > 0, log(entry_wage), NA_real_),

    entry_year       = factor(entry_year),
    role_k50          = factor(role_k50),
    metro_area        = factor(metro_area),
    curr_size_bucket  = factor(curr_size_bucket),

    job_seniority_num = parse_seniority_num(job_seniority_raw),
    job_seniority = factor(
      job_seniority_num,
      levels = 1:7,
      labels = c("1 Entry","2 Junior","3 Associate","4 Manager","5 Director","6 Executive","7 SrExecutive"),
      ordered = TRUE
    )
  )

# Drop NA only on variables needed for calibration estimation
vars_needed <- c("log_wage","job_seniority","curr_size_bucket","entry_year","role_k50","metro_area","w")
n_before <- nrow(dd)
dd_cal <- dd %>% select(all_of(vars_needed)) %>% tidyr::drop_na()
n_after <- nrow(dd_cal)
logi("  -> drop_na on calibration vars: n_before=%s, n_after=%s", n_before, n_after)
stopifnot(n_after > 1000)

# =========================
# Step 4: Calibration model (estimated WITH FEs)
# log(wage) ~ seniority + size_bucket + seniority×size_bucket | occ + geo + year
# =========================
logi("[Step 4] Estimating calibration model (with fixed effects) ...")

fml <- as.formula(
  "log_wage ~ job_seniority + curr_size_bucket + job_seniority:curr_size_bucket | role_k50 + metro_area + entry_year"
)

step9_stage("calibration_feols",n=nrow(dd_cal))
fit <- step9_fit(function() feols(
  fml, data=dd_cal, weights=~w, vcov=~metro_area+entry_year,mem.clean=TRUE,nthreads=6
))

saveRDS(fit, out_rds_fit)
logi("  [Saved] fit -> %s", out_rds_fit)

# Export coefficients (broom)
coefs_df <- broom::tidy(fit) %>%
  as_tibble() %>%
  mutate(model = "calibration_log_wage_overall_US")

readr::write_csv(coefs_df, out_csv_coefs)
logi("  [Saved] coefficients -> %s", out_csv_coefs)

# =========================
# Step 5: Produce structural cell scores (exclude ALL FEs)
# =========================
logi("[Step 5] Producing structural cell scores (excluding occupation/metro/year FE) ...")

# X %*% beta is constant within a (seniority, size) cell. Computing this once
# for each observed cell is mathematically identical to per-row predictions
# followed by averaging, but avoids storing 19M predicted values in R.
if (any(!is.finite(dd_cal$w)) || any(dd_cal$w < 0) || sum(dd_cal$w) <= 0) {
  stop("Invalid calibration weights: non-finite, negative, or zero total weight.")
}
cell_N <- dd_cal %>%
  group_by(job_seniority, curr_size_bucket) %>%
  summarise(N = n(), sum_w = sum(w), .groups = "drop")
cell_rep <- dd_cal %>%
  group_by(job_seniority, curr_size_bucket) %>%
  slice_head(n = 1) %>%
  ungroup()

# Any valid FE profile must give the same X beta after FE subtraction. Use
# high-frequency, observed FE levels in all cells to avoid predicting with a
# rare FE level that fixest may have removed as a singleton during estimation.
for (fe_name in c("role_k50", "metro_area", "entry_year")) {
  frequencies <- table(dd_cal[[fe_name]])
  ref <- names(frequencies)[which.max(frequencies)]
  cell_rep[[fe_name]] <- factor(rep(ref, nrow(cell_rep)),
                                levels = levels(dd_cal[[fe_name]]))
}

struct_score <- predict_excluding_fe(fit, cell_rep)
cell_mean <- cell_rep %>%
  transmute(job_seniority, curr_size_bucket, raw_xbeta = struct_score) %>%
  left_join(cell_N, by = c("job_seniority", "curr_size_bucket")) %>%
  arrange(curr_size_bucket, job_seniority)

# With absorbed FEs, the common intercept is unidentified. For Figure S2 to
# show wage *levels* (rather than exp(0) = 1 in the reference cell), set ONE
# common intercept so the weighted mean structural score matches the weighted
# mean observed log wage. This does not reintroduce cell-specific FEs, and
# cancels out in all adjusted-promotion changes and binary comparisons.
plot_anchor <- weighted.mean(dd_cal$log_wage, dd_cal$w) -
  sum(cell_mean$raw_xbeta * cell_mean$sum_w) / sum(cell_mean$sum_w)
stopifnot(is.finite(plot_anchor))
logi("  -> Common log-wage level anchor for Figure S2: %.6f (cancels in job-to-job changes)", plot_anchor)

cell_mean <- cell_mean %>%
  transmute(job_seniority, curr_size_bucket,
            mean_pred_log_wage_exclFE = raw_xbeta + plot_anchor,
            N)

stopifnot(nrow(cell_mean) == nrow(cell_N),
          !anyDuplicated(cell_mean[c("job_seniority", "curr_size_bucket")]),
          all(is.finite(cell_mean$mean_pred_log_wage_exclFE)),
          all(!is.na(cell_mean$N)))
readr::write_csv(cell_mean, out_csv_cell)
logi("  [Saved] %s observed seniority x size cells -> %s", nrow(cell_mean), out_csv_cell)

# =========================
# Step 6: Save a sample of structurally predicted values for QA
# =========================
logi("[Step 6] Saving up to %s QA rows of structural predictions ...", Sys.getenv("STEP9_QA_ROWS","2000"))
set.seed(42)
idx <- sample.int(nrow(dd_cal), size = min(as.integer(Sys.getenv("STEP9_QA_ROWS","2000")), nrow(dd_cal)))
pred_sample <- dd_cal[idx, c("log_wage", "job_seniority", "curr_size_bucket", "entry_year")] %>%
  left_join(
    cell_mean %>% select(job_seniority, curr_size_bucket,
                         pred_log_wage_exclFE = mean_pred_log_wage_exclFE),
    by = c("job_seniority", "curr_size_bucket")
  ) %>%
  select(log_wage, pred_log_wage_exclFE, job_seniority, curr_size_bucket, entry_year) %>%
  mutate(entry_year = as.character(entry_year))
stopifnot(nrow(pred_sample) == length(idx), all(is.finite(pred_sample$pred_log_wage_exclFE)))
readr::write_csv(pred_sample, out_csv_pred)
logi("  [Saved] sample (exclude FE) -> %s", out_csv_pred)

# =========================
# Step 7: Write a small note so future-you remembers what this file means
# =========================
note_lines <- c(
  "Calibration method version: structural_FE_subtracted_common_anchor_v1",
  "This run produces a STRUCTURAL wage-space mapping by seniority x employer-size bucket.",
  "Same calibrated cell scores are used for Figure S2 and Table S10 adjusted outcomes.",
  "Calibration model is estimated with occupation, geographic labor-market, and year fixed effects,",
  "Score is X beta with a single common log-wage anchor for plotting absolute wage levels.",
  "The shared anchor equals weighted mean observed log wage minus weighted mean X beta,",
  "and cancels exactly in adjusted promotion/score changes.",
  paste0("Common log-wage anchor: ", format(plot_anchor, digits = 12)),
  "",
  paste0("Input parquet: ", parquet_in),
  paste0("Weights: ", w_file),
  paste0("Output cell mean (exclude FE): ", out_csv_cell),
  paste0("Output prediction sample (exclude FE): ", out_csv_pred),
  paste0("Saved fit: ", out_rds_fit),
  "",
  paste0("Detected true destination seniority column: ", sen_col)
)

writeLines(note_lines, con = out_txt_meta)
logi("  [Saved] metadata note -> %s", out_txt_meta)

logi("[Done] Outputs saved in: %s", out_dir)

# Small, all-cell algebra checks: full prediction - FE == X beta; common anchor.
mm <- model.matrix(~job_seniority+curr_size_bucket+job_seniority:curr_size_bucket,cell_rep)
stopifnot(all(names(coef(fit)) %in% colnames(mm)))
independent_xbeta <- as.numeric(mm[,names(coef(fit)),drop=FALSE] %*% coef(fit))
err_xbeta <- max(abs(independent_xbeta-struct_score))
alt_rep <- cell_rep
for(fe_name in c("role_k50","metro_area","entry_year")) {
  levels_by_n <- names(sort(table(dd_cal[[fe_name]]),decreasing=TRUE))
  alt_rep[[fe_name]] <- factor(rep(levels_by_n[min(2,length(levels_by_n))],nrow(alt_rep)),levels=levels(dd_cal[[fe_name]]))
}
err_FE_invariance <- max(abs(predict_excluding_fe(fit,alt_rep)-struct_score))
stopifnot(err_xbeta<1e-8,err_FE_invariance<1e-8)
raw_cells <- cell_rep %>% transmute(job_seniority,curr_size_bucket,raw_xbeta=struct_score)
anchor_check <- cell_mean %>% left_join(raw_cells,by=c("job_seniority","curr_size_bucket"))
stopifnot(max(abs(anchor_check$mean_pred_log_wage_exclFE-anchor_check$raw_xbeta-plot_anchor))<1e-10)
write_csv(anchor_check,file.path(out_dir,"structural_score_algebra_check.csv"))
jsonlite::write_json(list(status="PASS",n_weighted_input=n_before,n_calibration_complete=n_after,
 n_fit=nobs(fit),removed_by_estimator=n_after-nobs(fit),cells=nrow(cell_mean),sum_cell_N=sum(cell_mean$N),
 formula=paste(deparse(fml),collapse=" "),weights_source=w_file,seniority_source=sen_col,
 size_source="entity curr_size_bucket; no parent fallback",score_method="structural_FE_subtracted_common_anchor_v1",
 max_abs_error_Xbeta=err_xbeta,max_abs_error_FE_invariance=err_FE_invariance,common_anchor=plot_anchor,
 score_md5=unname(tools::md5sum(out_csv_cell)),warnings=fit$step9_warnings,absorbed=paste(fit$collin.var,collapse=";")),
 file.path(out_dir,"calibration_validation.json"),auto_unbox=TRUE,pretty=TRUE,digits=16)
step9_stage("calibration_complete",n=nobs(fit),cells=nrow(cell_mean))
