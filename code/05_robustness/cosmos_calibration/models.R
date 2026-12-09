#!/usr/bin/env Rscript
suppressPackageStartupMessages({library(fixest);library(data.table);library(arrow);library(jsonlite)})
args<-commandArgs(TRUE);cfg<-fromJSON(args[1]);out<-cfg$out;setFixest_nthreads(6)
stage <- function(name,...) {
 z<-c(list(stage=name,updated_at=format(Sys.time(),tz='UTC',usetz=TRUE)),list(...))
 if(!is.null(cfg$logs)){p<-file.path(cfg$logs,'stage.json');write_json(z,paste0(p,'.tmp'),auto_unbox=TRUE,pretty=TRUE);file.rename(paste0(p,'.tmp'),p)}
}
stage('loading_common_regression_sample')
sv<-fromJSON(file.path(out,'sample_validation.json'));stopifnot(sv$status=='PASS')
d<-as.data.table(read_parquet(file.path(out,'common_input.parquet')))
d[,row_id:=as.integer(row_id)]
stopifnot(!anyNA(d),!anyDuplicated(d$row_id),all(diff(d$row_id)>0),all(d$w>0),all(is.finite(d$w)))
labels<-c('1 Entry','2 Junior','3 Associate','4 Manager','5 Director','6 Executive','7 SrExecutive')
d[,prev_seniority:=factor(as.integer(prev_seniority),levels=1:7,labels=labels,ordered=TRUE)]
fes<-c('prev_seniority','ethnicity_predicted','prev_role_k50','prev_naics2','prev_metro_area','entry_year')
for(x in fes[-1])set(d,j=x,value=factor(d[[x]]))
controls<-c('f_prob','log_prev_wag','prev_pagerank_z','log_prev_parent_headcount')
expected<-as.integer(read_parquet(file.path(out,'expected_effective_members.parquet'))$row_id)
rows<-list();effective<-NULL
run_one<-function(y) {
  f<-as.formula(paste0(y,' ~ eligible_sharp + ',paste(controls,collapse=' + '),' | ',paste(fes,collapse=' + ')))
  stage('posted_promotion_feols',outcome=y,n_complete=nrow(d))
  cat('Fitting',y,'complete',nrow(d),'\n');flush.console()
  warnings<-messages<-character()
  fit<-withCallingHandlers(feols(f,data=d,weights=~w,vcov=~prev_metro_area+entry_year,nthreads=6,mem.clean=TRUE),
    warning=function(x)warnings<<-c(warnings,conditionMessage(x)),message=function(x)messages<<-c(messages,conditionMessage(x)))
  ix<-fixest::obs(fit);stopifnot(identical(d$row_id[ix],expected))
  if(is.null(effective))effective<<-ix else stopifnot(identical(effective,ix))
  if(length(fit$collin.var))stop('Absorbed treatment/control terms; report without changing formula')
  ct<-coeftable(fit);ci<-confint(fit,'eligible_sharp');t<-d$eligible_sharp[ix];w<-d$w[ix]
  data.table(method=if(grepl('posted',y))'COSMOS_posted' else if(grepl('modeled',y))'Revelio_modeled' else 'Raw_seniority',
    outcome=y,coef=unname(coef(fit)['eligible_sharp']),SE=ct['eligible_sharp','Std. Error'],
    ci_low=as.numeric(ci[1]),ci_high=as.numeric(ci[2]),p=ct['eligible_sharp','Pr(>|t|)'],N=nobs(fit),n_complete=nrow(d),
    n_treated=sum(t==1),n_control=sum(t==0),sum_w_treated=sum(w[t==1]),sum_w_control=sum(w[t==0]),
    n_metro=uniqueN(d$prev_metro_area[ix]),n_year=uniqueN(d$entry_year[ix]),
    formula=paste(deparse(f),collapse=' '),weight_source=cfg$weights,cluster='prev_metro_area + entry_year',
    source='new Step9D common-sample fit',reused=FALSE,warnings=paste(unique(warnings),collapse=' | '),
    messages=paste(unique(messages),collapse=' | '),absorbed=paste(fit$collin.var,collapse=';'))
}
for(y in c('posted_promotion','posted_change')) {
 rows[[y]]<-run_one(y);fwrite(rbindlist(rows,fill=TRUE),file.path(out,'new_regressions.csv'));gc()
}
if(isTRUE(sv$reuse_previous_comparisons)) {
  raw<-fread(file.path(cfg$diagnostic,'9C/new_regressions.csv'))[method=='raw_on_adjusted_sample']
  stopifnot(nrow(raw)==1)
  raw[,`:=`(method='Raw_seniority',source='reused verified bounded diagnostic raw-on-adjusted-sample',reused=TRUE,weight_source=cfg$weights,cluster='prev_metro_area + entry_year')]
  rows[['raw']]<-raw
  oldcfg<-fromJSON(file.path(cfg$root,'config/within_worker.json'))
  aud<-fread(file.path(oldcfg$audit_dir,'adjusted_models.csv'))
  for(kind in c('binary','continuous')) {
    a<-fread(if(kind=='binary')cfg$modeled_binary else cfg$modeled_continuous)
    b<-aud[outcome==a$outcome]
    stopifnot(nrow(a)==1,nrow(b)==1,b$n_complete==nrow(d),b$n==length(effective))
    rows[[kind]]<-data.table(method='Revelio_modeled',outcome=if(kind=='binary')'modeled_promotion' else 'modeled_change',
      coef=a$coef_eligible,SE=a$se_eligible,ci_low=a$ci_low_95,ci_high=a$ci_high_95,p=a$p_value,N=a$N,
      n_complete=b$n_complete,n_treated=b$n_treated,n_control=b$n_control,sum_w_treated=b$weight_sum_treated,
      sum_w_control=b$weight_sum_control,n_metro=b$n_metros,n_year=b$n_years,formula=b$formula,
      cluster=b$cluster,weight_source=cfg$weights,source='reused verified formal Step9C',reused=TRUE,
      warnings=b$warnings,messages=b$messages,absorbed=b$absorbed_terms)
  }
} else {
 for(y in c('promotion_at_entry','modeled_promotion','modeled_change'))rows[[y]]<-run_one(y)
}
res<-rbindlist(rows,fill=TRUE)
stopifnot(nrow(res)==5,all(res$N==length(effective)),all(res$n_complete==nrow(d)),
 all(res$n_treated==sum(d$eligible_sharp[effective]==1)),all(res$n_control==sum(d$eligible_sharp[effective]==0)),
 max(abs(res$sum_w_control-sum(d$w[effective][d$eligible_sharp[effective]==0])))<1e-6)
res[,significant_005:=p<.05]
fwrite(res,file.path(out,'common_sample_results.csv'))
write_parquet(data.frame(row_id=d$row_id[effective]),file.path(out,'actual_effective_members.parquet'))
# Light classification/distribution outputs restricted to the same effective rows.
eff<-d[effective,c('eligible_sharp','w','promotion_at_entry','modeled_promotion','posted_promotion','modeled_change','posted_change'),with=FALSE]
x<-eff[,.(N=.N,sum_w=sum(w)),by=.(eligible_sharp,promotion_at_entry,modeled_promotion,posted_promotion)]
fwrite(x,file.path(out,'binary_cross_classification.csv'))
flip<-eff[,.(N=.N,sum_w=sum(w),flips=sum(modeled_promotion!=posted_promotion),
 zero_to_one=sum(modeled_promotion==0 & posted_promotion==1),one_to_zero=sum(modeled_promotion==1 & posted_promotion==0),
 flip_share=mean(modeled_promotion!=posted_promotion),weighted_flip_share=sum(w*(modeled_promotion!=posted_promotion))/sum(w),
 weighted_zero_to_one=sum(w*(modeled_promotion==0 & posted_promotion==1))/sum(w),
 weighted_one_to_zero=sum(w*(modeled_promotion==1 & posted_promotion==0))/sum(w)),by=eligible_sharp]
fwrite(flip,file.path(out,'classification_flips_by_treatment.csv'))
summarize<-function(x,w){
 q<-quantile(x,c(0,.01,.05,.25,.5,.75,.95,.99,1),names=FALSE)
 wm<-weighted.mean(x,w)
 as.list(c(N=length(x),mean=mean(x),sd=sd(x),weighted_mean=wm,weighted_population_sd=sqrt(sum(w*(x-wm)^2)/sum(w)),
 min=q[1],p01=q[2],p05=q[3],p25=q[4],median=q[5],p75=q[6],p95=q[7],p99=q[8],max=q[9],
 negative=mean(x<0),zero=mean(x==0),positive=mean(x>0),weighted_negative=sum(w*(x<0))/sum(w),weighted_zero=sum(w*(x==0))/sum(w),weighted_positive=sum(w*(x>0))/sum(w)))
}
dist<-list()
for(g in c('all','0','1')){
 ix<-if(g=='all')seq_len(nrow(eff)) else which(eff$eligible_sharp==as.integer(g))
 for(m in c('modeled','posted','posted_minus_modeled')){
  v<-switch(m,modeled=eff$modeled_change[ix],posted=eff$posted_change[ix],posted_minus_modeled=eff$posted_change[ix]-eff$modeled_change[ix])
  dist[[paste(g,m)]]<-as.data.table(c(list(treatment=g,method=m),summarize(v,eff$w[ix])))
 }
}
fwrite(rbindlist(dist),file.path(out,'continuous_distributions.csv'))
write_json(list(status='PASS',n_complete=nrow(d),n_effective=length(effective),
 actual_member_vector_identical_to_reconstructed_original_effective_sample=TRUE,
 same_members_all_five_results=TRUE,n_new_regressions=sum(!res$reused),n_reused=sum(res$reused),
 controls=controls,fixed_effects=fes,cluster='previous metro + entry year',ssc='unchanged fixest defaults, t(df=4)',
 weights=cfg$weights,model_ipw_reestimated=FALSE,score_uncertainty_propagated=FALSE),
 file.path(out,'models_validation.json'),auto_unbox=TRUE,pretty=TRUE,digits=16)
cat('PASS: five common-sample outcomes; exact member equality; no IPW estimation\n')

stage('outcome_models_complete',n_effective=length(effective))
