# Previous comparison definition, parsed by the M0--M3 sensitivity consumer only.
build_formula <- function(outcome, log_headcount = FALSE) {
  fe_terms <- c(
    "prev_seniority",
    "ethnicity_predicted",
    "prev_naics2",
    "prev_metro_area",
    "role_k50^entry_year"
  )

  lhs <- outcome
  if (log_headcount) lhs <- "log(curr_parent_headcount + 1)"

  as.formula(paste0(
    lhs, " ~ eligible_sharp + ", paste(CTRL_full, collapse = " + "),
    " | ", paste(fe_terms, collapse = " + ")
  ))
}
