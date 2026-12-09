#!/usr/bin/env Rscript
# Independent covariance sensitivity: no changes to formal model consumers.
suppressPackageStartupMessages({library(fixest);library(data.table);library(arrow);library(jsonlite)})
SSC <- function() ssc(K.adj=TRUE,K.fixef="nonnested",K.exact=FALSE,G.adj=TRUE,G.df="min",t.df="min")
controls <- c("f_prob","log_prev_wag","prev_pagerank_z","log_prev_parent_headcount")
fes <- c("prev_seniority","ethnicity_predicted","prev_role_k50","prev_naics2","prev_metro_area","entry_year")
formula_for <- function(outcome,spec) as.formula(paste(outcome,"~ eligible_sharp +",paste(controls,collapse=" + "),"|",
 paste(c(fes,if(spec=="destination_NAICS2") "naics2" else if(spec=="destination_firm_FE") "rcid"),collapse=" + ")))
stage <- function(label,...) {
  z<-c(list(stage=label,stage_updated_at=format(Sys.time(),tz="UTC",usetz=TRUE)),list(...))
  cat(toJSON(z,auto_unbox=TRUE),"\n");flush.console()
  p<-Sys.getenv("INFERENCE_STAGE");if(nzchar(p)){write_json(z,paste0(p,".tmp"),auto_unbox=TRUE,pretty=TRUE);stopifnot(file.rename(paste0(p,".tmp"),p))}
}
write_csv <- function(x,p) {dir.create(dirname(p),recursive=TRUE,showWarnings=FALSE);fwrite(x,p,na="NA")}
hash_vector <- function(x,tmp) {
  p<-tempfile("fingerprint_",tmpdir=tmp);on.exit(unlink(p));con<-file(p,"wb");serialize(x,con,version=3);close(con)
  strsplit(system2("sha256sum",shQuote(p),stdout=TRUE)," ",fixed=TRUE)[[1]][1]
}
infer <- function(fit,actual,out,tag,fixture=FALSE,original=actual) {
  j<-match("eligible_sharp",names(coef(fit)));stopifnot(!is.na(j),!is.null(fit$scores))
  bread<-fit$cov.iid/fit$sigma2
  influence<-as.vector(fit$scores%*%bread[,j])
  period<-list(year=as.integer(as.character(actual$entry_year)),quarter=actual$time_quarter,month=actual$time_month)
  area<-as.integer(factor(as.character(actual$prev_metro_area)));ga<-uniqueN(area)
  original_period<-list(year=as.integer(as.character(original$entry_year)),quarter=original$time_quarter,month=original$time_month)
  ag<-rowsum(influence,area,reorder=FALSE)[,1];area_meat<-sum(ag^2)
  specs<-c("area_year","area_quarter","area_month","DK_month_L12")
  result<-list();covdiag<-list()
  monthly<-rowsum(influence,actual$time_month,reorder=TRUE)
  stopifnot(identical(as.integer(rownames(monthly)),1:60))
  ht<-as.vector(monthly)
  # HAC of the national monthly score includes all within/cross-area score pairs.
  dk_raw<-sum(ht^2)+2*sum(vapply(1:12,function(l)(1-l/13)*sum(ht[(l+1):60]*ht[1:(60-l)]),numeric(1)))
  for(type in specs) {
    stage("covariance",model=tag,method=type,n=nobs(fit))
    if(type=="DK_month_L12") {
      request<-vcov_DK(time="time_month",lag=12,vcov_fix=FALSE)
      request_fixed<-vcov_DK(time="time_month",lag=12,vcov_fix=TRUE)
      time<-actual$time_month;raw_meat<-dk_raw;intersection_meat<-time_meat<-NA_real_;gt<-uniqueN(time)
    } else {
      unit<-sub("area_","",type);time<-period[[unit]];gt<-uniqueN(time)
      # fixest requires original-input-length vectors, then applies obs_selection.
      # The actual rows used by the independent sandwich remain unchanged.
      request<-vcov_cluster(cluster=list(original$prev_metro_area,original_period[[unit]]),vcov_fix=FALSE)
      request_fixed<-vcov_cluster(cluster=list(original$prev_metro_area,original_period[[unit]]),vcov_fix=TRUE)
      time_meat<-sum(rowsum(influence,time,reorder=FALSE)[,1]^2)
      joint<-as.numeric(area)+as.numeric(time)*ga
      intersection_meat<-sum(rowsum(influence,joint,reorder=FALSE)[,1]^2)
      raw_meat<-area_meat+time_meat-intersection_meat
    }
    warning_text<-character()
    raw<-withCallingHandlers(vcov(fit,vcov=request,ssc=SSC(),attr=TRUE),warning=function(w){warning_text<<-c(warning_text,conditionMessage(w));invokeRestart("muffleWarning")})
    v<-withCallingHandlers(vcov(fit,vcov=request_fixed,ssc=SSC(),attr=TRUE),warning=function(w){warning_text<<-c(warning_text,conditionMessage(w));invokeRestart("muffleWarning")})
    # t df and finite corrections come from the installed fixest implementation.
    df<-attr(v,"df.t");K<-attr(v,"df.K");G<-if(type=="DK_month_L12") gt else min(ga,gt)
    stopifnot(df==G-1,identical(as.integer(nobs(fit)),as.integer(nrow(actual))))
    correction<-(nobs(fit)-1)/(nobs(fit)-K)*G/(G-1)
    manual<-raw_meat*correction
    stopifnot(abs(manual-raw[j,j])<max(1e-12,abs(raw[j,j])*2e-7))
    se<-sqrt(v[j,j]);beta<-unname(coef(fit)[j]);t<-beta/se;p<-2*pt(-abs(t),df=df);ci<-beta+c(-1,1)*qt(.975,df)*se
    # Independently reconcile software coefficient table and confidence limits.
    sm<-summary(fit,vcov=v,ssc=SSC());ct<-coeftable(sm);cs<-confint(sm,level=.95)
    stopifnot(abs(ct[j,1]-beta)<1e-14,abs(ct[j,2]-se)<1e-14,
      abs(ct[j,4]-p)<1e-12,max(abs(cs[j,]-ci))<1e-12)
    result[[type]]<-data.table(model=tag,method=type,coefficient=beta,SE=se,t_statistic=t,p_value=p,
      CI_low=ci[1],CI_high=ci[2],N=nobs(fit),T=sum(actual$eligible_sharp==1),C=sum(actual$eligible_sharp==0),
      area_clusters=if(type=="DK_month_L12") NA_integer_ else ga,time_clusters=gt,df_t=df,df_K=K,
      G_adjustment=G/(G-1),K_adjustment=(nobs(fit)-1)/(nobs(fit)-K),
      raw_target_variance=raw[j,j],reported_target_variance=v[j,j],
      raw_vcov_min_eigenvalue=min(eigen(raw,symmetric=TRUE,only.values=TRUE)$values),
      vcov_regularized=max(abs(raw-v))>1e-14,warnings=paste(unique(warning_text),collapse=" | "))
    covdiag[[type]]<-data.table(model=tag,method=type,area_component=if(type=="DK_month_L12") NA_real_ else area_meat,
      time_component=time_meat,intersection_component=intersection_meat,DK_component=if(type=="DK_month_L12") dk_raw else NA_real_,
      finite_multiplier=correction,manual_variance=manual,fixest_raw_variance=raw[j,j],difference=manual-raw[j,j])
  }
  z<-rbindlist(result);stopifnot(uniqueN(z$coefficient)==1L)
  write_csv(z,file.path(out,paste0(tag,"_inference.csv")))
  write_csv(rbindlist(covdiag),file.path(out,paste0(tag,"_variance_components.csv")))
  write_csv(data.table(time_month=1:60,year=2020L+(0:59)%/%12,month=1L+(0:59)%%12,
    treatment_coefficient_influence_sum=ht),file.path(out,paste0(tag,"_monthly_scores.csv")))
  ac<-as.vector(acf(ht,lag.max=12,plot=FALSE,demean=TRUE)$acf)[-1]
  write_csv(data.table(model=tag,lag=1:12,monthly_score_ACF=ac),file.path(out,paste0(tag,"_score_ACF.csv")))
  list(result=z,covariance_components=rbindlist(covdiag))
}
fixture <- function(out) {
  dir.create(out,recursive=TRUE,showWarnings=FALSE);set.seed(20261121)
  n<-12000L;d<-data.table(time_month=rep(1:60,length.out=n),prev_metro_area=sample(1:80,n,TRUE),
    eligible_sharp=rbinom(n,1,.23),f_prob=runif(n),log_prev_wag=rnorm(n,10,.5),
    prev_pagerank_z=rnorm(n),log_prev_parent_headcount=rnorm(n,6,1),w=runif(n,.05,1.9),
    prev_seniority=sample(1:7,n,TRUE),ethnicity_predicted=sample(1:4,n,TRUE),
    prev_role_k50=sample(1:12,n,TRUE),prev_naics2=sample(1:10,n,TRUE),naics2=sample(1:10,n,TRUE),rcid=sample(1:100,n,TRUE))
  d[,`:=`(entry_year=2020L+(time_month-1L)%/%12L,time_quarter=1L+(time_month-1L)%/%3L)]
  d[,log_wage_growth:=.04*eligible_sharp+.15*f_prob-.1*log_prev_wag+rnorm(n)+sin(time_month/4)*.2]
  singleton<-copy(d[1]);singleton[,prev_metro_area:=81L]
  missing<-copy(d[2]);missing[,log_wage_growth:=NA_real_]
  d<-rbind(d,singleton,missing)
  f<-feols(formula_for("log_wage_growth","baseline"),data=d,weights=~w,vcov=~prev_metro_area+entry_year,ssc=SSC(),demeaned=TRUE,nthreads=2)
  actual<-d[obs(f)];stopifnot(nrow(d)-nrow(actual)==2L)
  stopifnot(max(abs(f$cov.iid/f$sigma2-solve(crossprod(f$X_demeaned,f$X_demeaned*actual$w))))<1e-10)
  stopifnot(max(abs(f$scores-f$X_demeaned*as.vector(resid(f)*actual$w)))<1e-10)
  z<-infer(f,actual,out,"fixture",TRUE,original=d)$result
  stopifnot(all(z$df_t==c(4L,19L,59L,59L)),uniqueN(z$coefficient)==1)
  write_json(list(status="PASS",checks=c("calendar-quarter and calendar-month indexing","same fit and exact rows for all covariances",
    "singleton and outcome-NA observation alignment","manual weighted sandwich and SSC replication","native t/CI/p reconciliation","DK Bartlett 12-month score-HAC replication"),
    fixest=as.character(packageVersion("fixest")),ssc=unclass(SSC())),file.path(out,"fixture_validation.json"),auto_unbox=TRUE,pretty=TRUE)
}
production <- function(cfg) {
  out<-cfg$out;dir.create(out,recursive=TRUE,showWarnings=FALSE);setFixest_nthreads(6)
  stage("read_frozen_C1_input")
  cols<-c("row_id","rcid","eligible_sharp","w","f_prob","prev_wage","prev_pagerank_z","prev_parent_headcount",fes[!fes%in%c("entry_year")],"entry_year","naics2","log_wage_growth","promotion_at_entry")
  d<-as.data.table(read_parquet(cfg$input,col_select=unique(cols)))
  dates<-as.data.table(read_parquet(cfg$dates));stopifnot(identical(d$row_id,dates$row_id),nrow(d)==32248653L)
  d[,`:=`(time_month=dates$time_month,time_quarter=dates$time_quarter,
    log_prev_wag=log1p(prev_wage),log_prev_parent_headcount=log1p(prev_parent_headcount))];rm(dates);gc()
  stopifnot(!anyNA(d$time_month),all(d$time_month%in%1:60),all(as.integer(d$entry_year)==2020L+(d$time_month-1L)%/%12L))
  d[,prev_seniority:=factor(prev_seniority,levels=1:7,labels=c("1 Entry","2 Junior","3 Associate","4 Manager","5 Director","6 Executive","7 SrExecutive"),ordered=TRUE)]
  for(v in c("prev_naics2","naics2","ethnicity_predicted","prev_role_k50","prev_metro_area","entry_year"))set(d,j=v,value=factor(d[[v]]))
  reference<-rbindlist(lapply(cfg$references,function(p){z<-fread(p);z[,reference_source:=p];z}),fill=TRUE)
  all_result<-list();reconciliation<-list()
  for(outcome in c("log_wage_growth","promotion_at_entry")) {
    needed<-unique(c("eligible_sharp","w",controls,fes,outcome))
    clean<-d[complete.cases(d[,..needed])]
    for(spec in c("baseline","destination_NAICS2","destination_firm_FE")) {
      tag<-paste(outcome,spec,sep="__");stage("fit_once",model=tag)
      if(spec=="baseline")input<-clean
      if(spec=="destination_NAICS2")input<-base_actual
      if(spec=="destination_firm_FE") {
        mixed<-clean[!is.na(rcid),.(both=any(eligible_sharp==0L)&any(eligible_sharp==1L)),by=rcid][both==TRUE,rcid]
        input<-clean[!is.na(rcid)&rcid%in%mixed];rm(mixed);gc()
      }
      warnings<-character()
      f<-withCallingHandlers(feols(formula_for(outcome,spec),data=input,weights=~w,vcov=~prev_metro_area+entry_year,
        ssc=SSC(),demeaned=TRUE,mem.clean=TRUE,nthreads=6),warning=function(w){warnings<<-c(warnings,conditionMessage(w));invokeRestart("muffleWarning")})
      ix<-obs(f);actual<-input[ix];stopifnot(!anyDuplicated(actual$row_id),nrow(actual)==nobs(f))
      refspec<-switch(spec,baseline="M1_baseline",destination_NAICS2="destination_NAICS2",destination_firm_FE="M3_firm_FE")
      target_outcome<-outcome
      ref<-reference[outcome==target_outcome & spec==refspec]
      # M1 occurs twice in source tables; frozen copies must agree.
      stopifnot(nrow(ref)>=1,uniqueN(ref$coef_eligible)==1,uniqueN(ref$n)==1);ref<-ref[1]
      ct<-coeftable(f);target<-ct["eligible_sharp",]
      stopifnot(nobs(f)==ref$n,sum(actual$eligible_sharp==1)==ref$n_treated,sum(actual$eligible_sharp==0)==ref$n_control,
        abs(target[1]-ref$coef_eligible)<1e-8,abs(target[2]-ref$se_eligible)<1e-8,abs(target[4]-ref$p_value)<1e-7)
      rowhash<-hash_vector(actual$row_id,cfg$temp);whash<-hash_vector(actual$w,cfg$temp)
      if(spec!="baseline") {
        member<-as.data.table(read_parquet(ref$member_path))
        stopifnot(identical(actual$row_id,member$row_id),identical(actual$w,member$w));rm(member);gc()
        stopifnot(rowhash==ref$row_id_sha256,whash==ref$weights_sha256)
      }
      write_json(list(formula=paste(deparse(formula_for(outcome,spec)),collapse=" "),weight_source=cfg$weights,
        input=cfg$input,entry_dates=cfg$dates,n=nobs(f),complete_case_n=nrow(input),
        row_id_sha256=rowhash,weights_sha256=whash,reference=ref$reference_source,
        FE=f$fixef_vars,ssc=unclass(SSC()),fixest=as.character(packageVersion("fixest")),
        absorbed=f$collin.var,warnings=warnings,iterations=f$iterations),file.path(out,paste0(tag,"_model.json")),auto_unbox=TRUE,pretty=TRUE)
      z<-infer(f,actual,out,tag,original=input)$result;z[,`:=`(outcome=outcome,spec=spec)];all_result[[tag]]<-z
      reconciliation[[tag]]<-data.table(model=tag,reference_coefficient=ref$coef_eligible,reproduced_coefficient=target[1],
        reference_SE=ref$se_eligible,reproduced_SE=target[2],reference_p=ref$p_value,reproduced_p=target[4],
        N=nobs(f),reference_N=ref$n,exact_members_verified=spec!="baseline",row_id_sha256=rowhash,weights_sha256=whash)
      if(spec=="baseline")base_actual<-actual
      rm(f,actual,input);gc()
      write_csv(rbindlist(all_result,fill=TRUE),file.path(out,"inference_comparison.csv"))
      write_csv(rbindlist(reconciliation,fill=TRUE),file.path(out,"formal_result_reproduction.csv"))
    }
    rm(clean,base_actual);gc()
  }
  write_json(list(status="PASS",n_fits=6,n_inference_rows=nrow(rbindlist(all_result)),
    no_PS_estimation=TRUE,formal_outputs_unchanged=TRUE,next_analysis_started=FALSE),file.path(out,"production_validation.json"),auto_unbox=TRUE,pretty=TRUE)
  stage("all_models_complete",n_fits=6)
}
if(sys.nframe()==0L) {
  a<-commandArgs(trailingOnly=TRUE)
  if(a[1]=="fixture")fixture(a[2]) else if(a[1]=="production")production(fromJSON(a[2])) else stop("fixture <out> | production <config>")
}
