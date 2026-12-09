# Approved C1 extension of 5_1; no execution on source and no baseline refits.
suppressPackageStartupMessages({library(data.table)})
step5_cfg <- function() jsonlite::fromJSON(Sys.getenv("STEP5_CONFIG"), simplifyVector=TRUE)
step5_clean <- function(dd, outcome, ctrl, extra_FE=NULL) {
  needed <- unique(c("eligible_sharp","w",ctrl,"prev_seniority","ethnicity_predicted",
    "prev_role_k50","prev_naics2","prev_metro_area","entry_year",outcome,extra_FE))
  # Match original local drop_na; extra diagnostic fields never filter rows.
  dd[complete.cases(dd[, ..needed])]
}
step5_load_data <- function() {
  cfg<-step5_cfg();step4_stage("C1_read_narrow_input",branch=Sys.getenv("STEP5_BRANCH"))
  d<-as.data.table(arrow::read_parquet(cfg$input))
  stopifnot(nrow(d)==32248653L,!anyDuplicated(d$row_id),all(is.finite(d$w)),all(d$w>0))
  stopifnot(sum(d$eligible_sharp==1)==1043785L,sum(d$eligible_sharp==0)==31204868L)
  d[,`:=`(log_prev_wag=log1p(prev_wage),log_prev_parent_headcount=log1p(prev_parent_headcount),
    delta_log_size=log1p(curr_parent_headcount)-log1p(prev_parent_headcount),
    delta_centrality=curr_pagerank_z-prev_pagerank_z)]
  d[,prev_seniority:=factor(prev_seniority,levels=1:7,labels=c("1 Entry","2 Junior","3 Associate",
    "4 Manager","5 Director","6 Executive","7 SrExecutive"),ordered=TRUE)]
  for(v in c("prev_naics2","naics2","ethnicity_predicted","prev_role_k50","prev_metro_area","entry_year"))
    set(d,j=v,value=factor(d[[v]]))
  d
}
step5_sample <- function(d,fml) {
  # Preprocessing only: same fixest NA/singleton rules, no coefficient solve.
  step4_stage("C1_sample_preprocess_only",n=nrow(d))
  e<-fixest::feols(fml,data=d,weights=~w,vcov=as.formula(CLUSTER_full),
    only.env=TRUE,mem.clean=TRUE,nthreads=6)
  z<-get("res",e);class(z)<-"fixest";idx<-fixest::obs(z)
  stopifnot(length(idx)==get("nobs",e),!anyDuplicated(idx))
  rm(e,z);gc();idx
}
step5_run_model_once <- function(dd,outcome,ctrl,drop_FE=NULL,log_headcount=FALSE,
                                extra_FE=NULL,keep_vars=NULL,demeaned=FALSE) {
  d<-step5_clean(dd,outcome,ctrl,extra_FE)
  stopifnot(nrow(d)>1L,length(unique(d$eligible_sharp))==2L)
  fit<-step4_fit(build_formula(outcome,ctrl,drop_FE,log_headcount,extra_FE),d,
    weights=~w,vcov=as.formula(CLUSTER_full),demeaned=demeaned)
  s<-step4_summary(fit);s$p_stars<-ifelse(s$p_value<.001,"***",ifelse(s$p_value<.01,"**",ifelse(s$p_value<.05,"*","")))
  if(s$status!="estimated") stop("Treatment absorbed: pause for scientific review")
  idx<-fixest::obs(fit)
  list(summary=s,fit=fit,data=d,idx=idx,
    rows=d$row_id[idx],extra=if(length(keep_vars)) d[idx,..keep_vars] else NULL)
}
step5_signature <- function(d) {
  # Order is canonical row_id order from the shared input; no floating rounding.
  hash<-function(x) {
    tmp<-step5_cfg()$temp;if(is.null(tmp))tmp<-tempdir()
    p<-tempfile("step5_fingerprint_",tmpdir=tmp);on.exit(unlink(p))
    con<-file(p,"wb");serialize(x,con,version=3);close(con)
    z<-system2("sha256sum",shQuote(p),stdout=TRUE);stopifnot(is.null(attr(z,"status")))
    strsplit(z," ",fixed=TRUE)[[1]][1]
  }
  list(row_id_sha256=hash(d$row_id),weights_sha256=hash(d$w))
}
step5_counts <- function(d) {
  firms<-d[!is.na(rcid),.(n=.N,t=sum(eligible_sharp==1L),c=sum(eligible_sharp==0L)),by=rcid]
  w<-d$w;g<-d$eligible_sharp
  data.frame(n=nrow(d),n_treated=sum(g==1L),n_control=sum(g==0L),
    n_firms=nrow(firms),n_firms_both=sum(firms$t>0L&firms$c>0L),
    missing_rcid=sum(is.na(d$rcid)),ESS=sum(w)^2/sum(w*w),
    ESS_treated=sum(w[g==1])^2/sum(w[g==1]^2),ESS_control=sum(w[g==0])^2/sum(w[g==0]^2))
}
step5_identification <- function(fit,d) {
  x<-fit$X_demeaned;stopifnot(nrow(x)==nrow(d),"eligible_sharp"%in%colnames(x))
  x<-x[,colnames(x)%in%names(coef(fit)),drop=FALSE]
  j<-match("eligible_sharp",colnames(x));other<-setdiff(seq_len(ncol(x)),j)
  gram<-matrix(0,length(other),length(other));rhs<-numeric(length(other))
  # Weighted FWL projection of FE-demeaned treatment on the original controls.
  for(a in seq.int(1L,nrow(x),by=250000L)) {
    ii<-a:min(a+249999L,nrow(x));z<-x[ii,other,drop=FALSE];w<-d$w[ii]
    gram<-gram+crossprod(z,z*w);rhs<-rhs+as.vector(crossprod(z,x[ii,j]*w))
  }
  scale<-sqrt(diag(gram));stopifnot(all(scale>0))
  b<-as.vector(qr.solve(gram/outer(scale,scale),rhs/scale,tol=1e-12))/scale
  sse<-fe_ss<-0;nonzero<-0L;max_abs<-0
  for(a in seq.int(1L,nrow(x),by=250000L)) {
    ii<-a:min(a+249999L,nrow(x));t<-x[ii,j];v<-t-as.vector(x[ii,other,drop=FALSE]%*%b);w<-d$w[ii]
    sse<-sse+sum(w*v*v);fe_ss<-fe_ss+sum(w*t*t);nonzero<-nonzero+sum(abs(v)>1e-10);max_abs<-max(max_abs,abs(v))
  }
  raw_ss<-sum(d$w*(d$eligible_sharp-weighted.mean(d$eligible_sharp,d$w))^2)
  z<-data.frame(treatment_FE_weighted_SS=fe_ss,treatment_after_FE_controls_weighted_SS=sse,
    residual_variance=sse/sum(d$w),residual_to_raw_SS=sse/raw_ss,
    residual_nonzero_n_tol_1e10=nonzero,residual_max_abs=max_abs,
    diagnostic="weighted FWL using saved model X_demeaned; no extra regression or PS")
  if(!is.finite(sse)||sse<=.Machine$double.eps*raw_ss||nonzero==0L)
    stop("Insufficient residual treatment identification: pause without changing specification")
  z
}
step5_write <- function(x,name) {
  cfg<-step5_cfg();p<-file.path(cfg$out,name);dir.create(dirname(p),recursive=TRUE,showWarnings=FALSE)
  if(file.exists(p)) stop(paste("Do not overwrite",p))
  readr::write_csv(x,p);invisible(x)
}
step5_member <- function(d,name) {
  cfg<-step5_cfg();p<-file.path(cfg$members,paste0(name,".parquet"))
  stopifnot(!file.exists(p));arrow::write_parquet(d[,.(row_id,w)],p)
  p
}
step5_record <- function(z,branch,spec,outcome,input_n,member,ident=NULL) {
  actual<-z$data[z$idx];s<-cbind(data.frame(branch=branch,spec=spec,outcome=outcome),as.data.frame(z$summary))
  counts<-step5_counts(actual);s<-cbind(s,counts[,setdiff(names(counts),names(s)),drop=FALSE])
  sig<-step5_signature(actual)
  s$input_n<-input_n;s$member_path<-member;s$row_id_sha256<-sig$row_id_sha256;s$weights_sha256<-sig$weights_sha256
  s$weights_source<-step5_cfg()$weights;s$formula<-paste(deparse(z$fit$fml_all$linear),collapse=" ")
  s$FE<-paste(z$fit$fixef_vars,collapse=" + ");s$cluster<-CLUSTER_full
  s$fit_iterations<-paste(z$fit$iterations,collapse=";")
  s$coefficients_reused<-FALSE
  if(!is.null(ident))s<-cbind(s,ident)
  step5_write(s,paste0(branch,"/",outcome,"_",spec,".csv"))
  ct<-as.data.frame(fixest::coeftable(z$fit));ct$term<-rownames(ct)
  step5_write(ct,paste0(branch,"/",outcome,"_",spec,"_all_coefficients.csv"))
  s
}
step5_baseline <- function(d,outcome,spec="M1_baseline",branch="5A") {
  cfg<-step5_cfg();b<-as.data.frame(readr::read_csv(cfg$baseline,show_col_types=FALSE))
  b<-b[b$outcome==outcome,,drop=FALSE];stopifnot(nrow(b)==1L,nrow(d)==b$n,
    sum(d$eligible_sharp==1)==b$n_treated,sum(d$eligible_sharp==0)==b$n_control)
  b$branch<-branch;b$spec<-spec;b$coefficients_reused<-TRUE
  counts<-step5_counts(d);b<-cbind(b,counts[,setdiff(names(counts),names(b)),drop=FALSE])
  sig<-step5_signature(d);b$row_id_sha256<-sig$row_id_sha256;b$weights_sha256<-sig$weights_sha256
  b$weights_source<-cfg$weights;b$source<-cfg$baseline_source
  step5_write(b,paste0(branch,"/",outcome,"_",spec,".csv"));b
}
step5_5a <- function(d,outcome) {
  step4_context("US","5A",outcome);clean<-step5_clean(d,outcome,CTRL_full)
  base<-step5_sample(clean,build_formula(outcome,CTRL_full))
  step5_baseline(clean[base],outcome)
  both<-clean[!is.na(rcid),.(both=any(eligible_sharp==0)&any(eligible_sharp==1)),by=rcid][both==TRUE,rcid]
  candidate<-clean[!is.na(rcid)&rcid%in%both];rm(clean);gc()
  step4_context("US","5A_M3_firm_FE",outcome)
  m3<-run_model_once(candidate,outcome,CTRL_full,extra_FE="rcid",keep_vars=c("row_id","rcid"),demeaned=TRUE)
  actual<-m3$data[m3$idx];member<-step5_member(actual,paste0("5A_",outcome,"_common"))
  i3<-step5_identification(m3$fit,actual)
  s3<-step5_record(m3,"5A","M3_firm_FE",outcome,nrow(candidate),member,i3)
  rm(m3);gc()
  step4_context("US","5A_M2_restricted",outcome)
  m2<-run_model_once(actual,outcome,CTRL_full,keep_vars=c("row_id","rcid"),demeaned=TRUE)
  stopifnot(identical(m2$rows,actual$row_id),identical(m2$data$w[m2$idx],actual$w))
  i2<-step5_identification(m2$fit,actual)
  s2<-step5_record(m2,"5A","M2_restricted",outcome,nrow(candidate),member,i2)
  stopifnot(s2$row_id_sha256==s3$row_id_sha256,s2$weights_sha256==s3$weights_sha256)
  step5_write(data.frame(outcome=outcome,outcome_complete_n=nrow(d)-sum(!complete.cases(d[,unique(c(outcome,CTRL_full)),with=FALSE])),
    candidate_both_treatment_firms=length(both),candidate_n=nrow(candidate),
    candidate_treated=sum(candidate$eligible_sharp==1),candidate_control=sum(candidate$eligible_sharp==0),
    final_common_n=nrow(actual),removed_by_M3_FE=nrow(candidate)-nrow(actual),
    M2_M3_exact_rows_and_weights=TRUE),paste0("5A/",outcome,"_sample_flow.csv"))
  rm(m2,candidate,actual);gc()
}
step5_5b <- function(d,outcome) {
  logsize<-outcome=="curr_parent_headcount";step4_context("US","5B_sample",outcome)
  clean<-step5_clean(d,outcome,CTRL_full);ib<-step5_sample(clean,build_formula(outcome,CTRL_full,log_headcount=logsize))
  base<-clean[ib];rm(clean);gc()
  # The accepted M1 is reused only after its exact estimator rules/counts agree.
  step5_baseline(base,outcome,"M1_baseline","5B")
  stopifnot(!anyNA(base$naics2))
  step4_context("US","5B_destination_NAICS2",outcome)
  z<-run_model_once(base,outcome,CTRL_full,log_headcount=logsize,extra_FE="naics2",keep_vars="row_id")
  actual<-z$data[z$idx];member<-step5_member(actual,paste0("5B_",outcome,"_common"))
  step5_record(z,"5B","destination_NAICS2",outcome,nrow(base),member)
  if(!identical(z$rows,base$row_id)) {
    rm(z);gc();step4_context("US","5B_baseline_common",outcome)
    zz<-run_model_once(actual,outcome,CTRL_full,log_headcount=logsize,keep_vars="row_id")
    stopifnot(identical(zz$rows,actual$row_id))
    step5_record(zz,"5B","baseline_common",outcome,nrow(actual),member)
  } else {
    # Same actual sample signature: no baseline model rerun.
    step5_baseline(actual,outcome,"baseline_common_reused","5B")
  }
  step5_write(data.frame(outcome=outcome,baseline_actual_n=nrow(base),destination_actual_n=nrow(actual),
    destination_missing=sum(is.na(base$naics2)),extra_FE_removed=nrow(base)-nrow(actual),
    common_actual_rows_verified=TRUE),paste0("5B/",outcome,"_sample_flow.csv"))
}
step5_5c <- function(d,outcome) {
  size<-outcome=="delta_log_size";reference<-if(size) "curr_parent_headcount" else "curr_pagerank_z"
  step4_context("US","5C_changes",outcome)
  ctrl<-setdiff(CTRL_full,if(size) "log_prev_parent_headcount" else "prev_pagerank_z")
  base<-step5_clean(d,reference,CTRL_full);ix<-step5_sample(base,build_formula(reference,CTRL_full,log_headcount=size))
  ref<-base[ix];step5_baseline(ref,reference,"reference_level_baseline","5C")
  # No relaxation of IPW entrance even though one outcome-specific control is removed.
  candidate<-if(size) d[!is.na(size_pair_observed)&size_pair_observed==TRUE] else d
  candidate<-step5_clean(candidate,outcome,ctrl)
  stopifnot(all(is.finite(candidate[[outcome]])))
  cover<-rbindlist(lapply(0:1,function(g) {
    allg<-d[eligible_sharp==g];valid<-candidate[eligible_sharp==g];rg<-ref[eligible_sharp==g]
    data.table(outcome=outcome,eligible_sharp=g,IPW_n=nrow(allg),reference_model_n=nrow(rg),
      valid_n=nrow(valid),coverage_of_IPW=nrow(valid)/nrow(allg),
      reference_rows_valid=sum(rg$row_id%in%valid$row_id),
      coverage_of_reference=sum(rg$row_id%in%valid$row_id)/nrow(rg))
  }))
  step5_write(cover,paste0("5C/",outcome,"_coverage.csv"))
  step4_context("US",paste0("5C_",outcome),outcome)
  z<-run_model_once(candidate,outcome,ctrl,keep_vars="row_id");actual<-z$data[z$idx]
  member<-step5_member(actual,paste0("5C_",outcome))
  step5_record(z,"5C","change_without_corresponding_previous_control",outcome,nrow(candidate),member)
  descriptive<-function(x,pop) rbindlist(lapply(0:1,function(g) {
    dd<-x[eligible_sharp==g];v<-dd[[outcome]];w<-dd$w
    data.table(outcome=outcome,population=pop,eligible_sharp=g,n=length(v),mean=mean(v),median=median(v),
      negative_share=mean(v<0),positive_share=mean(v>0),zero_share=mean(v==0),
      ATT_weighted_mean=sum(w*v)/sum(w),ATT_weighted_negative_share=sum(w*(v<0))/sum(w))
  }))
  step5_write(rbind(descriptive(candidate,"valid_IPW_before_FE_singletons"),descriptive(actual,"actual_change_regression")),
    paste0("5C/",outcome,"_descriptives.csv"))
}
step5_main <- function(d) {
  cfg<-step5_cfg();branch<-Sys.getenv("STEP5_BRANCH");stopifnot(branch%in%c("5A","5B","5C"))
  outcomes<-switch(branch,`5A`=c("log_wage_growth","promotion_at_entry"),
    `5B`=c("log_wage_growth","promotion_at_entry","curr_pagerank_z","curr_parent_headcount","cross_metro_move"),
    `5C`=c("delta_log_size","delta_centrality"))
  for(outcome in outcomes) {
    step4_stage("C1_outcome_start",branch=branch,outcome=outcome)
    switch(branch,`5A`=step5_5a(d,outcome),`5B`=step5_5b(d,outcome),`5C`=step5_5c(d,outcome));gc()
  }
  jsonlite::write_json(list(status="models_completed_requires_independent_validation",branch=branch,
    Phase_C_C1_only=TRUE,next_step_started=FALSE),file.path(cfg$out,paste0(branch,"_completion.json")),auto_unbox=TRUE,pretty=TRUE)
}
