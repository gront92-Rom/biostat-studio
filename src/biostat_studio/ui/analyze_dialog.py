"""Interactive Analyze dialog — clean Prism-like per-method parameter pages."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from biostat_studio.core.config import RuntimeEnvironment
from biostat_studio.core.dual_view import detect_pseudoreplication
from biostat_studio.core.models import AnalysisSpec, ColumnMeta, ColumnRole, TableType
from biostat_studio.core.registry import (
    MethodDefinition,
    get_method,
    list_methods_grouped,
)
from biostat_studio.validation.validation_cards import format_validation_badge, get_validation_card

ROLE_LABELS = {
    "value_col": "Value (Y):",
    "group_col": "Group / Condition:",
    "factor_a_col": "Factor A:",
    "factor_b_col": "Factor B:",
    "subject_col": "Biological unit (Animal/Donor/Patient):",
    "subunit_col": "Subunit (Cell/ROI):",
    "x_col": "X / Dose / Time:",
    "y_col": "Y / Response:",
    "offset_col": "Exposure offset:",
    "covariate_col": "Covariate:",
    "label_col": "Label:",
}


class AnalyzeDialog(QDialog):
    def __init__(
        self,
        project_id: str,
        table_id: str,
        table_name: str,
        structured_cols: list[ColumnMeta],
        structured_rows: list[list[Any]],
        runtime: RuntimeEnvironment,
        scope_label: str = "Entire table",
        selection_bounds: tuple[int, int, int, int] | None = None,
        table_type: TableType | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.project_id = project_id
        self.table_id = table_id
        self.table_name = table_name
        self.structured_cols = structured_cols
        self.structured_rows = structured_rows
        self.runtime = runtime
        self.scope_label = scope_label
        self.selection_bounds = selection_bounds
        self.table_type = table_type
        self._current_method: MethodDefinition | None = None
        self._role_combos: dict[str, QComboBox] = {}
        self._feature_list: QListWidget | None = None
        self._result_spec: AnalysisSpec | None = None

        self.setWindowTitle(f"Analyze data — {table_name}")
        self.resize(1040, 740)
        self._build_ui()

    def _choose_default_method_id(self) -> str:
        grp_col = next((c.name for c in self.structured_cols if c.role in (ColumnRole.GROUP, ColumnRole.FACTOR)), None)
        rep = detect_pseudoreplication(self.structured_cols, self.structured_rows, condition_col=grp_col)
        has_offset = any(c.role == ColumnRole.OFFSET for c in self.structured_cols)
        if self.table_type == TableType.XY:
            return "nonlinear_regression"
        if self.table_type == TableType.REPEATED_MEASURES and not rep.is_detected:
            return "rm_anova"
        if self.table_type == TableType.NESTED or rep.is_detected:
            return "count_glmm" if has_offset else "mixed_effects"
        if self.table_type == TableType.REPEATED_MEASURES:
            return "rm_anova"
        if self.table_type == TableType.GROUPED:
            return "two_way_anova"
        if self.table_type == TableType.MULTIVARIABLE:
            return "pca"
        grp_col_idx = next((i for i, c in enumerate(self.structured_cols) if c.role in (ColumnRole.GROUP, ColumnRole.FACTOR)), None)
        if grp_col_idx is not None:
            distinct = {
                str(r[grp_col_idx])
                for r in self.structured_rows
                if grp_col_idx < len(r) and r[grp_col_idx] is not None and str(r[grp_col_idx]).strip() != ""
            }
            if 1 <= len(distinct) <= 2:
                return "ttest_independent"
        return "one_way_anova"

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        title = QLabel(
            f"Analyze: {self.table_name}  ·  Scope: {self.scope_label}  ({len(self.structured_rows)} structured rows)"
        )
        title.setStyleSheet("font-size: 15px; font-weight: 600; color: #16202a;")
        root.addWidget(title)

        splitter = QSplitter(Qt.Horizontal)

        self.method_tree = QTreeWidget()
        self.method_tree.setHeaderHidden(True)
        self.method_tree.setMinimumWidth(275)
        default_mid = self._choose_default_method_id()
        first_item = None
        fallback_item = None
        for cat, methods in list_methods_grouped().items():
            cat_item = QTreeWidgetItem([cat])
            cat_item.setFlags(Qt.ItemIsEnabled)
            f = cat_item.font(0)
            f.setBold(True)
            cat_item.setFont(0, f)
            self.method_tree.addTopLevelItem(cat_item)
            for m in methods:
                mi = QTreeWidgetItem([m.title])
                mi.setData(0, Qt.UserRole, m.method_id)
                cat_item.addChild(mi)
                if m.method_id == default_mid:
                    first_item = mi
                if fallback_item is None and m.method_id == "one_way_anova":
                    fallback_item = mi
            cat_item.setExpanded(True)
        if first_item is None:
            first_item = fallback_item
        self.method_tree.currentItemChanged.connect(self._on_method_selected)
        splitter.addWidget(self.method_tree)

        right = QWidget()
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(10, 4, 12, 6)

        name_row = QFormLayout()
        self.name_edit = QLineEdit()
        self.conf_combo = QComboBox()
        self.conf_combo.addItem("95%", 0.95)
        self.conf_combo.addItem("99%", 0.99)
        self.conf_combo.addItem("90%", 0.90)
        self.alt_combo = QComboBox()
        self.alt_combo.addItem("Two-sided", "two-sided")
        self.alt_combo.addItem("Greater (A > B)", "greater")
        self.alt_combo.addItem("Less (A < B)", "less")
        name_row.addRow("Analysis name:", self.name_edit)
        top_opts = QHBoxLayout()
        top_opts.addWidget(QLabel("Confidence:"))
        top_opts.addWidget(self.conf_combo)
        top_opts.addSpacing(12)
        top_opts.addWidget(QLabel("Tails:"))
        top_opts.addWidget(self.alt_combo)
        top_opts.addStretch(1)
        name_row.addRow("Inference:", top_opts)
        rlay.addLayout(name_row)

        self.desc_lbl = QLabel("")
        self.desc_lbl.setWordWrap(True)
        self.desc_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.desc_lbl.setStyleSheet("color: #4b5d70; font-size: 12px;")
        rlay.addWidget(self.desc_lbl)

        self.val_badge_lbl = QLabel("")
        self.val_badge_lbl.setWordWrap(True)
        self.val_badge_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.val_badge_lbl.setStyleSheet(
            "background: #eef4fa; border: 1px solid #c3d7ea; color: #1e4163; border-radius: 6px; padding: 4px 8px; margin-bottom: 5px; font-size: 11.5px; font-weight: 600;"
        )
        rlay.addWidget(self.val_badge_lbl)

        # Engine selection (NO silent fallback)
        eng_box = QGroupBox("Statistical engine (explicit — no silent fallback)")
        eng_form = QFormLayout(eng_box)
        self.engine_combo = QComboBox()
        self.engine_combo.setMinimumContentsLength(12)
        self.engine_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.engine_combo.currentIndexChanged.connect(self._update_engine_hint)
        self.engine_hint = QLabel("")
        self.engine_hint.setWordWrap(True)
        self.engine_hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.engine_hint.setStyleSheet("font-size: 12px;")
        eng_form.addRow("Engine:", self.engine_combo)
        eng_form.addRow("", self.engine_hint)
        rlay.addWidget(eng_box)

        # Role mapping
        self.roles_box = QGroupBox("Column mapping (from Structured view)")
        self.roles_form = QFormLayout(self.roles_box)
        rlay.addWidget(self.roles_box)

        # Per-method dedicated parameter pages (clean Prism-style)
        param_box = QGroupBox("Method-specific parameters")
        p_lay = QVBoxLayout(param_box)
        self.param_stack = QStackedWidget()
        self._build_param_pages()
        p_lay.addWidget(self.param_stack)
        rlay.addWidget(param_box)

        # Live pseudoreplication banner + explicit biological-unit mean summary option
        self.pseudo_lbl = QLabel("")
        self.pseudo_lbl.setWordWrap(True)
        self.pseudo_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        rlay.addWidget(self.pseudo_lbl)
        self.bio_unit_summary_chk = QCheckBox(
            "Summarize to biological-unit means (1 mean per Animal/Donor/Patient — SuperPlot diamonds, logged in Methods)"
        )
        self.bio_unit_summary_chk.setChecked(False)
        rlay.addWidget(self.bio_unit_summary_chk)
        rlay.addStretch(1)

        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        right_scroll.setFrameShape(QFrame.NoFrame)
        right_scroll.setWidget(right)
        splitter.addWidget(right_scroll)
        splitter.setSizes([275, 735])
        root.addWidget(splitter, 1)

        btn_row = QHBoxLayout()
        btn_copy = QPushButton("Copy configuration JSON")
        btn_copy.clicked.connect(self._copy_config)
        btn_row.addWidget(btn_copy)
        btn_row.addStretch(1)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        btn_run = QPushButton("Run Analysis")
        btn_run.setObjectName("primaryAction")
        btn_run.clicked.connect(self._on_run)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_run)
        root.addLayout(btn_row)

        if first_item is not None:
            self.method_tree.setCurrentItem(first_item)

    def _build_param_pages(self) -> None:
        self._page_idx: dict[str, int] = {}

        def add_page(key: str, widget: QWidget) -> None:
            self._page_idx[key] = self.param_stack.addWidget(widget)

        # Default blank page
        p_def = QWidget()
        QFormLayout(p_def).addRow(QLabel("Standard parameters (alpha, CI, advisory checks only)."))
        add_page("default", p_def)

        # t-test page
        p_t = QWidget()
        ft = QFormLayout(p_t)
        self.equal_var_chk = QCheckBox("Assume equal variances (Student t-test; unchecked = Welch recommended)")
        self.equal_var_chk.setChecked(False)
        ft.addRow("Variance:", self.equal_var_chk)
        ft.addRow("", QLabel("Shapiro–Wilk and Brown–Forsythe checks are advisory only (never auto-switch test)."))
        add_page("ttest", p_t)

        # Nonparametric page
        p_np = QWidget()
        fnp = QFormLayout(p_np)
        self.continuity_chk = QCheckBox("Apply continuity correction (Mann–Whitney)")
        self.continuity_chk.setChecked(True)
        self.zero_method_combo = QComboBox()
        self.zero_method_combo.addItem("wilcox (discard zero differences)", "wilcox")
        self.zero_method_combo.addItem("pratt (rank zero differences)", "pratt")
        self.zero_method_combo.addItem("zsplit", "zsplit")
        fnp.addRow("Continuity:", self.continuity_chk)
        fnp.addRow("Zero diffs (Wilcoxon):", self.zero_method_combo)
        add_page("nonparam", p_np)

        # ANOVA page
        p_aov = QWidget()
        fa = QFormLayout(p_aov)
        self.ss_type_combo = QComboBox()
        self.ss_type_combo.setMinimumContentsLength(12)
        self.ss_type_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.ss_type_combo.addItem("Type III SS (sum-to-zero contrasts, Prism-compatible)", 3)
        self.ss_type_combo.addItem("Type II SS", 2)
        self.ss_type_combo.addItem("Type I SS (sequential)", 1)
        self.mult_combo = QComboBox()
        fa.addRow("Sums of squares:", self.ss_type_combo)
        fa.addRow("Post-hoc multiplicity:", self.mult_combo)
        add_page("anova", p_aov)

        # RM-ANOVA page
        p_rm = QWidget()
        fr = QFormLayout(p_rm)
        self.rm_missing_combo = QComboBox()
        self.rm_missing_combo.setMinimumContentsLength(12)
        self.rm_missing_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.rm_missing_combo.addItem("Fail loudly on missing values (recommended)", "error")
        self.rm_missing_combo.addItem("Explicitly drop incomplete subjects (listwise)", "listwise_drop")
        self.rm_missing_combo.addItem("Require explicit switch to Mixed-effects", "explicit_mixed_effects")
        self.allow_agg_chk = QCheckBox("Explicitly allow afex/RM replicate aggregation (logged in Methods)")
        self.allow_agg_chk.setChecked(False)
        self.agg_fn_combo = QComboBox()
        self.agg_fn_combo.addItems(["mean", "median"])
        fr.addRow("Missing policy:", self.rm_missing_combo)
        fr.addRow("Replicate guard:", self.allow_agg_chk)
        fr.addRow("Aggregation function:", self.agg_fn_combo)
        add_page("rm", p_rm)

        # Mixed-effects page
        p_lmm = QWidget()
        fl = QFormLayout(p_lmm)
        self.reml_chk = QCheckBox("Use REML estimation (unchecked = ML for nested model comparison)")
        self.reml_chk.setChecked(True)
        self.ddf_combo = QComboBox()
        self.ddf_combo.setMinimumContentsLength(12)
        self.ddf_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.ddf_combo.addItem("Satterthwaite (R lmerTest)", "Satterthwaite")
        self.ddf_combo.addItem("Kenward–Roger (R pbkrtest, small N)", "Kenward-Roger")
        fl.addRow("Estimation:", self.reml_chk)
        fl.addRow("Denominator df (R):", self.ddf_combo)
        fl.addRow("", QLabel("Note: Python Statsmodels uses Wald z (use R lme4+lmerTest for small-N p-values)."))
        add_page("lmm", p_lmm)

        # Count GLMM page
        p_cnt = QWidget()
        fc = QFormLayout(p_cnt)
        self.count_fam_combo = QComboBox()
        self.count_fam_combo.setMinimumContentsLength(12)
        self.count_fam_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.count_fam_combo.addItem("Negative Binomial (nbinom2)", "nbinom2")
        self.count_fam_combo.addItem("Poisson", "poisson")
        self.count_fam_combo.addItem("Negative Binomial (nbinom1, R)", "nbinom1")
        self.zi_chk = QCheckBox("Include zero-inflation term (R glmmTMB only)")
        fc.addRow("Count family:", self.count_fam_combo)
        fc.addRow("Zero inflation:", self.zi_chk)
        fc.addRow("", QLabel("Warning: Python GLM omits random intercepts (1|Animal); use R glmmTMB for nested Ca sparks."))
        add_page("count", p_cnt)

        # Correlation page
        p_cor = QWidget()
        fco = QFormLayout(p_cor)
        self.corr_combo = QComboBox()
        self.corr_combo.addItem("Pearson r (linear)", "pearson")
        self.corr_combo.addItem("Spearman rho (rank)", "spearman")
        self.corr_combo.addItem("Kendall tau", "kendall")
        fco.addRow("Method:", self.corr_combo)
        add_page("corr", p_cor)

        # Curve fitting / Dose-response page
        p_fit = QWidget()
        ff = QFormLayout(p_fit)
        self._fit_form = ff
        self.nonlin_combo = QComboBox()
        self.nonlin_combo.setMinimumContentsLength(12)
        self.nonlin_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.nonlin_combo.addItem("One-phase exponential decay", "exp_decay")
        self.nonlin_combo.addItem("4PL Hill / logEC50", "hill_4pl")
        self.nonlin_combo.addItem("Linear OLS (Y = a + b·X)", "linear")
        self.drc_model_combo = QComboBox()
        self.drc_model_combo.setMinimumContentsLength(12)
        self.drc_model_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.drc_model_combo.addItem("LL.4 (4-parameter log-logistic)", "LL.4")
        self.drc_model_combo.addItem("LL.5 (5-parameter asymmetric, R drc)", "LL.5")
        self.logx_chk = QCheckBox("X values are already log10(dose)")
        ff.addRow("Nonlinear model:", self.nonlin_combo)
        ff.addRow("Dose–response:", self.drc_model_combo)
        ff.addRow("Log scale:", self.logx_chk)
        add_page("fit", p_fit)

        # Effect size page
        p_es = QWidget()
        fes = QFormLayout(p_es)
        self.eff_type_combo = QComboBox()
        self.eff_type_combo.addItem("Hedges' g (small-sample bias corrected)", "hedges")
        self.eff_type_combo.addItem("Cohen's d", "cohen")
        self.eff_paired_chk = QCheckBox("Paired design (uses subject_col)")
        fes.addRow("Estimator:", self.eff_type_combo)
        fes.addRow("Design:", self.eff_paired_chk)
        add_page("effect", p_es)

        # PCA page
        p_pca = QWidget()
        fpca = QFormLayout(p_pca)
        self.pca_scale_chk = QCheckBox("Standardize features to unit variance")
        self.pca_scale_chk.setChecked(True)
        self.pca_ddof_combo = QComboBox()
        self.pca_ddof_combo.addItem("ddof = 1 (matches R stats::prcomp)", 1)
        self.pca_ddof_combo.addItem("ddof = 0 (matches sklearn StandardScaler)", 0)
        fpca.addRow("Scaling:", self.pca_scale_chk)
        fpca.addRow("Std denominator:", self.pca_ddof_combo)
        add_page("pca", p_pca)

    def _on_method_selected(self, current: QTreeWidgetItem | None, _prev: Any) -> None:
        if current is None:
            return
        mid = current.data(0, Qt.UserRole)
        if not mid:
            return
        m = get_method(mid)
        self._current_method = m
        self.name_edit.setText(f"{m.title.split('(')[0].strip()} — {self.table_name}")
        self.desc_lbl.setText(m.description)
        vc = get_validation_card(m.method_id)
        self.val_badge_lbl.setText(
            f"Validation: {format_validation_badge(m.method_id)}  |  Primary: {vc.primary_package} ({vc.primary_function})  |  Tol: {vc.numerical_tolerance}"
        )

        # Engines
        self.engine_combo.blockSignals(True)
        self.engine_combo.clear()
        for eng in m.engines:
            avail = True if eng.runtime == "python" else bool(self.runtime.rscript_exe)
            tag = "available" if avail else "R not installed — fails loudly"
            self.engine_combo.addItem(f"{eng.label}  [{tag}]", eng.engine_id)
        selected_idx = 0
        for i, eng in enumerate(m.engines):
            if eng.runtime == "python" or self.runtime.rscript_exe:
                selected_idx = i
                if eng.is_primary:
                    break
        self.engine_combo.setCurrentIndex(selected_idx)
        self.engine_combo.blockSignals(False)
        self._update_engine_hint()

        # Roles
        while self.roles_form.count():
            item = self.roles_form.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._role_combos.clear()
        self._feature_list = None

        for rk in list(m.required_roles) + list(m.optional_roles):
            if rk == "feature_cols":
                lw = QListWidget()
                lw.setMaximumHeight(92)
                for col in self.structured_cols:
                    it = QListWidgetItem(f"{col.name} ({col.role.value})")
                    it.setData(Qt.UserRole, col.name)
                    it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                    it.setCheckState(Qt.Checked if col.role == ColumnRole.VALUE else Qt.Unchecked)
                    lw.addItem(it)
                self._feature_list = lw
                self.roles_form.addRow("Numeric features:", lw)
                continue
            combo = QComboBox()
            combo.setMinimumContentsLength(12)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            is_req = rk in m.required_roles
            if not is_req:
                combo.addItem("(none)", "")
            for col in self.structured_cols:
                combo.addItem(f"{col.name}  [{col.role.value}]", col.name)
            self._auto_select_role(combo, rk)
            combo.currentIndexChanged.connect(self._update_pseudo_banner)
            self.roles_form.addRow(ROLE_LABELS.get(rk, rk) + ("" if is_req else " (opt)"), combo)
            self._role_combos[rk] = combo

        # Switch dedicated parameter page
        page_map = {
            "ttest_independent": "ttest",
            "ttest_paired": "default",
            "mann_whitney": "nonparam",
            "wilcoxon_signed_rank": "nonparam",
            "one_way_anova": "anova",
            "two_way_anova": "anova",
            "rm_anova": "rm",
            "mixed_effects": "lmm",
            "count_glmm": "count",
            "correlation": "corr",
            "nonlinear_regression": "fit",
            "dose_response": "fit",
            "effect_size": "effect",
            "pca": "pca",
        }
        self.param_stack.setCurrentIndex(self._page_idx[page_map.get(m.method_id, "default")])
        if m.supports_multiplicity:
            self.mult_combo.clear()
            for adj in m.allowed_multiplicity:
                self.mult_combo.addItem(adj, adj)
        self._fit_form.setRowVisible(self.nonlin_combo, m.method_id == "nonlinear_regression")
        self._fit_form.setRowVisible(self.drc_model_combo, m.method_id == "dose_response")
        self._fit_form.setRowVisible(self.logx_chk, m.method_id == "dose_response")
        self.allow_agg_chk.setChecked(False)
        self.bio_unit_summary_chk.setChecked(False)
        self._update_pseudo_banner()

    def _auto_select_role(self, combo: QComboBox, role_key: str) -> None:
        role_map = {
            "value_col": [ColumnRole.VALUE],
            "y_col": [ColumnRole.VALUE],
            "x_col": [ColumnRole.TIME_OR_DOSE, ColumnRole.COVARIATE],
            "group_col": [ColumnRole.GROUP, ColumnRole.FACTOR],
            "factor_a_col": [ColumnRole.FACTOR, ColumnRole.GROUP],
            "factor_b_col": [ColumnRole.GROUP, ColumnRole.FACTOR],
            "subject_col": [ColumnRole.SUBJECT],
            "subunit_col": [ColumnRole.SUBUNIT],
            "offset_col": [ColumnRole.OFFSET],
            "covariate_col": [ColumnRole.COVARIATE],
            "label_col": [ColumnRole.LABEL],
        }
        for r in role_map.get(role_key, []):
            for i in range(combo.count()):
                cname = combo.itemData(i)
                if not cname:
                    continue
                for col in self.structured_cols:
                    if col.name == cname and col.role == r:
                        if role_key == "factor_b_col" and "factor_a_col" in self._role_combos:
                            if self._role_combos["factor_a_col"].currentData() == cname:
                                continue
                        combo.setCurrentIndex(i)
                        return
        if role_key == "x_col":
            row_id_idx = -1
            for i in range(combo.count()):
                cname = combo.itemData(i)
                if not cname:
                    continue
                col_idx = next((idx for idx, c in enumerate(self.structured_cols) if c.name == cname), -1)
                if col_idx < 0:
                    continue
                col = self.structured_cols[col_idx]
                if col.role == ColumnRole.VALUE:
                    continue
                has_num = False
                for r in self.structured_rows[:50]:
                    if col_idx < len(r) and isinstance(r[col_idx], (int, float)):
                        has_num = True
                        break
                if has_num:
                    if cname == "Row_ID":
                        row_id_idx = i
                    else:
                        combo.setCurrentIndex(i)
                        return
            if row_id_idx >= 0:
                combo.setCurrentIndex(row_id_idx)

    def _update_engine_hint(self) -> None:
        if not self._current_method:
            return
        eid = self.engine_combo.currentData()
        eng = next((e for e in self._current_method.engines if e.engine_id == eid), None)
        if not eng:
            return
        if eng.runtime == "r" and not self.runtime.rscript_exe:
            self.engine_hint.setStyleSheet("color: #b44c3c; font-size: 12px;")
            self.engine_hint.setText(
                f"{eng.function_ref} — Rscript NOT installed on this PC. Running fails loudly (no silent fallback)."
            )
        else:
            self.engine_hint.setStyleSheet("color: #1f7a68; font-size: 12px;")
            self.engine_hint.setText(f"{eng.function_ref} — exact version locked on run.")

    def _update_pseudo_banner(self) -> None:
        subj = self._role_combos["subject_col"].currentData() if "subject_col" in self._role_combos else None
        grp = self._role_combos["group_col"].currentData() if "group_col" in self._role_combos else None
        has_subj_col = bool(subj) or any(c.role == ColumnRole.SUBJECT for c in self.structured_cols)
        self.bio_unit_summary_chk.setEnabled(has_subj_col)
        if not has_subj_col:
            self.bio_unit_summary_chk.setChecked(False)
        rep = detect_pseudoreplication(self.structured_cols, self.structured_rows, subj or None, None, grp or None)
        if rep.is_detected:
            self.pseudo_lbl.setStyleSheet(
                "background: #fff8eb; border: 1px solid #e0c080; color: #754a0e; border-radius: 6px; padding: 6px 8px; font-size: 12px;"
            )
        else:
            self.pseudo_lbl.setStyleSheet(
                "background: #eef6f4; border: 1px solid #b8d8d0; color: #195649; border-radius: 6px; padding: 6px 8px; font-size: 12px;"
            )
        self.pseudo_lbl.setText(rep.message)

    def _build_spec(self) -> AnalysisSpec:
        assert self._current_method is not None
        m = self._current_method
        roles: dict[str, Any] = {}
        for rk, combo in self._role_combos.items():
            val = combo.currentData()
            if val:
                roles[rk] = val
        if self._feature_list is not None:
            roles["feature_cols"] = [
                self._feature_list.item(i).data(Qt.UserRole)
                for i in range(self._feature_list.count())
                if self._feature_list.item(i).checkState() == Qt.Checked
            ]

        opts = dict(m.default_options)
        opts["confidence_level"] = float(self.conf_combo.currentData())
        opts["alpha"] = round(1.0 - opts["confidence_level"], 6)
        opts["alternative"] = self.alt_combo.currentData()
        if self.selection_bounds is not None:
            opts["selection_bounds"] = list(self.selection_bounds)
        if m.method_id == "ttest_independent":
            opts["equal_var"] = self.equal_var_chk.isChecked()
        elif m.method_id in ("mann_whitney", "wilcoxon_signed_rank"):
            opts["continuity"] = self.continuity_chk.isChecked()
            opts["zero_method"] = self.zero_method_combo.currentData()
        elif m.method_id in ("one_way_anova", "two_way_anova"):
            opts["ss_type"] = int(self.ss_type_combo.currentData())
            opts["p_adjust"] = self.mult_combo.currentData()
        elif m.method_id == "rm_anova":
            opts["rm_missing_policy"] = self.rm_missing_combo.currentData()
            opts["allow_afex_aggregation"] = self.allow_agg_chk.isChecked()
            opts["afex_agg_fn"] = self.agg_fn_combo.currentText()
        elif m.method_id == "mixed_effects":
            opts["reml"] = self.reml_chk.isChecked()
            opts["ddf_method"] = self.ddf_combo.currentData()
        elif m.method_id == "count_glmm":
            opts["count_family"] = self.count_fam_combo.currentData()
            opts["zero_inflation"] = self.zi_chk.isChecked()
        elif m.method_id == "correlation":
            opts["corr_method"] = self.corr_combo.currentData()
        elif m.method_id == "nonlinear_regression":
            opts["model_name"] = self.nonlin_combo.currentData()
        elif m.method_id == "dose_response":
            opts["drc_model"] = self.drc_model_combo.currentData()
            opts["x_is_log10"] = self.logx_chk.isChecked()
        elif m.method_id == "effect_size":
            opts["effect_type"] = self.eff_type_combo.currentData()
            opts["paired"] = self.eff_paired_chk.isChecked()
        elif m.method_id == "pca":
            opts["scale"] = self.pca_scale_chk.isChecked()
            opts["ddof"] = int(self.pca_ddof_combo.currentData())

        if self.bio_unit_summary_chk.isChecked():
            summary_subj = roles.get("subject_col") or next(
                (c.name for c in self.structured_cols if c.role == ColumnRole.SUBJECT), None
            )
            if summary_subj:
                opts["summarize_by_subject_mean"] = True
                opts["summary_subject_col"] = summary_subj

        return AnalysisSpec(
            analysis_id="",
            project_id=self.project_id,
            table_id=self.table_id,
            name=self.name_edit.text().strip() or m.title,
            method_id=m.method_id,
            engine_id=self.engine_combo.currentData(),
            role_mapping=roles,
            options=opts,
        )

    def _copy_config(self) -> None:
        if not self._current_method:
            return
        QApplication.clipboard().setText(json.dumps(self._build_spec().to_dict(), ensure_ascii=False, indent=2))

    def _on_run(self) -> None:
        if not self._current_method:
            return
        self._result_spec = self._build_spec()
        self.accept()

    def get_spec(self) -> AnalysisSpec | None:
        return self._result_spec
