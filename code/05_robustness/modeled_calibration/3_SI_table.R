#!/usr/bin/env Rscript
suppressPackageStartupMessages({
  library(readr)
  library(dplyr)
  library(stringr)
  library(tibble)
  library(glue)
})

# =========================================================
# Paths
# =========================================================
cfg <- jsonlite::fromJSON(Sys.getenv("STEP9_CONFIG"))
base_dir <- cfg$baseline_results

# baseline main results folder
baseline_root <- file.path(base_dir, "PSM_effects")

# adjusted promotion results folder
adj_root <- cfg$adj_out
adj_model_dir <- file.path(adj_root, "modeling")
si_dir <- file.path(adj_root, "SI")
dir.create(si_dir, showWarnings = FALSE, recursive = TRUE)

# Inputs
f_baseline_promo <- file.path(baseline_root, "promotion_at_entry", "overall_US.csv")

f_adj_bin  <- file.path(adj_model_dir, "overall_US_adjusted_promotion_binary.csv")
f_adj_cont <- file.path(adj_model_dir, "overall_US_adjusted_promotion_continuous.csv")

# Output
out_tex <- file.path(si_dir, "SI_adjusted_promotion_overall_US.tex")

# =========================================================
# Helpers
# =========================================================
ts <- function() format(Sys.time(), "%Y-%m-%d %H:%M:%S")
logi <- function(...) { cat(sprintf("[%s] ", ts()), sprintf(...), "\n", sep = ""); flush.console() }

fmt_num <- function(x, digits = 4) {
  ifelse(is.na(x), "", formatC(x, format = "f", digits = digits))
}
cell_est <- function(est, stars) ifelse(is.na(est), "", paste0(fmt_num(est, 4), stars))
cell_se  <- function(se)         ifelse(is.na(se),  "", paste0("(", fmt_num(se, 4), ")"))
fmt_int  <- function(x)          ifelse(is.na(x),   "", format(as.integer(x), big.mark = ","))

# pick first existing column from candidates
pick_col <- function(nms, candidates) {
  hit <- candidates[candidates %in% nms]
  if (length(hit) == 0) return(NA_character_)
  hit[[1]]
}

# robust extractor for one-row result CSV
extract_one_row <- function(df, label, file_tag = "") {
  if (nrow(df) != 1L) {
    stop(sprintf("Expected one row for %s in %s, found %d", label, file_tag, nrow(df)))
  }

  nms <- names(df)

  col_coef  <- pick_col(nms, c("coef_eligible","coef_is_remote","estimate","coef","beta","att","treat_effect"))
  col_se    <- pick_col(nms, c("se_eligible","se_is_remote","std_error","se","stderr"))
  col_p     <- pick_col(nms, c("p_value","pval","p","p_eligible","p_is_remote"))
  col_star  <- pick_col(nms, c("p_stars","stars","sig","signif"))
  col_N     <- pick_col(nms, c("N","n","nobs","n_obs","obs"))
  col_ar2   <- pick_col(nms, c("adj_r2","ar2","r2_adj","adjr2","ar2_adj"))

  missing <- c(
    if (is.na(col_coef)) "coef",
    if (is.na(col_se))   "se",
    if (is.na(col_p))    "p_value",
    if (is.na(col_star)) "p_stars",
    if (is.na(col_N))    "N"
    # ar2 optional; we won't hard fail on it
  )
  missing <- missing[!is.na(missing)]
  if (length(missing) > 0) {
    stop(
      paste0(
        "Missing required fields in ", file_tag, ": {", paste(missing, collapse = ", "), "}\n",
        "Columns available are:\n",
        paste(nms, collapse = ", ")
      )
    )
  }

  p_raw <- as.numeric(df[[col_p]])
  if (!is.finite(p_raw) || p_raw < 0 || p_raw > 1) {
    stop("Invalid p value in ", file_tag)
  }
  expected <- if (p_raw < 0.001) "***" else if (p_raw < 0.01) "**" else if (p_raw < 0.05) "*" else ""
  supplied <- df[[col_star]][[1L]]
  # readr parses empty, unmarked cells as NA.
  supplied <- if (is.na(supplied)) "" else trimws(as.character(supplied))
  if (!identical(supplied, expected)) {
    stop("Significance mark disagrees with the p value in ", file_tag)
  }
  out <- tibble(
    outcome_label = label,
    coef  = as.numeric(df[[col_coef]]),
    se    = as.numeric(df[[col_se]]),
    p     = p_raw,
    stars = expected,
    N     = as.numeric(df[[col_N]]),
    ar2   = if (!is.na(col_ar2)) suppressWarnings(as.numeric(df[[col_ar2]])) else NA_real_
  )

  out
}

# =========================================================
# Step 1: Read inputs
# =========================================================
logi("[Step 1] Reading baseline + adjusted results ...")
stopifnot(file.exists(f_baseline_promo), file.exists(f_adj_bin), file.exists(f_adj_cont))

baseline_raw <- readr::read_csv(f_baseline_promo, show_col_types = FALSE)
adj_bin_raw  <- readr::read_csv(f_adj_bin,         show_col_types = FALSE)
adj_cont_raw <- readr::read_csv(f_adj_cont,        show_col_types = FALSE)

# =========================================================
# Step 2: Standardize 3 rows
# =========================================================
logi("[Step 2] Standardizing into 3-row SI table ...")

tb <- bind_rows(
  extract_one_row(baseline_raw, "Upward seniority move (raw indicator)", file_tag = f_baseline_promo),
  extract_one_row(adj_bin_raw,  "Adjusted upward seniority move (binary)",        file_tag = f_adj_bin),
  extract_one_row(adj_cont_raw, "Adjusted seniority change (continuous)",  file_tag = f_adj_cont)
) %>%
  mutate(
    est_cell = cell_est(coef, stars),
    se_cell  = cell_se(se),
    N_cell   = fmt_int(N)
  )

# =========================================================
# Step 3: Emit LaTeX
# Requires \usepackage{booktabs}
# =========================================================
logi("[Step 3] Writing LaTeX table ...")

latex <- c(
  "% Auto-generated by 3_SI_table.R",
  "% Requires: \\usepackage{booktabs}",
  "\\begin{table}[!htbp]",
  "\\centering",
  "\\caption{\\textbf{Robustness: employer-size-adjusted promotion measure based on calibrated wage space.}}",
  "\\label{tab:si-adjusted-promotion-us}",
  "\\small",
  "\\setlength{\\tabcolsep}{6pt}",
  "\\begin{tabular}{lccc}",
  "\\toprule",
  " & \\multicolumn{1}{c}{Estimate} & \\multicolumn{1}{c}{Std. error} & \\multicolumn{1}{c}{N} \\\\",
  "\\midrule"
)

for (i in seq_len(nrow(tb))) {
  latex <- c(latex, glue("{tb$outcome_label[i]} & {tb$est_cell[i]} & {tb$se_cell[i]} & {tb$N_cell[i]} \\\\"))
}
latex <- c(latex, "\\bottomrule")


notes <- paste0(
  "\\begin{flushleft}\\footnotesize\n",
  "\\textit{Notes:} ",
  "Each row reports the coefficient on \\textit{Remote-eligible} from a separate regression ",
  "estimated on the U.S. overall sample with the same inverse-probability weights used in the main analysis. ",
  "All specifications include controls for predicted female probability, log previous wage, previous employer centrality, ",
  "and log previous employer headcount. Fixed effects match the baseline specification, and standard errors are clustered ",
  "by metro area and entry year. The adjusted outcomes are derived from a calibration model that maps ",
  "(seniority $\\times$ employer-size bucket) into predicted log wage, excluding occupation, metro, and year ",
  "fixed-effect contributions when generating the wage-equivalent score (Supplementary Section~5). ",
  "Significance: $^{***}p<0.001$, $^{**}p<0.01$, $^{*}p<0.05$.\n",
  "\\end{flushleft}"
)

latex <- c(
  latex,
  "\\end{tabular}",
  notes,
  "\\end{table}"
)


writeLines(latex, out_tex)
logi("  [Saved] %s", out_tex)
logi("[Done]")
