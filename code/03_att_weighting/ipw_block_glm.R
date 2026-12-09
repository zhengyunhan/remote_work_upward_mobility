# Exact full-sample logistic IRLS with bounded-size QR factorizations.
# R's LINPACK QR cannot accept a single matrix with >2^31-1 elements.
# Each block is orthogonally reduced to (R, Q'y), then those small systems
# are reduced again. This preserves the full weighted least-squares problem
# without sampling, normal equations, penalization, or a dense n-by-p matrix.
fit_ipw_block_glm <- function(data, formula, block_rows = 100000L,
                              control = stats::glm.control()) {
  n <- nrow(data); y <- data[[all.vars(formula)[1L]]]
  stopifnot(all(y %in% c(0, 1)), block_rows >= 1L)
  blocks <- split(seq_len(n), (seq_len(n) - 1L) %/% block_rows)
  # Global factor levels and contrast settings survive row subsetting.
  matrix_at <- function(i) stats::model.matrix(formula, data = data[i, , drop = FALSE])
  prototype <- matrix_at(blocks[[1L]])
  cn <- colnames(prototype); p <- ncol(prototype); rm(prototype)
  family <- stats::binomial()
  mu <- .25 + .5 * y
  eta <- family$linkfun(mu)
  devold <- sum(family$dev.resids(y, mu, rep(1, n)))
  coefold <- NULL; converged <- FALSE; boundary <- FALSE
  predict_all <- function(beta) {
    result <- numeric(n)
    for (i in blocks) result[i] <- drop(matrix_at(i) %*% beta)
    result
  }
  compress <- function(a, b) {
    qq <- qr(a, LAPACK = TRUE)
    k <- min(nrow(a), ncol(a))
    list(R = qr.R(qq)[seq_len(k), order(qq$pivot), drop = FALSE],
         z = qr.qty(qq, b)[seq_len(k)])
  }
  history <- list()
  for (iter in seq_len(control$maxit)) {
    reduced <- NULL
    for (j in seq_along(blocks)) {
      i <- blocks[[j]]
      vv <- family$variance(mu[i]); derivative <- family$mu.eta(eta[i])
      if (anyNA(vv) || any(vv == 0) || anyNA(derivative)) stop("Invalid IRLS working variance/derivative")
      good <- derivative != 0
      if (!any(good)) next
      z <- eta[i][good] + (y[i] - mu[i])[good] / derivative[good]
      w <- sqrt(derivative[good]^2 / vv[good])
      mm <- matrix_at(i)[good, , drop = FALSE]
      stopifnot(identical(colnames(mm), cn))
      current <- compress(mm * w, z * w)
      reduced <- if (is.null(reduced)) current else
        compress(rbind(reduced$R, current$R), c(reduced$z, current$z))
      if (j %% 25L == 0L || j == length(blocks))
        ipw_stage("fit_overall_ATT_block_QR", iteration = iter,
                  blocks_completed = j, blocks_total = length(blocks), rows_completed = max(i), n = n, p = p)
    }
    if (is.null(reduced)) stop("No informative observations in IRLS")
    # Same rank tolerance as stats::glm.fit. Rank-deficient coefficients
    # contribute zero to predictions, as in glm.fit's pivoted solver.
    qq <- qr(reduced$R, tol = min(1e-7, control$epsilon / 1000))
    beta <- qr.coef(qq, reduced$z); beta[is.na(beta)] <- 0
    if (any(!is.finite(beta))) stop("Non-finite IRLS coefficients")
    eta <- predict_all(beta); mu <- family$linkinv(eta)
    dev <- sum(family$dev.resids(y, mu, rep(1, n)))
    bad <- !is.finite(dev) || !family$validmu(mu) || !family$valideta(eta)
    if (bad && is.null(coefold)) stop("No valid initial IRLS step")
    halving <- 0L
    while (bad) {
      halving <- halving + 1L
      if (halving > control$maxit) stop("IRLS step halving failed")
      beta <- (beta + coefold) / 2
      eta <- predict_all(beta); mu <- family$linkinv(eta)
      dev <- sum(family$dev.resids(y, mu, rep(1, n)))
      bad <- !is.finite(dev) || !family$validmu(mu) || !family$valideta(eta)
    }
    boundary <- halving > 0L
    relative_deviance <- abs(dev - devold) / (.1 + abs(dev))
    history[[iter]] <- data.frame(iteration = iter, deviance = dev,
                                  relative_deviance = relative_deviance, rank = qq$rank,
                                  step_halvings = halving)
    ipw_stage("fit_overall_ATT_IRLS_iteration_complete", iteration = iter,
              deviance = dev, relative_deviance = relative_deviance, rank = qq$rank, n = n, p = p)
    if (relative_deviance < control$epsilon) {converged <- TRUE; break}
    devold <- dev; coefold <- beta
  }
  if (!converged) stop("Overall propensity GLM did not converge within original maxit")
  if (any(mu < 10 * .Machine$double.eps | mu > 1 - 10 * .Machine$double.eps))
    warning("Fitted propensity scores numerically zero/one; no trimming performed")
  names(beta) <- cn
  list(coefficients = beta, fitted.values = mu, converged = converged, iter = iter,
       rank = qq$rank, deviance = dev, df.residual = n - qq$rank, boundary = boundary,
       iteration_history = do.call(rbind, history), control = control,
       block_rows = block_rows, design_columns = cn, solver = "full-sample IRLS / block QR")
}
