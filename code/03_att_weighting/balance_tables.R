#!/usr/bin/env Rscript
suppressPackageStartupMessages({
  library(readr)
  library(dplyr)
  library(tidyr)
  library(stringr)
  library(knitr)
})

# ----------------------------
# Progress helpers
# ----------------------------
ts <- function() format(Sys.time(), "%Y-%m-%d %H:%M:%S")
logi <- function(...) {
  cat(sprintf("[%s] ", ts()), sprintf(...), "\n", sep = "")
  flush.console()
}
tic <- function() proc.time()[["elapsed"]]
toc <- function(t0) proc.time()[["elapsed"]] - t0

# =========================================================
# SETTINGS (cobalt-aligned)
# =========================================================
SMD_DENOM <- "treated"   # match cobalt s.d.denom="treated" (ATT-friendly)
BINARY_STD <- TRUE       # match cobalt binary="std"
ASD_THRESH <- 0.10

# =========================================================
# INPUTS
# =========================================================
out_dir <- Sys.getenv("IPW_OUT_DIR", "./outputs/PSM_result")
prep_dir <- file.path(out_dir, "PSM_data")
in_rds   <- file.path(prep_dir, "d0_US_clean.rds")

logi("Loading RDS: %s", in_rds)
stopifnot(file.exists(in_rds))
t0 <- tic()
d0 <- readRDS(in_rds)
logi("Loaded d0: n=%s cols=%s (%.1fs)", nrow(d0), ncol(d0), toc(t0))

# Step 3 closeout can verify the RDS against the narrow Step 4 input while
# reusing this already-loaded sample. This does not change table calculations.
weights_check <- Sys.getenv("IPW_VALIDATE_WEIGHTS")
if (nzchar(weights_check)) {
  w_check <- arrow::read_parquet(weights_check, col_select = c("row_id", "w", "ps"))
  stopifnot(!anyNA(d0$row_id), !anyDuplicated(d0$row_id),
            identical(d0$row_id, w_check$row_id),
            identical(d0$w, w_check$w), identical(d0$ps, w_check$ps))
  jsonlite::write_json(list(n = nrow(d0), unique_row_id = TRUE,
                           weights_and_ps_identical = TRUE,
                           ordered_seniority = is.ordered(d0$prev_seniority)),
                       file.path(out_dir, "first_stage/rds_validation.json"),
                       auto_unbox = TRUE, pretty = TRUE)
  rm(w_check); gc(verbose = FALSE)
}

# =========================================================
# REQUIRED VARS
# =========================================================
must_have <- c("eligible_sharp","w",
               "f_prob","prev_pagerank_z",
               "ethnicity_predicted","prev_role_k50","prev_seniority","prev_naics2","entry_year")
miss0 <- setdiff(must_have, names(d0))
if (length(miss0) > 0) stop("Missing columns in d0: ", paste(miss0, collapse=", "))

use_log_wage <- "log_prev_wage" %in% names(d0)
use_log_head <- "log_prev_parent_headcount" %in% names(d0)

if (!use_log_wage && !"prev_wage" %in% names(d0)) stop("Need prev_wage or log_prev_wage in d0.")
if (!use_log_head && !"prev_parent_headcount" %in% names(d0)) stop("Need prev_parent_headcount or log_prev_parent_headcount in d0.")

# ensure factors
d0 <- d0 %>%
  mutate(
    ethnicity_predicted = as.factor(ethnicity_predicted),
    prev_role_k50       = as.factor(prev_role_k50),
    prev_seniority      = as.factor(prev_seniority),
    prev_naics2         = as.factor(prev_naics2),
    entry_year          = as.factor(entry_year)
  )

# =========================================================
# Choose covariates to show
# =========================================================
wage_var <- if (use_log_wage) "log_prev_wage" else "prev_wage"
head_var <- if (use_log_head) "log_prev_parent_headcount" else "prev_parent_headcount"

cont_vars <- c("f_prob", wage_var, "prev_pagerank_z", head_var)

cat_vars <- c(
  "ethnicity_predicted",
  "prev_role_k50",     # compute ASD for all levels; display Top-K ∪ Top-M
  "prev_seniority",
  "prev_naics2",
  "entry_year"
)

pretty_base <- function(x) {
  x <- gsub("^f_prob$",                    "Female (prob.)",                       x)
  x <- gsub("^prev_wage$",                 "Previous wage (raw)",                  x)
  x <- gsub("^log_prev_wage$",             "Log(1 + previous wage)",               x)
  x <- gsub("^prev_pagerank_z$",           "Previous employer prestige",           x)
  x <- gsub("^prev_parent_headcount$",     "Previous employer headcount (raw)",    x)
  x <- gsub("^log_prev_parent_headcount$", "Log(1 + previous employer headcount)", x)

  x <- gsub("^ethnicity_predicted$",       "Ethnicity",                            x)
  x <- gsub("^prev_role_k50$",             "Previous role (K50)",                  x)
  x <- gsub("^prev_seniority$",            "Previous seniority",                   x)
  x <- gsub("^prev_naics2$",               "Previous industry (NAICS-2)",           x)
  x <- gsub("^entry_year$",                "Entry year",                           x)
  x
}

# =========================================================
# Helpers: weighted mean/sd
# =========================================================
w_mean <- function(x, w) {
  ok <- is.finite(x) & is.finite(w)
  if (!any(ok)) return(NA_real_)
  sum(w[ok] * x[ok]) / sum(w[ok])
}
w_var <- function(x, w) {
  ok <- is.finite(x) & is.finite(w)
  if (!any(ok)) return(NA_real_)
  mu <- sum(w[ok] * x[ok]) / sum(w[ok])
  sum(w[ok] * (x[ok] - mu)^2) / sum(w[ok])
}
w_sd <- function(x, w) sqrt(w_var(x, w))

# =========================================================
# cobalt-aligned denominators (FIXED, from UNWEIGHTED sample)
#   - s.d.denom = "treated": denom uses SD in treated group (UNWEIGHTED)
#   - For binary: SD = sqrt(p*(1-p)) in treated group (UNWEIGHTED)
# =========================================================
denom_cont_unw <- function(x, g) {
  x <- as.numeric(x); g <- as.integer(g)
  x1 <- x[g == 1]
  s1 <- sd(x1, na.rm = TRUE)
  if (!is.finite(s1) || s1 == 0) return(NA_real_)
  s1
}

denom_bin_unw <- function(z, g) {
  z <- as.numeric(z); g <- as.integer(g)
  p1 <- mean(z[g == 1], na.rm = TRUE)
  denom <- sqrt(p1 * (1 - p1))
  if (!is.finite(denom) || denom == 0) return(NA_real_)
  denom
}

# =========================================================
# ASD/SMD (cobalt-aligned):
#   - Numerator uses unweighted or weighted means/proportions
#   - Denominator FIXED from UNWEIGHTED treated SD
# =========================================================
asd_cont_fixed <- function(x, g, w = NULL, denom_unw) {
  x <- as.numeric(x); g <- as.integer(g)
  if (!is.finite(denom_unw) || denom_unw == 0) return(NA_real_)

  if (is.null(w)) {
    m1 <- mean(x[g==1], na.rm=TRUE)
    m0 <- mean(x[g==0], na.rm=TRUE)
  } else {
    w <- as.numeric(w)
    m1 <- w_mean(x[g==1], w[g==1])
    m0 <- w_mean(x[g==0], w[g==0])
  }
  abs(m1 - m0) / denom_unw
}

asd_bin_fixed <- function(z, g, w = NULL, denom_unw) {
  z <- as.numeric(z); g <- as.integer(g)
  if (!is.finite(denom_unw) || denom_unw == 0) return(NA_real_)

  if (is.null(w)) {
    p1 <- mean(z[g==1], na.rm=TRUE)
    p0 <- mean(z[g==0], na.rm=TRUE)
  } else {
    w <- as.numeric(w)
    p1 <- w_mean(z[g==1], w[g==1])
    p0 <- w_mean(z[g==0], w[g==0])
  }
  abs(p1 - p0) / denom_unw
}

# =========================================================
# Formatters
# =========================================================
fmt_mean_sd <- function(m, s, digits=2) {
  if (!is.finite(m) || !is.finite(s)) return("")
  paste0(formatC(m, digits=digits, format="f"),
         " (", formatC(s, digits=digits, format="f"), ")")
}
fmt_n_pct <- function(n_show, pct, digits=2) {
  if (!is.finite(n_show) || !is.finite(pct)) return("")
  paste0(formatC(round(n_show), format="d"),
         " (", formatC(100*pct, digits=digits, format="f"), "\\%)")
}
fmt_num <- function(x, digits=4) ifelse(is.na(x), "", formatC(x, digits=digits, format="f"))

# =========================================================
# Build baseline table
# =========================================================
make_baseline <- function(df, cont_vars, cat_vars,
                          scheme=c("unweighted","weighted"),
                          level_report_every = 25,
                          asd_digits = 4,
                          role_topK = 12,
                          role_topM_asd = 8) {

  scheme <- match.arg(scheme)
  g <- as.integer(df$eligible_sharp)

  # weights for TABLE VALUES (means, SDs, counts, %)
  if (scheme == "unweighted") {
    w_tbl <- rep(1, nrow(df))
    w_asd <- NULL
    title_suffix <- "Unweighted"
  } else {
    w_tbl <- as.numeric(df$w)
    w_asd <- as.numeric(df$w)
    title_suffix <- "Weighted (IPW)"
  }

  # Header N: ALWAYS raw #observations
  N_t <- sum(g == 1, na.rm = TRUE)
  N_c <- sum(g == 0, na.rm = TRUE)

  logi("Start make_baseline(%s): raw Nt=%d raw Nc=%d", title_suffix, N_t, N_c)
  t_all <- tic()

  rows <- list()
  idx <- 0

  # ---- continuous ----
  logi("  Continuous vars: %s", paste(cont_vars, collapse=", "))
  for (v in cont_vars) {
    t_v <- tic()
    x <- df[[v]]

    # Table values use scheme weights
    m_t <- w_mean(x[g==1], w_tbl[g==1]); s_t <- w_sd(x[g==1], w_tbl[g==1])
    m_c <- w_mean(x[g==0], w_tbl[g==0]); s_c <- w_sd(x[g==0], w_tbl[g==0])

    # Denominator fixed from UNWEIGHTED treated SD
    denom_unw <- denom_cont_unw(x, g)

    # ASD uses fixed denom; numerator depends on scheme
    asd <- asd_cont_fixed(x, g, w = w_asd, denom_unw = denom_unw)

    idx <- idx + 1
    rows[[idx]] <- tibble(
      covariate = pretty_base(v),
      level     = "",
      treated   = fmt_mean_sd(m_t, s_t, digits=2),
      control   = fmt_mean_sd(m_c, s_c, digits=2),
      asd       = fmt_num(asd, digits=asd_digits)
    )
    logi("    done %s (%.2fs)", v, toc(t_v))
  }

  # pick display levels for prev_role_k50 (Top-K freq + Top-M UNWEIGHTED ASD)
  pick_key_levels_for_display <- function(x_factor, g, K = 12, M = 8) {
    x <- as.factor(x_factor)
    levs <- levels(x)
    if (length(levs) == 0) return(character(0))

    # raw frequency (unweighted)
    freq <- sapply(levs, function(lv) sum(x == lv, na.rm = TRUE))

    # UNWEIGHTED ASD for each level dummy, denom fixed as UNWEIGHTED treated SD (binary)
    asd_unw <- sapply(levs, function(lv) {
      z <- as.numeric(x == lv)
      denom_unw <- denom_bin_unw(z, g)
      asd_bin_fixed(z, g, w = NULL, denom_unw = denom_unw)
    })

    top_freq <- levs[order(freq, decreasing = TRUE)][seq_len(min(K, length(levs)))]
    top_asd  <- levs[order(asd_unw, decreasing = TRUE)][seq_len(min(M, length(levs)))]

    key <- unique(c(top_freq, top_asd))
    key <- key[order(freq[key], decreasing = TRUE)]
    key
  }

  # ---- categorical ----
  logi("  Categorical blocks: %s", paste(cat_vars, collapse=", "))
  for (v in cat_vars) {
    t_blk <- tic()
    x <- as.factor(df[[v]])
    levs_all <- levels(x)
    logi("    block %s: %d levels", v, length(levs_all))

    # header row
    idx <- idx + 1
    rows[[idx]] <- tibble(
      covariate = paste0(pretty_base(v), ", no. (\\%)"),
      level     = "",
      treated   = "",
      control   = "",
      asd       = ""
    )

    # denominators for percentages depend on scheme weights
    denom_t <- sum(w_tbl[g==1], na.rm=TRUE)
    denom_c <- sum(w_tbl[g==0], na.rm=TRUE)

    # prev_role_k50: display subset only
    if (v == "prev_role_k50") {
      key_levels <- pick_key_levels_for_display(x, g, K = role_topK, M = role_topM_asd)
      logi("      prev_role_k50: displaying %d levels (Top-%d freq ∪ Top-%d ASD); others omitted",
           length(key_levels), role_topK, role_topM_asd)

      for (j in seq_along(key_levels)) {
        lv <- key_levels[j]
        z <- as.numeric(x == lv)

        # counts shown in table:
        n_t_show <- if (scheme=="unweighted") sum(z[g==1], na.rm=TRUE) else sum(w_tbl[g==1] * z[g==1], na.rm=TRUE)
        n_c_show <- if (scheme=="unweighted") sum(z[g==0], na.rm=TRUE) else sum(w_tbl[g==0] * z[g==0], na.rm=TRUE)

        p_t <- ifelse(denom_t > 0, n_t_show / denom_t, NA_real_)
        p_c <- ifelse(denom_c > 0, n_c_show / denom_c, NA_real_)

        # ASD fixed denom from UNWEIGHTED treated SD (binary)
        denom_unw <- denom_bin_unw(z, g)
        asd <- asd_bin_fixed(z, g, w = w_asd, denom_unw = denom_unw)

        idx <- idx + 1
        rows[[idx]] <- tibble(
          covariate = "  ",
          level     = as.character(lv),
          treated   = fmt_n_pct(n_t_show, p_t, digits=2),
          control   = fmt_n_pct(n_c_show, p_c, digits=2),
          asd       = fmt_num(asd, digits=asd_digits)
        )

        if (j %% level_report_every == 0 || j == length(key_levels)) {
          logi("      prev_role_k50: %d/%d displayed levels done", j, length(key_levels))
        }
      }

      logi("    done block %s (%.2fs)", v, toc(t_blk))
      next
    }

    # default: show all levels
    for (j in seq_along(levs_all)) {
      lv <- levs_all[j]
      z <- as.numeric(x == lv)

      n_t_show <- if (scheme=="unweighted") sum(z[g==1], na.rm=TRUE) else sum(w_tbl[g==1] * z[g==1], na.rm=TRUE)
      n_c_show <- if (scheme=="unweighted") sum(z[g==0], na.rm=TRUE) else sum(w_tbl[g==0] * z[g==0], na.rm=TRUE)

      p_t <- ifelse(denom_t > 0, n_t_show / denom_t, NA_real_)
      p_c <- ifelse(denom_c > 0, n_c_show / denom_c, NA_real_)

      denom_unw <- denom_bin_unw(z, g)
      asd <- asd_bin_fixed(z, g, w = w_asd, denom_unw = denom_unw)

      idx <- idx + 1
      rows[[idx]] <- tibble(
        covariate = "  ",
        level     = as.character(lv),
        treated   = fmt_n_pct(n_t_show, p_t, digits=2),
        control   = fmt_n_pct(n_c_show, p_c, digits=2),
        asd       = fmt_num(asd, digits=asd_digits)
      )

      if (j %% level_report_every == 0 || j == length(levs_all)) {
        logi("      %s: %d/%d levels done", v, j, length(levs_all))
      }
    }

    logi("    done block %s (%.2fs)", v, toc(t_blk))
  }

  tab <- bind_rows(rows)

  # quick balance check (ignore header rows where asd=="")
  asd_num <- suppressWarnings(as.numeric(tab$asd))
  max_asd <- max(asd_num, na.rm = TRUE)
  all_ok  <- is.finite(max_asd) && max_asd <= ASD_THRESH
  logi("Finish make_baseline(%s): rows=%d max|ASD|=%.4f all<=%.2f=%s (%.1fs)",
       title_suffix, nrow(tab), max_asd, ASD_THRESH, all_ok, toc(t_all))

  list(table = tab, N_t = N_t, N_c = N_c, title_suffix = title_suffix,
       max_abs_asd = max_asd, all_balanced = all_ok)
}

# =========================================================
# OUTPUT PATHS
# =========================================================
dir.create(file.path(out_dir, "first_stage"), recursive=TRUE, showWarnings=FALSE)

out_csv_unw <- file.path(out_dir, "first_stage", "baseline_table_US_unweighted.csv")
out_tex_unw <- file.path(out_dir, "first_stage", "baseline_table_US_unweighted.tex")

out_csv_w   <- file.path(out_dir, "first_stage", "baseline_table_US_weighted.csv")
out_tex_w   <- file.path(out_dir, "first_stage", "baseline_table_US_weighted.tex")

out_note    <- file.path(out_dir, "first_stage", "baseline_table_US_balance_note.txt")

# =========================================================
# RUN + SAVE
# =========================================================
logi("=== BUILD UNWEIGHTED TABLE ===")
res_unw <- make_baseline(d0, cont_vars, cat_vars,
                         scheme="unweighted",
                         level_report_every=25,
                         asd_digits=4,
                         role_topK=12,
                         role_topM_asd=8)

logi("=== BUILD WEIGHTED TABLE ===")
res_w <- make_baseline(d0, cont_vars, cat_vars,
                       scheme="weighted",
                       level_report_every=25,
                       asd_digits=4,
                       role_topK=12,
                       role_topM_asd=8)

write_csv(res_unw$table, out_csv_unw)
write_csv(res_w$table,   out_csv_w)
logi("Wrote CSVs:\n  %s\n  %s", out_csv_unw, out_csv_w)

# =========================================================
# LaTeX export (remove \addlinespace aggressively)
# =========================================================
strip_addlinespace <- function(tex) {
  tex <- gsub("\\\\addlinespace\\s*\n", "", tex)
  tex <- gsub("\\\\addlinespace", "", tex)
  tex
}

write_baseline_tex <- function(res, out_tex) {
  tab <- res$table %>%
    mutate(Characteristics = ifelse(level=="", covariate, paste0("\\hspace{3mm}", level))) %>%
    select(Characteristics, treated, control, asd)

  colnames(tab) <- c(
    "Baseline characteristics",
    sprintf("Treated\\\\(N=%s)", formatC(res$N_t, format="d")),
    sprintf("Control\\\\(N=%s)", formatC(res$N_c, format="d")),
    "Absolute standardized\\\\difference"
  )

  role_note <- paste0(
    "ASDs are computed to match cobalt (stats=mean.diffs, abs=TRUE, s.d.denom=",
    SMD_DENOM, ", binary=std). For prev\\_role\\_k50, ASDs are computed for each role level as a binary indicator, ",
    "but we display only a compact set of levels: the 12 most frequent roles and the 8 roles with the largest ",
    "unweighted ASDs (union of the two sets). Remaining role levels are omitted for readability."
  )

  caption_txt <- sprintf(
    "Baseline characteristics and covariate balance (%s). Continuous variables are reported as mean (SD); categorical variables as count (\\%%). Absolute standardized differences (ASD; standardized mean differences) are shown for each row. In the weighted table, all entries are computed using IPW weights (including categorical counts and percentages), while the column-header N reports the raw number of observations. %s",
    res$title_suffix,
    role_note
  )

  label_txt <- ifelse(grepl("Weighted", res$title_suffix),
                      "tab:baseline_weighted",
                      "tab:baseline_unweighted")

  t0 <- tic()
  tex0 <- knitr::kable(
    tab,
    format    = "latex",
    booktabs  = TRUE,
    longtable = TRUE,
    caption   = caption_txt,
    label     = label_txt,
    align     = c("l","r","r","r"),
    escape    = FALSE
  )

  tex0 <- strip_addlinespace(tex0)
  tex1 <- paste0("{\\footnotesize\n", tex0, "\n}\n")
  cat(tex1, file=out_tex)
  logi("Wrote LaTeX: %s (%.2fs)", out_tex, toc(t0))
}

write_baseline_tex(res_unw, out_tex_unw)
write_baseline_tex(res_w,   out_tex_w)

# short note for SI methods/diagnostics
note_lines <- c(
  sprintf("Balance metric: ASD (standardized mean difference) aligned with cobalt."),
  sprintf("Settings: stats=mean.diffs, abs=TRUE, s.d.denom=%s, binary=std.", SMD_DENOM),
  sprintf("Threshold: max|ASD| <= %.2f.", ASD_THRESH),
  sprintf("Unweighted: max|ASD| = %.4f", res_unw$max_abs_asd),
  sprintf("Weighted:   max|ASD| = %.4f ; all balanced = %s", res_w$max_abs_asd, res_w$all_balanced)
)
writeLines(note_lines, out_note)
logi("Wrote note: %s", out_note)

logi("DONE.\n- %s\n- %s\n- %s\n- %s\n- %s",
     out_csv_unw, out_tex_unw, out_csv_w, out_tex_w, out_note)
