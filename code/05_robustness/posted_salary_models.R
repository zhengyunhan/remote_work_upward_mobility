#!/usr/bin/env Rscript
# Overall and destination-Engineer posted-salary models using baseline ATT weights.
suppressPackageStartupMessages({library(arrow);library(dplyr);library(tidyr);library(readr);library(fixest);library(jsonlite)})
args <- commandArgs(trailingOnly=TRUE)
if (length(args)!=2L || args[1]!="--config") stop("Use --config <posted-salary JSON>")
cfg <- jsonlite::fromJSON(args[2],simplifyVector=TRUE)
if (!cfg$scope %in% c("overall","engineer")) stop("Unknown posted-salary scope")
engineer <- identical(cfg$scope,"engineer")
if (engineer && (!identical(cfg$specification,"engineer_posted_salary") || !isTRUE(cfg$enable_engineer)))
  stop("Engineer requires the engineer_posted_salary specification and isolated configuration")
root <- cfg$root
Sys.setenv(PROJECT_ROOT=root,STEP4_WEIGHTS=cfg$weights,STEP4_AUDIT_DIR=cfg$audit_dir,
           STEP4_FAMILY=paste0("posted_salary_",cfg$scope),STEP4_STATUS_FILE=file.path(cfg$run_dir,"model_stage.json"),
           STEP4_GROUP_BALANCE="1")
source(file.path(root,"code/shared/model_runtime.R"))
out <- cfg$results_dir
dir.create(out,recursive=TRUE,showWarnings=FALSE)
result_path <- file.path(out,if (engineer) "engineer_US.csv" else "overall_US.csv")
if (file.exists(result_path)) stop("Existing result: explicit recovery required")
step4_context("US",if (engineer) "Engineer" else "overall","log_posted_salary")
step4_stage("read_narrow_input")
dd <- arrow::read_parquet(cfg$model_input)
if (engineer) {
  stopifnot("job_category" %in% names(dd))
  dd <- dd %>% filter(job_category=="Engineer")
  stopifnot(nrow(dd)>0L,all(dd$job_category=="Engineer"))
}
stopifnot(!anyDuplicated(dd$row_id),all(dd$eligible_sharp %in% c(0,1)),all(is.finite(dd$w)),all(dd$w>0))
dd <- dd %>% mutate(log_prev_wag=log1p(prev_wage),
  log_prev_parent_headcount=log1p(prev_parent_headcount),
  prev_seniority=factor(prev_seniority,levels=1:7,
    labels=c("1 Entry","2 Junior","3 Associate","4 Manager","5 Director","6 Executive","7 SrExecutive"),ordered=TRUE),
  ethnicity_predicted=factor(ethnicity_predicted),prev_role_k50=factor(prev_role_k50),
  prev_naics2=factor(prev_naics2),prev_metro_area=factor(prev_metro_area),entry_year=factor(entry_year)) %>% droplevels()
CTRL_full <- c("f_prob","log_prev_wag","prev_pagerank_z","log_prev_parent_headcount")
CLUSTER_full <- "~ prev_metro_area + entry_year"
p_stars <- function(p) ifelse(is.na(p),"",ifelse(p<.001,"***",ifelse(p<.01,"**",ifelse(p<.05,"*",""))))
has_variation <- function(x) {x<-x[is.finite(x)&!is.na(x)];length(x)>1 && var(x)>0}
build_formula <- function(outcome,rhs_ctrl,drop_FE=NULL,log_headcount=FALSE) {
  stopifnot(is.null(drop_FE),!log_headcount,identical(outcome,"log_posted_salary"))
  as.formula(paste0(outcome," ~ eligible_sharp + ",paste(rhs_ctrl,collapse=" + "),
    " | prev_seniority + ethnicity_predicted + prev_role_k50 + prev_naics2 + prev_metro_area + entry_year"))
}
# Shared wrapper preserves original outcome-specific NA handling, FE solver and VCOV.
z <- step4_run_model(dd,"log_posted_salary",CTRL_full,return_fit=TRUE)
if (is.null(z$fit) || z$summary$status!="estimated") stop("Posted-salary model not estimable")
write_csv(z$summary,result_path)
ct <- coeftable(z$fit);ci <- confint(z$fit,level=.95)
write_csv(tibble(term=rownames(ct),estimate=ct[,1],std_error=ct[,2],p_value=ct[,4],
                 ci_low_95=ci[,1],ci_high_95=ci[,2]),file.path(out,"all_coefficients_US.csv"))
needed <- unique(c("eligible_sharp","w",CTRL_full,"prev_seniority","ethnicity_predicted","prev_role_k50","prev_naics2","prev_metro_area","entry_year","log_posted_salary"))
keep <- complete.cases(dd[,needed]); clean_ids <- dd$row_id[keep];used <- fixest::obs(z$fit)
if (engineer) {
  if (file.exists(cfg$used_row_ids)) stop("Refusing to overwrite actual model members")
  arrow::write_parquet(data.frame(row_id=clean_ids[used]),cfg$used_row_ids)
}
write_json(list(input_n=nrow(dd),complete_case_n=sum(keep),actual_n=length(used),
  used_row_id_sum=sum(as.numeric(clean_ids[used])),used_row_id_min=min(clean_ids[used]),used_row_id_max=max(clean_ids[used]),
  weights_source=cfg$weights,scope=cfg$scope,outcome="destination log posted salary; not individual wage growth"),
  file.path(out,"model_input_record.json"),auto_unbox=TRUE,pretty=TRUE,digits=16)
step4_stage(paste0(cfg$scope,"_posted_salary_complete"),n=z$summary$n)
