"""Isolated Python statistical worker using official libraries ONLY.

Architectural rules enforced:
- No custom reimplementation of statistical tests.
- Missing values remain NaN (never imputed as 0).
- No automatic outlier removal.
- No automatic switching between parametric/nonparametric or engines.
- No silent aggregation of duplicate within-subject observations.
- Advisory assumption checks never alter the selected test.
"""

from __future__ import annotations

import argparse
import importlib.metadata as meta
import json
import math
import sys
import time
from itertools import combinations
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import optimize, stats

from biostat_studio.core.provenance import utc_now_iso


def _pkg_ver(name: str) -> str:
    try:
        return meta.version(name)
    except meta.PackageNotFoundError:
        return "not_installed"


def _safe_float(x: Any) -> float | None:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return v


def _clean_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _clean_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean_obj(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        return _safe_float(obj)
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return _clean_obj(obj.tolist())
    return obj


def _require_pkg(name: str) -> tuple[bool, str]:
    ver = _pkg_ver(name)
    return (ver != "not_installed", ver)


def _normality_and_levene(groups: list[tuple[str, np.ndarray]]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for gname, arr in groups:
        if 3 <= len(arr) <= 5000:
            if np.allclose(arr, arr[0]):
                checks.append({
                    "test": f"Shapiro-Wilk ({gname})",
                    "statistic": None,
                    "p_value": None,
                    "note": "Constant values (zero variance); advisory only.",
                })
            else:
                res = stats.shapiro(arr)
                checks.append({
                    "test": f"Shapiro-Wilk ({gname})",
                    "statistic": _safe_float(res.statistic),
                    "p_value": _safe_float(res.pvalue),
                    "note": "Advisory only — does NOT auto-switch test.",
                })
        else:
            checks.append({
                "test": f"Shapiro-Wilk ({gname})",
                "statistic": None,
                "p_value": None,
                "note": f"Skipped (n={len(arr)}; requires 3..5000).",
            })
    valid_groups = [arr for _, arr in groups if len(arr) >= 2]
    if len(valid_groups) >= 2:
        lev = stats.levene(*valid_groups, center="median")
        checks.append({
            "test": "Brown-Forsythe / Levene (median)",
            "statistic": _safe_float(lev.statistic),
            "p_value": _safe_float(lev.pvalue),
            "note": "Advisory only — does NOT auto-switch equal_var.",
        })
    return checks


def _check_pseudoreplication(
    df: pd.DataFrame,
    subject_col: str | None,
    group_col: str | None = None,
) -> list[dict[str, Any]]:
    if not subject_col or subject_col not in df.columns:
        return []
    sub = df[df[subject_col].notna() & (df[subject_col].astype(str).str.strip() != "")]
    if sub.empty:
        return []
    if group_col and group_col in sub.columns:
        counts = sub.groupby([subject_col, group_col], dropna=True).size()
        scope = f"({subject_col}, {group_col})"
    else:
        counts = sub.groupby(subject_col, dropna=True).size()
        scope = subject_col
    if counts.empty:
        return []
    if int(counts.max()) > 1:
        return [{
            "code": "PSEUDOREPLICATION_WARNING",
            "severity": "warning",
            "message": (
                f"Detected up to {int(counts.max())} observations per {scope} "
                f"(median {float(counts.median()):.1f}, n_obs={int(counts.sum())}, "
                f"n_units={sub[subject_col].nunique()}). Naive test treats them as independent."
            ),
        }]
    return []


def _ci_mean(arr: np.ndarray, conf: float) -> tuple[float | None, float | None]:
    if len(arr) < 2:
        return None, None
    mean = float(np.mean(arr))
    sem = float(stats.sem(arr, ddof=1))
    if sem == 0.0:
        return mean, mean
    lo, hi = stats.t.interval(conf, df=len(arr) - 1, loc=mean, scale=sem)
    return _safe_float(lo), _safe_float(hi)


def _welch_df(a: np.ndarray, b: np.ndarray) -> float | None:
    va = float(np.var(a, ddof=1))
    vb = float(np.var(b, ddof=1))
    na, nb = len(a), len(b)
    sa = va / na
    sb = vb / nb
    denom = (sa ** 2) / (na - 1) + (sb ** 2) / (nb - 1)
    if denom == 0.0:
        return None
    return (sa + sb) ** 2 / denom


def _to_numeric_col(df: pd.DataFrame, col: str) -> tuple[pd.Series, int]:
    ser = pd.to_numeric(df[col], errors="coerce")
    return ser, int(ser.isna().sum())


def _align_paired(df: pd.DataFrame, subject_col: str, group_col: str, value_col: str) -> tuple[list[str], pd.DataFrame, list[dict[str, Any]]]:
    warnings: list[dict[str, Any]] = []
    work = df[[subject_col, group_col, value_col]].copy()
    work[value_col] = pd.to_numeric(work[value_col], errors="coerce")
    work = work[work[subject_col].notna() & work[group_col].notna()]
    dup = work.groupby([subject_col, group_col]).size()
    if int(dup.max()) > 1:
        raise ValueError(
            f"DUPLICATE_WITHIN_SUBJECT_REPLICATES: Found up to {int(dup.max())} rows per "
            f"({subject_col}, {group_col}). BioStat Studio never silently aggregates replicates; "
            f"use a linear mixed-effects model (e.g. (1|{subject_col})) or explicitly summarize first."
        )
    piv = work.pivot(index=subject_col, columns=group_col, values=value_col)
    groups = list(piv.columns)
    if len(groups) != 2:
        raise ValueError(f"Paired two-group test requires exactly 2 groups, found {len(groups)}: {groups}")
    before = len(piv)
    piv_clean = piv.dropna(how="any")
    dropped = before - len(piv_clean)
    if dropped > 0:
        warnings.append({
            "code": "INCOMPLETE_PAIRS_DROPPED",
            "severity": "info",
            "message": f"Dropped {dropped} incomplete pair(s) with missing value in one condition.",
        })
    return [str(g) for g in groups], piv_clean, warnings


def _descriptive_rows(df: pd.DataFrame, value_col: str, group_col: str | None, conf: float) -> tuple[list[dict[str, Any]], int]:
    work = df.copy()
    work["_y"], n_missing_total = _to_numeric_col(work, value_col)
    rows: list[dict[str, Any]] = []
    if group_col and group_col in work.columns:
        grouped = work.groupby(group_col, dropna=True, sort=False)
        items = [(str(k), g["_y"]) for k, g in grouped]
    else:
        items = [("All", work["_y"])]

    for gname, ser in items:
        n_miss = int(ser.isna().sum())
        arr = ser.dropna().to_numpy(dtype=float)
        n = len(arr)
        if n == 0:
            rows.append({"group": gname, "n": 0, "n_missing": n_miss})
            continue
        lo, hi = _ci_mean(arr, conf)
        q25, q75 = np.percentile(arr, [25, 75])
        rows.append({
            "group": gname,
            "n": n,
            "n_missing": n_miss,
            "mean": _safe_float(np.mean(arr)),
            "sd": _safe_float(np.std(arr, ddof=1)) if n > 1 else None,
            "sem": _safe_float(stats.sem(arr, ddof=1)) if n > 1 else None,
            f"ci_low_{int(round(conf*100))}": lo,
            f"ci_high_{int(round(conf*100))}": hi,
            "median": _safe_float(np.median(arr)),
            "iqr": _safe_float(q75 - q25),
            "min": _safe_float(np.min(arr)),
            "max": _safe_float(np.max(arr)),
        })
    return rows, n_missing_total


def execute_analysis(df: pd.DataFrame, spec: dict[str, Any]) -> dict[str, Any]:
    """Run a registered statistical analysis on a pandas DataFrame (long format)."""
    t0 = time.perf_counter()
    method_id = str(spec["method_id"])
    engine_id = str(spec.get("engine_id", "python_scipy"))
    roles = dict(spec.get("role_mapping", {}))
    opts = dict(spec.get("options", {}))
    conf = float(opts.get("confidence_level", 0.95))
    alpha = float(opts.get("alpha", 1.0 - conf))

    pkg_versions = {
        "python": ".".join(map(str, sys.version_info[:3])),
        "numpy": _pkg_ver("numpy"),
        "pandas": _pkg_ver("pandas"),
        "scipy": _pkg_ver("scipy"),
    }

    def err_response(code: str, message: str, warnings: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return _clean_obj({
            "status": "error",
            "error_code": code,
            "error_message": message,
            "engine_id": engine_id,
            "engine_version": f"Python {pkg_versions['python']}",
            "package_versions": pkg_versions,
            "method_id": method_id,
            "metrics": {},
            "summary_tables": [],
            "assumptions": [],
            "warnings": warnings or [],
            "n_summary": "error",
            "timestamp_utc": utc_now_iso(),
            "duration_ms": (time.perf_counter() - t0) * 1000.0,
        })

    try:
        warnings: list[dict[str, Any]] = []
        assumptions: list[dict[str, Any]] = []
        summary_tables: list[dict[str, Any]] = []
        metrics: dict[str, Any] = {}
        n_summary = ""

        # ── Descriptive statistics ────────────────────────────────────────
        if method_id == "descriptive_stats":
            vcol = roles["value_col"]
            gcol = roles.get("group_col") or None
            desc, n_miss = _descriptive_rows(df, vcol, gcol, conf)
            summary_tables.append({"title": "Descriptive statistics", "rows": desc})
            metrics = {"n_groups": len(desc), "n_missing_total": n_miss}
            n_summary = f"{sum(r['n'] for r in desc)} valid, {n_miss} missing across {len(desc)} group(s)"

        # ── Independent t-test (Welch default) ────────────────────────────
        elif method_id == "ttest_independent":
            vcol, gcol = roles["value_col"], roles["group_col"]
            scol = roles.get("subject_col") or None
            equal_var = bool(opts.get("equal_var", False))
            alternative = str(opts.get("alternative", "two-sided"))
            warnings.extend(_check_pseudoreplication(df, scol, gcol))

            work = df[[gcol, vcol]].copy()
            work[vcol], n_miss = _to_numeric_col(work, vcol)
            groups = [(str(k), g[vcol].dropna().to_numpy(dtype=float)) for k, g in work.groupby(gcol, sort=False)]
            if len(groups) != 2:
                return err_response("INVALID_GROUP_COUNT", f"Independent t-test requires exactly 2 groups, found {len(groups)}.")
            (n1, a), (n2, b) = groups
            if len(a) < 2 or len(b) < 2:
                return err_response("INSUFFICIENT_N", f"Each group requires >= 2 valid observations (got {n1}={len(a)}, {n2}={len(b)}).")

            res = stats.ttest_ind(a, b, equal_var=equal_var, alternative=alternative)
            df_val = float(len(a) + len(b) - 2) if equal_var else _welch_df(a, b)
            diff = float(np.mean(a) - np.mean(b))
            ci = res.confidence_interval(confidence_level=conf)
            test_name = "Student t-test (equal variances)" if equal_var else "Welch t-test (unequal variances)"
            metrics = {
                "test": test_name,
                "comparison": f"{n1} - {n2}",
                "mean_diff": diff,
                "statistic_t": float(res.statistic),
                "df": df_val,
                "p_value": float(res.pvalue),
                "ci_low": float(ci.low),
                "ci_high": float(ci.high),
                "confidence_level": conf,
                "alternative": alternative,
                "equal_var": equal_var,
                "n_missing": n_miss,
            }
            assumptions = _normality_and_levene(groups)
            desc, _ = _descriptive_rows(df, vcol, gcol, conf)
            summary_tables.append({"title": "Group summary", "rows": desc})
            summary_tables.append({"title": test_name, "rows": [metrics]})
            n_summary = f"{n1} n={len(a)}, {n2} n={len(b)} (missing={n_miss})"

        # ── Paired t-test ─────────────────────────────────────────────────
        elif method_id == "ttest_paired":
            vcol, gcol, scol = roles["value_col"], roles["group_col"], roles["subject_col"]
            alternative = str(opts.get("alternative", "two-sided"))
            try:
                gnames, piv, p_warns = _align_paired(df, scol, gcol, vcol)
            except ValueError as exc:
                code = "DUPLICATE_WITHIN_SUBJECT_REPLICATES" if "DUPLICATE_WITHIN_SUBJECT_REPLICATES" in str(exc) else "INVALID_PAIRED_DATA"
                return err_response(code, str(exc))
            warnings.extend(p_warns)
            if len(piv) < 2:
                return err_response("INSUFFICIENT_N", f"Paired t-test requires >= 2 complete pairs, got {len(piv)}.")
            a = piv.iloc[:, 0].to_numpy(dtype=float)
            b = piv.iloc[:, 1].to_numpy(dtype=float)
            diffs = a - b
            res = stats.ttest_rel(a, b, alternative=alternative)
            ci = res.confidence_interval(confidence_level=conf)
            metrics = {
                "test": "Paired t-test",
                "comparison": f"{gnames[0]} - {gnames[1]}",
                "n_pairs": len(piv),
                "mean_diff": float(np.mean(diffs)),
                "sd_diff": float(np.std(diffs, ddof=1)),
                "statistic_t": float(res.statistic),
                "df": float(len(piv) - 1),
                "p_value": float(res.pvalue),
                "ci_low": float(ci.low),
                "ci_high": float(ci.high),
                "confidence_level": conf,
                "alternative": alternative,
            }
            assumptions = _normality_and_levene([("Differences", diffs)])
            summary_tables.append({"title": "Paired t-test", "rows": [metrics]})
            n_summary = f"{len(piv)} complete pairs ({gnames[0]} vs {gnames[1]})"

        # ── Mann-Whitney U ────────────────────────────────────────────────
        elif method_id == "mann_whitney":
            vcol, gcol = roles["value_col"], roles["group_col"]
            scol = roles.get("subject_col") or None
            alternative = str(opts.get("alternative", "two-sided"))
            mw_method = str(opts.get("method", "auto"))
            continuity = bool(opts.get("continuity", True))
            warnings.extend(_check_pseudoreplication(df, scol, gcol))

            work = df[[gcol, vcol]].copy()
            work[vcol], n_miss = _to_numeric_col(work, vcol)
            groups = [(str(k), g[vcol].dropna().to_numpy(dtype=float)) for k, g in work.groupby(gcol, sort=False)]
            if len(groups) != 2:
                return err_response("INVALID_GROUP_COUNT", f"Mann-Whitney requires exactly 2 groups, found {len(groups)}.")
            (n1, a), (n2, b) = groups
            if len(a) < 1 or len(b) < 1:
                return err_response("INSUFFICIENT_N", "Both groups must have >= 1 valid value.")
            res = stats.mannwhitneyu(a, b, alternative=alternative, method=mw_method, use_continuity=continuity)
            metrics = {
                "test": "Mann-Whitney U",
                "comparison": f"{n1} vs {n2}",
                "statistic_U": float(res.statistic),
                "p_value": float(res.pvalue),
                "method": mw_method,
                "continuity_correction": continuity,
                "alternative": alternative,
                "median_diff": float(np.median(a) - np.median(b)),
                "n_missing": n_miss,
            }
            desc, _ = _descriptive_rows(df, vcol, gcol, conf)
            summary_tables.append({"title": "Group summary", "rows": desc})
            summary_tables.append({"title": "Mann-Whitney U test", "rows": [metrics]})
            n_summary = f"{n1} n={len(a)}, {n2} n={len(b)} (missing={n_miss})"

        # ── Wilcoxon signed-rank ──────────────────────────────────────────
        elif method_id == "wilcoxon_signed_rank":
            vcol, gcol, scol = roles["value_col"], roles["group_col"], roles["subject_col"]
            alternative = str(opts.get("alternative", "two-sided"))
            zero_method = str(opts.get("zero_method", "wilcox"))
            try:
                gnames, piv, p_warns = _align_paired(df, scol, gcol, vcol)
            except ValueError as exc:
                code = "DUPLICATE_WITHIN_SUBJECT_REPLICATES" if "DUPLICATE_WITHIN_SUBJECT_REPLICATES" in str(exc) else "INVALID_PAIRED_DATA"
                return err_response(code, str(exc))
            warnings.extend(p_warns)
            a = piv.iloc[:, 0].to_numpy(dtype=float)
            b = piv.iloc[:, 1].to_numpy(dtype=float)
            if len(a) < 1:
                return err_response("INSUFFICIENT_N", "No complete pairs available.")
            res = stats.wilcoxon(a, b, zero_method=zero_method, alternative=alternative)
            metrics = {
                "test": "Wilcoxon signed-rank",
                "comparison": f"{gnames[0]} vs {gnames[1]}",
                "n_pairs": len(piv),
                "statistic_W": float(res.statistic),
                "p_value": float(res.pvalue),
                "zero_method": zero_method,
                "alternative": alternative,
                "median_diff": float(np.median(a - b)),
            }
            summary_tables.append({"title": "Wilcoxon signed-rank", "rows": [metrics]})
            n_summary = f"{len(piv)} complete pairs ({gnames[0]} vs {gnames[1]})"

        # ── Kruskal-Wallis ────────────────────────────────────────────────
        elif method_id == "kruskal_wallis":
            vcol, gcol = roles["value_col"], roles["group_col"]
            scol = roles.get("subject_col") or None
            warnings.extend(_check_pseudoreplication(df, scol, gcol))
            work = df[[gcol, vcol]].copy()
            work[vcol], n_miss = _to_numeric_col(work, vcol)
            groups = [(str(k), g[vcol].dropna().to_numpy(dtype=float)) for k, g in work.groupby(gcol, sort=False)]
            groups = [(k, arr) for k, arr in groups if len(arr) > 0]
            if len(groups) < 2:
                return err_response("INVALID_GROUP_COUNT", "Kruskal-Wallis requires >= 2 non-empty groups.")
            res = stats.kruskal(*[arr for _, arr in groups])
            metrics = {
                "test": "Kruskal-Wallis H",
                "statistic_H": float(res.statistic),
                "df": float(len(groups) - 1),
                "p_value": float(res.pvalue),
                "n_groups": len(groups),
                "n_missing": n_miss,
            }
            desc, _ = _descriptive_rows(df, vcol, gcol, conf)
            summary_tables.append({"title": "Group summary", "rows": desc})
            summary_tables.append({"title": "Kruskal-Wallis test", "rows": [metrics]})
            n_summary = ", ".join(f"{k} n={len(arr)}" for k, arr in groups)

        # ── One-way & Two-way ANOVA (explicit Type III SS, Sum contrasts) ─
        elif method_id in ("one_way_anova", "two_way_anova"):
            ok, sm_ver = _require_pkg("statsmodels")
            if not ok:
                return err_response("MISSING_PYTHON_PACKAGE", "statsmodels is not installed.")
            pkg_versions["statsmodels"] = sm_ver
            import statsmodels.formula.api as smf
            from statsmodels.stats.anova import anova_lm
            from statsmodels.stats.multicomp import pairwise_tukeyhsd
            from statsmodels.stats.multitest import multipletests

            ss_type = int(opts.get("ss_type", 3))
            p_adjust = str(opts.get("p_adjust", "tukey")).lower()
            vcol = roles["value_col"]
            scol = roles.get("subject_col") or None

            if method_id == "one_way_anova":
                gcol = roles["group_col"]
                warnings.extend(_check_pseudoreplication(df, scol, gcol))
                work = df[[gcol, vcol]].copy()
                work["_y"], n_miss = _to_numeric_col(work, vcol)
                work["_g"] = work[gcol].astype(str)
                work = work[work[gcol].notna() & work["_y"].notna()]
                if work["_g"].nunique() < 2:
                    return err_response("INVALID_GROUP_COUNT", "One-way ANOVA requires >= 2 groups.")
                formula = "_y ~ C(_g, Sum)"
                model = smf.ols(formula, data=work).fit()
                aov = anova_lm(model, typ=ss_type)
                grps = [(str(k), g["_y"].to_numpy(dtype=float)) for k, g in work.groupby("_g", sort=False)]
                assumptions = _normality_and_levene(grps)
                desc, _ = _descriptive_rows(df, vcol, gcol, conf)
                summary_tables.append({"title": "Group summary", "rows": desc})

                # Post-hoc
                posthoc_rows: list[dict[str, Any]] = []
                unique_g = list(work["_g"].unique())
                if len(unique_g) >= 2 and p_adjust != "none_skip":
                    if p_adjust == "tukey":
                        tk = pairwise_tukeyhsd(endog=work["_y"], groups=work["_g"], alpha=alpha)
                        tk_tbl = tk._results_table.data
                        hdr = tk_tbl[0]
                        for row in tk_tbl[1:]:
                            posthoc_rows.append(dict(zip(hdr, row)))
                        summary_tables.append({"title": "Post-hoc: Tukey HSD", "rows": posthoc_rows})
                    else:
                        pairs = list(combinations(unique_g, 2))
                        raw_p = []
                        pair_recs = []
                        for g1, g2 in pairs:
                            x1 = work.loc[work["_g"] == g1, "_y"].to_numpy(dtype=float)
                            x2 = work.loc[work["_g"] == g2, "_y"].to_numpy(dtype=float)
                            tt = stats.ttest_ind(x1, x2, equal_var=False)
                            raw_p.append(float(tt.pvalue))
                            pair_recs.append({"comparison": f"{g1} vs {g2}", "mean_diff": float(np.mean(x1) - np.mean(x2)), "t_welch": float(tt.statistic), "p_raw": float(tt.pvalue)})
                        if p_adjust == "none":
                            for r in pair_recs:
                                r["p_adj"] = r["p_raw"]
                                r["method"] = "none"
                        else:
                            _, padj, _, _ = multipletests(raw_p, alpha=alpha, method=p_adjust)
                            for r, pa in zip(pair_recs, padj):
                                r["p_adj"] = float(pa)
                                r["method"] = f"Welch pairwise + {p_adjust}"
                        summary_tables.append({"title": f"Post-hoc ({p_adjust})", "rows": pair_recs})
                n_summary = f"N={len(work)}, {len(unique_g)} groups, missing={n_miss}"
            else:
                fa, fb = roles["factor_a_col"], roles["factor_b_col"]
                warnings.extend(_check_pseudoreplication(df, scol, fa))
                work = df[[fa, fb, vcol]].copy()
                work["_y"], n_miss = _to_numeric_col(work, vcol)
                work["_a"] = work[fa].astype(str)
                work["_b"] = work[fb].astype(str)
                work = work[work[fa].notna() & work[fb].notna() & work["_y"].notna()]
                if work["_a"].nunique() < 2 or work["_b"].nunique() < 2:
                    return err_response("INVALID_GROUP_COUNT", "Two-way ANOVA requires >= 2 levels in both factors.")
                formula = "_y ~ C(_a, Sum) * C(_b, Sum)"
                model = smf.ols(formula, data=work).fit()
                aov = anova_lm(model, typ=ss_type)
                n_summary = f"N={len(work)}, {fa}={work['_a'].nunique()} × {fb}={work['_b'].nunique()}, missing={n_miss}"

            aov_rows = []
            for term, row in aov.iterrows():
                rec = {"term": str(term)}
                for col_k, val_k in row.items():
                    rec[str(col_k)] = _safe_float(val_k)
                aov_rows.append(rec)
            summary_tables.append({"title": f"ANOVA Table (Type {ss_type} SS, Sum contrasts)", "rows": aov_rows})
            metrics = {
                "ss_type": ss_type,
                "contrasts": "Sum (sum-to-zero, Prism-compatible)",
                "r_squared": _safe_float(model.rsquared),
                "adj_r_squared": _safe_float(model.rsquared_adj),
                "n_valid": len(work),
                "n_missing": n_miss,
                "anova_terms": aov_rows,
            }

        # ── Repeated-measures ANOVA (Pingouin, NO silent agg/switch) ─────
        elif method_id == "rm_anova":
            ok, pg_ver = _require_pkg("pingouin")
            if not ok:
                return err_response("MISSING_PYTHON_PACKAGE", "pingouin is not installed.")
            pkg_versions["pingouin"] = pg_ver
            import pingouin as pg

            vcol, gcol, scol = roles["value_col"], roles["group_col"], roles["subject_col"]
            allow_agg = bool(opts.get("allow_afex_aggregation", False))
            agg_fn = str(opts.get("afex_agg_fn", "mean"))
            missing_policy = str(opts.get("rm_missing_policy", "error"))

            work = df[[scol, gcol, vcol]].copy()
            work["_y"], n_miss = _to_numeric_col(work, vcol)
            work = work[work[scol].notna() & work[gcol].notna()]

            dup = work.groupby([scol, gcol]).size()
            if not dup.empty and int(dup.max()) > 1:
                if not allow_agg:
                    return err_response(
                        "DUPLICATE_WITHIN_SUBJECT_REPLICATES",
                        f"Found up to {int(dup.max())} rows per ({scol}, {gcol}). "
                        f"Silent aggregation is FORBIDDEN. Either switch to mixed_effects or "
                        f"explicitly opt in to aggregation ({agg_fn}).",
                    )
                n_before = len(work)
                work = work.groupby([scol, gcol], as_index=False)["_y"].agg(agg_fn)
                warnings.append({
                    "code": "EXPLICIT_AGGREGATION_APPLIED",
                    "severity": "warning",
                    "message": f"Aggregated {n_before} rows into {len(work)} ({scol}, {gcol}) cells using '{agg_fn}'.",
                })

            # Check completeness per subject across all levels
            levels = list(work[gcol].unique())
            piv = work.pivot(index=scol, columns=gcol, values="_y")
            incomplete_ids = [str(idx) for idx, r in piv.iterrows() if r.isna().any()]
            if incomplete_ids:
                if missing_policy == "error":
                    return err_response(
                        "RM_MISSING_VALUES",
                        f"Missing value(s) in subject(s): {', '.join(incomplete_ids[:10])}. "
                        f"BioStat Studio will NOT silently drop subjects or switch to mixed-effects. "
                        f"Choose rm_missing_policy='listwise_drop' or explicitly select mixed_effects.",
                    )
                if missing_policy == "explicit_mixed_effects":
                    return err_response(
                        "EXPLICIT_SWITCH_REQUIRED",
                        "Missing data present for RM-ANOVA. Switch engine/method explicitly to mixed_effects.",
                    )
                if missing_policy == "listwise_drop":
                    work = work[~work[scol].astype(str).isin(set(incomplete_ids))]
                    warnings.append({
                        "code": "RM_LISTWISE_SUBJECTS_DROPPED",
                        "severity": "warning",
                        "message": f"Explicitly dropped {len(incomplete_ids)} incomplete subject(s): {', '.join(incomplete_ids[:10])}.",
                    })

            if work[scol].nunique() < 2 or len(levels) < 2:
                return err_response("INSUFFICIENT_N", "RM-ANOVA requires >= 2 complete subjects and >= 2 within-subject levels.")

            rm_df = pg.rm_anova(data=work, dv="_y", within=gcol, subject=scol, detailed=True, correction=True)
            rm_rows = [{str(k): _clean_obj(v) for k, v in rec.items()} for rec in rm_df.to_dict(orient="records")]
            summary_tables.append({"title": "Repeated-measures ANOVA (Pingouin, GG correction)", "rows": rm_rows})
            first = rm_rows[0] if rm_rows else {}
            def _pick_key(d: dict[str, Any], *keys: str) -> Any:
                for k in keys:
                    if k in d and d[k] is not None:
                        return d[k]
                return None

            metrics = {
                "test": "Repeated-measures ANOVA",
                "n_subjects": int(work[scol].nunique()),
                "n_levels": len(levels),
                "F": _pick_key(first, "F"),
                "p_unc": _pick_key(first, "p-unc", "p_unc"),
                "p_GG_corr": _pick_key(first, "p-GG-corr", "p_GG_corr"),
                "eps": _pick_key(first, "eps"),
                "sphericity_p": _pick_key(first, "p_spher", "p-spher"),
                "missing_policy": missing_policy,
            }
            n_summary = f"{int(work[scol].nunique())} subjects × {len(levels)} levels (missing={n_miss})"

        # ── Linear Mixed-Effects (Statsmodels MixedLM validator) ──────────
        elif method_id == "mixed_effects":
            ok, sm_ver = _require_pkg("statsmodels")
            if not ok:
                return err_response("MISSING_PYTHON_PACKAGE", "statsmodels is not installed.")
            pkg_versions["statsmodels"] = sm_ver
            import statsmodels.formula.api as smf

            vcol, gcol, scol = roles["value_col"], roles["group_col"], roles["subject_col"]
            reml = bool(opts.get("reml", True))
            fb = roles.get("factor_b_col") or None
            cols_needed = [scol, gcol, vcol] + ([fb] if fb and fb in df.columns else [])
            work = df[cols_needed].copy()
            work["_y"], n_miss = _to_numeric_col(work, vcol)
            work["_g"] = work[gcol].astype(str)
            work["_s"] = work[scol].astype(str)
            work = work[work[scol].notna() & work[gcol].notna() & work["_y"].notna()]
            if fb and fb in work.columns:
                work = work[work[fb].notna()].copy()
                work["_b"] = work[fb].astype(str)
                formula = "_y ~ C(_g) * C(_b)"
            else:
                formula = "_y ~ C(_g)"
            if work["_s"].nunique() < 2:
                return err_response("INSUFFICIENT_N", "Mixed-effects model requires >= 2 biological units (groups).")

            warnings.append({
                "code": "WALD_Z_SMALL_N_CAUTION",
                "severity": "warning",
                "message": (
                    "Statsmodels MixedLM uses Wald z-tests (NOT Satterthwaite/Kenward-Roger df). "
                    "Use R / lme4 + lmerTest as primary engine for small-N biomedical inference."
                ),
            })

            md = smf.mixedlm(formula, data=work, groups=work["_s"])
            mdf = md.fit(reml=reml)
            coef_rows = []
            ci_df = mdf.conf_int(alpha=alpha)
            for name in mdf.params.index:
                coef_rows.append({
                    "term": str(name),
                    "estimate": _safe_float(mdf.params[name]),
                    "se": _safe_float(mdf.bse[name]),
                    "z": _safe_float(mdf.tvalues[name]),
                    "p_wald": _safe_float(mdf.pvalues[name]),
                    "ci_low": _safe_float(ci_df.loc[name, 0]),
                    "ci_high": _safe_float(ci_df.loc[name, 1]),
                })
            summary_tables.append({"title": "Fixed effects (Statsmodels MixedLM — Wald z)", "rows": coef_rows})
            metrics = {
                "formula": f"{formula} + (1|{scol})",
                "reml": reml,
                "n_obs": len(work),
                "n_groups": int(work["_s"].nunique()),
                "log_likelihood": _safe_float(mdf.llf),
                "group_var": _safe_float(mdf.cov_re.iloc[0, 0]) if mdf.cov_re.size > 0 else None,
                "resid_var": _safe_float(mdf.scale),
                "converged": bool(mdf.converged),
            }
            n_summary = f"{len(work)} obs in {int(work['_s'].nunique())} units ({scol}), missing={n_miss}"

        # ── Count model (Statsmodels GLM Poisson / NB2 validator) ─────────
        elif method_id == "count_glmm":
            ok, sm_ver = _require_pkg("statsmodels")
            if not ok:
                return err_response("MISSING_PYTHON_PACKAGE", "statsmodels is not installed.")
            pkg_versions["statsmodels"] = sm_ver
            import statsmodels.api as sm
            import statsmodels.formula.api as smf

            vcol, gcol = roles["value_col"], roles["group_col"]
            ocol = roles.get("offset_col") or None
            scol = roles.get("subject_col") or None
            count_fam = str(opts.get("count_family", "poisson")).lower()
            warnings.extend(_check_pseudoreplication(df, scol, gcol))
            if scol:
                warnings.append({
                    "code": "NO_RANDOM_EFFECT_IN_PYTHON_GLM",
                    "severity": "warning",
                    "message": "Python Statsmodels GLM omits random intercepts (1|subject). Use R / glmmTMB for hierarchical count GLMM.",
                })

            cols_needed = [gcol, vcol] + ([ocol] if ocol and ocol in df.columns else [])
            work = df[cols_needed].copy()
            work["_y"], n_miss = _to_numeric_col(work, vcol)
            work["_g"] = work[gcol].astype(str)
            offset_arr = None
            if ocol and ocol in work.columns:
                exp_s, _ = _to_numeric_col(work, ocol)
                work["_exp"] = exp_s
                work = work[work["_y"].notna() & work[gcol].notna() & work["_exp"].notna()]
                if (work["_exp"] <= 0).any():
                    return err_response("INVALID_OFFSET", f"Exposure offset column '{ocol}' must be strictly positive (> 0).")
                offset_arr = np.log(work["_exp"].to_numpy(dtype=float))
            else:
                work = work[work["_y"].notna() & work[gcol].notna()]

            if (work["_y"] < 0).any():
                return err_response("INVALID_COUNT", "Count values must be non-negative.")

            if count_fam == "nbinom1":
                return err_response(
                    "UNSUPPORTED_MODEL",
                    "Python Statsmodels GLM validator does not support nbinom1. Select R / glmmTMB.",
                )
            if count_fam == "poisson":
                family = sm.families.Poisson()
            elif count_fam in ("nbinom2", "nb", "nbinom"):
                family = sm.families.NegativeBinomial(alpha=1.0)
                warnings.append({
                    "code": "FIXED_NB_DISPERSION",
                    "severity": "warning",
                    "message": "Python Statsmodels GLM NegativeBinomial uses fixed alpha=1.0. Use R / glmmTMB for estimated dispersion.",
                })
            else:
                return err_response("INVALID_OPTIONS", f"Unknown count_family: {count_fam}")
            glm = smf.glm("_y ~ C(_g)", data=work, family=family, offset=offset_arr).fit()
            dispersion = float(glm.pearson_chi2 / glm.df_resid) if glm.df_resid > 0 else None
            ci_df = glm.conf_int(alpha=alpha)
            coef_rows = []
            for nm in glm.params.index:
                b = float(glm.params[nm])
                coef_rows.append({
                    "term": str(nm),
                    "log_estimate": _safe_float(b),
                    "rate_ratio_exp": _safe_float(math.exp(b)),
                    "se": _safe_float(glm.bse[nm]),
                    "z": _safe_float(glm.tvalues[nm]),
                    "p_value": _safe_float(glm.pvalues[nm]),
                    "ci_low_rr": _safe_float(math.exp(float(ci_df.loc[nm, 0]))),
                    "ci_high_rr": _safe_float(math.exp(float(ci_df.loc[nm, 1]))),
                })
            summary_tables.append({"title": f"Count GLM ({family.__class__.__name__})", "rows": coef_rows})
            metrics = {
                "family": family.__class__.__name__,
                "offset_col": ocol,
                "n_obs": len(work),
                "n_zeros": int((work["_y"] == 0).sum()),
                "pearson_dispersion": _safe_float(dispersion),
                "aic": _safe_float(glm.aic),
                "deviance": _safe_float(glm.deviance),
            }
            n_summary = f"{len(work)} obs ({int((work['_y']==0).sum())} zeros), missing={n_miss}"

        # ── Correlation ───────────────────────────────────────────────────
        elif method_id == "correlation":
            xcol, ycol = roles["x_col"], roles["y_col"]
            scol = roles.get("subject_col") or None
            cmethod = str(opts.get("corr_method", "pearson")).lower()
            alternative = str(opts.get("alternative", "two-sided"))
            warnings.extend(_check_pseudoreplication(df, scol, None))

            work = df[[xcol, ycol]].copy()
            work["_x"], mx = _to_numeric_col(work, xcol)
            work["_y"], my = _to_numeric_col(work, ycol)
            work = work.dropna(subset=["_x", "_y"])
            x = work["_x"].to_numpy(dtype=float)
            y = work["_y"].to_numpy(dtype=float)
            if len(x) < 3:
                return err_response("INSUFFICIENT_N", f"Correlation requires >= 3 complete XY pairs, got {len(x)}.")
            if cmethod == "pearson":
                res = stats.pearsonr(x, y, alternative=alternative)
                r_val = float(res.statistic)
                ci = res.confidence_interval(confidence_level=conf)
                ci_lo, ci_hi = float(ci.low), float(ci.high)
                stat_name = "r"
            elif cmethod == "spearman":
                res = stats.spearmanr(x, y, alternative=alternative)
                r_val = float(res.statistic)
                ci_lo, ci_hi = None, None
                stat_name = "rho"
            elif cmethod == "kendall":
                res = stats.kendalltau(x, y, alternative=alternative)
                r_val = float(res.statistic)
                ci_lo, ci_hi = None, None
                stat_name = "tau"
            else:
                return err_response("INVALID_OPTION", f"Unsupported correlation method: {cmethod}")
            metrics = {
                "method": cmethod,
                stat_name: r_val,
                "r_squared": r_val ** 2 if cmethod == "pearson" else None,
                "p_value": float(res.pvalue),
                "ci_low": ci_lo,
                "ci_high": ci_hi,
                "n_pairs": len(x),
                "alternative": alternative,
            }
            summary_tables.append({"title": f"{cmethod.title()} correlation", "rows": [metrics]})
            n_summary = f"{len(x)} XY pairs (missing x={mx}, y={my})"

        # ── Nonlinear regression & Dose-response (4PL logEC50) ────────────
        elif method_id in ("nonlinear_regression", "dose_response"):
            if method_id == "dose_response" and str(opts.get("drc_model", "LL.4")).upper() == "LL.5":
                return err_response(
                    "UNSUPPORTED_MODEL",
                    "Python SciPy validator supports LL.4 only (no silent downgrade from LL.5). Select R / drc for LL.5.",
                )
            gcol_opt = roles.get("group_col") or None
            if method_id == "dose_response" and gcol_opt and gcol_opt in df.columns and df[gcol_opt].dropna().nunique() > 1:
                return err_response(
                    "UNSUPPORTED_MODEL",
                    "Python SciPy dose_response fits a single curve only (refusing to silently pool groups). Select R / drc for grouped curves.",
                )
            xcol, ycol = roles["x_col"], roles["y_col"]
            model_name = "ll4" if method_id == "dose_response" else str(opts.get("model_name", "exp_decay"))
            x_is_log = bool(opts.get("x_is_log10", False))

            work = df[[xcol, ycol]].copy()
            work["_x"], mx = _to_numeric_col(work, xcol)
            work["_y"], my = _to_numeric_col(work, ycol)
            work = work.dropna(subset=["_x", "_y"])
            x = work["_x"].to_numpy(dtype=float)
            y = work["_y"].to_numpy(dtype=float)
            if len(x) < 4:
                return err_response("INSUFFICIENT_N", f"Curve fitting requires >= 4 valid XY points, got {len(x)}.")

            x_min_val = float(np.min(x))
            x_max_val = float(np.max(x))
            n_grid = 80
            fit_curve: dict[str, Any] | None = None

            if model_name in ("ll4", "hill_4pl"):
                if not x_is_log:
                    if (x <= 0).any():
                        return err_response("INVALID_DOSE", "Positive X values required when x_is_log10=False.")
                    lx = np.log10(x)
                else:
                    lx = x

                def fn(logx: np.ndarray, bottom: float, top: float, log_ec50: float, hill: float) -> np.ndarray:
                    return bottom + (top - bottom) / (1.0 + np.power(10.0, (log_ec50 - logx) * hill))

                p0 = [float(np.min(y)), float(np.max(y)), float(np.median(lx)), 1.0]
                names = ["bottom", "top", "log10_EC50", "hill_slope"]
                popt, pcov = optimize.curve_fit(fn, lx, y, p0=p0, maxfev=20000)
                yhat = fn(lx, *popt)
                dof = max(len(y) - len(popt), 1)
                t_crit = float(stats.t.ppf(0.5 + conf / 2.0, dof))
                cov_finite = bool(np.all(np.isfinite(pcov)))
                se = np.sqrt(np.maximum(np.diag(pcov), 0.0)) if cov_finite else np.full(len(popt), np.nan)
                param_rows = [
                    {
                        "param": nm,
                        "estimate": float(pv),
                        "se": _safe_float(sv),
                        "ci_low": _safe_float(pv - t_crit * sv) if np.isfinite(sv) else None,
                        "ci_high": _safe_float(pv + t_crit * sv) if np.isfinite(sv) else None,
                    }
                    for nm, pv, sv in zip(names, popt, se)
                ]
                # Delta-method confidence band over observed [x_min, x_max]
                if not x_is_log and x_min_val > 0:
                    lx_g = np.linspace(float(np.log10(x_min_val)), float(np.log10(x_max_val)), n_grid)
                    xg_out = np.power(10.0, lx_g)
                else:
                    lx_g = np.linspace(float(np.min(lx)), float(np.max(lx)), n_grid)
                    xg_out = lx_g
                yg = fn(lx_g, *popt)
                ci_lo_arr: list[float] | None = None
                ci_hi_arr: list[float] | None = None
                if cov_finite:
                    jac = np.zeros((len(lx_g), len(popt)), dtype=float)
                    for j in range(len(popt)):
                        step = max(abs(float(popt[j])) * 1e-6, 1e-7)
                        p_plus = popt.copy()
                        p_minus = popt.copy()
                        p_plus[j] += step
                        p_minus[j] -= step
                        jac[:, j] = (fn(lx_g, *p_plus) - fn(lx_g, *p_minus)) / (2.0 * step)
                    var_y = np.einsum("ij,jk,ik->i", jac, pcov, jac)
                    if np.all(np.isfinite(var_y)):
                        se_y = np.sqrt(np.maximum(var_y, 0.0))
                        ci_lo_arr = [float(v) for v in (yg - t_crit * se_y)]
                        ci_hi_arr = [float(v) for v in (yg + t_crit * se_y)]
                fit_curve = {
                    "x": [float(v) for v in xg_out],
                    "y": [float(v) for v in yg],
                    "ci_low": ci_lo_arr,
                    "ci_high": ci_hi_arr,
                }
                log_ec50 = float(popt[2])
                log_se = float(se[2])
                metrics = {
                    "model": "LL.4 (logEC50 parameterization)",
                    "EC50": float(10.0 ** log_ec50),
                    "log10_EC50": log_ec50,
                    "EC50_ci_low": float(10.0 ** (log_ec50 - t_crit * log_se)) if np.isfinite(log_se) else None,
                    "EC50_ci_high": float(10.0 ** (log_ec50 + t_crit * log_se)) if np.isfinite(log_se) else None,
                    "r_squared": _safe_float(1.0 - np.sum((y - yhat) ** 2) / max(np.sum((y - np.mean(y)) ** 2), 1e-30)),
                    "n_points": len(y),
                    "x_min": x_min_val,
                    "x_max": x_max_val,
                    "x_is_log10": bool(x_is_log),
                    "confidence_level": float(conf),
                    "fit_curve": fit_curve,
                }
            elif model_name == "exp_decay":
                def fn_exp(xv: np.ndarray, y0: float, plateau: float, k: float) -> np.ndarray:
                    return plateau + (y0 - plateau) * np.exp(-k * xv)

                p0 = [float(y[0]), float(y[-1]), 1.0 / max(float(np.ptp(x)), 1e-9)]
                names = ["Y0", "Plateau", "K"]
                popt, pcov = optimize.curve_fit(fn_exp, x, y, p0=p0, maxfev=20000)
                yhat = fn_exp(x, *popt)
                dof = max(len(y) - len(popt), 1)
                t_crit = float(stats.t.ppf(0.5 + conf / 2.0, dof))
                cov_finite = bool(np.all(np.isfinite(pcov)))
                se = np.sqrt(np.maximum(np.diag(pcov), 0.0)) if cov_finite else np.full(len(popt), np.nan)
                param_rows = [
                    {
                        "param": nm,
                        "estimate": float(pv),
                        "se": _safe_float(sv),
                        "ci_low": _safe_float(pv - t_crit * sv) if np.isfinite(sv) else None,
                        "ci_high": _safe_float(pv + t_crit * sv) if np.isfinite(sv) else None,
                    }
                    for nm, pv, sv in zip(names, popt, se)
                ]
                xg_out = np.linspace(x_min_val, x_max_val, n_grid)
                yg = fn_exp(xg_out, *popt)
                ci_lo_arr = None
                ci_hi_arr = None
                if cov_finite:
                    jac = np.zeros((len(xg_out), len(popt)), dtype=float)
                    for j in range(len(popt)):
                        step = max(abs(float(popt[j])) * 1e-6, 1e-7)
                        p_plus = popt.copy()
                        p_minus = popt.copy()
                        p_plus[j] += step
                        p_minus[j] -= step
                        jac[:, j] = (fn_exp(xg_out, *p_plus) - fn_exp(xg_out, *p_minus)) / (2.0 * step)
                    var_y = np.einsum("ij,jk,ik->i", jac, pcov, jac)
                    if np.all(np.isfinite(var_y)):
                        se_y = np.sqrt(np.maximum(var_y, 0.0))
                        ci_lo_arr = [float(v) for v in (yg - t_crit * se_y)]
                        ci_hi_arr = [float(v) for v in (yg + t_crit * se_y)]
                fit_curve = {
                    "x": [float(v) for v in xg_out],
                    "y": [float(v) for v in yg],
                    "ci_low": ci_lo_arr,
                    "ci_high": ci_hi_arr,
                }
                metrics = {
                    "model": "One-phase exponential decay",
                    "half_life": _safe_float(math.log(2.0) / popt[2]) if popt[2] > 0 else None,
                    "r_squared": _safe_float(1.0 - np.sum((y - yhat) ** 2) / max(np.sum((y - np.mean(y)) ** 2), 1e-30)),
                    "n_points": len(y),
                    "x_min": x_min_val,
                    "x_max": x_max_val,
                    "x_is_log10": bool(x_is_log),
                    "confidence_level": float(conf),
                    "fit_curve": fit_curve,
                }
            elif model_name == "linear":
                lr = stats.linregress(x, y)
                dof = max(len(x) - 2, 1)
                t_crit = float(stats.t.ppf(0.5 + conf / 2.0, dof))
                i_se = float(lr.intercept_stderr)
                s_se = float(lr.stderr)
                param_rows = [
                    {
                        "param": "intercept",
                        "estimate": float(lr.intercept),
                        "se": i_se,
                        "ci_low": _safe_float(float(lr.intercept) - t_crit * i_se),
                        "ci_high": _safe_float(float(lr.intercept) + t_crit * i_se),
                    },
                    {
                        "param": "slope",
                        "estimate": float(lr.slope),
                        "se": s_se,
                        "ci_low": _safe_float(float(lr.slope) - t_crit * s_se),
                        "ci_high": _safe_float(float(lr.slope) + t_crit * s_se),
                    },
                ]
                xg_out = np.linspace(x_min_val, x_max_val, n_grid)
                yg = float(lr.intercept) + float(lr.slope) * xg_out
                yhat = float(lr.intercept) + float(lr.slope) * x
                s_e = float(np.sqrt(np.sum((y - yhat) ** 2) / dof))
                x_bar = float(np.mean(x))
                sxx = float(np.sum((x - x_bar) ** 2))
                if sxx > 0:
                    se_y = s_e * np.sqrt((1.0 / len(x)) + ((xg_out - x_bar) ** 2) / sxx)
                    ci_lo_arr = [float(v) for v in (yg - t_crit * se_y)]
                    ci_hi_arr = [float(v) for v in (yg + t_crit * se_y)]
                else:
                    ci_lo_arr = None
                    ci_hi_arr = None
                fit_curve = {
                    "x": [float(v) for v in xg_out],
                    "y": [float(v) for v in yg],
                    "ci_low": ci_lo_arr,
                    "ci_high": ci_hi_arr,
                }
                metrics = {
                    "model": "Linear OLS",
                    "r_squared": float(lr.rvalue ** 2),
                    "p_value": float(lr.pvalue),
                    "n_points": len(y),
                    "x_min": x_min_val,
                    "x_max": x_max_val,
                    "x_is_log10": bool(x_is_log),
                    "confidence_level": float(conf),
                    "fit_curve": fit_curve,
                }
            else:
                return err_response("INVALID_OPTION", f"Unsupported nonlinear model: {model_name}")

            summary_tables.append({"title": "Fitted parameters (asymptotic t-CI)", "rows": param_rows})
            n_summary = f"{len(y)} XY points (missing x={mx}, y={my})"

        # ── Effect size (Pingouin) ────────────────────────────────────────
        elif method_id == "effect_size":
            ok, pg_ver = _require_pkg("pingouin")
            if not ok:
                return err_response("MISSING_PYTHON_PACKAGE", "pingouin is not installed.")
            pkg_versions["pingouin"] = pg_ver
            import pingouin as pg

            vcol, gcol = roles["value_col"], roles["group_col"]
            scol = roles.get("subject_col") or None
            eff_type = str(opts.get("effect_type", "hedges"))
            paired = bool(opts.get("paired", False))

            if paired:
                if not scol or scol not in df.columns:
                    return err_response("INVALID_OPTIONS", "Paired effect size requires subject_col.")
                try:
                    gnames, piv, p_warns = _align_paired(df, scol, gcol, vcol)
                except ValueError as exc:
                    code = "DUPLICATE_WITHIN_SUBJECT_REPLICATES" if "DUPLICATE_WITHIN_SUBJECT_REPLICATES" in str(exc) else "INVALID_PAIRED_DATA"
                    return err_response(code, str(exc))
                warnings.extend(p_warns)
                a = piv.iloc[:, 0].to_numpy(dtype=float)
                b = piv.iloc[:, 1].to_numpy(dtype=float)
                n1, n2 = gnames
            else:
                warnings.extend(_check_pseudoreplication(df, scol, gcol))
                work = df[[gcol, vcol]].copy()
                work[vcol], _ = _to_numeric_col(work, vcol)
                groups = [(str(k), g[vcol].dropna().to_numpy(dtype=float)) for k, g in work.groupby(gcol, sort=False)]
                if len(groups) != 2:
                    return err_response("INVALID_GROUP_COUNT", "Effect size requires exactly 2 groups.")
                (n1, a), (n2, b) = groups

            es = float(pg.compute_effsize(a, b, paired=paired, eftype=eff_type))
            ci = pg.compute_esci(stat=es, nx=len(a), ny=len(b), paired=paired, eftype=eff_type, confidence=conf)
            metrics = {
                "effect_type": eff_type,
                "paired": paired,
                "comparison": f"{n1} vs {n2}",
                "estimate": es,
                "ci_low": float(ci[0]),
                "ci_high": float(ci[1]),
                "confidence_level": conf,
            }
            summary_tables.append({"title": f"Effect size ({eff_type})", "rows": [metrics]})
            n_summary = f"{n1} n={len(a)}, {n2} n={len(b)}"

        # ── PCA (Scikit-learn with explicit ddof provenance) ──────────────
        elif method_id == "pca":
            ok, sk_ver = _require_pkg("scikit-learn")
            if not ok:
                return err_response("MISSING_PYTHON_PACKAGE", "scikit-learn is not installed.")
            pkg_versions["scikit-learn"] = sk_ver
            from sklearn.decomposition import PCA

            fcols = list(roles["feature_cols"])
            scale = bool(opts.get("scale", True))
            ddof = int(opts.get("ddof", 1))
            n_comp = int(opts.get("n_components", min(2, len(fcols))))

            work = df[fcols].apply(pd.to_numeric, errors="coerce")
            n_before = len(work)
            work = work.dropna(how="any")
            dropped = n_before - len(work)
            if dropped > 0:
                warnings.append({
                    "code": "PCA_LISTWISE_DROP",
                    "severity": "info",
                    "message": f"Dropped {dropped} row(s) with missing values (no silent imputation).",
                })
            if len(work) < 2 or len(fcols) < 2:
                return err_response("INSUFFICIENT_N", "PCA requires >= 2 complete rows and >= 2 numeric feature columns.")

            X = work.to_numpy(dtype=float)
            X_c = X - X.mean(axis=0)
            if scale:
                stds = X_c.std(axis=0, ddof=ddof)
                stds[stds == 0] = 1.0
                X_c = X_c / stds

            n_comp = max(1, min(n_comp, min(X_c.shape)))
            pca = PCA(n_components=n_comp)
            pca.fit(X_c)
            ev_rows = [
                {
                    "component": f"PC{i + 1}",
                    "explained_variance": float(pca.explained_variance_[i]),
                    "explained_variance_ratio": float(pca.explained_variance_ratio_[i]),
                    "cumulative_ratio": float(np.sum(pca.explained_variance_ratio_[: i + 1])),
                }
                for i in range(n_comp)
            ]
            load_rows = []
            for j, fc in enumerate(fcols):
                row = {"feature": fc}
                for i in range(n_comp):
                    row[f"PC{i + 1}"] = float(pca.components_[i, j])
                load_rows.append(row)
            summary_tables.append({"title": "Explained variance", "rows": ev_rows})
            summary_tables.append({"title": "Loadings (note: PC sign ±1 is arbitrary)", "rows": load_rows})
            metrics = {
                "n_samples": len(work),
                "n_features": len(fcols),
                "scale": scale,
                "ddof": ddof,
                "pc1_var_ratio": float(pca.explained_variance_ratio_[0]),
            }
            n_summary = f"{len(work)} complete samples × {len(fcols)} features (dropped {dropped})"

        else:
            return err_response("UNKNOWN_METHOD", f"Method {method_id!r} is not implemented in Python worker.")

        return _clean_obj({
            "status": "ok",
            "error_code": "",
            "error_message": "",
            "engine_id": engine_id,
            "engine_version": f"Python {pkg_versions['python']}",
            "package_versions": pkg_versions,
            "method_id": method_id,
            "metrics": metrics,
            "summary_tables": summary_tables,
            "assumptions": assumptions,
            "warnings": warnings,
            "n_summary": n_summary,
            "timestamp_utc": utc_now_iso(),
            "duration_ms": (time.perf_counter() - t0) * 1000.0,
        })

    except Exception as exc:
        return err_response("PYTHON_WORKER_EXCEPTION", f"{type(exc).__name__}: {exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="BioStat Studio isolated Python worker")
    parser.add_argument("--spec", required=True)
    parser.add_argument("--data", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    df = pd.read_csv(args.data, keep_default_na=True)
    res = execute_analysis(df, spec)
    Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if res.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
