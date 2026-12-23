# Explicit installer for BioStat Studio R statistical engine packages (run after installing R).
required <- c(
  "jsonlite",
  "car",
  "afex",
  "lme4",
  "lmerTest",
  "emmeans",
  "glmmTMB",
  "drc",
  "effectsize"
)

missing <- required[!vapply(required, function(p) requireNamespace(p, quietly = TRUE), logical(1))]
if (length(missing) > 0) {
  message("Installing missing R packages: ", paste(missing, collapse = ", "))
  install.packages(missing, repos = "https://cloud.r-project.org")
} else {
  message("All required R packages are already installed.")
}

for (p in required) {
  ver <- if (requireNamespace(p, quietly = TRUE)) as.character(utils::packageVersion(p)) else "MISSING"
  cat(sprintf("%s=%s\n", p, ver))
}
