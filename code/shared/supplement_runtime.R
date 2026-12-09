# Instrumentation only: caller formulas, filters, weights and SSC are unchanged.
suppressPackageStartupMessages({library(jsonlite);library(readr);library(fixest)})
setFixest_nthreads(6)
step9_fit <- function(fun) {
  warnings<-messages<-character()
  fit<-withCallingHandlers(fun(),warning=function(w) warnings<<-c(warnings,conditionMessage(w)),
    message=function(m) messages<<-c(messages,conditionMessage(m)))
  fit$step9_warnings<-paste(unique(warnings),collapse=" | ")
  fit$step9_messages<-paste(unique(messages),collapse=" | ");fit
}
step9_stage <- function(stage,...) {
  x<-c(list(stage=stage,stage_updated_at=format(Sys.time(),tz="UTC",usetz=TRUE)),list(...))
  cat(toJSON(x,auto_unbox=TRUE),"\n");flush.console()
  p<-Sys.getenv("STEP9_STATUS");if(nzchar(p)){write_json(x,paste0(p,".tmp"),auto_unbox=TRUE,pretty=TRUE);file.rename(paste0(p,".tmp"),p)}
}
step9_record <- function(fit,dd,outcome,fml,cluster,treat="eligible_sharp",weight="w",pair=NULL,users=NULL) {
  idx<-fixest::obs(fit);stopifnot(length(idx)==nobs(fit),!anyDuplicated(idx))
  x<-dd[[treat]][idx];w<-if(is.null(weight)) rep(1,length(idx)) else dd[[weight]][idx]
  y<-data.frame(family=Sys.getenv("STEP9_FAMILY"),outcome=outcome,n_complete=nrow(dd),n=nobs(fit),
    n_treated=sum(x==1),n_control=sum(x==0),removed=nrow(dd)-nobs(fit),
    weight_sum_treated=sum(w[x==1]),weight_sum_control=sum(w[x==0]),
    n_pairs=if(is.null(pair)) NA_integer_ else length(unique(dd[[pair]][idx])),
    n_users=if(is.null(users)) NA_integer_ else length(unique(users[idx])),
    n_metros=if("prev_metro_area"%in%names(dd)) length(unique(dd$prev_metro_area[idx])) else NA_integer_,
    n_years=if("entry_year"%in%names(dd)) length(unique(dd$entry_year[idx])) else NA_integer_,
    formula=paste(deparse(fml),collapse=" "),cluster=cluster,
    weight_source=if(is.null(weight)) "none: original unweighted matched pairs" else Sys.getenv("STEP9_WEIGHTS"),
    absorbed_terms=paste(fit$collin.var,collapse=";"),
    warnings=if(is.null(fit$step9_warnings)) "" else fit$step9_warnings,
    messages=if(is.null(fit$step9_messages)) "" else fit$step9_messages)
  stopifnot(y$n_treated+y$n_control==y$n)
  dir<-Sys.getenv("STEP9_AUDIT_DIR");dir.create(dir,recursive=TRUE,showWarnings=FALSE)
  p<-file.path(dir,paste0(Sys.getenv("STEP9_FAMILY"),"_models.csv"));exists<-file.exists(p)
  write_csv(y,p,append=exists,col_names=!exists)
  step9_stage("model_complete",outcome=outcome,n=nobs(fit))
  invisible(y)
}
