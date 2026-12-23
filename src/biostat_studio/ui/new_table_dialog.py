"""Prism-workflow New Table dialog supporting all 6 experimental structures."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QRadioButton,
    QVBoxLayout,
)

from biostat_studio.core.models import (
    TABLE_TYPE_LABELS,
    ColumnMeta,
    ColumnRole,
    TableType,
)


def default_template_for(ttype: TableType) -> tuple[list[ColumnMeta], list[list[Any]]]:
    if ttype == TableType.COLUMN:
        cols = [
            ColumnMeta("Control", ColumnRole.VALUE),
            ColumnMeta("Treatment_A", ColumnRole.VALUE),
            ColumnMeta("Treatment_B", ColumnRole.VALUE),
        ]
    elif ttype == TableType.XY:
        cols = [
            ColumnMeta("Dose_or_Time", ColumnRole.TIME_OR_DOSE),
            ColumnMeta("Response_1", ColumnRole.VALUE),
            ColumnMeta("Response_2", ColumnRole.VALUE),
        ]
    elif ttype == TableType.GROUPED:
        cols = [
            ColumnMeta("WT_1", ColumnRole.VALUE, group_header="WT"),
            ColumnMeta("WT_2", ColumnRole.VALUE, group_header="WT"),
            ColumnMeta("KO_1", ColumnRole.VALUE, group_header="KO"),
            ColumnMeta("KO_2", ColumnRole.VALUE, group_header="KO"),
        ]
    elif ttype == TableType.NESTED:
        cols = [
            ColumnMeta("Animal", ColumnRole.SUBJECT, unit_level="animal"),
            ColumnMeta("Cell", ColumnRole.SUBUNIT, unit_level="cell"),
            ColumnMeta("Group", ColumnRole.GROUP),
            ColumnMeta("Value", ColumnRole.VALUE),
        ]
    elif ttype == TableType.REPEATED_MEASURES:
        cols = [
            ColumnMeta("Animal", ColumnRole.SUBJECT, unit_level="animal"),
            ColumnMeta("Baseline", ColumnRole.VALUE),
            ColumnMeta("Drug", ColumnRole.VALUE),
            ColumnMeta("Washout", ColumnRole.VALUE),
        ]
    else:  # MULTIVARIABLE
        cols = [
            ColumnMeta("Sample", ColumnRole.LABEL),
            ColumnMeta("Group", ColumnRole.GROUP),
            ColumnMeta("Var_1", ColumnRole.VALUE),
            ColumnMeta("Var_2", ColumnRole.VALUE),
            ColumnMeta("Var_3", ColumnRole.VALUE),
        ]
    rows = [[None] * len(cols) for _ in range(8)]
    return cols, rows


class NewTableDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New Data Table")
        self.setMinimumWidth(520)
        root = QVBoxLayout(self)

        form = QFormLayout()
        self.name_edit = QLineEdit("Data Table")
        form.addRow("Table name:", self.name_edit)
        root.addLayout(form)

        box = QGroupBox("Select experimental data structure")
        grid = QGridLayout(box)
        self.btn_group = QButtonGroup(self)
        self.radios: dict[TableType, QRadioButton] = {}
        for idx, ttype in enumerate(TableType):
            title, desc = TABLE_TYPE_LABELS[ttype]
            rb = QRadioButton(title)
            if ttype == TableType.COLUMN:
                rb.setChecked(True)
            self.btn_group.addButton(rb)
            self.radios[ttype] = rb
            lbl = QLabel(desc)
            lbl.setStyleSheet("color: #526071; font-size: 12px;")
            lbl.setWordWrap(True)
            r, c = divmod(idx, 2)
            grid.addWidget(rb, r * 2, c)
            grid.addWidget(lbl, r * 2 + 1, c)
        root.addWidget(box)

        note = QLabel("All empty cells remain missing (NULL) — never converted to 0. Raw initial snapshot is locked in SQLite.")
        note.setStyleSheet("color: #526071; font-size: 12px;")
        note.setWordWrap(True)
        root.addWidget(note)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def selected(self) -> tuple[str, TableType, list[ColumnMeta], list[list[Any]]]:
        chosen = TableType.COLUMN
        for ttype, rb in self.radios.items():
            if rb.isChecked():
                chosen = ttype
                break
        cols, rows = default_template_for(chosen)
        return self.name_edit.text().strip() or "Data Table", chosen, cols, rows
