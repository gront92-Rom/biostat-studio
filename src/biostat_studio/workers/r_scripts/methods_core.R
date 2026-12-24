# Core R statistical methods (official packages only; strict non-silent guards).

df_to_rows <- function(d) {
  d <- as.data.frame(d, check.names = FALSE, stringsAsFactors = FALSE)
  if (nrow(d) == 0) return(list())
  lapply(seq_len(nrow(d)), function(i) as.list(d[i, , drop = FALSE]))
}

check_pseudo_r <- function(df, subject_col, group_col = NULL) {
  if (is.null(subject_col) || !nzchar(subject_col) || !(subject_col %in% names(df))) return(list())
  s <- df[[subject_col]]
  keep <- !is.na(s) & nzchar(trimws(as.character(s)))
  sub <- df[keep, , drop = FALSE]
  if (nrow(sub) == 0) return(list())
  if (!is.null(group_col) && nzchar(group_col) && group_col %in% names(sub)) {
    tab <- table(sub[[subject_col]], sub[[group_col]])
    mx <- max(tab)
  } else {
    tab <- table(sub[[subject_col]])
    mx <- max(tab)
  }
  if (mx > 1) {
    return(list(list(
      code = "PSEUDOREPLICATION_WARNING",
      severity = "warning",
      message = sprintf("Detected up to %d observations per biological unit '%s'. Verify hierarchical model.", mx, subject_col)
    )))
  }
  return(list())
}

run_core_r_method <- function(df, spec, pkg_vers) {
  m <- spec$method_id
  r <- spec$role_mapping
  o <- if (!is.null(spec$options)) spec$options else list()
  conf <- if (!is.null(o$confidence_level)) as.numeric(o$confidence_level) else 0.95
  warns <- list()
  assump <- list()
  tables <- list()
  metrics <- list()
  n_sum <- ""

  if (m == "ttest_independent") {
    vcol <- r$value_col; gcol <- r$group_col
    eq <- isTRUE(o$equal_var)
    alt <- if (!is.null(o$alternative)) o$alternative else "two.sided"
    alt <- sub("two-sided", "two.sided", alt, fixed = TRUE)
    warns <- c(warns, check_pseudo_r(df, r$subject_col, gcol))
    work <- data.frame(y = suppressWarnings(as.numeric(df[[vcol]])), g = as.factor(df[[gcol]]))
    work <- work[!is.na(work$y) & !is.na(work$g), , drop = FALSE]
    work$g <- droplevels(work$g)
    if (nlevels(work$g) != 2) stop("INVALID_GROUP_COUNT: t-test requires 2 groups.")
    fit <- stats::t.test(y ~ g, data = work, var.equal = eq, alternative = alt, conf.level = conf)
    metrics <- list(
      test = if (eq) "Student t-test" else "Welch t-test",
      comparison = paste(levels(work$g)[1], "vs", levels(work$g)[2]),
      statistic_t = unname(fit$statistic),
      df = unname(fit$parameter),
      p_value = fit$p.value,
      ci_low = fit$conf.int[1],
      ci_high = fit$conf.int[2],
      equal_var = eq
    )
    tables <- list(list(title = "R stats::t.test", rows = list(metrics)))
    n_sum <- sprintf("N=%d across 2 groups", nrow(work))

  } else if (m == "ttest_paired") {
    vcol <- r$value_col; gcol <- r$group_col; scol <- r$subject_col
    alt <- sub("two-sided", "two.sided", if (!is.null(o$alternative)) o$alternative else "two.sided", fixed = TRUE)
    work <- data.frame(s = as.character(df[[scol]]), g = as.character(df[[gcol]]), y = suppressWarnings(as.numeric(df[[vcol]])))
    work <- work[!is.na(work$s) & !is.na(work$g), , drop = FALSE]
    if (nrow(work) == 0) stop("INSUFFICIENT_N: No valid rows for paired t-test.")
    dup <- max(table(work$s, work$g))
    if (dup > 1) stop(sprintf("DUPLICATE_WITHIN_SUBJECT_REPLICATES: up to %d rows per (%s, %s).", dup, scol, gcol))
    wide <- stats::reshape(work, idvar = "s", timevar = "g", direction = "wide")
    wide <- wide[stats::complete.cases(wide), , drop = FALSE]
    if (ncol(wide) != 3) stop("INVALID_GROUP_COUNT: Paired t-test requires 2 conditions.")
    fit <- stats::t.test(wide[[2]], wide[[3]], paired = TRUE, alternative = alt, conf.level = conf)
    metrics <- list(comparison = paste(sub("^y\\.", "", names(wide)[2]), "vs", sub("^y\\.", "", names(wide)[3])),
                    statistic_t = unname(fit$statistic), df = unname(fit$parameter), p_value = fit$p.value,
                    mean_diff = unname(fit$estimate), ci_low = fit$conf.int[1], ci_high = fit$conf.int[2], n_pairs = nrow(wide))
    tables <- list(list(title = "R stats::t.test (paired)", rows = list(metrics)))
    n_sum <- sprintf("%d complete pairs", nrow(wide))

  } else if (m == "mann_whitney") {
    vcol <- r$value_col; gcol <- r$group_col
    alt <- sub("two-sided", "two.sided", if (!is.null(o$alternative)) o$alternative else "two.sided", fixed = TRUE)
    cont <- if (!is.null(o$continuity)) isTRUE(o$continuity) else TRUE
    warns <- c(warns, check_pseudo_r(df, r$subject_col, gcol))
    work <- data.frame(y = suppressWarnings(as.numeric(df[[vcol]])), g = droplevels(as.factor(df[[gcol]])))
    work <- work[!is.na(work$y) & !is.na(work$g), , drop = FALSE]
    work$g <- droplevels(work$g)
    if (nlevels(work$g) != 2) stop("INVALID_GROUP_COUNT: Mann-Whitney requires 2 groups.")
    fit <- stats::wilcox.test(y ~ g, data = work, alternative = alt, correct = cont, conf.int = FALSE)
    metrics <- list(comparison = paste(levels(work$g)[1], "vs", levels(work$g)[2]), statistic_U = unname(fit$statistic), p_value = fit$p.value, continuity_correction = cont)
    tables <- list(list(title = "R stats::wilcox.test", rows = list(metrics)))
    n_sum <- sprintf("N=%d across 2 groups", nrow(work))

  } else if (m == "wilcoxon_signed_rank") {
    vcol <- r$value_col; gcol <- r$group_col; scol <- r$subject_col
    work <- data.frame(s = as.character(df[[scol]]), g = as.character(df[[gcol]]), y = suppressWarnings(as.numeric(df[[vcol]])))
    work <- work[!is.na(work$s) & !is.na(work$g), , drop = FALSE]
    if (nrow(work) == 0) stop("INSUFFICIENT_N: No valid paired observations.")
    if (max(table(work$s, work$g)) > 1) stop("DUPLICATE_WITHIN_SUBJECT_REPLICATES: Duplicate paired rows.")
    wd_all <- stats::reshape(work, idvar = "s", timevar = "g", direction = "wide")
    wd <- wd_all[stats::complete.cases(wd_all), , drop = FALSE]
    if (ncol(wd) != 3 || nrow(wd) < 1) stop("INSUFFICIENT_N: Wilcoxon signed-rank requires 2 conditions with >= 1 complete pair.")
    alt <- sub("two-sided", "two.sided", if (!is.null(o$alternative)) o$alternative else "two.sided", fixed = TRUE)
    if (!is.null(o$zero_method) && tolower(as.character(o$zero_method)) != "wilcox") {
      stop(sprintf("INVALID_OPTIONS: R stats::wilcox.test does not support zero_method='%s' (use 'wilcox' or Python SciPy).", o$zero_method))
    }
    fit <- stats::wilcox.test(wd[[2]], wd[[3]], paired = TRUE, alternative = alt)
    metrics <- list(comparison = paste(sub("^y\\.", "", names(wd)[2]), "vs", sub("^y\\.", "", names(wd)[3])), statistic_W = unname(fit$statistic), p_value = fit$p.value, n_pairs = nrow(wd))
    tables <- list(list(title = "R stats::wilcox.test (paired)", rows = list(metrics)))
    n_sum <- sprintf("%d complete pairs", nrow(wd))

  } else if (m == "kruskal_wallis") {
    vcol <- r$value_col; gcol <- r$group_col
    warns <- c(warns, check_pseudo_r(df, r$subject_col, gcol))
    work <- data.frame(y = suppressWarnings(as.numeric(df[[vcol]])), g = droplevels(as.factor(df[[gcol]])))
    work <- work[!is.na(work$y) & !is.na(work$g), , drop = FALSE]
    fit <- stats::kruskal.test(y ~ g, data = work)
    metrics <- list(statistic_H = unname(fit$statistic), df = unname(fit$parameter), p_value = fit$p.value)
    tables <- list(list(title = "R stats::kruskal.test", rows = list(metrics)))
    n_sum <- sprintf("N=%d across %d groups", nrow(work), nlevels(work$g))

  } else if (m %in% c("one_way_anova", "two_way_anova")) {
    vcol <- r$value_col
    p_adj <- if (!is.null(o$p_adjust)) tolower(o$p_adjust) else "tukey"
    ss_type <- if (!is.null(o$ss_type)) as.integer(o$ss_type) else 3L
    old_contr <- options("contrasts")
    on.exit(options(old_contr), add = TRUE)
    options(contrasts = c("contr.sum", "contr.poly"))
    if (m == "one_way_anova") {
      gcol <- r$group_col
      warns <- c(warns, check_pseudo_r(df, r$subject_col, gcol))
      work <- data.frame(y = suppressWarnings(as.numeric(df[[vcol]])), g = droplevels(as.factor(df[[gcol]])))
      work <- work[!is.na(work$y) & !is.na(work$g), , drop = FALSE]
      fit <- stats::lm(y ~ g, data = work)
      av <- if (ss_type == 1L) stats::anova(fit) else car::Anova(fit, type = ss_type)
      emm <- emmeans::emmeans(fit, ~ g)
      pairs_df <- as.data.frame(pairs(emm, adjust = if (p_adj == "fdr_bh") "BH" else p_adj))
      tables <- list(
        list(title = sprintf("%s (Type %d SS, contr.sum)", if (ss_type == 1L) "stats::anova" else "car::Anova", ss_type), rows = df_to_rows(cbind(term = rownames(av), av))),
        list(title = sprintf("emmeans post-hoc (%s)", p_adj), rows = df_to_rows(pairs_df))
      )
      n_sum <- sprintf("N=%d, %d groups", nrow(work), nlevels(work$g))
    } else {
      fa <- r$factor_a_col; fb <- r$factor_b_col
      warns <- c(warns, check_pseudo_r(df, r$subject_col, fa))
      work <- data.frame(y = suppressWarnings(as.numeric(df[[vcol]])),
                         a = as.factor(df[[fa]]),
                         b = as.factor(df[[fb]]))
      work <- work[stats::complete.cases(work), , drop = FALSE]
      work$a <- droplevels(work$a); work$b <- droplevels(work$b)
      fit <- stats::lm(y ~ a * b, data = work)
      av <- if (ss_type == 1L) stats::anova(fit) else car::Anova(fit, type = ss_type)
      emm <- emmeans::emmeans(fit, ~ a * b)
      pairs_df <- as.data.frame(pairs(emm, adjust = if (p_adj == "fdr_bh") "BH" else p_adj))
      tables <- list(
        list(title = sprintf("%s Two-way (Type %d SS, contr.sum)", if (ss_type == 1L) "stats::anova" else "car::Anova", ss_type), rows = df_to_rows(cbind(term = rownames(av), av))),
        list(title = sprintf("emmeans post-hoc (%s)", p_adj), rows = df_to_rows(pairs_df))
      )
      n_sum <- sprintf("N=%d (%s x %s)", nrow(work), fa, fb)
    }
    metrics <- list(ss_type = ss_type, contrasts = "contr.sum", p_adjust = p_adj, r_squared = summary(fit)$r.squared)

  } else if (m == "rm_anova") {
    # CRITICAL GUARD: fun_aggregate = NULL by default — NEVER allow silent afex aggregation!
    vcol <- r$value_col; gcol <- r$group_col; scol <- r$subject_col
    allow_agg <- isTRUE(o$allow_afex_aggregation)
    agg_name <- if (!is.null(o$afex_agg_fn)) as.character(o$afex_agg_fn) else "mean"
    miss_pol <- if (!is.null(o$rm_missing_policy)) as.character(o$rm_missing_policy) else "error"
    p_adj <- if (!is.null(o$p_adjust)) tolower(o$p_adjust) else "holm"

    work <- data.frame(s = as.character(df[[scol]]), g = as.factor(df[[gcol]]), y = suppressWarnings(as.numeric(df[[vcol]])))
    work <- work[!is.na(work$s) & !is.na(work$g), , drop = FALSE]
    dup_tab <- table(work$s, work$g)
    if (max(dup_tab) > 1) {
      if (!allow_agg) {
        stop(sprintf("DUPLICATE_WITHIN_SUBJECT_REPLICATES: Found up to %d rows per (%s, %s). Silent afex aggregation is forbidden.", max(dup_tab), scol, gcol))
      }
      fun_agg <- get(agg_name, mode = "function")
      warns <- c(warns, list(list(
        code = "EXPLICIT_AGGREGATION_APPLIED",
        severity = "warning",
        message = sprintf("Explicit afex fun_aggregate='%s' applied over %d raw rows.", agg_name, nrow(work))
      )))
    } else {
      fun_agg <- NULL
    }
    complete_mask <- stats::complete.cases(work)
    if (any(!complete_mask)) {
      if (miss_pol == "error") {
        stop("RM_MISSING_VALUES: Missing cells present. Explicit listwise_drop or explicit switch to mixed_effects required.")
      }
      if (miss_pol == "explicit_mixed_effects") {
        stop("EXPLICIT_SWITCH_REQUIRED: Switch method explicitly to mixed_effects.")
      }
      if (miss_pol == "listwise_drop") {
        bad_s <- unique(work$s[!complete_mask])
        work <- work[!(work$s %in% bad_s), , drop = FALSE]
        warns <- c(warns, list(list(
          code = "RM_LISTWISE_SUBJECTS_DROPPED",
          severity = "warning",
          message = sprintf("Explicitly dropped %d incomplete subject(s): %s.", length(bad_s), paste(head(bad_s, 10), collapse = ", "))
        )))
      }
    }
    if (length(unique(work$s)) < 2) stop("INSUFFICIENT_N: RM-ANOVA requires >= 2 complete subjects.")
    fit <- afex::aov_car(y ~ Error(s / g), data = work, fun_aggregate = fun_agg, type = 3)
    av_tbl <- as.data.frame(fit$anova_table)
    av_tbl <- cbind(term = rownames(av_tbl), av_tbl)
    emm <- emmeans::emmeans(fit, ~ g)
    pairs_df <- as.data.frame(pairs(emm, adjust = if (p_adj == "fdr_bh") "BH" else p_adj))
    tables <- list(
      list(title = "afex::aov_car (Type III, fun_aggregate explicit)", rows = df_to_rows(av_tbl)),
      list(title = sprintf("emmeans post-hoc (%s)", p_adj), rows = df_to_rows(pairs_df))
    )
    metrics <- list(allow_afex_aggregation = allow_agg, missing_policy = miss_pol, n_subjects = length(unique(work$s)))
    n_sum <- sprintf("%d subjects x %d levels", length(unique(work$s)), nlevels(droplevels(work$g)))

  } else if (m == "mixed_effects") {
    vcol <- r$value_col; gcol <- r$group_col; scol <- r$subject_col
    reml <- if (!is.null(o$reml)) isTRUE(o$reml) else TRUE
    ddf <- if (!is.null(o$ddf_method)) as.character(o$ddf_method) else "Satterthwaite"
    p_adj <- if (!is.null(o$p_adjust)) tolower(o$p_adjust) else "holm"

    work <- data.frame(s = as.factor(df[[scol]]), g = as.factor(df[[gcol]]), y = suppressWarnings(as.numeric(df[[vcol]])))
    work <- work[stats::complete.cases(work), , drop = FALSE]
    fit <- lmerTest::lmer(y ~ g + (1 | s), data = work, REML = reml)
    anv <- as.data.frame(stats::anova(fit, ddf = ddf))
    anv <- cbind(term = rownames(anv), anv)
    coef_df <- as.data.frame(summary(fit)$coefficients)
    coef_df <- cbind(term = rownames(coef_df), coef_df)
    emm <- emmeans::emmeans(fit, ~ g)
    pairs_df <- as.data.frame(pairs(emm, adjust = if (p_adj == "fdr_bh") "BH" else p_adj))
    tables <- list(
      list(title = sprintf("lmerTest::anova (%s df)", ddf), rows = df_to_rows(anv)),
      list(title = "Fixed effects (lme4 + lmerTest)", rows = df_to_rows(coef_df)),
      list(title = sprintf("emmeans post-hoc (%s)", p_adj), rows = df_to_rows(pairs_df))
    )
    metrics <- list(
      formula = sprintf("%s ~ %s + (1|%s)", vcol, gcol, scol),
      reml = reml,
      ddf_method = ddf,
      n_obs = nrow(work),
      n_units = nlevels(work$s),
      logLik = as.numeric(stats::logLik(fit)),
      is_singular = lme4::isSingular(fit)
    )
    if (lme4::isSingular(fit)) {
      warns <- c(warns, list(list(code = "SINGULAR_FIT", severity = "warning", message = "lme4 reported singular random-effect fit.")))
    }
    n_sum <- sprintf("%d obs across %d units (%s)", nrow(work), nlevels(work$s), scol)

  } else if (m == "correlation") {
    xcol <- r$x_col; ycol <- r$y_col
    cm <- if (!is.null(o$corr_method)) tolower(o$corr_method) else "pearson"
    alt <- sub("two-sided", "two.sided", if (!is.null(o$alternative)) o$alternative else "two.sided", fixed = TRUE)
    warns <- c(warns, check_pseudo_r(df, r$subject_col, NULL))
    work <- data.frame(x = suppressWarnings(as.numeric(df[[xcol]])), y = suppressWarnings(as.numeric(df[[ycol]])))
    work <- work[stats::complete.cases(work), , drop = FALSE]
    fit <- stats::cor.test(work$x, work$y, method = cm, alternative = alt, conf.level = conf)
    metrics <- list(method = cm, estimate = unname(fit$estimate), p_value = fit$p.value, n_pairs = nrow(work))
    tables <- list(list(title = sprintf("R stats::cor.test (%s)", cm), rows = list(metrics)))
    n_sum <- sprintf("%d XY pairs", nrow(work))
  }

  list(metrics = metrics, summary_tables = tables, assumptions = assump, warnings = warns, n_summary = n_sum)
}
