"""Scrolling graph of ring position, stimulation strength and heart rate on a shared time axis."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

_LIGHT = {
    "surface": "#ffffff", "text": "#191919", "muted": "#666666", "grid": "#e7e7e7",
    "ring": "#257de0", "heart": "#f47230", "strength": "#00b894", "slip": "#dc3c3d",
}
_DARK = {
    "surface": "#191919", "text": "#efefef", "muted": "#9c9c9c", "grid": "#303030",
    "ring": "#338ced", "heart": "#e76624", "strength": "#00a888", "slip": "#dc3c3d",
}
_LEFT, _RIGHT, _BOTTOM = 52, 12, 22
_TITLE_H = 20
_GAP_S = 1.0            # do not draw a line across longer interruptions
_HR_GAP_S = 5.0


def nice_step(span: float, target_lines: int = 4) -> float:
    """Grid step of 1, 2 or 5 times a power of ten."""
    raw = max(span, 1e-9) / target_lines
    base = 10.0 ** math.floor(math.log10(raw))
    for factor in (1, 2, 5, 10):
        if factor * base >= raw:
            return factor * base
    return 10 * base


def reduce_samples(samples, t0: float, t1: float, columns: int, gap_s: float):
    """Split samples into unbroken runs with at most first/min/max/last per pixel column.

    Keeps short spikes visible while bounding the number of points drawn.
    """
    runs: list[list[tuple[float, float]]] = []
    bucket: list[tuple[float, float]] = []
    bucket_col = None
    last_t = None
    scale = columns / (t1 - t0)

    def flush() -> None:
        if not bucket:
            return
        keep = {0, len(bucket) - 1}
        keep.add(min(range(len(bucket)), key=lambda i: bucket[i][1]))
        keep.add(max(range(len(bucket)), key=lambda i: bucket[i][1]))
        runs[-1].extend(bucket[i] for i in sorted(keep))
        bucket.clear()

    for t, value in samples:
        if t < t0 or t > t1:
            continue
        col = int((t - t0) * scale)
        if last_t is None or t - last_t > gap_s:
            flush()
            runs.append([])
            bucket_col = col
        elif col != bucket_col:
            flush()
            bucket_col = col
        bucket.append((t, value))
        last_t = t
    flush()
    return runs


class ArousalGraph(QWidget):
    """Three panels, one measure each, so neither needs a second y axis."""

    def __init__(self, monitor, parent=None) -> None:
        super().__init__(parent)
        self._monitor = monitor
        self._window_s = 30.0
        self._mouse_x: float | None = None
        self.setMinimumHeight(240)
        self.setMouseTracking(True)

    def set_window(self, seconds: float) -> None:
        self._window_s = seconds
        self.update()

    def mouseMoveEvent(self, event) -> None:
        self._mouse_x = event.position().x()
        self.update()

    def leaveEvent(self, event) -> None:
        self._mouse_x = None
        self.update()

    def paintEvent(self, event) -> None:
        dark = self.palette().window().color().lightness() < 128
        colors = {k: QColor(v) for k, v in (_DARK if dark else _LIGHT).items()}
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), colors["surface"])

        width = self.width() - _LEFT - _RIGHT
        usable = self.height() - _BOTTOM - 3 * _TITLE_H
        if width < 50 or usable < 60:
            return
        t1 = self._monitor.now()
        t0 = t1 - self._window_s
        ring_h = usable * 0.5
        small_h = (usable - ring_h) / 2
        ring_rect = QRectF(_LEFT, _TITLE_H, width, ring_h)
        strength_rect = QRectF(_LEFT, ring_rect.bottom() + _TITLE_H, width, small_h)
        heart_rect = QRectF(_LEFT, strength_rect.bottom() + _TITLE_H, width, small_h)

        # Each recorded value inside the window, plus the calibration points.
        ring = [s for s in self._monitor.ring if s[0] >= t0]
        strength = [s for s in self._monitor.strength if s[0] >= t0]
        heart = [s for s in self._monitor.heart_rate if s[0] >= t0]
        self._draw_time_axis(painter, colors, (ring_rect, strength_rect, heart_rect), t0, t1)
        self._draw_events(painter, colors, ring_rect, heart_rect, t0, t1)
        self._draw_panel(
            painter, colors, ring_rect, "Ring position (mm)", ring, colors["ring"], t0, t1,
            min_span=0.5, gap_s=_GAP_S,
            references=[("relaxed", self._monitor.relaxed_mm), ("fully hard", self._monitor.hard_mm)],
        )
        self._draw_panel(
            painter, colors, strength_rect, "Strength (mA)", strength, colors["strength"], t0, t1,
            min_span=5.0, gap_s=_GAP_S, references=[],
        )
        self._draw_panel(
            painter, colors, heart_rect, "Heart rate (bpm)", heart, colors["heart"], t0, t1,
            min_span=20.0, gap_s=_HR_GAP_S, references=[],
        )
        self._draw_crosshair(painter, colors, ring_rect, heart_rect, ring, strength, heart, t0, t1)

    @staticmethod
    def _x(rect: QRectF, t: float, t0: float, t1: float) -> float:
        return rect.left() + (t - t0) / (t1 - t0) * rect.width()

    def _draw_time_axis(self, painter, colors, rects, t0, t1) -> None:
        top, bottom = rects[0], rects[-1]
        step = 5 if self._window_s <= 30 else 20
        for ago in range(0, int(self._window_s) + 1, step):
            x = self._x(top, t1 - ago, t0, t1)
            painter.setPen(QPen(colors["grid"], 1))
            for rect in rects:
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            painter.setPen(colors["muted"])
            flag = Qt.AlignmentFlag.AlignRight if ago == 0 else Qt.AlignmentFlag.AlignHCenter
            box = QRectF(x - 60, bottom.bottom() + 3, 60 + _RIGHT, 18) if ago == 0 else QRectF(
                x - 30, bottom.bottom() + 3, 60, 18)
            painter.drawText(box, flag, "now" if ago == 0 else f"-{ago} s")

    def _draw_events(self, painter, colors, top, bottom, t0, t1) -> None:
        for t, kind in self._monitor.marks:
            if t >= t0:
                self._draw_event(painter, colors["text"], colors["text"], top, bottom,
                                 self._x(top, t, t0, t1), kind, Qt.PenStyle.SolidLine)
        for t, size in self._monitor.slips:
            if t >= t0:
                self._draw_event(painter, colors["slip"], colors["text"], top, top,
                                 self._x(top, t, t0, t1), f"slip {size:+.0f} mm", Qt.PenStyle.DashLine)

    @staticmethod
    def _draw_event(painter, line, text, top, bottom, x, label, style) -> None:
        painter.setPen(QPen(line, 1.5, style))
        painter.drawLine(QPointF(x, top.top()), QPointF(x, bottom.bottom()))
        painter.setPen(text)
        w = painter.fontMetrics().horizontalAdvance(label)
        left = x + 4 if x + 4 + w <= top.right() else x - 4 - w
        painter.drawText(QPointF(left, top.bottom() - 5), label)

    def _draw_panel(self, painter, colors, rect, title, samples, color, t0, t1,
                    min_span, gap_s, references) -> None:
        painter.setPen(colors["text"])
        painter.drawText(QRectF(rect.left(), rect.top() - _TITLE_H, rect.width(), _TITLE_H),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        if not samples:
            painter.setPen(colors["muted"])
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "no data")
            return

        references = [(name, v) for name, v in references if v is not None]
        values = [v for _, v in samples] + [v for _, v in references]
        low, high = min(values), max(values)
        if high - low < min_span:
            middle = (low + high) / 2
            low, high = middle - min_span / 2, middle + min_span / 2
        margin = (high - low) * 0.08
        low, high = low - margin, high + margin

        def y(value: float) -> float:
            return rect.bottom() - (value - low) / (high - low) * rect.height()

        step = nice_step(high - low, 4 if rect.height() > 90 else 2)
        decimals = max(0, -math.floor(math.log10(step)))
        for i in range(math.ceil(low / step), math.floor(high / step) + 1):
            value = i * step
            painter.setPen(QPen(colors["grid"], 1))
            painter.drawLine(QPointF(rect.left(), y(value)), QPointF(rect.right(), y(value)))
            painter.setPen(colors["muted"])
            painter.drawText(QRectF(0, y(value) - 9, _LEFT - 6, 18),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             f"{value:.{decimals}f}")

        for name, value in references:
            painter.setPen(QPen(colors["muted"], 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(rect.left(), y(value)), QPointF(rect.right(), y(value)))
            painter.setPen(colors["muted"])
            painter.drawText(QPointF(rect.left() + 4, y(value) - 3), name)

        painter.setPen(QPen(color, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
        for run in reduce_samples(samples, t0, t1, int(rect.width()), gap_s):
            points = [QPointF(self._x(rect, t, t0, t1), y(v)) for t, v in run]
            if len(points) == 1:
                painter.drawPoint(points[0])
            else:
                painter.drawPolyline(QPolygonF(points))

    def _draw_crosshair(self, painter, colors, top, bottom, ring, strength, heart, t0, t1) -> None:
        if self._mouse_x is None or not top.left() <= self._mouse_x <= top.right():
            return
        t = t0 + (self._mouse_x - top.left()) / top.width() * (t1 - t0)
        lines = [f"{t1 - t:.1f} s ago"]
        for samples, limit, text in ((ring, 0.5, "{:.3f} mm"), (strength, 0.5, "{:.1f} mA"), (heart, _HR_GAP_S, "{:.0f} bpm")):
            if samples:
                nearest = min(samples, key=lambda s: abs(s[0] - t))
                if abs(nearest[0] - t) <= limit:
                    lines.append(text.format(nearest[1]))
        painter.setPen(QPen(colors["muted"], 1))
        painter.drawLine(QPointF(self._mouse_x, top.top()), QPointF(self._mouse_x, bottom.bottom()))
        metrics = painter.fontMetrics()
        w = max(metrics.horizontalAdvance(line) for line in lines) + 12
        h = metrics.height() * len(lines) + 8
        x = self._mouse_x + 8 if self._mouse_x + 8 + w < self.width() else self._mouse_x - 8 - w
        box = QRectF(x, top.top() + 4, w, h)
        painter.setBrush(colors["surface"])
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(colors["text"])
        painter.drawText(box.adjusted(6, 4, -6, -4), Qt.AlignmentFlag.AlignLeft, "\n".join(lines))
