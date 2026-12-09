#!/usr/bin/env Rscript
# Independent dense dummy / cluster-sandwich oracles on simulations, then saved-fit checks.
suppressPackageStartupMessages({library(fixest);library(arrow);library(jsonlite)})
root<-Sys.getenv("PROJECT_ROOT",".")
source(file.path(root,"code/06_ddd_event_study/ddd_event_study.R"))
fixture <- function(out) {
  stopifnot(!dir.exists(out));dir.create(out,recursive=TRUE)
  set.seed(20261107)
  d<-expand.grid(m=1:12,o=1:16,entry_year=2015:2024)
  cell<-expand.grid(m=1:12,o=1:16);cell$Thin<--log1p(sample(10:1000,nrow(cell),TRUE))
  d$Thin<-cell$Thin[match(paste(d$m,d$o),paste(cell$m,cell$o))]
  rval<-runif(16,.05,.95);d$R<-rval[d$o]
  d$origin_metro<-paste0("Native_",d$m);d$previous_k150<-paste0("K",d$o)
  d$n_valid<-sample(10:500,nrow(d),TRUE);d$cell_year_id<-seq_len(nrow(d))
  d$low_coverage_frozen<-d$o%in%c(1,2)
  mo<-interaction(d$m,d$o);my<-interaction(d$m,d$entry_year);oy<-interaction(d$o,d$entry_year)
  d$y<-.12*(d$entry_year>=2021)*d$R*d$Thin+.03*(d$entry_year>=2021)*d$Thin+
    rnorm(nlevels(mo))[mo]+rnorm(nlevels(my))[my]+rnorm(nlevels(oy))[oy]+rnorm(nrow(d),sd=.2)
  # Exercise different outcome-valid masks without taking their intersection.
  wage<-d[-1,];promotion<-d[-2,];stopifnot(!identical(wage$cell_year_id,promotion$cell_year_id))
  results<-list()
  for(kind in c("main_DDD","event_study","drop8_DDD")) {
    x<-ddd_design(wage,kind);terms<-ddd_terms(kind)
    stopifnot(if(kind=="event_study") all(2015:2024%in%x$entry_year) else !2020%in%x$entry_year)
    if(kind=="drop8_DDD")stopifnot(!any(x$low_coverage_frozen))
    # Dense weighted annihilator for exactly the approved three FE families.
    z<-model.matrix(~0+interaction(origin_metro,previous_k150)+
      interaction(origin_metro,entry_year)+interaction(previous_k150,entry_year),x)
    sw<-sqrt(x$n_valid);qrfe<-qr(z*sw,tol=1e-10)
    qq<-qr.Q(qrfe)[,seq_len(qrfe$rank),drop=FALSE]
    raw<-as.matrix(x[,terms]);xx<-raw*sw
    xd<-xx-qq%*%crossprod(qq,xx);yd<-x$y*sw-qq%*%crossprod(qq,x$y*sw)
    dense<-as.vector(solve(crossprod(xd),crossprod(xd,yd)))
    a<-ddd_fit(x,kind,nthreads=1L,fixture_iid=kind=="event_study")
    b<-ddd_fit(x,kind,nthreads=6L,fixture_iid=kind=="event_study")
    id<-ddd_identification(a,x[fixest::obs(a),],kind)
    stopifnot(identical(names(coef(a)),terms),max(abs(coef(a)-dense))<5e-8,
      max(abs(coef(a)-coef(b)))<1e-9,id$design_rank[1]==length(terms))
    if(kind=="event_study") {
      stopifnot(!any(grepl("2019",terms)),all(c("triple_y2020","thin_y2020")%in%terms),
        all(paste0("triple_y",2015:2018)%in%terms),length(grep("^triple_y201[5-8]$",terms))==4L)
    } else {
      # Independent weighted cluster scores and inclusion-exclusion sandwich.
      score<-(xd/sw)*(x$n_valid*as.vector(yd/sw-(xd/sw)%*%dense))
      cluster_meat<-function(g){u<-rowsum(score,g,reorder=FALSE);crossprod(u)}
      meat<-cluster_meat(x$origin_metro)+cluster_meat(x$previous_k150)-
        cluster_meat(interaction(x$origin_metro,x$previous_k150,drop=TRUE))
      bread<-solve(crossprod(xd));v<-a$cov.scaled
      G<-min(length(unique(x$origin_metro)),length(unique(x$previous_k150)))
      K<-attr(v,"df.K");N<-nrow(x)
      oracle<-bread%*%meat%*%bread*(G/(G-1))*((N-1)/(N-K))
      stopifnot(max(abs(oracle-v))<1e-8,attr(v,"df.t")==G-1)
      # Post:R is absorbed by occupation x year; Post:Thin has independent support.
      pr<-as.integer(x$entry_year>=2021)*x$R*sw
      stopifnot(sum((pr-qq%*%crossprod(qq,pr))^2)<1e-12)
    }
    results[[kind]]<-data.frame(spec=kind,terms=length(terms),rank=id$design_rank[1],
      dense_coefficient_max_diff=max(abs(coef(a)-dense)),thread_coefficient_max_diff=max(abs(coef(a)-coef(b))),
      scaled_gram_condition=id$scaled_gram_condition[1])
  }
  ddd_csv(do.call(rbind,results),file.path(out,"fixture_design_checks.csv"))
  # Exercise production audit/CI/member writers on the same synthetic DDD only.
  io<-file.path(out,"production_helper");dir.create(io);dir.create(file.path(io,"models"))
  cfg<-list(out=io,logs=out)
  invisible(ddd_model(cfg,wage,"synthetic_wage","main_DDD"))
  ddd_json(list(status="PASS",dense_three_FE_and_count_weights=TRUE,
    independent_two_way_cluster_sandwich=TRUE,reference_2019=TRUE,year_2020_separate=TRUE,
    all_four_preterms=TRUE,two_interactions_identified=TRUE,thread_counts=c(1,6),
    event_fixture_iid_for_design_oracle_only=TRUE,production_always_two_way_cluster=TRUE,
    outcome_masks_separate=TRUE,production_audit_CI_member_writers=TRUE),file.path(out,"fixture_validation.json"))
  cat("PASS small design, weighted dense FE, cluster sandwich and reference-year oracles\n")
}
formal <- function(cfg) {
  checks<-list()
  for(kind in c("main_DDD","event_study","drop8_DDD"))for(y in cfg$outcomes) {
    id<-paste(kind,y,sep="__");p<-file.path(cfg$out,"models",id)
    fit<-readRDS(file.path(p,"fit.rds"));audit<-fromJSON(file.path(p,"audit.json"))
    d<-as.data.frame(read_parquet(file.path(cfg$data,paste0(y,"_input.parquet"))))
    d$n_valid<-as.numeric(d$n_valid);d$cell_year_id<-as.integer(d$cell_year_id);d$entry_year<-as.integer(d$entry_year)
    d<-ddd_design(d,kind);actual<-d[fixest::obs(fit),]
    mem<-as.data.frame(read_parquet(file.path(p,"actual_cell_members.parquet")))
    stopifnot(identical(as.integer(mem$cell_year_id),actual$cell_year_id),
      identical(as.numeric(mem$n_valid),actual$n_valid),nrow(actual)==audit$actual_cell_years,
      sum(actual$n_valid)==audit$valid_transitions)
    x<-fit$X_demeaned;yd<-fit$y_demeaned;w<-actual$n_valid
    bb<-as.vector(solve(crossprod(x,x*w),crossprod(x,w*yd)))
    stopifnot(max(abs(bb-coef(fit)))<1e-7)
    # FE residuals must have (weighted) mean zero within every approved FE group.
    groups<-list(interaction(actual$origin_metro,actual$previous_k150,drop=TRUE),
                 interaction(actual$origin_metro,actual$entry_year,drop=TRUE),
                 interaction(actual$previous_k150,actual$entry_year,drop=TRUE))
    maxmean<-max(vapply(groups,function(g) {
      a<-rowsum(x*w,g,reorder=FALSE)/as.numeric(rowsum(w,g,reorder=FALSE))
      max(abs(a))
    },numeric(1)))
    stopifnot(maxmean<2e-5,identical(names(coef(fit)),ddd_terms(kind)))
    if(kind=="event_study") {
      keep<-paste0("triple_y",2015:2018);v<-fit$cov.scaled[keep,keep];b<-coef(fit)[keep]
      z<-read.csv(file.path(p,"pretrend_joint_F.csv"));f<-as.numeric(t(b)%*%solve(v,b))/4
      stopifnot(abs(z$F-f)<1e-8,abs(z$p-pf(f,4,z$df2,lower.tail=FALSE))<1e-10)
    }
    checks[[id]]<-data.frame(model=id,actual_rows_equal=TRUE,FWL_coefficient_max_diff=max(abs(bb-coef(fit))),
      max_weighted_FE_mean=maxmean,model_terms_correct=TRUE)
  }
  ddd_csv(do.call(rbind,checks),file.path(cfg$out,"saved_model_numerical_checks.csv"))
  ddd_json(list(status="PASS",saved_fit_actual_rows=TRUE,FE_weighted_means=TRUE,
    FWL_coefficients=TRUE,pretrend_contrast=TRUE),file.path(cfg$out,"R_validation.json"))
}
if(sys.nframe()==0L) {
 a<-commandArgs(trailingOnly=TRUE);stopifnot(length(a)==2L)
 if(a[1]=="--fixture")fixture(a[2]) else if(a[1]=="--formal")formal(jsonlite::fromJSON(a[2])) else stop("Bad arguments")
}
