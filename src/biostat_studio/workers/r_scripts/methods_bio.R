# Specialized biomedical R methods: glmmTMB, drc, nls, effectsize, prcomp.

run_bio_r_method <- function(df, spec, pkg_vers) {
  m <- spec$method_id
  r <- spec$role_mapping
  o <- if (!is.null(spec$options)) spec$options else list()
  conf <- if (!is.null(o$confidence_level)) as.numeric(o$confidence_level) else 0.95
  warns <- list()
  tables <- list()
  metrics <- list()
  n_sum <- ""

  if (m == "count_glmm") {
    vcol <- r$value_col; gcol <- r$group_col; scol <- r$subject_col; ocol <- r$offset_col
    fam_name <- if (!is.null(o$count_family)) tolower(o$count_family) else "nbinom2"
    zi <- if (isTRUE(o$zero_inflation)) ~1 else ~0
    fam <- switch(fam_name,
                  poisson = stats::poisson(),
                  nbinom1 = glmmTMB::nbinom1(),
                  glmmTMB::nbinom2())
    work <- data.frame(y = suppressWarnings(as.numeric(df[[vcol]])), g = as.factor(df[[gcol]]))
    has_re <- !is.null(scol) && nzchar(scol) && scol %in% names(df)
    if (has_re) work$s <- as.factor(df[[scol]])
    has_off <- !is.null(ocol) && nzchar(ocol) && ocol %in% names(df)
    if (has_off) {
      work$exp_val <- suppressWarnings(as.numeric(df[[ocol]]))
      if (any(!is.na(work$exp_val) & work$exp_val <= 0)) stop("INVALID_OFFSET: Exposure offset must be > 0.")
    }
    work <- work[stats::complete.cases(work), , drop = FALSE]
    fml <- if (has_re && has_off) {
      y ~ g + offset(log(exp_val)) + (1 | s)
    } else if (has_re) {
      y ~ g + (1 | s)
    } else if (has_off) {
      y ~ g + offset(log(exp_val))
    } else {
      y ~ g
    }
    fit <- glmmTMB::glmmTMB(fml, data = work, family = fam, ziformula = zi)
    co <- as.data.frame(summary(fit)$coefficients$cond)
    co <- cbind(term = rownames(co), co)
    tables <- list(list(title = sprintf("glmmTMB (%s)", fam_name), rows = df_to_rows(co)))
    metrics <- list(family = fam_name, zero_inflation = isTRUE(o$zero_inflation), offset_col = ocol, aic = stats::AIC(fit), n_obs = nrow(work))
    n_sum <- sprintf("%d count observations (%d zeros)", nrow(work), sum(work$y == 0))

  } else if (m == "dose_response") {
    xcol <- r$x_col; ycol <- r$y_col
    fct_name <- if (!is.null(o$drc_model)) toupper(o$drc_model) else "LL.4"
    work <- data.frame(x = suppressWarnings(as.numeric(df[[xcol]])), y = suppressWarnings(as.numeric(df[[ycol]])))
    work <- work[stats::complete.cases(work), , drop = FALSE]
    fct <- if (fct_name == "LL.5") drc::LL.5() else drc::LL.4()
    fit <- drc::drm(y ~ x, data = work, fct = fct)
    sm <- as.data.frame(summary(fit)$coefficients)
    sm <- cbind(param = rownames(sm), sm)
    tables <- list(list(title = sprintf("drc::drm (%s)", fct_name), rows = df_to_rows(sm)))
    metrics <- list(model = fct_name, n_points = nrow(work))
    n_sum <- sprintf("%d XY points", nrow(work))

  } else if (m == "nonlinear_regression") {
    xcol <- r$x_col; ycol <- r$y_col
    work <- data.frame(x = suppressWarnings(as.numeric(df[[xcol]])), y = suppressWarnings(as.numeric(df[[ycol]])))
    work <- work[stats::complete.cases(work), , drop = FALSE]
    fit <- stats::nls(y ~ plateau + (y0 - plateau) * exp(-k * x), data = work,
                      start = list(y0 = work$y[1], plateau = tail(work$y, 1), k = 1.0 / max(diff(range(work$x)), 1e-9)))
    co <- as.data.frame(summary(fit)$coefficients)
    co <- cbind(param = rownames(co), co)
    tables <- list(list(title = "R stats::nls (exp_decay)", rows = df_to_rows(co)))
    metrics <- list(model = "exp_decay", n_points = nrow(work))
    n_sum <- sprintf("%d XY points", nrow(work))

  } else if (m == "effect_size") {
    vcol <- r$value_col; gcol <- r$group_col
    eff <- if (!is.null(o$effect_type)) tolower(o$effect_type) else "hedges"
    work <- data.frame(y = suppressWarnings(as.numeric(df[[vcol]])), g = droplevels(as.factor(df[[gcol]])))
    work <- work[stats::complete.cases(work), , drop = FALSE]
    es <- if (eff == "cohen") {
      effectsize::cohens_d(y ~ g, data = work, ci = conf)
    } else {
      effectsize::hedges_g(y ~ g, data = work, ci = conf)
    }
    tables <- list(list(title = sprintf("R effectsize (%s)", eff), rows = df_to_rows(as.data.frame(es))))
    metrics <- list(effect_type = eff, estimate = es[[1]][1], ci_low = es$CI_low[1], ci_high = es$CI_high[1])
    n_sum <- sprintf("N=%d across 2 groups", nrow(work))

  } else if (m == "pca") {
    fcols <- r$feature_cols
    sc <- if (!is.null(o$scale)) isTRUE(o$scale) else TRUE
    work <- df[, fcols, drop = FALSE]
    for (nm in fcols) work[[nm]] <- suppressWarnings(as.numeric(work[[nm]]))
    work <- work[stats::complete.cases(work), , drop = FALSE]
    fit <- stats::prcomp(work, center = TRUE, scale. = sc)
    evar <- fit$sdev^2
    prop <- evar / sum(evar)
    ev_df <- data.frame(component = paste0("PC", seq_along(evar)),
                        explained_variance = evar,
                        explained_variance_ratio = prop,
                        cumulative_ratio = cumsum(prop))
    tables <- list(list(title = "R stats::prcomp explained variance", rows = df_to_rows(ev_df)))
    metrics <- list(n_samples = nrow(work), n_features = ncol(work), scale = sc, ddof = 1, pc1_var_ratio = prop[1])
    n_sum <- sprintf("%d complete samples x %d features", nrow(work), ncol(work))
  }

  list(metrics = metrics, summary_tables = tables, assumptions = list(), warnings = warns, n_summary = n_sum)
}
