# BioStat Studio isolated Rscript runner (NO rpy2, NO silent fallback, NO silent afex aggregation).

if (!requireNamespace("jsonlite", quietly = TRUE)) {
  stop("MISSING_R_PACKAGE: 'jsonlite' is required. Run: install.packages('jsonlite')", call. = FALSE)
}

get_script_dir <- function() {
  env_dir <- Sys.getenv("BIOSTAT_R_SCRIPTS_DIR", unset = "")
  if (nzchar(env_dir) && dir.exists(env_dir)) {
    return(normalizePath(env_dir))
  }
  cmd_args <- commandArgs(trailingOnly = FALSE)
  file_arg <- grep("^--file=", cmd_args, value = TRUE)
  if (length(file_arg) > 0) {
    return(dirname(normalizePath(sub("^--file=", "", file_arg[1]))))
  }
  return(getwd())
}

source(file.path(get_script_dir(), "methods_core.R"), local = FALSE)
source(file.path(get_script_dir(), "methods_bio.R"), local = FALSE)

write_json_result <- function(out_path, obj) {
  # I(15) preserves significant digits so tiny p-values (< 1e-12) are NEVER rounded to 0.
  jsonlite::write_json(obj, path = out_path, auto_unbox = TRUE, digits = I(15), null = "null", na = "null", pretty = TRUE)
}

check_required_packages <- function(pkgs) {
  missing <- pkgs[!vapply(pkgs, function(p) requireNamespace(p, quietly = TRUE), logical(1))]
  if (length(missing) > 0) {
    stop(sprintf(
      "MISSING_R_PACKAGE: Missing required R package(s): %s. Install with: install.packages(c(%s))",
      paste(missing, collapse = ", "),
      paste(sprintf("'%s'", missing), collapse = ", ")
    ), call. = FALSE)
  }
  vers <- list()
  vers[["R"]] <- R.version.string
  for (p in unique(c("stats", "jsonlite", pkgs))) {
    vers[[p]] <- as.character(utils::packageVersion(p))
  }
  return(vers)
}

run_biostat_job <- function(spec_path, data_path, out_path) {
  t0 <- proc.time()[["elapsed"]]
  method_id <- "unknown"
  engine_id <- "r_unknown"

  res <- tryCatch({
    spec <- jsonlite::fromJSON(spec_path, simplifyVector = TRUE)
    method_id <- spec$method_id
    engine_id <- spec$engine_id
    req_pkgs <- if (!is.null(spec$required_packages)) spec$required_packages else character(0)
    pkg_vers <- check_required_packages(req_pkgs)
    df <- utils::read.csv(data_path, stringsAsFactors = FALSE, check.names = FALSE, na.strings = c("", "NA", "NaN", "null"))

    out <- if (method_id %in% c("ttest_independent", "ttest_paired", "mann_whitney",
                                "wilcoxon_signed_rank", "kruskal_wallis",
                                "one_way_anova", "two_way_anova",
                                "rm_anova", "mixed_effects", "correlation")) {
      run_core_r_method(df, spec, pkg_vers)
    } else if (method_id %in% c("count_glmm", "dose_response", "nonlinear_regression",
                                "effect_size", "pca")) {
      run_bio_r_method(df, spec, pkg_vers)
    } else {
      stop(sprintf("UNKNOWN_METHOD: Method '%s' is not registered in R worker.", method_id), call. = FALSE)
    }

    out$status <- "ok"
    out$error_code <- ""
    out$error_message <- ""
    out$engine_id <- engine_id
    out$engine_version <- R.version.string
    out$package_versions <- pkg_vers
    out$method_id <- method_id
    out$timestamp_utc <- format(Sys.time(), "%Y-%m-%dT%H:%M:%SZ", tz = "UTC")
    out$duration_ms <- (proc.time()[["elapsed"]] - t0) * 1000.0
    out
  }, error = function(e) {
    msg <- conditionMessage(e)
    code <- "R_WORKER_EXCEPTION"
    for (cand in c("MISSING_R_PACKAGE", "DUPLICATE_WITHIN_SUBJECT_REPLICATES",
                   "RM_MISSING_VALUES", "EXPLICIT_SWITCH_REQUIRED", "UNSUPPORTED_MODEL",
                   "INVALID_GROUP_COUNT", "INVALID_OFFSET", "INVALID_OPTIONS",
                   "INSUFFICIENT_N", "UNKNOWN_METHOD")) {
      if (startsWith(msg, cand) || grepl(cand, msg, fixed = TRUE)) {
        code <- cand
        break
      }
    }
    list(
      status = "error",
      error_code = code,
      error_message = msg,
      engine_id = engine_id,
      engine_version = R.version.string,
      package_versions = list(R = R.version.string),
      method_id = method_id,
      metrics = list(),
      summary_tables = list(),
      assumptions = list(),
      warnings = list(),
      n_summary = "error",
      timestamp_utc = format(Sys.time(), "%Y-%m-%dT%H:%M:%SZ", tz = "UTC"),
      duration_ms = (proc.time()[["elapsed"]] - t0) * 1000.0
    )
  })

  write_json_result(out_path, res)
  if (!identical(res$status, "ok")) quit(save = "no", status = 1)
}

if (!interactive() && length(commandArgs(trailingOnly = TRUE)) > 0) {
  args <- commandArgs(trailingOnly = TRUE)
  get_flag <- function(name) {
    idx <- match(name, args)
    if (is.na(idx) || idx == length(args)) stop(paste("Missing argument", name))
    args[idx + 1]
  }
  run_biostat_job(get_flag("--spec"), get_flag("--data"), get_flag("--out"))
}
