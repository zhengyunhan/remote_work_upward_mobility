suppressPackageStartupMessages({library(fixest);library(data.table);library(jsonlite)})
labels_seniority <- c('1 Entry','2 Junior','3 Associate','4 Manager','5 Director','6 Executive','7 SrExecutive')
structural <- function(fit,newdata) {
  as.numeric(predict(fit,newdata=newdata))-rowSums(predict(fit,newdata=newdata,fixef=TRUE))
}
normalize_calibration <- function(d) {
  d <- as.data.table(d)
  d[,seniority:=factor(seniority,levels=1:7,labels=labels_seniority,ordered=TRUE)]
  for (x in c('size_bucket','role_k50','metro_area','year')) set(d,j=x,value=factor(d[[x]]))
  d
}
fit_calibration <- function(d) {
  feols(mean_log_salary ~ seniority * size_bucket | role_k50 + metro_area + year,
    data=d,weights=~n_ads,fixef.rm='none',nthreads=6,mem.clean=TRUE)
}
extract_scores <- function(fit,d) {
  if(length(fit$collin.var) || length(coef(fit))!=55L) stop('Unidentified structural contrasts: stop without alternate model')
  grid <- expand.grid(seniority=levels(d$seniority),size_bucket=levels(d$size_bucket),stringsAsFactors=FALSE)
  stopifnot(nrow(grid)==56)
  grid$seniority <- factor(grid$seniority,levels=levels(d$seniority),ordered=TRUE)
  grid$size_bucket <- factor(grid$size_bucket,levels=levels(d$size_bucket))
  alternative <- grid
  for(x in c('role_k50','metro_area','year')) {
    lv <- levels(d[[x]]);stopifnot(length(lv)>=2)
    grid[[x]] <- factor(rep(lv[1],56),levels=lv)
    alternative[[x]] <- factor(rep(lv[2],56),levels=lv)
  }
  raw <- structural(fit,grid)
  mat <- model.matrix(~seniority*size_bucket,grid)
  algebra_error <- max(abs(raw-as.numeric(mat[,names(coef(fit)),drop=FALSE]%*%coef(fit))))
  invariant_error <- max(abs(raw-structural(fit,alternative)))
  stopifnot(all(is.finite(raw)),algebra_error<1e-8,invariant_error<1e-8)
  # Fixed 56-key map instead of large per-ad or per-cell full predictions.
  key <- function(s,b) paste(as.character(s),as.character(b),sep='|')
  idx <- match(key(d$seniority,d$size_bucket),key(grid$seniority,grid$size_bucket))
  stopifnot(!anyNA(idx))
  anchor <- sum(d$sum_log_salary)/sum(d$n_ads)-weighted.mean(raw[idx],d$n_ads)
  scores <- data.frame(seniority=as.integer(grid$seniority),job_seniority=as.character(grid$seniority),
    size_bucket=as.character(grid$size_bucket),raw_score=raw,posted_score=raw+anchor)
  stopifnot(!anyDuplicated(scores[c('seniority','size_bucket')]),all(is.finite(scores$posted_score)))
  list(scores=scores,anchor=anchor,algebra_error=algebra_error,invariant_error=invariant_error)
}
