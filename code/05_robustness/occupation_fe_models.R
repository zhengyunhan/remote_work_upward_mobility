#!/usr/bin/env Rscript
# Independent M0--M3 comparison; formal consumers and results remain unchanged.
source(file.path(Sys.getenv("PROJECT_ROOT"),"code/05_robustness/covariance_helpers.R"))
SPECS<-c("M0","M1","M2","M3")
occupation_formula<-function(outcome,spec) {
  fe<-switch(spec,M0=fes,M1=c(fes,"role_k50"),
    M2=c("prev_seniority","ethnicity_predicted","prev_role_k50","prev_naics2","prev_metro_area","role_k50^entry_year"),
    M3=c("prev_seniority","ethnicity_predicted","prev_naics2","prev_metro_area","role_k50^entry_year"))
  lhs<-if(outcome=="curr_parent_headcount") "log(curr_parent_headcount + 1)" else outcome
  as.formula(paste(lhs,"~ eligible_sharp +",paste(controls,collapse=" + "),"|",paste(fe,collapse=" + ")))
}
get_sample<-function(d,fml,allowed=NULL) {
  needed<-unique(c("w",all.vars(fml)))
  if(is.null(allowed))allowed<-seq_len(nrow(d))
  complete<-allowed[complete.cases(d[allowed,..needed])]
  input<-d[complete]
  e<-feols(fml,data=input,weights=~w,vcov=~prev_metro_area+entry_year,ssc=SSC(),
    only.env=TRUE,nthreads=6,mem.clean=TRUE)
  res<-get("res",e);class(res)<-"fixest";ix<-obs(res)
  stopifnot(length(ix)==get("nobs",e),!anyDuplicated(ix))
  z<-list(complete=complete,actual=complete[ix],FE_sizes=res$fixef_sizes,nparams=res$nparams)
  rm(e,res,input);gc();z
}
common_rows<-function(d,natural,outcome) {
  if(all(vapply(natural,function(x)identical(x$actual,natural[[1]]$actual),logical(1))))
    return(list(rows=natural[[1]]$actual,rounds=0L))
  keep<-rep(TRUE,nrow(d))
  for(z in natural){one<-rep(FALSE,nrow(d));one[z$actual]<-TRUE;keep<-keep&one}
  rows<-which(keep)
  for(round in 1:20) {
    next_keep<-rep(TRUE,length(rows))
    for(spec in SPECS){s<-get_sample(d,occupation_formula(outcome,spec),rows);next_keep<-next_keep&(rows%in%s$actual)}
    next_rows<-rows[next_keep]
    if(identical(rows,next_rows))return(list(rows=rows,rounds=round))
    rows<-next_rows
  }
  stop("Common FE sample did not stabilize; do not change definitions")
}
hashes<-function(d,rows,tmp)list(row_id_sha256=hash_vector(d$row_id[rows],tmp),weights_sha256=hash_vector(d$w[rows],tmp))
estimate<-function(d,sample,outcome,spec,variant,cfg,reference=NULL) {
  tag<-paste(outcome,spec,variant,sep="__");stage("occupation_FE_fit",model=tag,n_complete=length(sample$complete))
  fml<-occupation_formula(outcome,spec);input<-d[sample$complete]
  warnings<-messages<-character()
  fit<-withCallingHandlers(feols(fml,data=input,weights=~w,vcov=~prev_metro_area+entry_year,
      ssc=SSC(),mem.clean=TRUE,nthreads=6),
    warning=function(w){warnings<<-c(warnings,conditionMessage(w));invokeRestart("muffleWarning")},
    message=function(m){messages<<-c(messages,conditionMessage(m));invokeRestart("muffleMessage")})
  ix<-obs(fit);rows<-sample$complete[ix];stopifnot(identical(rows,sample$actual),"eligible_sharp"%in%names(coef(fit)))
  ct<-coeftable(fit)["eligible_sharp",];ci<-confint(fit,"eligible_sharp",level=.95);v<-vcov(fit,attr=TRUE)
  df<-degrees_freedom(fit,"t");stopifnot(df==4,nobs(fit)==length(rows))
  z<-data.table(outcome=outcome,model=spec,sample_variant=variant,coefficient=unname(ct[1]),SE=unname(ct[2]),
    t_statistic=unname(ct[3]),p_value=unname(ct[4]),CI_low=ci[1,1],CI_high=ci[1,2],
    adjusted_R2=as.numeric(fitstat(fit,"ar2")),N=nobs(fit),T=sum(input$eligible_sharp[ix]==1),C=sum(input$eligible_sharp[ix]==0),
    complete_case_N=nrow(input),singletons_removed=nrow(input)-nobs(fit),
    area_clusters=uniqueN(input$prev_metro_area[ix]),year_clusters=uniqueN(input$entry_year[ix]),df_t=df,
    df_K=attr(v,"df.K"),formula=paste(deparse(fml),collapse=" "),cluster="prev_metro_area + entry_year",
    coefficients_reused=FALSE,reference_source=if(is.null(reference)) "" else reference$reference_source,
    warnings=paste(unique(warnings),collapse=" | "),absorbed_terms=paste(fit$collin.var,collapse=";"))
  if(!is.null(reference)) {
    stopifnot(z$N==reference$n,abs(z$coefficient-reference$coef_eligible)<1e-8,
      abs(z$SE-reference$se_eligible)<1e-8,abs(z$p_value-reference$p_value)<1e-7,
      abs(z$adjusted_R2-reference$adj_r2)<1e-8)
  }
  sig<-hashes(d,rows,cfg$temp);for(k in names(sig))z[,(k):=sig[[k]]]
  write_json(list(model=tag,formula=z$formula,ssc=unclass(SSC()),fixest=as.character(packageVersion("fixest")),
    FE_variables=fit$fixef_vars,FE_sizes=fit$fixef_sizes,nparams=fit$nparams,iterations=fit$iterations,
    missing_regressors=setdiff(c("eligible_sharp",controls),names(coef(fit))),
    collinear_regressors=fit$collin.var,minimum_Cholesky_norm=fit$collin.min_norm,
    warnings=warnings,messages=messages,sample_fingerprints=sig),file.path(cfg$out,paste0(tag,"_diagnostics.json")),auto_unbox=TRUE,pretty=TRUE)
  co<-as.data.table(coeftable(fit),keep.rownames="term");fwrite(co,file.path(cfg$out,paste0(tag,"_all_coefficients.csv")))
  rm(fit,input);gc();z
}
reuse_baseline<-function(d,sample,outcome,cfg) {
  ref<-fread(cfg$baseline_files[[outcome]]);stopifnot(nrow(ref)==1)
  rows<-sample$actual;sig<-hashes(d,rows,cfg$temp)
  stopifnot(length(rows)==ref$n,sum(d$eligible_sharp[rows]==1)==ref$n_treated,
    sum(d$eligible_sharp[rows]==0)==ref$n_control,sig$row_id_sha256==ref$row_id_sha256,sig$weights_sha256==ref$weights_sha256)
  z<-data.table(outcome=outcome,model="M0",sample_variant="natural",coefficient=ref$coef_eligible,SE=ref$se_eligible,
    t_statistic=ref$coef_eligible/ref$se_eligible,p_value=ref$p_value,CI_low=ref$ci_low_95,CI_high=ref$ci_high_95,
    adjusted_R2=ref$adj_r2,N=ref$n,T=ref$n_treated,C=ref$n_control,complete_case_N=length(sample$complete),
    singletons_removed=length(sample$complete)-length(rows),area_clusters=ref$n_metro_clusters,year_clusters=ref$n_year_clusters,
    df_t=4,df_K=NA_real_,formula=paste(deparse(occupation_formula(outcome,"M0")),collapse=" "),
    cluster="prev_metro_area + entry_year",coefficients_reused=TRUE,reference_source=cfg$baseline_files[[outcome]],
    warnings="",absorbed_terms="",row_id_sha256=sig$row_id_sha256,weights_sha256=sig$weights_sha256)
  stopifnot(gsub("[[:space:]]","",z$formula)==gsub("[[:space:]]","",ref$formula));z
}
fixture_test<-function(out) {
  dir.create(out,recursive=TRUE,showWarnings=FALSE);set.seed(20261121);n<-2500L
  d<-data.table(row_id=1:n,eligible_sharp=rbinom(n,1,.2),w=runif(n,.1,2),f_prob=runif(n),
    log_prev_wag=rnorm(n),prev_pagerank_z=rnorm(n),log_prev_parent_headcount=rnorm(n),
    prev_seniority=factor(sample(1:7,n,TRUE)),ethnicity_predicted=factor(sample(1:3,n,TRUE)),
    prev_role_k50=factor(sample(1:8,n,TRUE)),role_k50=factor(sample(1:8,n,TRUE)),
    prev_naics2=factor(sample(1:5,n,TRUE)),prev_metro_area=factor(sample(1:20,n,TRUE)),entry_year=factor(sample(2020:2024,n,TRUE)))
  d[,log_wage_growth:=.04*eligible_sharp+.2*f_prob+.1*as.integer(role_k50)+rnorm(n)]
  d[1:9,role_k50:=NA];d[10:15,prev_role_k50:=NA];d[16:18,log_wage_growth:=NA]
  d[,promotion_at_entry:=rbinom(n,1,.25)]
  d[,prev_metro_area:=as.character(prev_metro_area)]
  extra<-copy(d[20]);extra[,`:=`(row_id=n+1L,prev_metro_area="singleton_area")];d<-rbind(d,extra)
  for(outcome in c("log_wage_growth","promotion_at_entry")) {
    ss<-setNames(lapply(SPECS,function(s)get_sample(d,occupation_formula(outcome,s))),SPECS)
    cc<-common_rows(d,ss,outcome);stopifnot(length(cc$rows)<length(ss$M0$actual),length(cc$rows)<length(ss$M3$actual))
    actual<-d[cc$rows];actual[,dest_role_year:=interaction(role_k50,entry_year,drop=TRUE)]
    for(s in SPECS) {
      f<-feols(occupation_formula(outcome,s),data=actual,weights=~w,vcov=~prev_metro_area+entry_year,ssc=SSC())
      rhs<-switch(s,M0=fes,M1=c(fes,"role_k50"),M2=c(setdiff(fes,"entry_year"),"dest_role_year"),M3=c(setdiff(fes,c("entry_year","prev_role_k50")),"dest_role_year"))
      oracle<-lm(as.formula(paste(outcome,"~ eligible_sharp +",paste(c(controls,rhs),collapse=" + "))),data=actual,weights=w)
      stopifnot(abs(coef(f)["eligible_sharp"]-coef(oracle)["eligible_sharp"])<1e-7,nobs(f)==length(cc$rows),degrees_freedom(f,"t")==4,
        length(setdiff(c("eligible_sharp",controls),names(coef(f))))==0)
    }
  }
  write_json(list(status="PASS",tests=c("native caret FE vs explicit weighted dummy-variable lm",
    "model-specific missingness, singleton deletion and strict common FE sample","source/destination occupations retained or removed exactly as specified",
    "all original controls retained; unchanged two-way cluster t4")),file.path(out,"fixture_validation.json"),auto_unbox=TRUE,pretty=TRUE)
}
production<-function(cfg) {
  stage("read_frozen_caches");cols<-c("row_id","eligible_sharp","w","f_prob","ethnicity_predicted","prev_role_k50","prev_seniority",
    "prev_wage","prev_pagerank_z","prev_parent_headcount","prev_naics2","prev_metro_area","entry_year",cfg$outcomes)
  d<-as.data.table(read_parquet(cfg$input,col_select=unique(cols)))
  roles<-as.data.table(read_parquet(cfg$role_input,col_select=c("row_id","role_k50")))
  stopifnot(nrow(d)==32248653L,identical(d$row_id,roles$row_id),!anyDuplicated(d$row_id))
  d[,role_k50:=roles$role_k50];rm(roles);gc()
  d[,`:=`(log_prev_wag=log1p(prev_wage),log_prev_parent_headcount=log1p(prev_parent_headcount))]
  d[,prev_seniority:=factor(prev_seniority,levels=1:7,labels=c("1 Entry","2 Junior","3 Associate","4 Manager","5 Director","6 Executive","7 SrExecutive"),ordered=TRUE)]
  for(v in c("prev_role_k50","role_k50","ethnicity_predicted","prev_naics2","prev_metro_area","entry_year"))set(d,j=v,value=factor(d[[v]]))
  # Load just the legacy formula definition, never execute its model runner.
  expressions<-parse(cfg$legacy_code);defs<-Filter(function(x)is.call(x)&&identical(x[[1]],as.name("<-"))&&identical(x[[2]],as.name("build_formula")),as.list(expressions))
  stopifnot(length(defs)==1);legacy<-new.env();legacy$CTRL_full<-controls;eval(defs[[1]],legacy)
  results<-list();flows<-list();fits<-0L
  for(outcome in cfg$outcomes) {
    stage("sample_preprocessing",outcome=outcome)
    stopifnot(identical(deparse(occupation_formula(outcome,"M3")),deparse(legacy$build_formula(outcome,log_headcount=outcome=="curr_parent_headcount"))))
    natural<-setNames(lapply(SPECS,function(s){stage("sample_preprocessing",outcome=outcome,spec=s);get_sample(d,occupation_formula(outcome,s))}),SPECS)
    common<-common_rows(d,natural,outcome)
    same<-all(vapply(natural,function(z)identical(z$actual,common$rows),logical(1)))
    old3<-fread(cfg$legacy_files[[outcome]]);old3[,reference_source:=cfg$legacy_files[[outcome]]]
    native_results<-list()
    for(s in SPECS) {
      if(s=="M0")z<-reuse_baseline(d,natural[[s]],outcome,cfg) else {
        z<-estimate(d,natural[[s]],outcome,s,"natural",cfg,if(s=="M3") old3 else NULL);fits<-fits+1L
      }
      if(same)z[,sample_variant:="natural_and_strict_common"]
      native_results[[s]]<-z;results[[paste(outcome,s,"natural")]]<-z
      flows[[paste(outcome,s)]]<-data.table(outcome=outcome,model=s,input_N=nrow(d),complete_case_N=length(natural[[s]]$complete),
        natural_N=length(natural[[s]]$actual),NA_exclusions=nrow(d)-length(natural[[s]]$complete),
        singleton_exclusions=length(natural[[s]]$complete)-length(natural[[s]]$actual),common_N=length(common$rows),
        natural_is_common=identical(natural[[s]]$actual,common$rows),common_stabilization_rounds=common$rounds)
      if(!same) {
        if(identical(natural[[s]]$actual,common$rows)){zz<-copy(z);zz[,sample_variant:="strict_common"]} else {
          zz<-estimate(d,list(complete=common$rows,actual=common$rows),outcome,s,"strict_common",cfg);fits<-fits+1L
        }
        results[[paste(outcome,s,"common")]]<-zz
      }
      fwrite(rbindlist(results,fill=TRUE),file.path(cfg$out,"model_comparison.csv"))
      fwrite(rbindlist(flows,fill=TRUE),file.path(cfg$out,"sample_flow.csv"))
    }
    good<-rbindlist(if(same) native_results else lapply(SPECS,function(s)results[[paste(outcome,s,"common")]]))
    stopifnot(nrow(good)==4,uniqueN(good$N)==1,uniqueN(good$row_id_sha256)==1,uniqueN(good$weights_sha256)==1)
    rm(natural,common,native_results,good);gc()
    stage("outcome_complete",outcome=outcome,new_fits=fits)
  }
  write_json(list(status="PASS",outcomes=cfg$outcomes,new_fits=fits,baseline_coefficients_reused_after_exact_hash_check=TRUE,
    M3_legacy_formula_and_numerical_results_reproduced=TRUE,common_sample_verified_by_row_and_weight_hashes=TRUE,
    no_PS_or_upstream_rebuild=TRUE),file.path(cfg$out,"production_validation.json"),auto_unbox=TRUE,pretty=TRUE)
  stage("occupation_sensitivity_complete",new_fits=fits)
}
if(sys.nframe()==0L){a<-commandArgs(trailingOnly=TRUE);if(a[1]=="fixture")fixture_test(a[2]) else production(fromJSON(a[2]))}
