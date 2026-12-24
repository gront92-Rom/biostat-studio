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
                  nbinom2 = glmmTMB::nbinom2(),
                  stop(sprintf("INVALID_OPTIONS: Unknown count_family '%s'.", fam_name)))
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
    xcol <- r$x_col; ycol <- r$y_col; gcol <- r$group_col
    fct_name <- if (!is.null(o$drc_model)) toupper(o$drc_model) else "LL.4"
    x_is_log <- isTRUE(o$x_is_log10)
    work <- data.frame(x = suppressWarnings(as.numeric(df[[xcol]])), y = suppressWarnings(as.numeric(df[[ycol]])))
    if (x_is_log) work$x <- 10^(work$x)
    has_grp <- !is.null(gcol) && nzchar(gcol) && gcol %in% names(df)
    if (has_grp) work$g <- as.factor(df[[gcol]])
    work <- work[stats::complete.cases(work), , drop = FALSE]
    if (any(work$x <= 0)) stop("INVALID_OPTIONS: Positive doses required for drc LL.4/LL.5.")
    if (fct_name == "LL.5") {
      fct <- drc::LL.5()
    } else if (fct_name == "LL.4") {
      fct <- drc::LL.4()
    } else {
      stop(sprintf("UNSUPPORTED_MODEL: Unknown drc_model '%s' (expected 'LL.4' or 'LL.5').", fct_name))
    }
    fit <- if (has_grp && nlevels(droplevels(work$g)) > 1) {
      drc::drm(y ~ x, curveid = g, data = work, fct = fct)
    } else {
      drc::drm(y ~ x, data = work, fct = fct)
    }
    sm <- as.data.frame(summary(fit)$coefficients)
    sm <- cbind(param = rownames(sm), sm)
    tables <- list(list(title = sprintf("drc::drm (%s)", fct_name), rows = df_to_rows(sm)))
    metrics <- list(model = fct_name, x_is_log10 = x_is_log, grouped = has_grp, n_points = nrow(work), x_min = min(work$x), x_max = max(work$x))
    n_sum <- sprintf("%d XY points", nrow(work))

  } else if (m == "nonlinear_regression") {
    xcol <- r$x_col; ycol <- r$y_col
    model_name <- if (!is.null(o$model_name)) tolower(o$model_name) else "exp_decay"
    work <- data.frame(x = suppressWarnings(as.numeric(df[[xcol]])), y = suppressWarnings(as.numeric(df[[ycol]])))
    work <- work[stats::complete.cases(work), , drop = FALSE]
    work <- work[order(work$x), , drop = FALSE]
    if (nrow(work) < 4) stop("INSUFFICIENT_N: Curve fitting requires >= 4 valid XY points.")
    if (model_name == "linear") {
      fit <- stats::lm(y ~ x, data = work)
      co <- as.data.frame(summary(fit)$coefficients)
      co <- cbind(param = c("intercept", "slope"), co)
      tables <- list(list(title = "R stats::lm (linear)", rows = df_to_rows(co)))
      metrics <- list(model = "linear", r_squared = summary(fit)$r.squared, n_points = nrow(work), x_min = min(work$x), x_max = max(work$x))
    } else if (model_name == "exp_decay") {
      dx <- diff(range(work$x))
      if (dx <= 0) stop("INVALID_OPTIONS: X values must vary for exponential decay fit.")
      fit <- stats::nls(
        y ~ plateau + (y0 - plateau) * exp(-k * x),
        data = work,
        start = list(y0 = work$y[1], plateau = tail(work$y, 1), k = 1.0 / dx),
        control = stats::nls.control(maxiter = 200, warnOnly = FALSE)
      )
      co <- as.data.frame(summary(fit)$coefficients)
      co <- cbind(param = c("Plateau", "Y0", "K"), co[c("plateau", "y0", "k"), , drop = FALSE])
      tables <- list(list(title = "R stats::nls (exp_decay)", rows = df_to_rows(co)))
      metrics <- list(model = "exp_decay", n_points = nrow(work), x_min = min(work$x), x_max = max(work$x))
    } else {
      stop(sprintf("UNSUPPORTED_MODEL: R nls worker does not support model_name='%s' (use 'linear' or 'exp_decay', or dose_response for 4PL).", model_name))
    }
    n_sum <- sprintf("%d XY points", nrow(work))

  } else if (m == "effect_size") {
    vcol <- r$value_col; gcol <- r$group_col; scol <- r$subject_col
    eff <- if (!is.null(o$effect_type)) tolower(o$effect_type) else "hedges"
    paired <- isTRUE(o$paired)
    if (paired && (is.null(scol) || !nzchar(scol) || !(scol %in% names(df)))) {
      stop("INVALID_OPTIONS: Paired effect size requires subject_col.")
    }
    if (paired) {
      work <- data.frame(s = as.character(df[[scol]]), g = as.character(df[[gcol]]), y = suppressWarnings(as.numeric(df[[vcol]])))
      work <- work[!is.na(work$s) & !is.na(work$g), , drop = FALSE]
      if (nrow(work) == 0 || max(table(work$s, work$g)) > 1) stop("DUPLICATE_WITHIN_SUBJECT_REPLICATES: Duplicate paired rows for effect_size.")
      wd_all <- stats::reshape(work, idvar = "s", timevar = "g", direction = "wide")
      wd <- wd_all[stats::complete.cases(wd_all), , drop = FALSE]
      if (ncol(wd) != 3 || nrow(wd) < 2) stop("INSUFFICIENT_N: Paired effect size requires 2 conditions with >= 2 pairs.")
      es <- if (eff == "cohen") {
        effectsize::cohens_d(wd[[2]], wd[[3]], paired = TRUE, ci = conf)
      } else {
        effectsize::hedges_g(wd[[2]], wd[[3]], paired = TRUE, ci = conf)
      }
    } else {
      work <- data.frame(y = suppressWarnings(as.numeric(df[[vcol]])), g = droplevels(as.factor(df[[gcol]])))
      work <- work[stats::complete.cases(work), , drop = FALSE]
      es <- if (eff == "cohen") {
        effectsize::cohens_d(y ~ g, data = work, ci = conf)
      } else {
        effectsize::hedges_g(y ~ g, data = work, ci = conf)
      }
    }
    es_df <- as.data.frame(es)
    est_col <- grep("^(Cohens_d|Hedges_g)$", names(es_df), value = TRUE)
    if (length(est_col) == 0) {
      num_cols <- names(es_df)[vapply(es_df, is.numeric, logical(1))]
      est_col <- if (length(num_cols) > 0) num_cols[1] else stop("effectsize returned no numeric estimate column.")
    }
    est_val <- as.numeric(es_df[[est_col[1]]][1])
    tables <- list(list(title = sprintf("R effectsize (%s)", eff), rows = df_to_rows(es_df)))
    metrics <- list(effect_type = eff, paired = paired, estimate = est_val, ci_low = es_df$CI_low[1], ci_high = es_df$CI_high[1])
    n_sum <- sprintf("N=%d (%s)", nrow(work), if (paired) "paired" else "independent")

  } else if (m == "pca") {
    fcols <- r$feature_cols
    sc <- if (!is.null(o$scale)) isTRUE(o$scale) else TRUE
    if (!is.null(o$ddof) && as.integer(o$ddof) == 0L) {
      stop("INVALID_OPTIONS: R stats::prcomp always scales with ddof=1. Switch to ddof=1 or Python scikit-learn for ddof=0.")
    }
    work <- df[, fcols, drop = FALSE]
    for (nm in fcols) work[[nm]] <- suppressWarnings(as.numeric(work[[nm]]))
    work <- work[stats::complete.cases(work), , drop = FALSE]
    if (nrow(work) < 2 || ncol(work) < 2) stop("INSUFFICIENT_N: PCA requires >= 2 complete rows and >= 2 features.")
    zero_var <- vapply(work, function(col) stats::sd(col) == 0, logical(1))
    if (sc && any(zero_var)) stop("INVALID_OPTIONS: Zero-variance column(s) cannot be scaled in R prcomp.")
    fit <- stats::prcomp(work, center = TRUE, scale. = sc)
    evar <- fit$sdev^2
    prop <- evar / sum(evar)
    ev_df <- data.frame(component = paste0("PC", seq_along(evar)),
                        explained_variance = evar,
                        explained_variance_ratio = prop,
                        cumulative_ratio = cumsum(prop))
    load_df <- cbind(feature = rownames(fit$rotation), as.data.frame(fit$rotation))
    tables <- list(
      list(title = "R stats::prcomp explained variance", rows = df_to_rows(ev_df)),
      list(title = "Loadings (note: PC sign +-1 is arbitrary)", rows = df_to_rows(load_df))
    )
    metrics <- list(n_samples = nrow(work), n_features = ncol(work), scale = sc, ddof = 1, pc1_var_ratio = prop[1])
    n_sum <- sprintf("%d complete samples x %d features", nrow(work), ncol(work))
  }

  list(metrics = metrics, summary_tables = tables, assumptions = list(), warnings = warns, n_summary = n_sum)
}
