#!/usr/bin/env Rscript
suppressPackageStartupMessages({
  library(fixest)
  library(readr)
  library(dplyr)
  library(tidyr)
  library(stringr)
  library(tibble)
  library(DBI)
  library(duckdb)
})

cfg <- jsonlite::fromJSON(Sys.getenv("STEP10_CONFIG",unset="config/gelbach.json"))
source(file.path(cfg$root,"code/shared/supplement_runtime.R"))
Sys.setenv(STEP9_WEIGHTS=cfg$weights,STEP9_FAMILY="step10_gelbach",STEP9_AUDIT_DIR=file.path(cfg$out,"audit"),STEP9_STATUS=file.path(cfg$logs,"stage.json"))
reference_idx <- NULL; model_records <- list()
step10_feols <- function(fml,data,weights,vcov) {
  label <- if(length(model_records)==0) "reduced" else if(length(model_records)==1) "full" else paste0("aux_",as.character(fml[[2]]))
  step9_stage("gelbach_feols",model=label,n_complete=nrow(data))
  fit <- step9_fit(function() fixest::feols(fml,data=data,weights=weights,vcov=vcov,nthreads=6,mem.clean=TRUE))
  idx <- fixest::obs(fit)
  if(is.null(reference_idx)) reference_idx <<- idx else stopifnot(identical(idx,reference_idx))
  step9_record(fit,data,label,fml,paste(deparse(vcov),collapse=" "))
  if(length(fit$collin.var))stop("Absorbed treatment/control/channel; do not change specification")
  ct<-coeftable(fit);ci<-confint(fit,"eligible_sharp")
  model_records[[label]] <<- data.frame(model=label,outcome=as.character(fml[[2]]),coef=unname(coef(fit)["eligible_sharp"]),
    SE=ct["eligible_sharp","Std. Error"],p_t=ct["eligible_sharp","Pr(>|t|)"],
    ci_low=as.numeric(ci[1]),ci_high=as.numeric(ci[2]),N=nobs(fit),n_complete=nrow(data),
    n_treated=sum(data$eligible_sharp[idx]==1),n_control=sum(data$eligible_sharp[idx]==0),
    sum_w_treated=sum(data$w[idx][data$eligible_sharp[idx]==1]),sum_w_control=sum(data$w[idx][data$eligible_sharp[idx]==0]),
    n_metro=length(unique(data$prev_metro_area[idx])),n_year=length(unique(data$entry_year[idx])),
    formula=paste(deparse(fml),collapse=" "),weight_source=cfg$weights,cluster=paste(deparse(vcov),collapse=" "),
    warnings=fit$step9_warnings,absorbed=paste(fit$collin.var,collapse=";"))
  readr::write_csv(dplyr::bind_rows(model_records),file.path(cfg$out,"gelbach_model_audit.csv"))
  fit
}
set.seed(42)

# =========================
# Paths
# =========================
base_dir <- cfg$out
psm_dir  <- file.path(base_dir, "PSM_result")
prep_dir <- file.path(psm_dir, "PSM_data")
out_root <- file.path(base_dir, "PSM_effects")
dir.create(out_root, showWarnings = FALSE, recursive = TRUE)

# Main job-entry analysis input
parquet_in <- cfg$main

# metro × NAICS2 availability table
avail_parquet <- cfg$availability

# Directory for decomposition results
out_dir <- cfg$gelbach_out
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

# Decomposition tables
out_gelbach_raw  <- file.path(out_dir, "gelbach_decomp_US_occWageRankChange.csv")
out_gelbach_mech <- file.path(out_dir, "gelbach_mechanism_table_US_occWageRankChange.csv")

# =========================
# Step 1: DuckDB read + merge avail_remote_share
# =========================
cat("[Step 1] Reading base parquet via DuckDB & merging avail_remote_share ...\n")

need_vars <- c(
  "row_id",
  "eligible_sharp","f_prob","ethnicity_predicted","prev_role_k50","prev_seniority",
  "prev_wage","prev_pagerank_z","prev_parent_headcount",
  "curr_parent_headcount","curr_pagerank_z",
  "prev_naics2","prev_metro_area","entry_year","country","job_category",
  "entry_wage", 'role_k50',
  "log_wage_growth","time_to_hire_days","promotion_at_entry",
  "cross_metro_move"
)


# join keys for availability table
join_vars <- c("metro_area", "naics2", "entry_year")
all_vars  <- unique(c(need_vars, join_vars))

stopifnot(file.exists(parquet_in), file.exists(avail_parquet))

con <- dbConnect(duckdb::duckdb(), dbdir = ":memory:")
dbExecute(con, "SET threads=6")
dbExecute(con, "SET memory_limit='32GB'")
dbExecute(con,sprintf("SET temp_directory='%s'",cfg$temp_dir))
dbExecute(con,"SET max_temp_directory_size='200GB'")

col_list <- paste(sprintf("m.%s", all_vars), collapse = ", ")

qry <- sprintf("
  SELECT
    %s,
    a.avail_remote_share, w.w
  FROM read_parquet('%s') AS m
  INNER JOIN read_parquet('%s') w ON m.row_id=w.row_id
  LEFT JOIN read_parquet('%s') AS a
    ON  m.country    = a.country
    AND m.metro_area = a.metro_area
    AND m.naics2     = a.naics2
    AND CAST(m.entry_year AS INTEGER) = a.year
", col_list, parquet_in, cfg$weights, avail_parquet)

df0 <- dbGetQuery(con, qry)
cat("[Check] Does df0 contain entry_wage? ", "entry_wage" %in% names(df0), "\n")
if (!("entry_wage" %in% names(df0))) {
  cat("[Check] Columns containing 'wage':\n")
  print(grep("wage", names(df0), value = TRUE))
  stop("entry_wage not returned by DuckDB query — check need_vars/column name.")
}

dbDisconnect(con, shutdown = TRUE)

stopifnot(all(need_vars %in% names(df0)))
cat("  -> Loaded rows: ", nrow(df0), "\n")

# =========================
# Step 1b: build df_use (factors / helpers)
# =========================
cat("[Step 1b] Building df_use ...\n")

df_use <- df0 %>%
  mutate(
    # numeric helpers
    prev_seniority_num = suppressWarnings(as.integer(prev_seniority)),
    entry_year_int     = suppressWarnings(as.integer(entry_year)),

    # log(1+x) controls
    log_prev_wage = log1p(prev_wage),
    log_prev_parent_headcount = log1p(prev_parent_headcount),

    # FE factors (keep as in baseline)
    prev_seniority    = factor(prev_seniority,
                               levels = 1:7,
                               labels = c("1 Entry","2 Junior","3 Associate",
                                          "4 Manager","5 Director","6 Executive","7 SrExecutive"),
                               ordered = TRUE),
    prev_naics2       = factor(prev_naics2),
    ethnicity_predicted = factor(ethnicity_predicted),
    prev_role_k50     = factor(prev_role_k50),
    role_k50          = factor(role_k50),
    prev_metro_area   = factor(prev_metro_area),
    entry_year        = factor(entry_year)
  ) %>%
  droplevels()

cat("  -> df_use rows: ", nrow(df_use), "\n")

# =========================
# Step 2: read PSM weights (US overall only)
# =========================
cat("[Step 2] Reading PSM weights (US overall only) ...\n")
dd <- df_use
n_weight_joined <- nrow(dd)
stopifnot(n_weight_joined==cfg$expected_ipw_n)
stopifnot(!anyDuplicated(dd$row_id),all(is.finite(dd$w)),all(dd$w>0))
rm(df0,df_use);gc()

cat("  -> After joining weights (US): ", nrow(dd), " rows\n")

# =========================
# Gelbach setup
# =========================
CTRL_full    <- c("f_prob","log_prev_wage","prev_pagerank_z","log_prev_parent_headcount")

FE_terms     <- c("prev_seniority","ethnicity_predicted","prev_role_k50",
                  "prev_naics2","prev_metro_area","entry_year")
CLUSTER_full <- "~ prev_metro_area + entry_year"

has_variation <- function(x) {
  x <- x[is.finite(x) & !is.na(x)]
  if (length(x) < 2) return(FALSE)
  stats::var(x) > 0
}

# =========================
# Build occupation-year wage rank map (within entry_year_int)
# Use entry_wage from the job-entry table. Rank both K50 occupations
# using the same destination-year distribution of mean entry wages.
# =========================
cat("[Step 3] Constructing occupation-year wage ranks ...\n")

dd_rank_base <- dd %>%
  select(entry_wage, entry_year_int, role_k50, prev_role_k50) %>%
  filter(
    !is.na(entry_wage),
    !is.na(entry_year_int),
    !is.na(role_k50),
    !is.na(prev_role_k50),
    is.finite(entry_wage)
  )


if (nrow(dd_rank_base) < 100) {
  stop("Too few rows to construct occupation-year wage ranks (need non-missing entry_wage).")
}

occ_year_wage <- dd_rank_base %>%
  group_by(entry_year_int, role_k50) %>%
  summarise(mean_entry_wage = mean(entry_wage, na.rm = TRUE), .groups = "drop") %>%
  group_by(entry_year_int) %>%
  mutate(
    # higher mean wage -> higher rank
    occ_wage_rank = dense_rank(mean_entry_wage)
  ) %>%
  ungroup()

cat("  -> occ_year_wage rows: ", nrow(occ_year_wage), "\n")
readr::write_csv(occ_year_wage,file.path(cfg$out,"occupation_year_wage_rank.csv"))
rm(dd_rank_base);gc()

# =========================
# Step 4: Gelbach decomposition (U.S. overall):
# ΔOccWageRank = rank(entry_role, year) - rank(prev_role, same year)
# =========================
cat("[Step 4] Running Gelbach decomposition (US overall) ...\n")

dd_g <- dd %>%
  mutate(
    curr_parent_headcount_log = log(curr_parent_headcount + 1)
  )

# join rank for entry role (role_k50)
dd_g <- dd_g %>%
  left_join(
    occ_year_wage %>%
      select(entry_year_int, role_k50, occ_wage_rank) %>%
      rename(rank_entry_role = occ_wage_rank),
    by = c("entry_year_int","role_k50")
  )

# join rank for prev role (prev_role_k50)
dd_g <- dd_g %>%
  left_join(
    occ_year_wage %>%
      transmute(entry_year_int,
                prev_role_k50 = role_k50,
                rank_prev_role = occ_wage_rank),
    by = c("entry_year_int","prev_role_k50")
  ) %>%
  mutate(
    occ_wage_rank_change = rank_entry_role - rank_prev_role
  )

# Six channels measured on a common estimation sample
MECH <- c(
  "promotion_at_entry",
  "cross_metro_move",
  "curr_parent_headcount_log",
  "curr_pagerank_z",
  "avail_remote_share",
  "occ_wage_rank_change"
)

vars_needed <- c(
  "row_id", "log_wage_growth",
  "eligible_sharp",
  "w",
  CTRL_full,
  FE_terms,
  "promotion_at_entry",
  "cross_metro_move",
  "curr_parent_headcount",
  "curr_parent_headcount_log",
  "curr_pagerank_z",
  "avail_remote_share",
  "entry_year_int","role_k50","prev_role_k50",
  "rank_entry_role","rank_prev_role","occ_wage_rank_change"
)

dd_g <- dd_g %>%
  select(any_of(vars_needed)) %>%
  tidyr::drop_na()

cat("  -> After drop_na on required vars: ", nrow(dd_g), " rows\n")
if (nrow(dd_g) < 100 || length(unique(dd_g$eligible_sharp)) < 2) {
  stop("Insufficient data after cleaning (or no treated/control variation).")
}
if (!has_variation(dd_g$log_wage_growth)) {
  stop("log_wage_growth has no variation after cleaning.")
}

fe_part <- paste(FE_terms, collapse = " + ")

# ---------- Reduced model: tau0 ----------
fml_reduced <- as.formula(
  paste0("log_wage_growth ~ eligible_sharp + ",
         paste(CTRL_full, collapse = " + "),
         " | ", fe_part)
)

fit_reduced <- step10_feols(
  fml_reduced,
  data    = dd_g,
  weights = ~ w,
  vcov    = as.formula(CLUSTER_full)
)

tau0 <- unname(coef(fit_reduced)["eligible_sharp"])

# ---------- Full model: tau1 ----------
rhs_full <- paste(c("eligible_sharp", CTRL_full, MECH), collapse = " + ")
fml_full <- as.formula(paste0("log_wage_growth ~ ", rhs_full, " | ", fe_part))

fit_full <- step10_feols(
  fml_full,
  data    = dd_g,
  weights = ~ w,
  vcov    = as.formula(CLUSTER_full)
)

tau1 <- unname(coef(fit_full)["eligible_sharp"])
delta_total <- tau0 - tau1

cat("  tau0 (reduced) =", round(tau0, 5), "\n")
cat("  tau1 (full)    =", round(tau1, 5), "\n")
cat("  delta_total    =", round(delta_total, 5), "\n")

# ---------- decomposition ----------
gelbach_list <- list()

for (mk in MECH) {
  if (!mk %in% names(coef(fit_full))) {
    warning("  [Warn] mechanism ", mk, " not in full model, skip.")
    next
  }

  # beta_k: mechanism -> log_wage_growth (from full model)
  beta_k   <- unname(coef(fit_full)[mk])
  beta_se  <- sqrt(vcov(fit_full)[mk, mk])
  beta_t   <- beta_k / beta_se
  # Reporting only: use the formal fit's clustered t inference (US df=4).
  # These are coefficient p-values, never tests of the product beta_k*pi_k.
  beta_p   <- unname(coeftable(fit_full)[mk,"Pr(>|t|)"])

  # pi_k: eligible_sharp -> mechanism
  fml_mk <- as.formula(
    paste0(mk, " ~ eligible_sharp + ",
           paste(CTRL_full, collapse = " + "),
           " | ", fe_part)
  )

  fit_mk <- step10_feols(
    fml_mk,
    data    = dd_g,
    weights = ~ w,
    vcov    = as.formula(CLUSTER_full)
  )

  if (!"eligible_sharp" %in% names(coef(fit_mk))) {
    warning("  [Warn] eligible_sharp not in mechanism model for ", mk, ", skip.")
    next
  }

  pi_k   <- unname(coef(fit_mk)["eligible_sharp"])
  pi_se  <- sqrt(vcov(fit_mk)["eligible_sharp","eligible_sharp"])
  pi_t   <- pi_k / pi_se
  pi_p   <- unname(coeftable(fit_mk)["eligible_sharp","Pr(>|t|)"])

  delta_k <- beta_k * pi_k

  gelbach_list[[mk]] <- tibble(
    scope         = "US",
    mechanism     = mk,
    beta_k        = beta_k,
    beta_se       = beta_se,
    beta_p        = beta_p,
    pi_k          = pi_k,
    pi_se         = pi_se,
    pi_p          = pi_p,
    delta_k       = delta_k
  )
}

if (length(gelbach_list) == 0) stop("No valid mechanisms estimated.")

gelbach_df_raw <- bind_rows(gelbach_list) %>%
  mutate(
    delta_total    = delta_total,
    tau0           = tau0,
    tau1           = tau1,
    N              = nobs(fit_reduced),
    share_of_delta = ifelse(delta_total == 0, NA_real_, delta_k / delta_total),
    share_of_total = ifelse(tau0 == 0, NA_real_, delta_k / tau0)
  )

# Save the unrounded decomposition estimates.
readr::write_csv(gelbach_df_raw, out_gelbach_raw)
cat("  [Saved] raw Gelbach -> ", out_gelbach_raw, "\n")

gelbach_mech <- gelbach_df_raw %>%
  mutate(
    mechanism_clean = case_when(
      mechanism == "promotion_at_entry"        ~ "Promotion at Entry",
      mechanism == "cross_metro_move"          ~ "Cross-Metro Move",
      mechanism == "curr_parent_headcount_log" ~ "Firm Size (log headcount)",
      mechanism == "curr_pagerank_z"           ~ "Employer Prestige",
      mechanism == "avail_remote_share"        ~ "Available Remote Jobs (metro×industry)",
      mechanism == "occ_wage_rank_change"      ~ "Occupation Upgrading (ΔOccWageRank)",
      TRUE                                     ~ mechanism
    )
  ) %>%
  select(
    scope,
    mechanism      = mechanism_clean,
    beta_k, beta_se, beta_p,
    pi_k, pi_se, pi_p,
    delta_k, share_of_total
  )

# Save the labeled channel contributions.
readr::write_csv(gelbach_mech, out_gelbach_mech)
cat("  [Saved] mechanism table -> ", out_gelbach_mech, "\n")

cat("\n=== Mechanism table preview (top 20) ===\n")
print(head(gelbach_mech, 20))

cat("\n[Done] Gelbach decomposition (US overall) with occupation wage-rank change finished.\n")

# Exact common estimator members, algebraic accounting, and baseline relationship.
stopifnot(length(model_records)==8,nrow(gelbach_df_raw)==6,all(is.finite(gelbach_df_raw$delta_k)))
identity_error <- sum(gelbach_df_raw$delta_k)-(tau0-tau1)
stopifnot(abs(identity_error)<1e-6)
arrow::write_parquet(data.frame(row_id=dd_g$row_id[reference_idx]),file.path(cfg$data_version,"gelbach_effective_members.parquet"))
baseline<-readr::read_csv(cfg$baseline,show_col_types=FALSE)
baseline_N <- if("n" %in% names(baseline)) baseline$n else baseline$N
stopifnot(length(baseline_N)==1,is.finite(baseline_N))
comparison<-tibble(model=c("Step4 baseline original wage sample","Gelbach reduced common sample","Gelbach full common sample"),
 coef=c(baseline$coef_eligible,tau0,tau1),N=c(baseline_N,nobs(fit_reduced),nobs(fit_full)),
 role=c("reference only; not share denominator","share_of_total denominator","unexplained conditional remainder"))
readr::write_csv(comparison,file.path(cfg$out,"gelbach_vs_baseline.csv"))
jsonlite::write_json(list(status="PASS",N_weight_joined=n_weight_joined,N_complete=nrow(dd_g),N_effective=length(reference_idx),
 n_treated=sum(dd_g$eligible_sharp[reference_idx]==1),n_control=sum(dd_g$eligible_sharp[reference_idx]==0),
 n_models=length(model_records),n_channels=6,same_effective_members_all_models=TRUE,
 tau0=tau0,tau1=tau1,delta_total=tau0-tau1,sum_contributions=sum(gelbach_df_raw$delta_k),identity_error=identity_error,
 sum_share_of_total=sum(gelbach_df_raw$share_of_total),unexplained_share=tau1/tau0,
 share_of_total_denominator="tau0 on the SAME common mechanism sample, not full Step4 coefficient",
 share_of_delta_denominator="tau0 - tau1 on that same sample",
 coefficient_channel_p="Formal coeftable clustered t inference (US df=4) for beta/pi only; no product/contribution significance test, stars or causal mediation interpretation",
 occupation_rank="Unweighted mean entry_wage on weight-joinable sample with finite entry_wage and nonmissing current/previous K50/year; dense_rank by entry year; previous rank uses same entry-year map",
 baseline_weight_source=cfg$weights),file.path(cfg$out,"gelbach_validation.json"),auto_unbox=TRUE,pretty=TRUE,digits=16)
step9_stage("gelbach_complete",N=length(reference_idx),identity_error=identity_error)
