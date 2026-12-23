"""Explicit Analysis Registry — allowed methods, engines, defaults, and guards.

Architectural rule:
- Only registered methods backed by official Python or R libraries may run.
- Switching engines requires an explicit user choice — never silent fallback.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class EngineOption:
    engine_id: str          # e.g. "python_scipy", "r_lme4"
    label: str              # human-readable label
    runtime: str            # "python" | "r"
    packages: tuple[str, ...]
    function_ref: str       # e.g. "scipy.stats.ttest_ind", "lme4::lmer + lmerTest"
    is_primary: bool = True


@dataclass(frozen=True)
class MethodDefinition:
    method_id: str
    title: str
    category: str
    description: str
    engines: tuple[EngineOption, ...]
    required_roles: tuple[str, ...]
    optional_roles: tuple[str, ...] = ()
    default_options: dict[str, Any] = field(default_factory=dict)
    supports_multiplicity: bool = False
    allowed_multiplicity: tuple[str, ...] = ()


ANALYSIS_METHODS: tuple[MethodDefinition, ...] = (
    MethodDefinition(
        method_id="ttest_independent",
        title="t-test (Independent / Welch or Student)",
        category="Group comparison",
        description="Two independent groups. Defaults to Welch t-test (equal_var=False) without silent switching.",
        engines=(
            EngineOption("python_scipy", "Python / SciPy", "python", ("scipy",), "scipy.stats.ttest_ind", True),
            EngineOption("r_stats", "R / stats", "r", ("stats",), "stats::t.test", False),
        ),
        required_roles=("value_col", "group_col"),
        optional_roles=("subject_col",),
        default_options={"equal_var": False, "alternative": "two-sided", "confidence_level": 0.95},
    ),
    MethodDefinition(
        method_id="ttest_paired",
        title="Paired t-test",
        category="Group comparison",
        description="Two paired conditions measured on the same biological unit or cell.",
        engines=(
            EngineOption("python_scipy", "Python / SciPy", "python", ("scipy",), "scipy.stats.ttest_rel", True),
            EngineOption("r_stats", "R / stats", "r", ("stats",), "stats::t.test(paired=TRUE)", False),
        ),
        required_roles=("value_col", "group_col", "subject_col"),
        default_options={"alternative": "two-sided", "confidence_level": 0.95},
    ),
    MethodDefinition(
        method_id="mann_whitney",
        title="Mann–Whitney U test (Wilcoxon rank-sum)",
        category="Nonparametric",
        description="Two independent groups (nonparametric). Method and tie handling explicitly recorded.",
        engines=(
            EngineOption("python_scipy", "Python / SciPy", "python", ("scipy",), "scipy.stats.mannwhitneyu", True),
            EngineOption("r_stats", "R / stats", "r", ("stats",), "stats::wilcox.test(paired=FALSE)", False),
        ),
        required_roles=("value_col", "group_col"),
        optional_roles=("subject_col",),
        default_options={"alternative": "two-sided", "method": "auto", "continuity": True, "confidence_level": 0.95},
    ),
    MethodDefinition(
        method_id="wilcoxon_signed_rank",
        title="Wilcoxon signed-rank test (Paired)",
        category="Nonparametric",
        description="Two paired conditions (nonparametric). Zero-difference handling explicitly fixed.",
        engines=(
            EngineOption("python_scipy", "Python / SciPy", "python", ("scipy",), "scipy.stats.wilcoxon", True),
            EngineOption("r_stats", "R / stats", "r", ("stats",), "stats::wilcox.test(paired=TRUE)", False),
        ),
        required_roles=("value_col", "group_col", "subject_col"),
        default_options={"alternative": "two-sided", "zero_method": "wilcox", "confidence_level": 0.95},
    ),
    MethodDefinition(
        method_id="kruskal_wallis",
        title="Kruskal–Wallis test",
        category="Nonparametric",
        description="Three or more independent groups (rank-based omnibus test).",
        engines=(
            EngineOption("python_scipy", "Python / SciPy", "python", ("scipy",), "scipy.stats.kruskal", True),
            EngineOption("r_stats", "R / stats", "r", ("stats",), "stats::kruskal.test", False),
        ),
        required_roles=("value_col", "group_col"),
        optional_roles=("subject_col",),
        default_options={"confidence_level": 0.95},
    ),
    MethodDefinition(
        method_id="one_way_anova",
        title="One-way ANOVA (+ post-hoc)",
        category="ANOVA",
        description="Ordinary one-way ANOVA with explicit Type III SS (sum-to-zero contrasts) and optional post-hoc.",
        engines=(
            EngineOption("r_afex_car", "R / afex + car + emmeans", "r", ("car", "emmeans"), "car::Anova(type=3) + emmeans", True),
            EngineOption("python_statsmodels", "Python / Statsmodels", "python", ("statsmodels",), "statsmodels.stats.anova.anova_lm(typ=3)", False),
        ),
        required_roles=("value_col", "group_col"),
        optional_roles=("subject_col",),
        default_options={"ss_type": 3, "p_adjust": "tukey", "confidence_level": 0.95},
        supports_multiplicity=True,
        allowed_multiplicity=("tukey", "holm", "bonferroni", "sidak", "fdr_bh", "none"),
    ),
    MethodDefinition(
        method_id="two_way_anova",
        title="Two-way ANOVA (Factor A × Factor B)",
        category="ANOVA",
        description="Factorial ANOVA with explicit Type III SS and sum-to-zero contrasts (Prism-compatible).",
        engines=(
            EngineOption("r_afex_car", "R / car + emmeans", "r", ("car", "emmeans"), "car::Anova(type=3) + emmeans", True),
            EngineOption("python_statsmodels", "Python / Statsmodels", "python", ("statsmodels",), "statsmodels.stats.anova.anova_lm(typ=3)", False),
        ),
        required_roles=("value_col", "factor_a_col", "factor_b_col"),
        optional_roles=("subject_col",),
        default_options={"ss_type": 3, "p_adjust": "tukey", "confidence_level": 0.95},
        supports_multiplicity=True,
        allowed_multiplicity=("tukey", "holm", "bonferroni", "sidak", "fdr_bh", "none"),
    ),
    MethodDefinition(
        method_id="rm_anova",
        title="Repeated-measures ANOVA",
        category="Repeated measures & Mixed",
        description=(
            "Repeated measures with Greenhouse–Geisser sphericity check. "
            "No silent afex aggregation and no silent switch to mixed-effects on missing cells."
        ),
        engines=(
            EngineOption("r_afex", "R / afex (+ emmeans)", "r", ("afex", "emmeans"), "afex::aov_car(fun_aggregate=NULL)", True),
            EngineOption("python_pingouin", "Python / Pingouin", "python", ("pingouin",), "pingouin.rm_anova(correction=True)", False),
        ),
        required_roles=("value_col", "group_col", "subject_col"),
        optional_roles=("factor_b_col",),
        default_options={
            "allow_afex_aggregation": False,
            "afex_agg_fn": "mean",
            "rm_missing_policy": "error",  # "error" | "listwise_drop" | "explicit_mixed_effects"
            "sphericity_correction": "GG",
            "p_adjust": "holm",
            "confidence_level": 0.95,
        },
        supports_multiplicity=True,
        allowed_multiplicity=("holm", "bonferroni", "sidak", "tukey", "fdr_bh", "none"),
    ),
    MethodDefinition(
        method_id="mixed_effects",
        title="Linear mixed-effects model (LMM)",
        category="Repeated measures & Mixed",
        description=(
            "Hierarchical / nested model (e.g. Value ~ Condition + (1|Animal)). "
            "R uses lme4 + lmerTest (Satterthwaite or Kenward–Roger df). "
            "Statsmodels uses Wald z-tests (validator for fixed betas/REML only on small N)."
        ),
        engines=(
            EngineOption("r_lme4", "R / lme4 + lmerTest", "r", ("lme4", "lmerTest", "emmeans"), "lme4::lmer + lmerTest::anova", True),
            EngineOption("python_statsmodels", "Python / Statsmodels MixedLM", "python", ("statsmodels",), "statsmodels.formula.api.mixedlm", False),
        ),
        required_roles=("value_col", "group_col", "subject_col"),
        optional_roles=("subunit_col", "factor_b_col", "covariate_col"),
        default_options={
            "reml": True,
            "ddf_method": "Satterthwaite",  # "Satterthwaite" | "Kenward-Roger"
            "random_intercept_subunit": False,
            "p_adjust": "holm",
            "confidence_level": 0.95,
        },
        supports_multiplicity=True,
        allowed_multiplicity=("holm", "tukey", "bonferroni", "sidak", "fdr_bh", "none"),
    ),
    MethodDefinition(
        method_id="count_glmm",
        title="Count / event-rate model (GLMM)",
        category="Biomedical specialized",
        description="Poisson / NB2 / zero-inflated count model (e.g. Ca sparks) with optional exposure offset log(area*duration).",
        engines=(
            EngineOption("r_glmmtmb", "R / glmmTMB", "r", ("glmmTMB", "emmeans"), "glmmTMB::glmmTMB", True),
            EngineOption("python_statsmodels", "Python / Statsmodels GLM", "python", ("statsmodels",), "statsmodels.api.GLM(Poisson/NB)", False),
        ),
        required_roles=("value_col", "group_col"),
        optional_roles=("subject_col", "offset_col"),
        default_options={
            "count_family": "nbinom2",  # "poisson" | "nbinom2" | "nbinom1"
            "zero_inflation": False,
            "p_adjust": "holm",
            "confidence_level": 0.95,
        },
        supports_multiplicity=True,
        allowed_multiplicity=("holm", "tukey", "bonferroni", "fdr_bh", "none"),
    ),
    MethodDefinition(
        method_id="correlation",
        title="Correlation (Pearson / Spearman / Kendall)",
        category="XY & Regression",
        description="Bivariate correlation. Uses explicit tie handling and flags nested pseudoreplication if subject_col is repeated.",
        engines=(
            EngineOption("python_scipy", "Python / SciPy", "python", ("scipy",), "scipy.stats.pearsonr / spearmanr / kendalltau", True),
            EngineOption("r_stats", "R / stats", "r", ("stats",), "stats::cor.test", False),
        ),
        required_roles=("x_col", "y_col"),
        optional_roles=("subject_col",),
        default_options={"corr_method": "pearson", "alternative": "two-sided", "confidence_level": 0.95},
    ),
    MethodDefinition(
        method_id="nonlinear_regression",
        title="Nonlinear regression (custom / exp / Hill)",
        category="XY & Regression",
        description="Curve fitting (exponential decay, one-phase assoc, linear, Hill 4PL) with explicit starting values and weighting.",
        engines=(
            EngineOption("python_scipy", "Python / SciPy curve_fit", "python", ("scipy",), "scipy.optimize.curve_fit", True),
            EngineOption("r_stats", "R / stats::nls", "r", ("stats",), "stats::nls", False),
        ),
        required_roles=("x_col", "y_col"),
        default_options={"model_name": "exp_decay", "weighting": "none", "confidence_level": 0.95},
    ),
    MethodDefinition(
        method_id="dose_response",
        title="Dose–response (4PL / 5PL, logEC50)",
        category="Biomedical specialized",
        description="Log-logistic dose–response curve (LL.4 / LL.5) reporting logEC50/IC50, Hill slope, Top/Bottom, and 95% CI.",
        engines=(
            EngineOption("r_drc", "R / drc", "r", ("drc",), "drc::drm(fct=LL.4())", True),
            EngineOption("python_scipy", "Python / SciPy (4PL logEC50)", "python", ("scipy",), "scipy.optimize.curve_fit (LL.4)", False),
        ),
        required_roles=("x_col", "y_col"),
        optional_roles=("group_col",),
        default_options={"drc_model": "LL.4", "x_is_log10": False, "confidence_level": 0.95},
    ),
    MethodDefinition(
        method_id="effect_size",
        title="Effect size (Hedges' g / Cohen's d)",
        category="Effect size & Multivariate",
        description="Standardized mean difference with explicit estimator (Hedges' g, d_z vs d_av) and CI.",
        engines=(
            EngineOption("python_pingouin", "Python / Pingouin", "python", ("pingouin",), "pingouin.compute_effsize", True),
            EngineOption("r_effectsize", "R / effectsize", "r", ("effectsize",), "effectsize::hedges_g / cohens_d", False),
        ),
        required_roles=("value_col", "group_col"),
        optional_roles=("subject_col",),
        default_options={"effect_type": "hedges", "paired": False, "confidence_level": 0.95},
    ),
    MethodDefinition(
        method_id="pca",
        title="Principal Component Analysis (PCA)",
        category="Effect size & Multivariate",
        description="PCA with explicit centering/scaling ddof provenance (ddof=0 sklearn vs ddof=1 R prcomp).",
        engines=(
            EngineOption("python_sklearn", "Python / Scikit-learn", "python", ("sklearn",), "sklearn.decomposition.PCA", True),
            EngineOption("r_stats", "R / stats::prcomp", "r", ("stats",), "stats::prcomp", False),
        ),
        required_roles=("feature_cols",),
        optional_roles=("label_col", "group_col"),
        default_options={"scale": True, "ddof": 1, "n_components": 2, "confidence_level": 0.95},
    ),
    MethodDefinition(
        method_id="descriptive_stats",
        title="Descriptive statistics",
        category="Summary",
        description="Per-group N, missing count, mean, SD, SEM, median, IQR, min/max, 95% CI (t-distribution).",
        engines=(
            EngineOption("python_scipy", "Python / SciPy + NumPy", "python", ("scipy", "numpy"), "numpy + scipy.stats.t", True),
        ),
        required_roles=("value_col",),
        optional_roles=("group_col",),
        default_options={"confidence_level": 0.95},
    ),
)

METHOD_BY_ID: dict[str, MethodDefinition] = {m.method_id: m for m in ANALYSIS_METHODS}


def get_method(method_id: str) -> MethodDefinition:
    if method_id not in METHOD_BY_ID:
        raise KeyError(f"Unregistered statistical method: {method_id!r}")
    return METHOD_BY_ID[method_id]


def get_engine(method_id: str, engine_id: str) -> EngineOption:
    method = get_method(method_id)
    for eng in method.engines:
        if eng.engine_id == engine_id:
            return eng
    allowed = ", ".join(e.engine_id for e in method.engines)
    raise ValueError(
        f"Engine {engine_id!r} is NOT registered for method {method_id!r}. Allowed: {allowed}"
    )


def list_methods_grouped() -> dict[str, list[MethodDefinition]]:
    grouped: dict[str, list[MethodDefinition]] = {}
    for m in ANALYSIS_METHODS:
        grouped.setdefault(m.category, []).append(m)
    return grouped
