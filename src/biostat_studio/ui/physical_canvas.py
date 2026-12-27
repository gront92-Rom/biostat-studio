"""True WYSIWYG fixed-physical-size Matplotlib Qt canvas inside a centered page mat.

Prevents Qt's QVBoxLayout / QSplitter from silently stretching a 90×62 mm journal
figure into a 160×115 mm canvas with tiny-looking fonts and spindly lines.
"""

from __future__ import annotations

from typing import Any

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtWidgets import QFrame


class FixedPhysicalSizeCanvas(FigureCanvasQTAgg):
    """FigureCanvasQTAgg whose underlying Figure keeps exact physical mm dimensions."""

    def __init__(self, figure: Figure, width_mm: float = 90.0, height_mm: float = 62.0) -> None:
        self._target_w_mm = max(20.0, float(width_mm))
        self._target_h_mm = max(20.0, float(height_mm))
        figure.set_size_inches(self._target_w_mm / 25.4, self._target_h_mm / 25.4, forward=False)
        super().__init__(figure)
        self.setStyleSheet("background: #ffffff; border: 1px solid #cbd5e1;")

    def physical_size_mm(self) -> tuple[float, float]:
        return self._target_w_mm, self._target_h_mm

    def set_physical_size_mm(self, width_mm: float, height_mm: float) -> None:
        self._target_w_mm = max(20.0, float(width_mm))
        self._target_h_mm = max(20.0, float(height_mm))
        w_in = self._target_w_mm / 25.4
        h_in = self._target_h_mm / 25.4
        dpr = float(getattr(self, "device_pixel_ratio", 1.0) or 1.0)
        if self.width() > 20:
            eff_dpi = max(36.0, (float(self.width()) * dpr) / max(w_in, 0.2))
            self.figure.set_dpi(eff_dpi)
        self.figure.set_size_inches(w_in, h_in, forward=False)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        w_in = self._target_w_mm / 25.4
        h_in = self._target_h_mm / 25.4
        dpr = float(getattr(self, "device_pixel_ratio", 1.0) or 1.0)
        new_w = max(1, int(event.size().width()))
        eff_dpi = max(36.0, (float(new_w) * dpr) / max(w_in, 0.2))
        self.figure.set_dpi(eff_dpi)
        self.figure.set_size_inches(w_in, h_in, forward=False)
        super().resizeEvent(event)
        # Restore exact physical inches if backend resizeEvent rounded pixel ratios
        self.figure.set_size_inches(w_in, h_in, forward=False)


class PhysicalPageStage(QFrame):
    """Neutral page mat centering a FixedPhysicalSizeCanvas at its true aspect ratio."""

    def __init__(self, canvas: FixedPhysicalSizeCanvas, parent: Any = None, *, pad_px: int = 10) -> None:
        super().__init__(parent)
        self._canvas = canvas
        self._pad_px = max(4, int(pad_px))
        self.setObjectName("PhysicalPageStage")
        self.setStyleSheet(
            "QFrame#PhysicalPageStage { background: #eef2f6; border: 1px solid #cbd5e1; border-radius: 6px; }"
        )
        canvas.setParent(self)
        canvas.show()

    def relayout_canvas(self) -> None:
        avail_w = max(40, self.width() - 2 * self._pad_px)
        avail_h = max(40, self.height() - 2 * self._pad_px)
        w_mm, h_mm = self._canvas.physical_size_mm()
        w_in = max(w_mm / 25.4, 0.2)
        h_in = max(h_mm / 25.4, 0.2)
        scale = min(avail_w / w_in, avail_h / h_in)
        cw = max(40, int(round(w_in * scale)))
        ch = max(40, int(round(h_in * scale)))
        x0 = (self.width() - cw) // 2
        y0 = (self.height() - ch) // 2
        self._canvas.setGeometry(x0, y0, cw, ch)
        # Keep DPI synchronized even when geometry size stayed identical after preset switch
        self._canvas.set_physical_size_mm(w_mm, h_mm)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.relayout_canvas()
