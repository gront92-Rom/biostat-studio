"""Publication GraphView with honest export validation, presets, proofing preview, and curve fit overlay."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("QtAgg")
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QByteArray, QMimeData, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from biostat_studio.core.models import AnalysisResult, ColumnMeta
from biostat_studio.ui.comparison_tool import (
    AddComparisonDialog,
    ComparisonBracketsDialog,
    _uid_bracket,
)
from biostat_studio.ui.physical_canvas import FixedPhysicalSizeCanvas, PhysicalPageStage
from biostat_studio.ui.plot_engine import (
    BRACKET_FORMAT_ITEMS,
    BRACKET_STYLE_ITEMS,
    CARDIAC_PLOT_TYPE_ITEMS,
    CARDIAC_PLOT_TYPE_KEYS,
    DEFAULT_PALETTE,
    MM,
    PLOT_PRESETS,
    PLOT_TYPE_ITEMS,
    PRESET_ITEMS,
    PROOFING_ITEMS,
    PlotReport,
    audit_figure_quality,
    build_figure_caption,
    export_plot_figure,
    extract_stat_brackets,
    extract_stat_brackets_from_results,
    extract_verified_fit,
    infer_default_plot_type,
    render_graph_preview_png,
    render_plot_to_axes,
)

__all__ = [
    "DEFAULT_PALETTE",
    "MM",
    "PLOT_PRESETS",
    "PLOT_TYPE_ITEMS",
    "PlotReport",
    "GraphView",
    "build_figure_caption",
    "export_plot_figure",
    "extract_stat_brackets",
    "extract_stat_brackets_from_results",
    "extract_verified_fit",
    "infer_default_plot_type",
    "render_plot_to_axes",
]


class GraphView(QWidget):
    graphChanged = Signal(str, dict)  # plot_type, style_dict
    analyzeRequested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._cols: list[ColumnMeta] = []
        self._rows: list[list[Any]] = []
        self._title = "Figure"
        self._is_stale = False
        self._has_error = False
        self._palette = list(DEFAULT_PALETTE)
        self._verified_fit: dict[str, Any] | None = None
        self._stat_brackets: list[dict[str, Any]] = []
        self._stat_annotations: list[dict[str, Any]] = []
        self._plotted_groups: list[str] = []
        self._draw_bracket_mode = False
        self._draw_first_group: str | None = None
        self._last_report: PlotReport | None = None
        self._suppress_emit = False

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(5)

        # Compact 2-row top bar so the window fits 1280/1366 monitors without clipping
        bar1 = QHBoxLayout()
        bar1.setSpacing(6)
        bar1.addWidget(QLabel("Plot:"))
        self.plot_type = QComboBox()
        self.plot_type.setMinimumContentsLength(6)
        self.plot_type.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.plot_type.setMinimumWidth(115)
        self.plot_type.setMaximumWidth(220)
        for label, key in PLOT_TYPE_ITEMS:
            self.plot_type.addItem(label, key)
        self.plot_type.currentIndexChanged.connect(self._on_core_plot_type_changed)
        bar1.addWidget(self.plot_type)

        self.toolkit_combo = QComboBox()
        self.toolkit_combo.setMinimumContentsLength(6)
        self.toolkit_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.toolkit_combo.setMinimumWidth(105)
        self.toolkit_combo.setMaximumWidth(190)
        self.toolkit_combo.setToolTip("S10.6 Cardiac Physiology Toolkit plot modes")
        self.toolkit_combo.addItem("Standard (core)", "")
        for label, key in CARDIAC_PLOT_TYPE_ITEMS:
            self.toolkit_combo.addItem(label, key)
        self.toolkit_combo.currentIndexChanged.connect(self._on_user_change)
        bar1.addWidget(self.toolkit_combo)
        bar1.addStretch(1)

        self.btn_draw_bracket_top = QPushButton("Draw bracket")
        self.btn_draw_bracket_top.setCheckable(True)
        self.btn_draw_bracket_top.setStyleSheet("padding: 4px 8px;")
        self.btn_draw_bracket_top.setToolTip("Click Group 1 then Group 2 directly on the plot to add a comparison bracket (Esc cancels)")
        self.btn_draw_bracket_top.toggled.connect(self.set_draw_bracket_mode)

        self.btn_audit = QPushButton("QC Audit")
        self.btn_audit.setStyleSheet("padding: 4px 8px;")
        self.btn_audit.setToolTip("Run S10.3 Scientific Figure Audit (typography, strokes, overlaps, whitespace, CVD, honesty)")
        self.btn_audit.clicked.connect(self.open_qc_audit_dialog)

        self.btn_copy_ppt = QPushButton("Copy for PowerPoint")
        self.btn_copy_ppt.setObjectName("primaryAction")
        self.btn_copy_ppt.setStyleSheet("padding: 4px 10px;")
        self.btn_copy_ppt.setToolTip("Copy crisp high-DPI PNG + bitmap to clipboard for PowerPoint/Word (Ctrl+Shift+C or Ctrl+C)")
        self.btn_copy_ppt.clicked.connect(lambda: self.copy_to_clipboard(silent=False))

        bar1.addWidget(self.btn_draw_bracket_top)
        bar1.addWidget(self.btn_audit)
        bar1.addWidget(self.btn_copy_ppt)
        root.addLayout(bar1)

        bar2 = QHBoxLayout()
        bar2.setSpacing(5)
        self.stale_lbl = QLabel("")
        self.stale_lbl.setWordWrap(False)
        self.stale_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.stale_lbl.setMinimumWidth(60)
        bar2.addWidget(self.stale_lbl, 1)

        self.dpi_combo = QComboBox()
        self.dpi_combo.setMinimumContentsLength(4)
        self.dpi_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.dpi_combo.setMinimumWidth(72)
        self.dpi_combo.setToolTip("Override raster export / clipboard DPI (PNG / TIFF / PowerPoint)")
        self.dpi_combo.addItem("Auto DPI", None)
        self.dpi_combo.addItem("300 dpi", 300)
        self.dpi_combo.addItem("450 dpi", 450)
        self.dpi_combo.addItem("600 dpi", 600)
        self.dpi_combo.addItem("1200 dpi", 1200)

        self.btn_svg = QPushButton("SVG")
        self.btn_svg.setToolTip("Export publication SVG vector")
        self.btn_pdf = QPushButton("PDF")
        self.btn_pdf.setToolTip("Export publication PDF (TrueType fonts)")
        self.btn_eps = QPushButton("EPS")
        self.btn_eps.setToolTip("Export publication EPS vector")
        self.btn_png = QPushButton("PNG")
        self.btn_png.setToolTip("Export PNG raster (default 600 dpi)")
        self.btn_tiff = QPushButton("TIFF")
        self.btn_tiff.setToolTip("Export TIFF LZW raster (default 300 dpi)")
        for b in (self.btn_svg, self.btn_pdf, self.btn_eps, self.btn_png, self.btn_tiff):
            b.setStyleSheet("padding: 4px 8px;")
        self.btn_svg.clicked.connect(lambda: self.export_figure("svg"))
        self.btn_pdf.clicked.connect(lambda: self.export_figure("pdf"))
        self.btn_eps.clicked.connect(lambda: self.export_figure("eps"))
        self.btn_png.clicked.connect(lambda: self.export_figure("png"))
        self.btn_tiff.clicked.connect(lambda: self.export_figure("tiff"))
        for b in (self.dpi_combo, self.btn_svg, self.btn_pdf, self.btn_eps, self.btn_png, self.btn_tiff):
            bar2.addWidget(b)
        root.addLayout(bar2)

        self._copy_shortcut = QShortcut(QKeySequence("Ctrl+Shift+C"), self)
        self._copy_shortcut.activated.connect(lambda: self.copy_to_clipboard(silent=False))

        split = QSplitter(Qt.Horizontal)
        init_preset = PLOT_PRESETS["journal_90mm"]
        left_pane = QWidget()
        left_pane.setMinimumWidth(340)
        left_lay = QVBoxLayout(left_pane)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(4)
        self.fig = Figure(
            figsize=(init_preset.width_mm * MM, init_preset.height_mm * MM),
            dpi=init_preset.screen_dpi,
            facecolor="#ffffff",
            layout="constrained",
        )
        self.canvas = FixedPhysicalSizeCanvas(self.fig, init_preset.width_mm, init_preset.height_mm)
        self.page_stage = PhysicalPageStage(self.canvas)
        self.canvas.mpl_connect("button_press_event", self._on_canvas_click)
        left_lay.addWidget(self.page_stage, 1)

        cap_row = QHBoxLayout()
        cap_row.setContentsMargins(0, 0, 0, 0)
        cap_row.setSpacing(6)
        self.caption_box = QPlainTextEdit()
        self.caption_box.setReadOnly(True)
        self.caption_box.setMaximumHeight(64)
        self.caption_box.setPlaceholderText("Auto-generated publication figure caption")
        self.btn_copy_caption = QPushButton("Copy caption")
        self.btn_copy_caption.setFixedHeight(28)
        self.btn_copy_caption.clicked.connect(lambda: QApplication.clipboard().setText(self.caption_box.toPlainText()))
        cap_row.addWidget(self.caption_box, 1)
        cap_row.addWidget(self.btn_copy_caption, 0, Qt.AlignTop)
        left_lay.addLayout(cap_row)
        split.addWidget(left_pane)

        # ── 4-Tab Per-Element Customization Sidebar ───────────────────────
        def _make_tab_scroll(inner_widget: QWidget) -> QScrollArea:
            sa = QScrollArea()
            sa.setWidgetResizable(True)
            sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            sa.setFrameShape(QFrame.NoFrame)
            sa.setWidget(inner_widget)
            return sa

        def _make_opt_spin(max_val: float, step: float, decimals: int = 1) -> QDoubleSpinBox:
            sp = QDoubleSpinBox()
            sp.setRange(0.0, max_val)
            sp.setSingleStep(step)
            sp.setDecimals(decimals)
            sp.setSpecialValueText("Auto")
            sp.setValue(0.0)
            return sp

        def _pair_row(lbl1: str, w1: QWidget, lbl2: str, w2: QWidget) -> QHBoxLayout:
            row = QHBoxLayout()
            row.setSpacing(4)
            l1 = QLabel(lbl1)
            l2 = QLabel(lbl2)
            row.addWidget(l1)
            row.addWidget(w1, 1)
            row.addSpacing(4)
            row.addWidget(l2)
            row.addWidget(w2, 1)
            return row

        self.inspector_tabs = QTabWidget()
        self.inspector_tabs.setMinimumWidth(290)
        self.inspector_tabs.setMaximumWidth(370)
        self.inspector_tabs.setUsesScrollButtons(True)

        # Core shared controls (created once, placed across the 4 tabs)
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumContentsLength(10)
        self.preset_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for label, key in PRESET_ITEMS:
            self.preset_combo.addItem(label, key)

        self.proof_combo = QComboBox()
        for label, key in PROOFING_ITEMS:
            self.proof_combo.addItem(label, key)
        self.proof_combo.setToolTip("Preview-only simulation; exports and Copy for PowerPoint always keep true colors.")

        self.x_col_combo = QComboBox()
        self.y_col_combo = QComboBox()
        self.group_col_combo = QComboBox()
        self.unit_col_combo = QComboBox()
        for cb in (self.x_col_combo, self.y_col_combo, self.group_col_combo, self.unit_col_combo):
            cb.setMinimumContentsLength(8)
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.addItem("(auto)", "")

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Auto from table")
        self.show_title_chk = QCheckBox("Show figure title")
        self.show_title_chk.setChecked(False)

        self.xlabel_edit = QLineEdit()
        self.xlabel_edit.setPlaceholderText("Auto X axis title")
        self.xunit_edit = QLineEdit()
        self.xunit_edit.setPlaceholderText("e.g. s, nM, min")
        self.xmin_edit = QLineEdit()
        self.xmin_edit.setPlaceholderText("auto")
        self.xmax_edit = QLineEdit()
        self.xmax_edit.setPlaceholderText("auto")
        self.xstep_edit = QLineEdit()
        self.xstep_edit.setPlaceholderText("auto")
        self.logx_chk = QCheckBox("Log X")

        self.ylabel_edit = QLineEdit()
        self.ylabel_edit.setPlaceholderText("Auto Y axis title")
        self.yunit_edit = QLineEdit()
        self.yunit_edit.setPlaceholderText("e.g. %, ΔR/R₀, mV")
        self.ymin_edit = QLineEdit()
        self.ymin_edit.setPlaceholderText("auto")
        self.ymax_edit = QLineEdit()
        self.ymax_edit.setPlaceholderText("auto")
        self.ystep_edit = QLineEdit()
        self.ystep_edit.setPlaceholderText("auto")
        self.logy_chk = QCheckBox("Log Y")

        # Tab 0: Axes & Text
        tab_axes = QWidget()
        tax_lay = QVBoxLayout(tab_axes)
        tax_lay.setContentsMargins(6, 6, 6, 6)
        tax_lay.setSpacing(6)

        fmt_box = QGroupBox("Format && title")
        ff = QFormLayout(fmt_box)
        ff.setContentsMargins(8, 10, 8, 8)
        ff.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        ff.addRow("Preset:", self.preset_combo)
        ff.addRow("Proofing:", self.proof_combo)
        ff.addRow("Title:", self.title_edit)
        ff.addRow("", self.show_title_chk)
        tax_lay.addWidget(fmt_box)

        x_box = QGroupBox("X axis (text, units && scale)")
        xf = QFormLayout(x_box)
        xf.setContentsMargins(8, 10, 8, 8)
        xf.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        xf.addRow("X label:", self.xlabel_edit)
        xf.addRow("X units:", self.xunit_edit)
        xf.addRow("Range:", _pair_row("Min", self.xmin_edit, "Max", self.xmax_edit))
        xf.addRow("Ticks:", _pair_row("Step", self.xstep_edit, "", self.logx_chk))
        tax_lay.addWidget(x_box)

        y_box = QGroupBox("Y axis (text, units && scale)")
        yf = QFormLayout(y_box)
        yf.setContentsMargins(8, 10, 8, 8)
        yf.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        yf.addRow("Y label:", self.ylabel_edit)
        yf.addRow("Y units:", self.yunit_edit)
        yf.addRow("Range:", _pair_row("Min", self.ymin_edit, "Max", self.ymax_edit))
        yf.addRow("Ticks:", _pair_row("Step", self.ystep_edit, "", self.logy_chk))
        tax_lay.addWidget(y_box)

        col_box = QGroupBox("Data columns")
        colf = QFormLayout(col_box)
        colf.setContentsMargins(8, 10, 8, 8)
        colf.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        colf.addRow("X column:", self.x_col_combo)
        colf.addRow("Y column:", self.y_col_combo)
        colf.addRow("Group / Series:", self.group_col_combo)
        colf.addRow("Unit / Pairing:", self.unit_col_combo)
        tax_lay.addWidget(col_box)
        tax_lay.addStretch(1)
        self.inspector_tabs.addTab(_make_tab_scroll(tab_axes), "Axes && Text")

        # Tab 1: Elements (per-element typography, strokes, ticks, colors, legend)
        self.title_pt_spin = _make_opt_spin(32.0, 0.5, 1)
        self.label_pt_spin = _make_opt_spin(32.0, 0.5, 1)
        self.tick_pt_spin = _make_opt_spin(32.0, 0.5, 1)
        self.legend_pt_spin = _make_opt_spin(32.0, 0.5, 1)
        self.spine_lw_spin = _make_opt_spin(5.0, 0.1, 2)
        self.data_lw_spin = _make_opt_spin(5.0, 0.1, 2)
        self.err_lw_spin = _make_opt_spin(5.0, 0.1, 2)
        self.tick_dir_combo = QComboBox()
        self.tick_dir_combo.addItem("Auto", "")
        self.tick_dir_combo.addItem("Out", "out")
        self.tick_dir_combo.addItem("In", "in")
        self.box_spines_combo = QComboBox()
        self.box_spines_combo.addItem("Auto", None)
        self.box_spines_combo.addItem("Open (L)", False)
        self.box_spines_combo.addItem("Box (4 sides)", True)
        self.grid_chk = QCheckBox("Subtle Y grid")
        self.grid_chk.setChecked(init_preset.default_grid)

        self.err_combo = QComboBox()
        self.err_combo.addItem("SD", "sd")
        self.err_combo.addItem("SEM", "sem")
        self.err_combo.addItem("95% CI", "ci95")
        self.err_combo.addItem("None", "none")
        self.err_combo.setCurrentIndex(1)  # default SEM for journal SuperPlots
        self.marker_combo = QComboBox()
        self.marker_combo.addItem("Circle (o)", "o")
        self.marker_combo.addItem("Square (s)", "s")
        self.marker_combo.addItem("Triangle (^)", "^")
        self.size_spin = QDoubleSpinBox()
        self.size_spin.setRange(12, 160)
        self.size_spin.setValue(init_preset.marker_size)
        self.alpha_spin = QDoubleSpinBox()
        self.alpha_spin.setRange(0.15, 1.00)
        self.alpha_spin.setSingleStep(0.05)
        self.alpha_spin.setDecimals(2)
        self.alpha_spin.setValue(0.88)
        self.fit_combo = QComboBox()
        self.fit_combo.addItem("No curve fit", "none")
        self.fit_combo.addItem("Linear OLS", "linear")
        self.fit_combo.addItem("Exp decay", "exp_decay")
        self.fit_combo.addItem("4PL / logEC50", "ll4")

        self.legend_chk = QCheckBox("Show legend")
        self.legend_loc_combo = QComboBox()
        for lbl, key in (
            ("Auto", ""),
            ("Best", "best"),
            ("Upper right", "upper right"),
            ("Upper left", "upper left"),
            ("Lower right", "lower right"),
            ("Lower left", "lower left"),
            ("Top outside", "top"),
            ("Right outside", "right"),
        ):
            self.legend_loc_combo.addItem(lbl, key)

        tab_el = QWidget()
        tel_lay = QVBoxLayout(tab_el)
        tel_lay.setContentsMargins(6, 6, 6, 6)
        tel_lay.setSpacing(6)

        typo_box = QGroupBox("Typography (pt, 0 = Auto)")
        tf = QFormLayout(typo_box)
        tf.setContentsMargins(8, 10, 8, 8)
        tf.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        tf.addRow("Title:", self.title_pt_spin)
        tf.addRow("Axis labels:", self.label_pt_spin)
        tf.addRow("Tick numbers:", self.tick_pt_spin)
        tf.addRow("Legend:", self.legend_pt_spin)
        tel_lay.addWidget(typo_box)

        lines_box = QGroupBox("Axes && lines (lw, 0 = Auto)")
        lnf = QFormLayout(lines_box)
        lnf.setContentsMargins(8, 10, 8, 8)
        lnf.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        lnf.addRow("Spine / ticks:", self.spine_lw_spin)
        lnf.addRow("Data / curves:", self.data_lw_spin)
        lnf.addRow("Error bars:", self.err_lw_spin)
        lnf.addRow("Tick direction:", self.tick_dir_combo)
        lnf.addRow("Frame:", self.box_spines_combo)
        lnf.addRow("", self.grid_chk)
        tel_lay.addWidget(lines_box)

        data_box = QGroupBox("Data && series")
        df_lay = QFormLayout(data_box)
        df_lay.setContentsMargins(8, 10, 8, 8)
        df_lay.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        df_lay.addRow("Error bars:", self.err_combo)
        df_lay.addRow("Symbol:", self.marker_combo)
        df_lay.addRow("Point size:", self.size_spin)
        df_lay.addRow("Opacity:", self.alpha_spin)
        df_lay.addRow("XY fit:", self.fit_combo)
        tel_lay.addWidget(data_box)

        pal_box = QGroupBox("Series / group colors")
        pal_row = QHBoxLayout(pal_box)
        pal_row.setContentsMargins(8, 10, 8, 8)
        pal_row.setSpacing(5)
        self._color_btns: list[QPushButton] = []
        for idx in range(6):
            cb_btn = QPushButton("")
            cb_btn.setFixedSize(26, 24)
            cb_btn.setToolTip(f"Pick color for series / group {idx + 1}")
            cb_btn.clicked.connect(lambda _checked=False, i=idx: self._pick_series_color(i))
            self._color_btns.append(cb_btn)
            pal_row.addWidget(cb_btn)
        pal_row.addStretch(1)
        btn_reset_pal = QPushButton("Reset")
        btn_reset_pal.clicked.connect(self._reset_palette)
        pal_row.addWidget(btn_reset_pal)
        self._refresh_color_swatches()
        tel_lay.addWidget(pal_box)

        leg_box = QGroupBox("Legend")
        lgf = QFormLayout(leg_box)
        lgf.setContentsMargins(8, 10, 8, 8)
        lgf.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        lgf.addRow("", self.legend_chk)
        lgf.addRow("Position:", self.legend_loc_combo)
        tel_lay.addWidget(leg_box)

        self.btn_reset_elements = QPushButton("Reset element overrides")
        self.btn_reset_elements.clicked.connect(self._reset_element_overrides)
        tel_lay.addWidget(self.btn_reset_elements)
        tel_lay.addStretch(1)
        self.inspector_tabs.addTab(_make_tab_scroll(tab_el), "Elements")

        # Tab 2: Stats (Comparison statistics)
        self.brackets_chk = QCheckBox("Show stat brackets")
        self.bracket_fmt_combo = QComboBox()
        for label, key in BRACKET_FORMAT_ITEMS:
            self.bracket_fmt_combo.addItem(label, key)
        idx_st = self.bracket_fmt_combo.findData("stars")
        if idx_st >= 0:
            self.bracket_fmt_combo.setCurrentIndex(idx_st)
        self.bracket_hide_ns_chk = QCheckBox("Hide ns (p ≥ 0.05)")
        self.bracket_style_combo = QComboBox()
        for label, key in BRACKET_STYLE_ITEMS:
            self.bracket_style_combo.addItem(label, key)
        self.bracket_spacing_spin = QDoubleSpinBox()
        self.bracket_spacing_spin.setRange(0.6, 2.0)
        self.bracket_spacing_spin.setSingleStep(0.1)
        self.bracket_spacing_spin.setValue(1.0)
        self.btn_draw_bracket = QPushButton("Draw bracket")
        self.btn_draw_bracket.setCheckable(True)
        self.btn_draw_bracket.setToolTip("Click two groups on the plot to draw a comparison bracket (Esc cancels)")
        self.btn_draw_bracket.toggled.connect(self.set_draw_bracket_mode)
        self.btn_edit_brackets = QPushButton("Comparisons…")
        self.btn_edit_brackets.clicked.connect(self.open_comparisons_dialog)
        self.btn_run_stat = QPushButton("Run test…")
        self.btn_run_stat.clicked.connect(self.analyzeRequested.emit)
        self.brackets_summary_lbl = QLabel("No brackets")
        self.brackets_summary_lbl.setWordWrap(True)
        self.brackets_summary_lbl.setStyleSheet("color: #475569; font-size: 11px;")

        tab_stats = QWidget()
        tst_lay = QVBoxLayout(tab_stats)
        tst_lay.setContentsMargins(6, 6, 6, 6)
        comp_box = QGroupBox("Comparison statistics")
        cpf = QFormLayout(comp_box)
        cpf.setContentsMargins(8, 10, 8, 8)
        cpf.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        cpf.addRow("", self.brackets_chk)
        cpf.addRow("Label:", self.bracket_fmt_combo)
        cpf.addRow("Line:", self.bracket_style_combo)
        cpf.addRow("Spacing:", self.bracket_spacing_spin)
        cpf.addRow("", self.bracket_hide_ns_chk)
        br_row = QHBoxLayout()
        br_row.addWidget(self.btn_draw_bracket)
        br_row.addWidget(self.btn_edit_brackets)
        cpf.addRow(br_row)
        cpf.addRow(self.btn_run_stat)
        cpf.addRow(self.brackets_summary_lbl)
        tst_lay.addWidget(comp_box)
        tst_lay.addStretch(1)
        self.inspector_tabs.addTab(_make_tab_scroll(tab_stats), "Stats")

        # Tab 3: Bio / Cardio (Hierarchical & Cardiac options)
        self.connect_units_chk = QCheckBox("Connect unit means (SuperPlot)")
        self.connect_units_chk.setChecked(True)
        self.obs_layout_combo = QComboBox()
        self.obs_layout_combo.addItem("Jitter", "jitter")
        self.obs_layout_combo.addItem("Beeswarm (packed)", "beeswarm")
        self.obs_layout_combo.addItem("Violin + Beeswarm", "violin")
        self.obs_layout_combo.setCurrentIndex(1)  # default clean packed beeswarm
        self.superplot_center_combo = QComboBox()
        self.superplot_center_combo.addItem("Mean", "mean")
        self.superplot_center_combo.addItem("Median (IQR)", "median")
        self.split_col_combo = QComboBox()
        self.offset_col_combo = QComboBox()
        for cb in (self.split_col_combo, self.offset_col_combo):
            cb.setMinimumContentsLength(8)
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.addItem("(none)" if cb is self.split_col_combo else "(auto)", "")
        self.scale_bar_chk = QCheckBox("L-shaped scale bar (traces)")
        self.indiv_traces_chk = QCheckBox("Show individual traces")
        self.indiv_traces_chk.setChecked(True)
        self.pacing_hz_edit = QLineEdit()
        self.pacing_hz_edit.setPlaceholderText("e.g. 1.0")
        self.drug_bar_edit = QLineEdit()
        self.drug_bar_edit.setPlaceholderText("e.g. ISO:20-80")
        self.slope1_chk = QCheckBox("Slope = 1 ref (restitution)")

        tab_bio = QWidget()
        tbio_lay = QVBoxLayout(tab_bio)
        tbio_lay.setContentsMargins(6, 6, 6, 6)
        adv_box = QGroupBox("Hierarchical && Cardiac options")
        af = QFormLayout(adv_box)
        af.setContentsMargins(8, 10, 8, 8)
        af.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        af.addRow("", self.connect_units_chk)
        af.addRow("Replicate layout:", self.obs_layout_combo)
        af.addRow("Unit center:", self.superplot_center_combo)
        af.addRow("Sub-factor / Split:", self.split_col_combo)
        af.addRow("Offset / 2nd col:", self.offset_col_combo)
        af.addRow("", self.scale_bar_chk)
        af.addRow("", self.indiv_traces_chk)
        af.addRow("Pacing Hz:", self.pacing_hz_edit)
        af.addRow("Drug bar:", self.drug_bar_edit)
        af.addRow("", self.slope1_chk)
        tbio_lay.addWidget(adv_box)
        tbio_lay.addStretch(1)
        self.inspector_tabs.addTab(_make_tab_scroll(tab_bio), "Bio/Cardio")

        # Connect signals for all customization controls
        for w in (
            self.title_edit,
            self.xlabel_edit,
            self.ylabel_edit,
            self.xunit_edit,
            self.yunit_edit,
            self.xmin_edit,
            self.xmax_edit,
            self.xstep_edit,
            self.ymin_edit,
            self.ymax_edit,
            self.ystep_edit,
            self.pacing_hz_edit,
            self.drug_bar_edit,
        ):
            w.editingFinished.connect(self._on_user_change)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        for c in (
            self.x_col_combo,
            self.y_col_combo,
            self.group_col_combo,
            self.unit_col_combo,
            self.err_combo,
            self.marker_combo,
            self.fit_combo,
            self.tick_dir_combo,
            self.box_spines_combo,
            self.legend_loc_combo,
            self.bracket_fmt_combo,
            self.bracket_style_combo,
            self.obs_layout_combo,
            self.superplot_center_combo,
            self.split_col_combo,
            self.offset_col_combo,
        ):
            c.currentIndexChanged.connect(self._on_user_change)
        self.proof_combo.currentIndexChanged.connect(lambda *_a: self.render())
        for sp in (
            self.size_spin,
            self.alpha_spin,
            self.bracket_spacing_spin,
            self.title_pt_spin,
            self.label_pt_spin,
            self.tick_pt_spin,
            self.legend_pt_spin,
            self.spine_lw_spin,
            self.data_lw_spin,
            self.err_lw_spin,
        ):
            sp.valueChanged.connect(self._on_user_change)
        for ck in (
            self.logx_chk,
            self.logy_chk,
            self.grid_chk,
            self.legend_chk,
            self.show_title_chk,
            self.connect_units_chk,
            self.brackets_chk,
            self.bracket_hide_ns_chk,
            self.scale_bar_chk,
            self.indiv_traces_chk,
            self.slope1_chk,
        ):
            ck.stateChanged.connect(self._on_user_change)

        split.addWidget(self.inspector_tabs)
        split.setCollapsible(1, False)
        split.setSizes([640, 340])
        root.addWidget(split, 1)

    def _on_preset_changed(self, *_args: Any) -> None:
        preset_obj = PLOT_PRESETS.get(self.current_preset_key(), PLOT_PRESETS["journal_90mm"])
        self.size_spin.blockSignals(True)
        self.size_spin.setValue(preset_obj.marker_size)
        self.size_spin.blockSignals(False)
        self._on_user_change()

    def _on_core_plot_type_changed(self, *_args: Any) -> None:
        if self.toolkit_combo.currentIndex() != 0:
            self.toolkit_combo.blockSignals(True)
            self.toolkit_combo.setCurrentIndex(0)
            self.toolkit_combo.blockSignals(False)
        self._on_user_change()

    def _on_user_change(self, *_args: Any) -> None:
        self.render()
        if not self._suppress_emit:
            self.graphChanged.emit(self.current_plot_type(), self.get_style())

    def current_plot_type(self) -> str:
        tk = str(self.toolkit_combo.currentData() or "")
        if tk:
            return tk
        return str(self.plot_type.currentData() or "grouped_scatter")

    def current_preset_key(self) -> str:
        return str(self.preset_combo.currentData() or "standard")

    def current_proofing_mode(self) -> str:
        return str(self.proof_combo.currentData() or "none")

    def _refresh_column_combos(self, cols: list[ColumnMeta], style_overrides: dict[str, Any] | None = None) -> None:
        ov = style_overrides or {}
        mapping = [
            (self.x_col_combo, ov.get("x_col", ""), "(auto)"),
            (self.y_col_combo, ov.get("y_col", ""), "(auto)"),
            (self.group_col_combo, ov.get("group_col", ""), "(auto)"),
            (self.unit_col_combo, ov.get("unit_col", ""), "(auto)"),
            (self.split_col_combo, ov.get("split_col", ""), "(none)"),
            (self.offset_col_combo, ov.get("offset_col", ""), "(auto)"),
        ]
        for cb, desired, empty_lbl in mapping:
            prev = desired if style_overrides is not None else (cb.currentData() or "")
            cb.blockSignals(True)
            cb.clear()
            cb.addItem(empty_lbl, "")
            for c in cols:
                cb.addItem(f"{c.name} [{c.role.value}]", c.name)
            idx = cb.findData(prev)
            cb.setCurrentIndex(idx if idx >= 0 else 0)
            cb.blockSignals(False)

    def _refresh_color_swatches(self) -> None:
        if not hasattr(self, "_color_btns"):
            return
        for i, btn in enumerate(self._color_btns):
            col = self._palette[i % len(self._palette)]
            btn.setStyleSheet(
                f"QPushButton {{ background: {col}; border: 1px solid #334155; border-radius: 4px; padding: 0; }}"
            )

    def _pick_series_color(self, idx: int) -> None:
        while len(self._palette) <= idx:
            self._palette.append(DEFAULT_PALETTE[len(self._palette) % len(DEFAULT_PALETTE)])
        c = QColorDialog.getColor(QColor(self._palette[idx]), self, f"Color for series / group {idx + 1}")
        if c.isValid():
            self._palette[idx] = c.name()
            self._refresh_color_swatches()
            self._on_user_change()

    def _reset_palette(self) -> None:
        self._palette = list(DEFAULT_PALETTE)
        self._refresh_color_swatches()
        self._on_user_change()

    def _reset_element_overrides(self) -> None:
        prev = self._suppress_emit
        self._suppress_emit = True
        try:
            for sp in (
                self.title_pt_spin,
                self.label_pt_spin,
                self.tick_pt_spin,
                self.legend_pt_spin,
                self.spine_lw_spin,
                self.data_lw_spin,
                self.err_lw_spin,
            ):
                sp.setValue(0.0)
            self.tick_dir_combo.setCurrentIndex(0)
            self.box_spines_combo.setCurrentIndex(0)
            self.legend_loc_combo.setCurrentIndex(0)
            self.alpha_spin.setValue(0.88)
        finally:
            self._suppress_emit = prev
        self._on_user_change()

    def _pick_color(self) -> None:
        self._pick_series_color(0)

    def get_style(self) -> dict[str, Any]:
        """Return persisted publication style dict (never includes preview-only proofing)."""
        def parse_lim(s: str) -> float | None:
            s = s.strip()
            if not s:
                return None
            try:
                return float(s)
            except ValueError:
                return None

        def opt_spin(sp: QDoubleSpinBox) -> float | None:
            v = float(sp.value())
            return round(v, 3) if v > 0.0 else None

        return {
            "preset": self.current_preset_key(),
            "palette": list(self._palette),
            "title_override": self.title_edit.text().strip(),
            "error_bars": self.err_combo.currentData(),
            "marker": self.marker_combo.currentData(),
            "point_size": float(self.size_spin.value()),
            "alpha": round(float(self.alpha_spin.value()), 2),
            "show_grid": self.grid_chk.isChecked(),
            "show_legend": self.legend_chk.isChecked(),
            "legend_loc": str(self.legend_loc_combo.currentData() or ""),
            "show_title": self.show_title_chk.isChecked(),
            "connect_units": self.connect_units_chk.isChecked(),
            "show_brackets": self.brackets_chk.isChecked(),
            "stat_annotations": [dict(a) for a in self._stat_annotations],
            "bracket_format": str(self.bracket_fmt_combo.currentData() or "stars_p"),
            "bracket_hide_ns": self.bracket_hide_ns_chk.isChecked(),
            "bracket_line_style": str(self.bracket_style_combo.currentData() or "bracket"),
            "bracket_spacing": float(self.bracket_spacing_spin.value()),
            "log_x": self.logx_chk.isChecked(),
            "log_y": self.logy_chk.isChecked(),
            "fit_mode": self.fit_combo.currentData(),
            "xlabel": self.xlabel_edit.text(),
            "ylabel": self.ylabel_edit.text(),
            "x_unit": self.xunit_edit.text().strip(),
            "y_unit": self.yunit_edit.text().strip(),
            "xmin": parse_lim(self.xmin_edit.text()),
            "xmax": parse_lim(self.xmax_edit.text()),
            "x_tick_step": parse_lim(self.xstep_edit.text()),
            "ymin": parse_lim(self.ymin_edit.text()),
            "ymax": parse_lim(self.ymax_edit.text()),
            "y_tick_step": parse_lim(self.ystep_edit.text()),
            "title_pt": opt_spin(self.title_pt_spin),
            "label_pt": opt_spin(self.label_pt_spin),
            "tick_pt": opt_spin(self.tick_pt_spin),
            "legend_pt": opt_spin(self.legend_pt_spin),
            "spine_lw": opt_spin(self.spine_lw_spin),
            "data_lw": opt_spin(self.data_lw_spin),
            "err_lw": opt_spin(self.err_lw_spin),
            "tick_dir": str(self.tick_dir_combo.currentData() or ""),
            "box_spines": self.box_spines_combo.currentData(),
            "x_col": self.x_col_combo.currentData() or "",
            "y_col": self.y_col_combo.currentData() or "",
            "group_col": self.group_col_combo.currentData() or "",
            "unit_col": self.unit_col_combo.currentData() or "",
            "superplot_obs_layout": str(self.obs_layout_combo.currentData() or "jitter"),
            "superplot_center": str(self.superplot_center_combo.currentData() or "mean"),
            "split_col": self.split_col_combo.currentData() or "",
            "offset_col": self.offset_col_combo.currentData() or "",
            "scale_bar_mode": self.scale_bar_chk.isChecked(),
            "show_individual_traces": self.indiv_traces_chk.isChecked(),
            "pacing_hz": self.pacing_hz_edit.text().strip() or None,
            "restitution_show_slope1": self.slope1_chk.isChecked(),
            **self._parse_drug_bar(self.drug_bar_edit.text().strip()),
        }

    @staticmethod
    def _parse_drug_bar(raw: str) -> dict[str, Any]:
        if not raw:
            return {"drug_label": "", "drug_start": None, "drug_end": None}
        if ":" in raw:
            lbl, rng = raw.split(":", 1)
            if "-" in rng:
                s_raw, e_raw = rng.split("-", 1)
                try:
                    return {"drug_label": lbl.strip(), "drug_start": float(s_raw.strip()), "drug_end": float(e_raw.strip())}
                except ValueError:
                    return {"drug_label": lbl.strip(), "drug_start": None, "drug_end": None}
            return {"drug_label": lbl.strip(), "drug_start": None, "drug_end": None}
        return {"drug_label": raw.strip(), "drug_start": None, "drug_end": None}

    def set_style(self, opts: dict[str, Any] | None, *, _render: bool = True) -> None:
        st = opts or {}
        prev_suppress = self._suppress_emit
        self._suppress_emit = True
        try:
            pal = st.get("palette")
            self._palette = list(pal) if pal else list(DEFAULT_PALETTE)
            self._refresh_color_swatches()
            preset_key = str(st.get("preset", "journal_90mm") or "journal_90mm")
            p_idx = self.preset_combo.findData(preset_key)
            self.preset_combo.setCurrentIndex(p_idx if p_idx >= 0 else 0)
            preset_obj = PLOT_PRESETS.get(preset_key, PLOT_PRESETS["journal_90mm"])

            self.title_edit.setText(str(st.get("title_override", "")))
            self.xlabel_edit.setText(str(st.get("xlabel", "")))
            self.ylabel_edit.setText(str(st.get("ylabel", "")))
            self.xunit_edit.setText(str(st.get("x_unit", "")))
            self.yunit_edit.setText(str(st.get("y_unit", "")))
            self.xmin_edit.setText("" if st.get("xmin") is None else str(st.get("xmin")))
            self.xmax_edit.setText("" if st.get("xmax") is None else str(st.get("xmax")))
            self.xstep_edit.setText("" if st.get("x_tick_step") is None else str(st.get("x_tick_step")))
            self.ymin_edit.setText("" if st.get("ymin") is None else str(st.get("ymin")))
            self.ymax_edit.setText("" if st.get("ymax") is None else str(st.get("ymax")))
            self.ystep_edit.setText("" if st.get("y_tick_step") is None else str(st.get("y_tick_step")))

            for sp, key in (
                (self.title_pt_spin, "title_pt"),
                (self.label_pt_spin, "label_pt"),
                (self.tick_pt_spin, "tick_pt"),
                (self.legend_pt_spin, "legend_pt"),
                (self.spine_lw_spin, "spine_lw"),
                (self.data_lw_spin, "data_lw"),
                (self.err_lw_spin, "err_lw"),
            ):
                val = st.get(key)
                sp.setValue(float(val) if val is not None else 0.0)
            td_idx = self.tick_dir_combo.findData(str(st.get("tick_dir", "") or ""))
            self.tick_dir_combo.setCurrentIndex(td_idx if td_idx >= 0 else 0)
            bs_val = st.get("box_spines")
            bs_idx = self.box_spines_combo.findData(bs_val if isinstance(bs_val, bool) else None)
            self.box_spines_combo.setCurrentIndex(bs_idx if bs_idx >= 0 else 0)
            self.alpha_spin.setValue(float(st.get("alpha", 0.88) or 0.88))
            ll_idx = self.legend_loc_combo.findData(str(st.get("legend_loc", "") or ""))
            self.legend_loc_combo.setCurrentIndex(ll_idx if ll_idx >= 0 else 0)

            for cb, key, default in (
                (self.err_combo, "error_bars", "sem"),
                (self.marker_combo, "marker", "o"),
                (self.fit_combo, "fit_mode", "none"),
            ):
                idx = cb.findData(st.get(key, default))
                cb.setCurrentIndex(idx if idx >= 0 else 0)

            self.size_spin.setValue(float(st.get("point_size", preset_obj.marker_size)))
            self.logx_chk.setChecked(bool(st.get("log_x", False)))
            self.logy_chk.setChecked(bool(st.get("log_y", False)))
            self.grid_chk.setChecked(bool(st["show_grid"]) if "show_grid" in st else preset_obj.default_grid)
            self.legend_chk.setChecked(bool(st.get("show_legend", False)))
            self.show_title_chk.setChecked(bool(st.get("show_title", False)))
            self.connect_units_chk.setChecked(bool(st.get("connect_units", True)))
            self.brackets_chk.setChecked(bool(st.get("show_brackets", False)))
            anns = st.get("stat_annotations")
            self._stat_annotations = [dict(a) for a in anns] if isinstance(anns, list) else []
            for cb, key, default in (
                (self.bracket_fmt_combo, "bracket_format", "stars"),
                (self.bracket_style_combo, "bracket_line_style", "bracket"),
            ):
                idx = cb.findData(st.get(key, default))
                cb.setCurrentIndex(idx if idx >= 0 else 0)
            self.bracket_hide_ns_chk.setChecked(bool(st.get("bracket_hide_ns", False)))
            self.bracket_spacing_spin.setValue(float(st.get("bracket_spacing", 1.0) or 1.0))

            for cb, key in (
                (self.x_col_combo, "x_col"),
                (self.y_col_combo, "y_col"),
                (self.group_col_combo, "group_col"),
                (self.unit_col_combo, "unit_col"),
                (self.split_col_combo, "split_col"),
                (self.offset_col_combo, "offset_col"),
            ):
                idx = cb.findData(st.get(key, "") or "")
                cb.setCurrentIndex(idx if idx >= 0 else 0)
            for cb, key, default in (
                (self.obs_layout_combo, "superplot_obs_layout", "beeswarm"),
                (self.superplot_center_combo, "superplot_center", "mean"),
            ):
                idx = cb.findData(st.get(key, default))
                cb.setCurrentIndex(idx if idx >= 0 else 0)
            self.scale_bar_chk.setChecked(bool(st.get("scale_bar_mode", False)))
            self.indiv_traces_chk.setChecked(bool(st.get("show_individual_traces", True)))
            self.pacing_hz_edit.setText("" if st.get("pacing_hz") in (None, "") else str(st.get("pacing_hz")))
            self.slope1_chk.setChecked(bool(st.get("restitution_show_slope1", False)))
            dlbl = str(st.get("drug_label", "") or "").strip()
            ds = st.get("drug_start")
            de = st.get("drug_end")
            if dlbl and ds is not None and de is not None:
                self.drug_bar_edit.setText(f"{dlbl}:{ds:g}-{de:g}")
            else:
                self.drug_bar_edit.setText(dlbl)
        finally:
            self._suppress_emit = prev_suppress
        if _render:
            self.render()

    def set_data(
        self,
        title: str,
        structured_cols: list[ColumnMeta],
        structured_rows: list[list[Any]],
        is_stale: bool = False,
        has_error: bool = False,
        preferred_type: str | None = None,
        linked_result: AnalysisResult | None = None,
        style_options: dict[str, Any] | None = None,
        available_results: list[AnalysisResult] | None = None,
    ) -> None:
        self._suppress_emit = True
        try:
            self._title = title
            self._cols = structured_cols
            self._rows = structured_rows
            self._is_stale = is_stale
            self._has_error = has_error
            self._verified_fit = extract_verified_fit(linked_result)
            res_pool: list[AnalysisResult | None] = [linked_result]
            if available_results:
                res_pool.extend(available_results)
            self._stat_brackets = extract_stat_brackets_from_results(res_pool)

            self._refresh_column_combos(structured_cols, style_overrides=style_options)
            if style_options is not None:
                self.set_style(style_options, _render=False)

            if preferred_type:
                if preferred_type in CARDIAC_PLOT_TYPE_KEYS:
                    tidx = self.toolkit_combo.findData(preferred_type)
                    if tidx >= 0:
                        self.toolkit_combo.blockSignals(True)
                        self.toolkit_combo.setCurrentIndex(tidx)
                        self.toolkit_combo.blockSignals(False)
                else:
                    self.toolkit_combo.blockSignals(True)
                    self.toolkit_combo.setCurrentIndex(0)
                    self.toolkit_combo.blockSignals(False)
                    idx = self.plot_type.findData(preferred_type)
                    if idx >= 0:
                        self.plot_type.blockSignals(True)
                        self.plot_type.setCurrentIndex(idx)
                        self.plot_type.blockSignals(False)
        finally:
            self._suppress_emit = False
        self.render()

    # ── Interactive comparison bracket drawing & management ───────────────
    def keyPressEvent(self, event: Any) -> None:
        if event.key() == Qt.Key_Escape and self._draw_bracket_mode:
            self.set_draw_bracket_mode(False)
            return
        if event.matches(QKeySequence.Copy):
            fw = QApplication.focusWidget()
            if not isinstance(fw, (QLineEdit, QPlainTextEdit, QTextEdit)):
                self.copy_to_clipboard(silent=False)
                return
        super().keyPressEvent(event)

    def set_draw_bracket_mode(self, enabled: bool) -> None:
        self._draw_bracket_mode = bool(enabled)
        self._draw_first_group = None
        for btn in (self.btn_draw_bracket, self.btn_draw_bracket_top):
            if btn.isChecked() != self._draw_bracket_mode:
                btn.blockSignals(True)
                btn.setChecked(self._draw_bracket_mode)
                btn.blockSignals(False)
        if self._draw_bracket_mode:
            self.canvas.setCursor(Qt.CrossCursor)
            self.brackets_summary_lbl.setText("Draw mode: click Group 1, then Group 2 (Esc cancels).")
            self.brackets_summary_lbl.setStyleSheet("color: #0072B2; font-weight: 600; font-size: 11px;")
        else:
            self.canvas.setCursor(Qt.ArrowCursor)
            self._refresh_bracket_summary()

    def _refresh_bracket_summary(self) -> None:
        if self._draw_bracket_mode:
            return
        meta = self._last_report.metadata if self._last_report is not None else {}
        n_drawn = int(meta.get("n_brackets_drawn", 0) or 0)
        n_ver = int(meta.get("n_verified_brackets", 0) or 0)
        n_man = int(meta.get("n_manual_brackets", 0) or 0)
        n_avail = len(self._stat_brackets)
        if n_drawn > 0:
            parts = []
            if n_ver:
                parts.append(f"{n_ver} verified")
            if n_man:
                parts.append(f"{n_man} manual")
            self.brackets_summary_lbl.setText(f"{n_drawn} bracket(s): {', '.join(parts)}  ·  {n_avail} verified avail.")
            self.brackets_summary_lbl.setStyleSheet("color: #7a4b0b; font-size: 11px;" if n_man else "color: #1f7a68; font-size: 11px;")
        elif n_avail > 0:
            self.brackets_summary_lbl.setText(f"{n_avail} verified comparison(s) available.")
            self.brackets_summary_lbl.setStyleSheet("color: #475569; font-size: 11px;")
        else:
            self.brackets_summary_lbl.setText("No brackets yet — draw or run a test.")
            self.brackets_summary_lbl.setStyleSheet("color: #475569; font-size: 11px;")

    def _on_canvas_click(self, event: Any) -> None:
        if not self._draw_bracket_mode or event.inaxes is None or event.xdata is None:
            return
        if not self._plotted_groups:
            return
        idx = int(round(float(event.xdata)))
        if 0 <= idx < len(self._plotted_groups):
            self.handle_group_click(self._plotted_groups[idx], auto_dialog=True)

    def handle_group_click(self, group_name: str, *, auto_dialog: bool = True) -> dict[str, Any] | None:
        """Handle clicking a group in Draw-Bracket mode. Returns added bracket when paired."""
        if group_name not in self._plotted_groups:
            return None
        if self._draw_first_group is None:
            self._draw_first_group = group_name
            self.brackets_summary_lbl.setText(f"Group 1: '{group_name}' — click Group 2 (Esc cancels).")
            self.brackets_summary_lbl.setStyleSheet("color: #0072B2; font-weight: 600; font-size: 11px;")
            return None
        if group_name == self._draw_first_group:
            return None
        g1, g2 = self._draw_first_group, group_name
        self._draw_first_group = None
        pk = frozenset((g1, g2))
        match = next((b for b in self._stat_brackets if frozenset((b["g1"], b["g2"])) == pk), None)

        if auto_dialog:
            dlg = AddComparisonDialog(self._plotted_groups, self._stat_brackets, initial_g1=g1, initial_g2=g2, parent=self)
            if dlg.exec():
                ann = dlg.get_annotation()
                self._stat_annotations.append(ann)
                self._ensure_brackets_checked()
                self._on_user_change()
                return ann
            if dlg.run_test_requested:
                self.set_draw_bracket_mode(False)
                self.analyzeRequested.emit()
            return None

        # Headless / quick click path: prefer matching verified result
        if match is not None:
            return self.add_comparison_bracket(
                match["g1"],
                match["g2"],
                p=float(match["p"]),
                source="verified",
                run_id=str(match.get("run_id", "")),
                analysis_id=str(match.get("analysis_id", "")),
                method_id=str(match.get("method_id", "")),
            )
        return None

    def _ensure_brackets_checked(self) -> None:
        if not self.brackets_chk.isChecked():
            self.brackets_chk.blockSignals(True)
            self.brackets_chk.setChecked(True)
            self.brackets_chk.blockSignals(False)

    def add_comparison_bracket(
        self,
        g1: str,
        g2: str,
        *,
        p: float | None = None,
        label: str = "",
        source: str = "manual",
        run_id: str = "",
        analysis_id: str = "",
        method_id: str = "",
        tier: int | None = None,
        y_offset: float = 0.0,
    ) -> dict[str, Any]:
        ann: dict[str, Any] = {
            "id": _uid_bracket(),
            "g1": str(g1),
            "g2": str(g2),
            "source": str(source),
            "p": float(p) if p is not None else None,
            "label": str(label or ""),
            "run_id": str(run_id or ""),
            "analysis_id": str(analysis_id or ""),
            "method_id": str(method_id or ""),
            "tier": tier,
            "y_offset": float(y_offset),
            "visible": True,
        }
        self._stat_annotations.append(ann)
        self._ensure_brackets_checked()
        self._on_user_change()
        return ann

    def import_verified_brackets(self, *, significant_only: bool = False) -> int:
        existing_keys = {
            (frozenset((a.get("g1", ""), a.get("g2", ""))), str(a.get("run_id", "")))
            for a in self._stat_annotations
            if a.get("source") == "verified"
        }
        gset = set(self._plotted_groups)
        added = 0
        for br in self._stat_brackets:
            if gset and (br["g1"] not in gset or br["g2"] not in gset):
                continue
            if significant_only and float(br["p"]) >= 0.05:
                continue
            key = (frozenset((br["g1"], br["g2"])), str(br.get("run_id", "")))
            if key in existing_keys:
                continue
            existing_keys.add(key)
            self._stat_annotations.append({
                "id": _uid_bracket(),
                "g1": br["g1"],
                "g2": br["g2"],
                "source": "verified",
                "p": float(br["p"]),
                "label": "",
                "run_id": str(br.get("run_id", "")),
                "analysis_id": str(br.get("analysis_id", "")),
                "method_id": str(br.get("method_id", "")),
                "tier": None,
                "y_offset": 0.0,
                "visible": True,
            })
            added += 1
        if added > 0:
            self._ensure_brackets_checked()
            self._on_user_change()
        return added

    def clear_comparison_brackets(self) -> None:
        self._stat_annotations.clear()
        self._on_user_change()

    def open_comparisons_dialog(self) -> None:
        dlg = ComparisonBracketsDialog(
            self._plotted_groups,
            self._stat_annotations,
            self._stat_brackets,
            options=self.get_style(),
            parent=self,
        )
        if dlg.exec():
            self._stat_annotations = dlg.get_annotations()
            opts = dlg.get_options()
            prev = self._suppress_emit
            self._suppress_emit = True
            try:
                for cb, key in (
                    (self.bracket_fmt_combo, "bracket_format"),
                    (self.bracket_style_combo, "bracket_line_style"),
                ):
                    idx = cb.findData(opts[key])
                    if idx >= 0:
                        cb.setCurrentIndex(idx)
                self.bracket_hide_ns_chk.setChecked(bool(opts["bracket_hide_ns"]))
                self.bracket_spacing_spin.setValue(float(opts["bracket_spacing"]))
                if self._stat_annotations:
                    self._ensure_brackets_checked()
            finally:
                self._suppress_emit = prev
            self._on_user_change()
        elif dlg.run_test_requested:
            self.analyzeRequested.emit()

    def _update_export_gate(self, report: PlotReport) -> None:
        blocking: list[str] = []
        if self._has_error:
            blocking.append("Linked analysis is in ERROR state.")
        if self._is_stale:
            blocking.append("STALE — underlying data changed; re-run analysis first.")
        blocking.extend(report.blocking_issues)

        is_blocked = bool(blocking)
        for b in (self.btn_copy_ppt, self.btn_svg, self.btn_pdf, self.btn_eps, self.btn_png, self.btn_tiff):
            b.setEnabled(not is_blocked)

        proof = self.current_proofing_mode()
        proof_suffix = f" · Proofing: {proof}" if proof != "none" else ""
        if is_blocked:
            reason = blocking[0]
            if len(reason) > 78:
                reason = reason[:75] + "…"
            self.stale_lbl.setText(f"Export blocked: {reason}")
            self.stale_lbl.setStyleSheet("color: #8f2f21; font-weight: 600;")
            self.stale_lbl.setToolTip("\n".join(blocking))
        elif report.warnings:
            w0 = report.warnings[0]
            if len(w0) > 68:
                w0 = w0[:65] + "…"
            self.stale_lbl.setText(f"Ready ({len(report.warnings)} warning{'s' if len(report.warnings) > 1 else ''}): {w0}{proof_suffix}")
            self.stale_lbl.setStyleSheet("color: #7a4b0b; font-weight: 600;")
            self.stale_lbl.setToolTip("\n".join(report.warnings))
        else:
            self.stale_lbl.setText(f"Publication export ready{proof_suffix}")
            self.stale_lbl.setStyleSheet("color: #1f7a68; font-weight: 500;")
            self.stale_lbl.setToolTip("No blocking issues or warnings.")

    def render(self) -> None:
        preset = PLOT_PRESETS.get(self.current_preset_key(), PLOT_PRESETS["journal_90mm"])
        self.canvas.set_physical_size_mm(preset.width_mm, preset.height_mm)
        self.page_stage.relayout_canvas()
        self.fig.clear()
        ax = self.fig.add_subplot(111)
        display_title = self.title_edit.text().strip() or self._title
        render_style = self.get_style()
        render_style["proofing"] = self.current_proofing_mode()
        report = render_plot_to_axes(
            ax,
            display_title,
            self._cols,
            self._rows,
            self.current_plot_type(),
            render_style,
            verified_fit=self._verified_fit,
            stat_brackets=self._stat_brackets,
        )
        self._last_report = report
        self._plotted_groups = list(report.metadata.get("groups") or [])
        self._refresh_bracket_summary()
        self.caption_box.setPlainText(
            build_figure_caption(
                display_title,
                self._cols,
                self._rows,
                self.current_plot_type(),
                style=self.get_style(),
                verified_fit=self._verified_fit,
                report=report,
            )
        )
        self._update_export_gate(report)
        self.canvas.draw_idle()

    def run_qc_audit(self) -> dict[str, Any]:
        """Execute headless S10.3 Scientific Figure Audit without touching the Qt canvas."""
        display_title = self.title_edit.text().strip() or self._title
        return audit_figure_quality(
            display_title,
            self._cols,
            self._rows,
            self.current_plot_type(),
            style=self.get_style(),
            verified_fit=self._verified_fit,
            stat_brackets=self._stat_brackets,
        )

    def open_qc_audit_dialog(self) -> None:
        audit = self.run_qc_audit()
        lines = [
            f"Overall: {audit['overall_status'].upper()}  ·  Preset: {audit['preset']} ({audit['width_mm']:.0f} × {audit['height_mm']:.0f} mm)",
            "",
        ]
        icon_map = {"pass": "PASS", "warning": "WARN", "fail": "FAIL"}
        for chk in audit["checks"]:
            lines.append(f"[{icon_map.get(chk['status'], chk['status'])}] {chk['label']}: {chk['detail']}")
        QMessageBox.information(self, "Scientific Figure Audit (S10.3)", "\n".join(lines))

    def copy_to_clipboard(self, *, dpi: int | None = None, silent: bool = True) -> bool:
        """Render the current graph as high-DPI PNG + bitmap onto clipboard for PowerPoint/Word."""
        reasons: list[str] = []
        if self._has_error:
            reasons.append("Linked analysis is in ERROR state.")
        if self._is_stale:
            reasons.append("STALE — re-run analysis before copying.")
        if self._last_report is not None and not self._last_report.is_exportable:
            reasons.extend(self._last_report.blocking_issues)
        if reasons:
            if not silent:
                QMessageBox.warning(self, "Copy blocked", "\n".join(reasons))
            return False

        eff_dpi = int(dpi or self.dpi_combo.currentData() or 300)
        display_title = self.title_edit.text().strip() or self._title
        png_bytes, _w, _h, report = render_graph_preview_png(
            display_title,
            self._cols,
            self._rows,
            self.current_plot_type(),
            style=self.get_style(),
            verified_fit=self._verified_fit,
            stat_brackets=self._stat_brackets,
            dpi=eff_dpi,
            proofing="none",
        )
        if not report.is_exportable:
            if not silent:
                QMessageBox.warning(self, "Copy blocked", "\n".join(report.blocking_issues))
            return False
        qimg = QImage.fromData(png_bytes, "PNG")
        if qimg.isNull():
            return False
        dpm = int(round(eff_dpi / 0.0254))
        qimg.setDotsPerMeterX(dpm)
        qimg.setDotsPerMeterY(dpm)
        mime = QMimeData()
        mime.setImageData(qimg)
        mime.setData("image/png", QByteArray(png_bytes))
        QApplication.clipboard().setMimeData(mime)
        self.btn_copy_ppt.setText(f"Copied ({eff_dpi} dpi) ✓")
        QTimer.singleShot(2200, lambda: self.btn_copy_ppt.setText("Copy for PowerPoint"))
        return True

    def export_to_path(self, output_path: str | Path, fmt: str, *, dpi: int | None = None) -> bool:
        return self.export_figure(fmt, output_path=output_path, dpi=dpi)

    def export_figure(self, fmt: str, output_path: str | Path | None = None, *, dpi: int | None = None) -> bool:
        reasons: list[str] = []
        if self._has_error:
            reasons.append("Linked analysis is in ERROR state.")
        if self._is_stale:
            reasons.append("STALE — re-run analysis before exporting.")
        if self._last_report is not None and not self._last_report.is_exportable:
            reasons.extend(self._last_report.blocking_issues)
        if reasons:
            if output_path is None:
                QMessageBox.warning(self, "Export blocked", "\n".join(reasons))
            return False

        if output_path is None:
            safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in self._title)
            path, _ = QFileDialog.getSaveFileName(self, f"Export {fmt.upper()}", f"{safe_name}.{fmt}", f"{fmt.upper()} (*.{fmt})")
            if not path:
                return False
            target = Path(path)
        else:
            target = Path(output_path)

        eff_dpi = dpi if dpi is not None else self.dpi_combo.currentData()
        display_title = self.title_edit.text().strip() or self._title
        report = export_plot_figure(
            target,
            fmt,
            display_title,
            self._cols,
            self._rows,
            self.current_plot_type(),
            style=self.get_style(),
            verified_fit=self._verified_fit,
            stat_brackets=self._stat_brackets,
            dpi=eff_dpi,
        )
        if not report.is_exportable:
            if output_path is None:
                QMessageBox.warning(self, "Export blocked", "\n".join(report.blocking_issues))
            return False
        ver = (report.metadata or {}).get("export_verification") or {}
        if output_path is None and ver and not ver.get("verified", True):
            QMessageBox.warning(self, "Export verification warning", "\n".join(ver.get("issues", [])))
        return True
