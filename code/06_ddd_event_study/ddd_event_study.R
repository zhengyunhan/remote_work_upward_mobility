#!/usr/bin/env Rscript
# DDD and event-study models using aggregated historical transition inputs.
suppressPackageStartupMessages({library(fixest);library(arrow);library(jsonlite)})
ddd_ssc <- function() fixest::ssc(K.adj=TRUE,K.fixef="nonnested",K.exact=FALSE,
                                  G.adj=TRUE,G.df="min",t.df="min")
ddd_vcov <- function() fixest::vcov_cluster(cluster=~origin_metro+previous_k150,
                                            ssc=ddd_ssc(),vcov_fix=FALSE)
ddd_years <- setdiff(2015:2024,2019L)
ddd_terms <- function(kind) {
  if(kind=="event_study") c(paste0("triple_y",ddd_years),paste0("thin_y",ddd_years))
  else c("post_r_thin","post_thin")
}
ddd_formula <- function(kind) as.formula(paste("y ~",paste(ddd_terms(kind),collapse=" + "),
  "| origin_metro^previous_k150 + origin_metro^entry_year + previous_k150^entry_year"))
ddd_design <- function(d,kind) {
  if(kind!="event_study") d<-d[d$entry_year!=2020L,,drop=FALSE]
  if(kind=="drop8_DDD") d<-d[!d$low_coverage_frozen,,drop=FALSE]
  stopifnot(nrow(d)>0L,!anyNA(d[,c("origin_metro","previous_k150","entry_year","y","n_valid","R","Thin")]),
    all(is.finite(d$y)),all(is.finite(d$n_valid)),all(d$n_valid>0),
    all(is.finite(d$R)),all(is.finite(d$Thin)),!anyDuplicated(d$cell_year_id))
  d$origin_metro<-factor(d$origin_metro);d$previous_k150<-factor(d$previous_k150)
  if(kind=="event_study") {
    for(yr in ddd_years) {
      d[[paste0("triple_y",yr)]]<-as.integer(d$entry_year==yr)*d$R*d$Thin
      d[[paste0("thin_y",yr)]]<-as.integer(d$entry_year==yr)*d$Thin
    }
    stopifnot(all(vapply(d[d$entry_year==2019L,ddd_terms(kind),drop=FALSE],function(x)all(x==0),logical(1))))
  } else {
    d$post_r_thin<-as.integer(d$entry_year>=2021L)*d$R*d$Thin
    d$post_thin<-as.integer(d$entry_year>=2021L)*d$Thin
  }
  d
}
ddd_identification <- function(fit,d,kind) {
  x<-fit$X_demeaned;expected<-ddd_terms(kind)
  stopifnot(identical(names(coef(fit)),expected),is.null(fit$collin.var),
    nrow(x)==nrow(d),identical(colnames(x),expected))
  gram<-crossprod(x,x*d$n_valid);scale<-sqrt(diag(gram))
  if(any(!is.finite(scale))||any(scale<=0)) stop("Unidentified FE-demeaned interaction")
  normalized<-gram/outer(scale,scale)
  ev<-eigen(normalized,symmetric=TRUE,only.values=TRUE)$values
  rank<-qr(normalized,tol=1e-10)$rank
  if(rank!=length(expected)||min(ev)<=1e-10) stop("Severe collinearity: pause without changing design")
  conditional_ss<-1/diag(solve(gram))
  data.frame(term=expected,weighted_FE_SS=diag(gram),conditional_weighted_SS=conditional_ss,
    design_rank=rank,design_columns=length(expected),scaled_gram_min_eigenvalue=min(ev),
    scaled_gram_condition=max(ev)/min(ev))
}
ddd_csv <- function(x,p) {
  if(file.exists(p))stop(paste("Do not overwrite",p))
  write.table(x,p,sep=",",row.names=FALSE,col.names=TRUE,quote=TRUE,na="",eol="\n")
}
ddd_json <- function(x,p) jsonlite::write_json(x,p,auto_unbox=TRUE,pretty=TRUE,digits=16,null="null",na="null")
ddd_stage <- function(cfg,name,...) {
  a<-c(list(stage=name,updated_at=format(Sys.time(),tz="UTC",usetz=TRUE)),list(...))
  tmp<-file.path(cfg$logs,"stage.json.tmp");ddd_json(a,tmp)
  stopifnot(file.rename(tmp,file.path(cfg$logs,"stage.json")));cat(name,"\n");flush.console()
}
ddd_fit <- function(d,kind,nthreads=6L,fixture_iid=FALSE) {
  # fixture_iid is used only for dense design-matrix oracles, never production.
  fixest::feols(ddd_formula(kind),data=d,weights=~n_valid,
    vcov=if(fixture_iid) "iid" else ddd_vcov(),ssc=ddd_ssc(),
    nthreads=nthreads,demeaned=TRUE,mem.clean=TRUE)
}
ddd_model <- function(cfg,d,outcome,kind) {
  id<-paste(kind,outcome,sep="__");p<-file.path(cfg$out,"models",id)
  dir.create(p,recursive=FALSE,showWarnings=FALSE);stopifnot(!file.exists(file.path(p,"fit.rds")))
  input<-ddd_design(d,kind);ddd_stage(cfg,"estimating",model=id,cell_years=nrow(input))
  warnings<-messages<-character()
  fit<-withCallingHandlers(ddd_fit(input,kind),
    warning=function(w)warnings<<-c(warnings,conditionMessage(w)),
    message=function(m)messages<<-c(messages,conditionMessage(m)))
  ix<-fixest::obs(fit);actual<-input[ix,,drop=FALSE]
  stopifnot(length(ix)==nobs(fit),!anyDuplicated(ix),!anyDuplicated(actual$cell_year_id))
  saveRDS(fit,file.path(p,"fit.rds"))
  arrow::write_parquet(actual[,c("cell_year_id","n_valid")],file.path(p,"actual_cell_members.parquet"))
  v<-fit$cov.scaled;ev<-eigen(v,symmetric=TRUE,only.values=TRUE)$values
  gm<-nlevels(droplevels(actual$origin_metro));go<-nlevels(droplevels(actual$previous_k150))
  df<-as.numeric(attr(v,"df.t"));stopifnot(length(df)==1L,df==min(gm,go)-1L)
  meta<-list(model=id,outcome=outcome,spec=kind,input_cell_years=nrow(input),actual_cell_years=nobs(fit),
    removed_FE_cell_years=nrow(input)-nobs(fit),valid_transitions=sum(actual$n_valid),
    removed_valid_transitions=sum(input$n_valid)-sum(actual$n_valid),
    pre_cell_years=sum(actual$entry_year<=2019),post_cell_years=sum(actual$entry_year>=2021),
    pre_valid_transitions=sum(actual$n_valid[actual$entry_year<=2019]),post_valid_transitions=sum(actual$n_valid[actual$entry_year>=2021]),
    native_metro_clusters=gm,k150_clusters=go,t_df=df,finite_K=attr(v,"df.K"),
    effective_G=attr(v,"G"),ssc=unclass(ddd_ssc()),vcov_fix=FALSE,
    vcov_min_eigenvalue=min(ev),vcov_max_eigenvalue=max(ev),warnings=warnings,messages=messages,
    formula=paste(deparse(ddd_formula(kind)),collapse=" "),cluster="native_origin_metro + previous_k150",
    iterations=fit$iterations,fixest_version=as.character(packageVersion("fixest")),
    inference_N="cell_years, not expanded transition counts",status="model_fitted",
    independent_validation="pending")
  ddd_json(meta,file.path(p,"audit.json"))
  if(length(warnings)||any(grepl("positive|singular|collinear|converg|not.*finite",messages,ignore.case=TRUE)))
    stop(paste("Model warning/inference anomaly; pause for review",id))
  if(any(!is.finite(v))||any(diag(v)<=0)||min(ev)< -1e-10*max(abs(ev)))
    stop(paste("Cluster VCOV not PSD/finite: pause, never silently repair",id))
  ident<-ddd_identification(fit,actual,kind);ddd_csv(ident,file.path(p,"identification.csv"))
  b<-coef(fit);se<-sqrt(diag(v));tt<-b/se;pp<-2*pt(abs(tt),df=df,lower.tail=FALSE)
  ci<-qt(.975,df=df)*se
  tab<-data.frame(outcome=outcome,spec=kind,term=names(b),coef=as.numeric(b),SE=as.numeric(se),
    ci_low=as.numeric(b-ci),ci_high=as.numeric(b+ci),p=as.numeric(pp),t=as.numeric(tt),df=df,
    cell_years=nobs(fit),valid_transitions=sum(actual$n_valid),native_metro_clusters=gm,k150_clusters=go)
  ct<-fixest::coeftable(fit)
  stopifnot(max(abs(ct[,1]-tab$coef))<1e-10,max(abs(ct[,2]-tab$SE))<1e-10,max(abs(ct[,4]-tab$p))<1e-10)
  ddd_csv(tab,file.path(p,"coefficients.csv"))
  covlong<-expand.grid(term_row=rownames(v),term_col=colnames(v),stringsAsFactors=FALSE)
  covlong$covariance<-as.vector(v);ddd_csv(covlong,file.path(p,"cluster_covariance.csv"))
  years<-aggregate(cbind(cell_years=rep(1,nrow(actual)),valid_transitions=actual$n_valid),
    list(entry_year=actual$entry_year),sum)
  years$outcome<-outcome;years$spec<-kind;ddd_csv(years,file.path(p,"actual_year_support.csv"))
  if(kind=="event_study") {
    keep<-paste0("triple_y",2015:2018);vv<-v[keep,keep,drop=FALSE];bb<-b[keep]
    if(min(eigen(vv,symmetric=TRUE,only.values=TRUE)$values)<=0)stop("Pretrend covariance not positive definite")
    f<-as.numeric(crossprod(bb,solve(vv,bb)))/4
    pval<-pf(f,df1=4,df2=df,lower.tail=FALSE)
    oracle<-fixest::wald(fit,keep="^triple_y201[5-8]$",print=FALSE)
    stopifnot(abs(oracle$stat-f)<1e-8,abs(oracle$p-pval)<1e-10,oracle$df1==4,oracle$df2==df)
    joint<-data.frame(outcome=outcome,F=f,df1=4,df2=df,p=pval,
      null="triple_y2015=triple_y2016=triple_y2017=triple_y2018=0",native_metro_clusters=gm,k150_clusters=go)
    ddd_csv(joint,file.path(p,"pretrend_joint_F.csv"))
    tab$term_family<-ifelse(startsWith(tab$term,"triple_y"),"triple","Thin")
    tab$entry_year<-as.integer(sub("^.*_y","",tab$term));tab$reference<-FALSE
    refs<-tab[rep(1L,2L),];refs$term<-c("triple_y2019_reference","thin_y2019_reference")
    refs$term_family<-c("triple","Thin");refs$entry_year<-2019L;refs$reference<-TRUE
    refs$coef<-0;refs$SE<-refs$ci_low<-refs$ci_high<-refs$p<-refs$t<-NA_real_
    tab<-rbind(tab,refs);tab<-tab[order(tab$term_family,tab$entry_year),]
    ddd_csv(tab,file.path(p,"event_years.csv"))
  }
  meta$status<-"estimation_completed"
  ddd_json(meta,file.path(p,"audit.json"))
  rm(fit);gc();tab
}
ddd_models <- function(cfg) {
  stopifnot(identical(cfg$authorization,"frozen_publication_DDD_design"),!cfg$run_other_analyses,
    cfg$vcov_fix==FALSE,cfg$event_reference==2019L,identical(as.integer(cfg$ddd_excluded_years),2020L))
  dir.create(file.path(cfg$out,"models"),recursive=FALSE,showWarnings=FALSE)
  inputs<-lapply(cfg$outcomes,function(y) {
    d<-as.data.frame(arrow::read_parquet(file.path(cfg$data,paste0(y,"_input.parquet"))))
    d$n_valid<-as.numeric(d$n_valid);d$cell_year_id<-as.integer(d$cell_year_id);d$entry_year<-as.integer(d$entry_year)
    stopifnot(length(unique(d$origin_metro))==107L,length(unique(d$previous_k150))==150L)
    d
  });names(inputs)<-cfg$outcomes
  result<-list();es<-list();joint<-list()
  for(kind in c("main_DDD","event_study","drop8_DDD")) for(y in cfg$outcomes) {
    tab<-ddd_model(cfg,inputs[[y]],y,kind)
    if(kind=="event_study") {
      es[[y]]<-tab
      joint[[y]]<-read.csv(file.path(cfg$out,"models",paste(kind,y,sep="__"),"pretrend_joint_F.csv"))
    } else result[[paste(kind,y)]]<-tab
  }
  ddd_csv(do.call(rbind,result),file.path(cfg$out,"ddd_results.csv"))
  ddd_csv(do.call(rbind,es),file.path(cfg$out,"event_study_years.csv"))
  ddd_csv(do.call(rbind,joint),file.path(cfg$out,"pretrend_joint_tests.csv"))
  ddd_json(list(status="estimation_completed",completed_models=length(result)+length(es),
    independent_validation="pending"),file.path(cfg$out,"model_completion.json"))
  ddd_stage(cfg,"DDD and event-study models completed")
}
ddd_plot <- function(cfg) {
  stopifnot(jsonlite::fromJSON(file.path(cfg$out,"final_validation.json"))$status=="PASS")
  suppressPackageStartupMessages(library(ggplot2))
  z<-read.csv(file.path(cfg$out,"event_study_years.csv"));z<-z[z$term_family=="triple",]
  z$outcome<-factor(z$outcome,levels=c("log_wage_growth","promotion_at_entry"),
    labels=c("Mean log wage growth","Promotion rate"))
  p<-ggplot(z,aes(entry_year,coef))+geom_hline(yintercept=0,color="grey55",linewidth=.35)+
    geom_vline(xintercept=2019.5,linetype="dashed",color="grey60",linewidth=.35)+
    geom_line(color="#315B7D",linewidth=.55)+
    geom_linerange(data=z[!z$reference,],aes(ymin=ci_low,ymax=ci_high),color="#315B7D",linewidth=.5)+
    geom_point(color="#315B7D",size=1.8)+facet_wrap(~outcome,scales="free_y",nrow=1)+
    scale_x_continuous(breaks=2015:2024)+theme_classic(base_size=11)+
    theme(axis.text.x=element_text(angle=45,hjust=1),strip.background=element_blank())+
    labs(x="Destination entry year (2019 reference)",y="Year x remoteability x Thin coefficient",
      caption="95% t confidence intervals; native metro / K150 two-way clusters. Reference year normalized to zero.\nPretrend non-rejection does not establish parallel trends; metro labels are vendor categories.")
  path<-file.path(cfg$out,"event_study_check.png");stopifnot(!file.exists(path))
  ggsave(path,p,width=10,height=4.8,dpi=180)
}
if(sys.nframe()==0L) {
  a<-commandArgs(trailingOnly=TRUE);stopifnot(length(a)==4L,a[1]=="--config",a[3]=="--task")
  cfg<-jsonlite::fromJSON(a[2]);setFixest_nthreads(6)
  if(a[4]=="models")ddd_models(cfg) else if(a[4]=="plot")ddd_plot(cfg) else stop("Unknown task")
}
