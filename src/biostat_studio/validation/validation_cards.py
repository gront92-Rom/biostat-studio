"""Per-method Validation Card Registry for all 16 registered BioStat Studio methods.

Strict honesty policy:
- `nist_verified` ONLY when tested directly against downloaded official NIST StRD `.dat` files.
- `r_status` stays `pending_r_install` until R runs live on this PC.
- `prism_status` stays `pending_prism_check` until cross-checked against GraphPad Prism 8.0.1 output.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ValidationCard:
    method_id: str
    display_name: str
    primary_package: str
    primary_function: str
    validator_engines: tuple[str, ...]
    checked_metrics: tuple[str, ...]
    numerical_tolerance: str
    python_status: str     # "nist_verified" | "reference_verified" | "unit_verified" | "r_primary_only"
    r_status: str          # "pending_r_install" | "verified"
    prism_status: str      # "pending_prism_check" | "verified" | "n/a"
    notes: str = ""


VALIDATION_CARDS: dict[str, ValidationCard] = {
    "descriptive_stats": ValidationCard(
        "descriptive_stats", "Descriptive statistics", "NumPy / SciPy", "numpy + scipy.stats.t",
        ("R stats", "GraphPad Prism 8"), ("n", "n_missing", "mean", "SD", "SEM", "median", "IQR", "95% CI"),
        "rel=1e-9", "reference_verified", "pending_r_install", "pending_prism_check",
        "Exact ddof=1 SD/SEM and Student t CI verified against closed-form.",
    ),
    "ttest_independent": ValidationCard(
        "ttest_independent", "Welch / Student t-test", "SciPy", "scipy.stats.ttest_ind",
        ("R stats::t.test", "GraphPad Prism 8"), ("t", "df", "p", "95% CI", "mean_diff"),
        "rel=1e-9", "reference_verified", "verified", "pending_prism_check",
        "Welch default (equal_var=False); live R 4.6.2 parity rel=1e-9.",
    ),
    "ttest_paired": ValidationCard(
        "ttest_paired", "Paired t-test", "SciPy", "scipy.stats.ttest_rel",
        ("R stats::t.test(paired=TRUE)", "GraphPad Prism 8"), ("t", "df", "p", "mean_diff", "sd_diff", "95% CI"),
        "rel=1e-9", "reference_verified", "verified", "pending_prism_check",
        "Live R 4.6.2 parity rel=1e-9; blocks duplicate IDs.",
    ),
    "mann_whitney": ValidationCard(
        "mann_whitney", "Mann–Whitney U", "SciPy", "scipy.stats.mannwhitneyu",
        ("R stats::wilcox.test", "GraphPad Prism 8"), ("U", "p", "median_diff"),
        "rel=1e-6 (match tie/continuity)", "reference_verified", "verified", "pending_prism_check",
        "Live R 4.6.2 wilcox.test formula call verified (no paired arg).",
    ),
    "wilcoxon_signed_rank": ValidationCard(
        "wilcoxon_signed_rank", "Wilcoxon signed-rank", "SciPy", "scipy.stats.wilcoxon",
        ("R stats::wilcox.test(paired=TRUE)", "GraphPad Prism 8"), ("W", "p", "median_diff"),
        "rel=1e-4 (match zero_method)", "reference_verified", "verified", "pending_prism_check",
        "Live R 4.6.2 parity verified; explicit zero_method guard.",
    ),
    "kruskal_wallis": ValidationCard(
        "kruskal_wallis", "Kruskal–Wallis", "SciPy", "scipy.stats.kruskal",
        ("R stats::kruskal.test", "GraphPad Prism 8"), ("H", "df", "p"),
        "rel=1e-8", "reference_verified", "verified", "pending_prism_check",
        "Live R 4.6.2 parity rel=1e-8.",
    ),
    "one_way_anova": ValidationCard(
        "one_way_anova", "One-way ANOVA", "Statsmodels (R primary)", "anova_lm(typ=3, Sum) / car::Anova",
        ("NIST StRD (SiRstv, AtmWtAg, SmLs01)", "R car/emmeans", "GraphPad Prism 8"),
        ("df", "SS_between", "SS_within", "F", "R²", "post-hoc p"),
        "rel=1e-4..1e-7 (NIST)", "nist_verified", "verified", "pending_prism_check",
        "Validated vs official NIST StRD SiRstv, AtmWtAg, SmLs01 and live R 4.6.2.",
    ),
    "two_way_anova": ValidationCard(
        "two_way_anova", "Two-way ANOVA", "Statsmodels (R primary)", "anova_lm(typ=3, Sum) / car::Anova",
        ("R car::Anova(type=3)", "GraphPad Prism 8"), ("df", "SS", "F", "interaction F", "p"),
        "rel=1e-8", "reference_verified", "verified", "pending_prism_check",
        "Live R 4.6.2 Type I & Type III SS parity on unbalanced design rel=1e-8.",
    ),
    "rm_anova": ValidationCard(
        "rm_anova", "Repeated-measures ANOVA", "Pingouin (R afex primary)", "pingouin.rm_anova / afex::aov_car",
        ("R afex::aov_car", "GraphPad Prism 8"), ("F", "p_unc", "p_GG_corr", "eps", "sphericity"),
        "rel=1e-6", "reference_verified", "verified", "pending_prism_check",
        "Live R afex 1.5.1 verified (fit$anova_table); blocks silent agg & missing cells; listwise_drop verified.",
    ),
    "mixed_effects": ValidationCard(
        "mixed_effects", "Linear mixed-effects (LMM)", "R lme4+lmerTest (Py validator)", "lmerTest::lmer / statsmodels.MixedLM",
        ("R lme4+lmerTest", "Statsmodels MixedLM (beta/REML only)"),
        ("beta", "SE", "logLik", "group_var", "ddf", "p"),
        "logLik rel=1e-2; p via R KR/Satt", "unit_verified", "verified", "pending_prism_check",
        "Live R lme4 2.1.0 + lmerTest 3.2.1 (Kenward-Roger) & standalone R ZIP verified.",
    ),
    "count_glmm": ValidationCard(
        "count_glmm", "Count / event-rate model", "R glmmTMB (Py GLM validator)", "glmmTMB::glmmTMB / statsmodels.GLM",
        ("R glmmTMB", "Statsmodels GLM (marginal only)"),
        ("log_rate", "rate_ratio", "offset", "dispersion", "AIC"),
        "rel=1e-4 (no-RE Poisson)", "unit_verified", "verified", "n/a",
        "Live R glmmTMB 1.1.15.2 Poisson, nbinom2, nbinom1 with offset + (1|Animal) verified.",
    ),
    "correlation": ValidationCard(
        "correlation", "Correlation (r / rho / tau)", "SciPy", "pearsonr / spearmanr / kendalltau",
        ("R stats::cor.test", "GraphPad Prism 8"), ("r/rho/tau", "p", "95% CI", "n_pairs"),
        "rel=1e-9", "reference_verified", "verified", "pending_prism_check",
        "Live R 4.6.2 parity rel=1e-9; flags repeated subject_col pseudoreplication.",
    ),
    "nonlinear_regression": ValidationCard(
        "nonlinear_regression", "Nonlinear / Linear regression", "SciPy", "curve_fit / linregress",
        ("NIST StRD (Norris)", "R stats::nls", "GraphPad Prism 8"),
        ("intercept/slope or Y0/Plateau/K", "SE", "R²", "half_life"),
        "rel=1e-9..1e-11 (NIST Norris)", "nist_verified", "verified", "pending_prism_check",
        "Linear verified vs NIST Norris.dat; R lm/nls branches explicit (no silent exp_decay).",
    ),
    "dose_response": ValidationCard(
        "dose_response", "Dose–response (4PL / 5PL)", "R drc (Py SciPy validator)", "drc::drm / scipy.optimize.curve_fit",
        ("R drc::drm(LL.4/LL.5)", "GraphPad Prism 8"), ("Bottom", "Top", "log10_EC50", "EC50", "Hill", "R²"),
        "rel=1e-4", "reference_verified", "verified", "pending_prism_check",
        "Live R drc 4.0.0 LL.4, LL.5, and x_is_log10 verified.",
    ),
    "effect_size": ValidationCard(
        "effect_size", "Effect size (g / d)", "Pingouin", "pingouin.compute_effsize",
        ("R effectsize", "Manual Hedges J formula"), ("estimate", "95% CI"),
        "rel=5e-3 (small-df Gamma vs approx J)", "reference_verified", "verified", "n/a",
        "Live R effectsize 1.0.3 verified (~0.26% diff vs Pingouin at df=4: exact Gamma J vs 1-3/(4df-1)).",
    ),
    "pca": ValidationCard(
        "pca", "PCA", "Scikit-learn", "sklearn.decomposition.PCA",
        ("R stats::prcomp",), ("explained_variance", "ratio", "loadings", "ddof"),
        "rel=1e-8 (up to PC ±1 sign)", "reference_verified", "verified", "n/a",
        "Live R stats::prcomp ddof=1 parity rel=1e-8.",
    ),
}


def get_validation_card(method_id: str) -> ValidationCard:
    return VALIDATION_CARDS[method_id]


def format_validation_badge(method_id: str) -> str:
    c = VALIDATION_CARDS.get(method_id)
    if not c:
        return "untracked"
    py_lbl = {
        "nist_verified": "NIST ✓",
        "reference_verified": "Py Ref ✓",
        "unit_verified": "Py Unit ✓",
        "r_primary_only": "R-only",
    }.get(c.python_status, c.python_status)
    r_lbl = "R ✓" if c.r_status == "verified" else "R pending"
    pr_lbl = "" if c.prism_status == "n/a" else (" · Prism ✓" if c.prism_status == "verified" else " · Prism pending")
    return f"{py_lbl} · {r_lbl}{pr_lbl}"
