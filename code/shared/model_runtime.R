# Shared Step 4 instrumentation. Scientific formulas and filters stay in callers.
suppressPackageStartupMessages({library(jsonlite); library(dplyr); library(readr); library(fixest)})
setFixest_nthreads(6)
.step4 <- new.env(parent = emptyenv())
.step4$scope <- "US"; .step4$spec <- "overall"; .step4$outcome <- "unknown"
.step4$balance_done <- character()
step4_context <- function(scope, spec, outcome) {
  .step4$scope <- scope; .step4$spec <- spec; .step4$outcome <- outcome
}
step4_stage <- function(stage, ...) {
  z <- c(list(stage = stage, stage_updated_at = format(Sys.time(), tz = "UTC", usetz = TRUE),
              scope = .step4$scope, spec = .step4$spec, outcome = .step4$outcome), list(...))
  cat(sprintf("[%s] %s | %s | %s | %s\n", z$stage_updated_at, stage, z$scope, z$spec, z$outcome))
  flush.console()
  path <- Sys.getenv("STEP4_STATUS_FILE")
  if (nzchar(path)) {
    write_json(z, paste0(path, ".tmp"), auto_unbox = TRUE, pretty = TRUE)
    if (!file.rename(paste0(path, ".tmp"), path)) stop("Cannot publish Step4 stage")
  }
}
step4_audit <- function(x, suffix = "models") {
  dir <- Sys.getenv("STEP4_AUDIT_DIR")
  if (!nzchar(dir)) return(invisible(x))
  dir.create(dir, recursive = TRUE, showWarnings = FALSE)
  file <- file.path(dir, paste0(Sys.getenv("STEP4_FAMILY", "models"), "_", suffix, ".csv"))
  exists <- file.exists(file)
  write_csv(x, file, append = exists, col_names = !exists)
  invisible(x)
}
step4_balance <- function(data) {
  if (Sys.getenv("STEP4_GROUP_BALANCE") != "1") return(invisible(NULL))
  key <- paste(.step4$scope, .step4$spec, sep = "::")
  if (key %in% .step4$balance_done) return(invisible(NULL))
  .step4$balance_done <- c(.step4$balance_done, key)
  step4_stage("group_balance")
  it <- which(data$eligible_sharp == 1); ic <- which(data$eligible_sharp == 0)
  if (!length(it) || !length(ic)) return(invisible(NULL))
  wt <- data$w[it]; wc <- data$w[ic]
  cont <- intersect(c("f_prob", "log_prev_wag", "log_prev_wage", "prev_pagerank_z", "log_prev_parent_headcount"), names(data))
  cats <- intersect(c("ethnicity_predicted", "prev_role_k50", "prev_seniority", "prev_naics2", "entry_year"), names(data))
  one <- function(term, denom, a, b, aw, bw, type) {
    # Fixed unweighted-treated SD, as in original S1/cobalt settings.
    # Zero treated SD: identical constants have undefined SMD. Weighted sums
    # can differ by rounding alone; retain Inf for a substantive difference.
    smd <- function(delta) if (is.finite(denom) && denom > 0) abs(delta)/denom else if (abs(delta) <= 1e-12) NA_real_ else Inf
    tibble(scope = .step4$scope, spec = .step4$spec, covariate = term, type = type,
           n_treated = length(it), n_control = length(ic), treated_sd_unweighted = denom,
           mean_treated_un = a, mean_control_un = b, mean_treated_w = aw, mean_control_w = bw,
           Diff.Un = smd(a-b), Diff.Adj = smd(aw-bw))
  }
  result <- list()
  for (v in cont) {
    t <- as.numeric(data[[v]][it]); c <- as.numeric(data[[v]][ic])
    stopifnot(all(is.finite(t)), all(is.finite(c)))
    result[[length(result)+1L]] <- one(v, sd(t), mean(t), mean(c),
                                      sum(t*wt)/sum(wt), sum(c*wc)/sum(wc), "Contin.")
  }
  for (v in cats) {
    x <- as.factor(data[[v]]); lev <- levels(x); k <- length(lev)
    xt <- as.integer(x[it]); xc <- as.integer(x[ic]); stopifnot(!anyNA(xt), !anyNA(xc))
    pt <- tabulate(xt, k)/length(it); pc <- tabulate(xc, k)/length(ic)
    weighted <- function(w, idx) {
      out <- numeric(k); z <- rowsum(w, idx, reorder = FALSE)
      out[as.integer(rownames(z))] <- z[,1L]/sum(w); out
    }
    pwt <- weighted(wt, xt); pwc <- weighted(wc, xc)
    for (j in seq_len(k)) result[[length(result)+1L]] <- one(paste0(v, "_", lev[j]),
      sqrt(pt[j]*(1-pt[j])), pt[j], pc[j], pwt[j], pwc[j], "Binary")
  }
  tab <- bind_rows(result)
  step4_audit(tab, "group_balance")
  invisible(tab)
}
step4_fit <- function(fml, data, weights = ~w, vcov, demeaned = FALSE) {
  step4_stage("feols", n_complete_case = nrow(data))
  warnings <- character(); messages <- character()
  fit <- withCallingHandlers(
    fixest::feols(fml, data = data, weights = weights, vcov = vcov, mem.clean = TRUE, nthreads = 6,
                  demeaned = demeaned),
    warning = function(w) warnings <<- c(warnings, conditionMessage(w)),
    message = function(m) messages <<- c(messages, conditionMessage(m)))
  idx <- fixest::obs(fit)
  stopifnot(length(idx) == nobs(fit), !anyDuplicated(idx), all(idx >= 1 & idx <= nrow(data)))
  g <- data$eligible_sharp[idx]
  meta <- tibble(scope = .step4$scope, spec = .step4$spec, outcome = .step4$outcome,
    n_complete_case = nrow(data), n = as.numeric(nobs(fit)),
    n_treated = sum(g == 1), n_control = sum(g == 0),
    n_removed_by_estimator = nrow(data)-nobs(fit),
    n_metro_clusters = n_distinct(data$prev_metro_area[idx]),
    n_year_clusters = n_distinct(data$entry_year[idx]),
    weight_sum_treated = sum(data$w[idx][g == 1]), weight_sum_control = sum(data$w[idx][g == 0]),
    formula = paste(deparse(fml), collapse = " "), cluster = paste(deparse(vcov), collapse = " "),
    absorbed_terms = paste(fit$collin.var, collapse = ";"),
    demeaning_iterations = paste(fit$iterations, collapse = ";"),
    warnings = paste(unique(warnings), collapse = " | "), messages = paste(unique(messages), collapse = " | "),
    weights_source = Sys.getenv("STEP4_WEIGHTS", "./work/derived/weights_US.parquet"))
  stopifnot(meta$n_treated + meta$n_control == meta$n)
  fit$step4_info <- meta
  step4_audit(meta)
  step4_stage("model_complete", n = meta$n, treated = meta$n_treated, control = meta$n_control)
  fit
}
step4_summary <- function(fit, term = "eligible_sharp") {
  ct <- fixest::coeftable(fit); meta <- fit$step4_info
  base <- tibble(status = "estimated", coef_eligible = NA_real_, se_eligible = NA_real_,
    ci_low_95 = NA_real_, ci_high_95 = NA_real_, p_value = NA_real_, p_stars = "",
    adj_r2 = as.numeric(fitstat(fit, "ar2")), n = as.numeric(nobs(fit)))
  if (!term %in% rownames(ct)) base$status <- "treatment_absorbed" else {
    ci <- stats::confint(fit, parm = term, level = .95)
    base$coef_eligible <- as.numeric(ct[term,"Estimate"]); base$se_eligible <- as.numeric(ct[term,"Std. Error"])
    base$p_value <- as.numeric(ct[term,"Pr(>|t|)"])
    base$ci_low_95 <- as.numeric(ci[1,1]); base$ci_high_95 <- as.numeric(ci[1,2])
    base$p_stars <- p_stars(base$p_value)
  }
  bind_cols(base, meta %>% select(n_complete_case,n_treated,n_control,n_removed_by_estimator,n_metro_clusters,n_year_clusters,warnings,absorbed_terms))
}
step4_run_model <- function(dd, outcome, rhs_ctrl, drop_FE = NULL, is_binary = FALSE,
                            log_headcount = FALSE, return_fit = FALSE) {
  step4_balance(dd)
  out_var <- if (log_headcount) "curr_parent_headcount" else outcome
  needed <- unique(c("eligible_sharp","w",rhs_ctrl,"prev_seniority","ethnicity_predicted",
                     "prev_role_k50","prev_naics2","prev_metro_area","entry_year",out_var))
  clean <- dd %>% select(all_of(needed)) %>% tidyr::drop_na()
  y <- if (log_headcount) log(clean$curr_parent_headcount+1) else clean[[outcome]]
  status <- if (nrow(clean)<2 || n_distinct(clean$eligible_sharp)<2) "insufficient_treatment" else
    if (outcome == "promotion_at_entry" && startsWith(.step4$spec,"seniority_7 ")) "N/A_ceiling" else
    if (!has_variation(y)) "zero_outcome_variation" else "estimated"
  if (status != "estimated") {
    z <- tibble(status=status,coef_eligible=NA_real_,se_eligible=NA_real_,ci_low_95=NA_real_,ci_high_95=NA_real_,
      p_value=NA_real_,p_stars="",adj_r2=NA_real_,n=NA_real_,n_complete_case=nrow(clean),
      n_treated=NA_real_,n_control=NA_real_,n_treated_complete=sum(clean$eligible_sharp==1),
      n_control_complete=sum(clean$eligible_sharp==0),n_removed_by_estimator=NA_real_,
      n_metro_clusters=NA_real_,n_year_clusters=NA_real_,warnings="",absorbed_terms="")
    step4_audit(bind_cols(tibble(scope=.step4$scope,spec=.step4$spec,outcome=outcome),z),"skipped")
    return(if (return_fit) list(summary=z,fit=NULL) else z)
  }
  fit <- step4_fit(build_formula(outcome,rhs_ctrl,drop_FE,log_headcount), clean,
                    weights=~w, vcov=as.formula(CLUSTER_full))
  z <- step4_summary(fit)
  if (return_fit) list(summary=z,fit=fit) else z
}
