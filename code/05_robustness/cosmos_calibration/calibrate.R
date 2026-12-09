#!/usr/bin/env Rscript
args <- commandArgs(TRUE);cfg <- jsonlite::fromJSON(args[1]);out <- cfg$out
source(file.path(cfg$root,'code/05_robustness/cosmos_calibration/calibration_functions.R'))
setFixest_nthreads(6)
stage <- function(name,...) {
 z<-c(list(stage=name,updated_at=format(Sys.time(),tz='UTC',usetz=TRUE)),list(...))
 p<-file.path(cfg$logs,'stage.json');write_json(z,paste0(p,'.tmp'),auto_unbox=TRUE,pretty=TRUE);file.rename(paste0(p,'.tmp'),p)
}
stage('loading_compact_calibration')
cat('Reading compact sufficient statistics\n');flush.console()
d <- normalize_calibration(as.data.frame(arrow::read_parquet(file.path(out,'calibration_input.parquet'))))
stopifnot(!anyNA(d),all(d$n_ads>0),all(is.finite(d$mean_log_salary)))
warn <- msgs <- character()
stage('calibration_feols',physical_cells=nrow(d),n_ads=sum(d$n_ads))
fit <- withCallingHandlers(fit_calibration(d),warning=function(x)warn<<-c(warn,conditionMessage(x)),message=function(x)msgs<<-c(msgs,conditionMessage(x)))
stopifnot(nobs(fit)==nrow(d))
stage('extracting_56_structural_scores')
s <- extract_scores(fit,d)
fwrite(s$scores,file.path(out,'posted_structural_scores.csv'))
fwrite(data.frame(term=names(coef(fit)),estimate=unname(coef(fit))),file.path(out,'calibration_coefficients.csv'))
# No serialized fit environment or fitted employee data.
saveRDS(list(coefficients=coef(fit),fixed_effects=fixef(fit),anchor=s$anchor,
 factor_levels=lapply(d[,.(seniority,size_bucket,role_k50,metro_area,year)],levels),
 contrasts=list(seniority=contrasts(d$seniority),size_bucket=contrasts(d$size_bucket))),file.path(out,'compact_calibration_parameters.rds'))
meta <- list(status='PASS',method='posted_ad_equal_frequency_structural_FE_subtracted_common_anchor_v1',
 formula=paste(deparse(formula(fit)),collapse=' '),frequency_weight='n_ads',fixef_rm='none',
 input_physical_cells=nrow(d),fit_physical_cells=nobs(fit),n_ads=sum(d$n_ads),
 n_scores=nrow(s$scores),n_structural_coefficients=length(coef(fit)),
 common_anchor=s$anchor,max_error_Xbeta=s$algebra_error,max_error_FE_invariance=s$invariant_error,
 max_error_anchor_cancellation=max(abs((s$scores$posted_score-s$scores$posted_score[1])-(s$scores$raw_score-s$scores$raw_score[1]))),
 score_md5=unname(tools::md5sum(file.path(out,'posted_structural_scores.csv'))),
 warnings=unique(warn),messages=unique(msgs),absorbed=fit$collin.var,
 calibration_inference='Calibration aggregate-cell SE/N not used as ad-level inference; only point-estimated structural score used downstream')
write_json(meta,file.path(out,'calibration_validation.json'),pretty=TRUE,auto_unbox=TRUE,digits=16)
cat(toJSON(meta,auto_unbox=TRUE),'\n')

stage('calibration_complete',n_scores=56,n_ads=sum(d$n_ads))
