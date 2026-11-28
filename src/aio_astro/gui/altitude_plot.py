"""Altitude-versus-local-time plot for one night: twilight bands, Moon and target curves.

The plot shows geometric altitudes from 0° to 90° (no refraction, as on the chart) against
local clock time in an explicit IANA zone. Background bands follow the supplied solar
altitudes, the Moon is dashed and labelled with its illuminated fraction, and hovering shows
a crosshair with the time, the cursor altitude and every curve's altitude at that moment.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from math import isfinite
from zoneinfo import ZoneInfo

import numpy as np
from numpy.typing import NDArray
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from aio_astro.gui.paint_safety import PaintErrorLog, paint_safely
from aio_astro.sky.ephemeris import SUNRISE_ALTITUDE_DEG, Darkness, Night

MAX_ALTITUDE_DEG = 90.0
MOON_COLOR = QColor("#c9d3dd")
NOW_COLOR = QColor("#ff6b6b")
MINIMUM_COLOR = QColor("#e8b04f")
TEXT_COLOR = QColor("#9aafc3")
GRID_COLOR = QColor(255, 255, 255, 30)
BACKGROUND = QColor("#0d131c")
READOUT_BACKGROUND = QColor(9, 14, 21, 225)

Curve = tuple[str, NDArray, QColor]
"""A labelled altitude series (degrees, on the plot's times) and its colour."""


class TwilightPhase(StrEnum):
    """Sky brightness phase from the Sun's geometric altitude; values are display labels."""

    DAY = "Day"
    CIVIL = "Civil twilight"
    NAUTICAL = "Nautical twilight"
    ASTRONOMICAL = "Astronomical twilight"
    NIGHT = "Night"


# Phase boundaries (degrees), brightest first: sunrise/sunset, then the end of each twilight.
PHASE_LIMITS_DEG = (
    SUNRISE_ALTITUDE_DEG,
    Darkness.CIVIL.sun_altitude_deg,
    Darkness.NAUTICAL.sun_altitude_deg,
    Darkness.ASTRONOMICAL.sun_altitude_deg,
)
_PHASES = tuple(TwilightPhase)
PHASE_COLORS = {
    TwilightPhase.DAY: QColor("#3b6189"),
    TwilightPhase.CIVIL: QColor("#2b4a6c"),
    TwilightPhase.NAUTICAL: QColor("#1d334f"),
    TwilightPhase.ASTRONOMICAL: QColor("#142439"),
    TwilightPhase.NIGHT: QColor("#0a1220"),
}


@dataclass(frozen=True, slots=True)
class TwilightBand:
    """A span of constant twilight phase (aware UTC bounds)."""

    start: datetime
    end: datetime
    phase: TwilightPhase


def _seconds(times: Sequence[datetime]) -> NDArray[np.float64]:
    values = []
    for when in times:
        if when.tzinfo is None or when.utcoffset() is None:
            raise ValueError("Altitude plots need timezone-aware datetimes")
        values.append(when.timestamp())
    return np.array(values, dtype=np.float64)


def _moment(seconds: float) -> datetime:
    return datetime.fromtimestamp(float(seconds), UTC)


def phase_of(sun_altitude_deg: float) -> TwilightPhase:
    """Twilight phase for one solar altitude (degrees)."""
    return _PHASES[sum(sun_altitude_deg < limit for limit in PHASE_LIMITS_DEG)]


def twilight_bands(
    times: Sequence[datetime], sun_altitude_deg: Sequence[float] | NDArray
) -> tuple[TwilightBand, ...]:
    """Phases of the linearly interpolated solar altitude, with exact threshold crossings."""
    seconds = _seconds(times)
    altitude = np.asarray(sun_altitude_deg, dtype=np.float64)
    if altitude.shape != seconds.shape:
        raise ValueError("Each time needs one solar altitude")
    if seconds.size < 2:
        return ()
    cuts = [seconds[:1], seconds[-1:]]
    for limit in PHASE_LIMITS_DEG:
        delta = altitude - limit
        crossing = np.flatnonzero(delta[:-1] * delta[1:] < 0)
        weight = delta[crossing] / (delta[crossing] - delta[crossing + 1])
        cuts.append(seconds[crossing] + weight * (seconds[crossing + 1] - seconds[crossing]))
        cuts.append(seconds[delta == 0])
    edges = np.unique(np.concatenate(cuts))
    middles = (edges[:-1] + edges[1:]) / 2
    phases = [phase_of(float(value)) for value in np.interp(middles, seconds, altitude)]
    bands: list[TwilightBand] = []
    start = 0
    for index in range(1, len(phases) + 1):
        if index == len(phases) or phases[index] is not phases[start]:
            bands.append(TwilightBand(_moment(edges[start]), _moment(edges[index]), phases[start]))
            start = index
    return tuple(bands)


def hour_ticks(
    start: datetime, end: datetime, tz: ZoneInfo, step_hours: int = 1
) -> tuple[datetime, ...]:
    """Whole local hours in ``[start, end]`` (aware, in ``tz``), every ``step_hours``."""
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("Hour ticks need timezone-aware datetimes")
    if step_hours < 1:
        raise ValueError("The tick step must be at least one hour")
    local = start.astimezone(tz).replace(minute=0, second=0, microsecond=0)
    tick = local.astimezone(UTC)
    if tick < start:
        tick += timedelta(hours=1)
    ticks = []
    while tick <= end:
        local = tick.astimezone(tz)
        if local.minute == 0 and local.hour % step_hours == 0:
            ticks.append(local)
        tick += timedelta(hours=1)
    return tuple(ticks)


def value_at(times: Sequence[datetime], values: NDArray, when: datetime) -> float | None:
    """Linearly interpolated value at ``when``; ``None`` outside the samples or at a gap."""
    seconds = _seconds(times)
    target = when.timestamp()
    if seconds.size == 0 or not seconds[0] <= target <= seconds[-1]:
        return None
    data = np.asarray(values, dtype=np.float64)
    index = int(np.clip(np.searchsorted(seconds, target), 1, max(seconds.size - 1, 1)))
    if seconds.size == 1:
        result = float(data[0])
    else:
        lo, hi = seconds[index - 1], seconds[index]
        weight = 0.0 if hi == lo else (target - lo) / (hi - lo)
        result = float(data[index - 1] + weight * (data[index] - data[index - 1]))
    return result if isfinite(result) else None


def percent(fraction: float) -> str:
    """A fraction as a whole percentage with a thin space, e.g. ``54 %``."""
    return f"{fraction * 100:.0f} %"


def zone_abbreviation(tz: ZoneInfo, when: datetime) -> str:
    """Zone abbreviation in force at ``when`` (e.g. ``GMT``), else the IANA key."""
    return when.astimezone(tz).tzname() or getattr(tz, "key", str(tz))


@dataclass(frozen=True, slots=True, eq=False)
class _PlotData:
    times: tuple[datetime, ...]
    seconds: NDArray[np.float64]
    sun_altitude_deg: NDArray[np.float64]
    moon_altitude_deg: NDArray[np.float64]
    curves: tuple[Curve, ...]
    night: Night
    minimum_altitude_deg: float
    tz: ZoneInfo
    now: datetime | None
    bands: tuple[TwilightBand, ...]


class AltitudePlot(QWidget):
    """Night altitude chart; call :meth:`set_plot` with samples or :meth:`clear` with a hint."""

    MARGINS = (36.0, 22.0, 12.0, 24.0)  # left, top, right, bottom (px)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumHeight(170)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._data: _PlotData | None = None
        self._message = "No altitudes to show"
        self._hover: QPointF | None = None
        self.paint_errors = PaintErrorLog("Altitude plot")

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(420, 230)

    # --- Data ---------------------------------------------------------------------------

    def set_plot(
        self,
        times: Sequence[datetime],
        sun_alt: NDArray,
        moon_alt: NDArray,
        curves: Sequence[Curve],
        night: Night,
        minimum_altitude_deg: float,
        tz: ZoneInfo,
        now: datetime | None = None,
    ) -> None:
        """Show altitudes (degrees) sampled at aware ``times``; ``now`` adds a marker."""
        times = tuple(times)
        seconds = _seconds(times)
        if seconds.size < 2:
            raise ValueError("An altitude plot needs at least two times")
        if np.any(np.diff(seconds) <= 0):
            raise ValueError("Altitude plot times must increase")
        series = {"Sun": sun_alt, "Moon": moon_alt}
        series.update({name: values for name, values, _ in curves})
        for name, values in series.items():
            if np.asarray(values).shape != seconds.shape:
                raise ValueError(f"{name} needs one altitude per time")
        if now is not None and (now.tzinfo is None or now.utcoffset() is None):
            raise ValueError("The 'now' marker needs a timezone-aware datetime")
        sun = np.asarray(sun_alt, dtype=np.float64)
        self._data = _PlotData(
            times=times,
            seconds=seconds,
            sun_altitude_deg=sun,
            moon_altitude_deg=np.asarray(moon_alt, dtype=np.float64),
            curves=tuple(
                (name, np.asarray(values, dtype=np.float64), QColor(color))
                for name, values, color in curves
            ),
            night=night,
            minimum_altitude_deg=float(minimum_altitude_deg),
            tz=tz,
            now=now,
            bands=twilight_bands(times, sun),
        )
        self.setToolTip("")
        self.update()

    def clear(self, message: str) -> None:
        """Remove the data and show ``message`` instead."""
        self._data = None
        self._message = message
        self._hover = None
        self.update()

    @property
    def message(self) -> str:
        """Hint shown while there is no data ("" while plotting)."""
        return "" if self._data is not None else self._message

    @property
    def curve_names(self) -> tuple[str, ...]:
        """Labels of the plotted target curves (the Moon is always drawn as well)."""
        return () if self._data is None else tuple(name for name, _, _ in self._data.curves)

    # --- Geometry -----------------------------------------------------------------------

    def plot_rect(self) -> QRectF:
        left, top, right, bottom = self.MARGINS
        return QRectF(left, top, self.width() - left - right, self.height() - top - bottom)

    def time_to_x(self, when: datetime) -> float | None:
        """Widget x (px) of an aware time, or ``None`` without data."""
        if self._data is None:
            return None
        rect, seconds = self.plot_rect(), self._data.seconds
        fraction = (when.timestamp() - seconds[0]) / (seconds[-1] - seconds[0])
        return rect.left() + fraction * rect.width()

    def x_to_time(self, x: float) -> datetime | None:
        """Aware UTC time at widget x (px), clamped to the plotted span."""
        if self._data is None:
            return None
        rect, seconds = self.plot_rect(), self._data.seconds
        fraction = min(max((x - rect.left()) / max(rect.width(), 1.0), 0.0), 1.0)
        return _moment(seconds[0] + fraction * (seconds[-1] - seconds[0]))

    def altitude_to_y(self, altitude_deg: float) -> float:
        rect = self.plot_rect()
        return rect.bottom() - altitude_deg / MAX_ALTITUDE_DEG * rect.height()

    def y_to_altitude(self, y: float) -> float:
        rect = self.plot_rect()
        return (rect.bottom() - y) / max(rect.height(), 1.0) * MAX_ALTITUDE_DEG

    # --- Hover --------------------------------------------------------------------------

    def hover_text(self) -> str:
        """Crosshair readout: local time, cursor altitude, phase, then each curve's altitude."""
        data, point = self._data, self._hover
        if data is None or point is None:
            return ""
        when = self.x_to_time(point.x())
        assert when is not None
        local = when.astimezone(data.tz)
        sun = value_at(data.times, data.sun_altitude_deg, when)
        phase = "" if sun is None else f" · {phase_of(sun)}"
        lines = [
            f"{local:%H:%M} {zone_abbreviation(data.tz, when)} · "
            f"{self.y_to_altitude(point.y()):.0f}°{phase}"
        ]
        for name, values, _ in data.curves:
            lines.append(_altitude_line(name, value_at(data.times, values, when)))
        lines.append(_altitude_line("Moon", value_at(data.times, data.moon_altitude_deg, when)))
        return "\n".join(lines)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt override
        point = event.position()
        inside = self._data is not None and self.plot_rect().contains(point)
        self._hover = QPointF(point) if inside else None
        self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._hover = None
        self.update()
        super().leaveEvent(event)

    # --- Painting -----------------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        paint_safely(self, self._paint, self.paint_errors)

    def _paint(self, painter: QPainter) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), BACKGROUND)
        font = QFont(self.font())
        font.setPointSizeF(max(font.pointSizeF() - 1.5, 8.0))
        painter.setFont(font)
        data = self._data
        rect = self.plot_rect()
        if data is None or rect.width() < 40 or rect.height() < 40:
            painter.setPen(TEXT_COLOR)
            painter.drawText(
                QRectF(self.rect()).adjusted(12, 8, -12, -8),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._message if data is None else "",
            )
            return
        self._paint_bands(painter, data, rect)
        self._paint_altitude_grid(painter, rect)
        self._paint_hours(painter, data, rect)
        self._paint_minimum(painter, data, rect)
        painter.save()
        painter.setClipRect(rect)
        self._paint_curve(painter, data, data.moon_altitude_deg, MOON_COLOR, 1.6, dashed=True)
        for _, values, color in data.curves:
            self._paint_curve(painter, data, values, color, 2.2)
        painter.restore()
        self._paint_now(painter, data, rect)
        self._paint_legend(painter, data, rect)
        self._paint_hover(painter, rect)

    def _paint_bands(self, painter: QPainter, data: _PlotData, rect: QRectF) -> None:
        for band in data.bands:
            left, right = self.time_to_x(band.start), self.time_to_x(band.end)
            assert left is not None and right is not None
            painter.fillRect(
                QRectF(left, rect.top(), right - left, rect.height()), PHASE_COLORS[band.phase]
            )

    def _paint_altitude_grid(self, painter: QPainter, rect: QRectF) -> None:
        step = 15 if rect.height() >= 150 else 30
        metrics = QFontMetricsF(painter.font())
        for altitude in range(0, int(MAX_ALTITUDE_DEG) + 1, step):
            y = self.altitude_to_y(altitude)
            painter.setPen(QPen(GRID_COLOR, 1))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            painter.setPen(TEXT_COLOR)
            label = f"{altitude}°"
            painter.drawText(
                QPointF(
                    rect.left() - metrics.horizontalAdvance(label) - 5, y + metrics.ascent() / 2.6
                ),
                label,
            )

    def _paint_hours(self, painter: QPainter, data: _PlotData, rect: QRectF) -> None:
        metrics = QFontMetricsF(painter.font())
        hours = (data.seconds[-1] - data.seconds[0]) / 3600.0
        per_hour = rect.width() / max(hours, 1e-9)
        step = next((s for s in (1, 2, 3, 4, 6) if per_hour * s >= 30), 12)
        start, end = data.times[0], data.times[-1]
        for tick in hour_ticks(start, end, data.tz, step):
            x = self.time_to_x(tick)
            assert x is not None
            painter.setPen(QPen(GRID_COLOR, 1))
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom() + 3))
            label = f"{tick:%H:%M}" if per_hour * step >= 44 else f"{tick:%H}"
            width = metrics.horizontalAdvance(label)
            if x - width / 2 < rect.left() - 4 or x + width / 2 > rect.right() + 6:
                continue
            painter.setPen(TEXT_COLOR)
            painter.drawText(QPointF(x - width / 2, rect.bottom() + 4 + metrics.ascent()), label)
        middle = start + (end - start) / 2
        zone = zone_abbreviation(data.tz, middle)
        painter.drawText(QPointF(4, rect.bottom() + 4 + metrics.ascent()), zone)

    def _paint_minimum(self, painter: QPainter, data: _PlotData, rect: QRectF) -> None:
        minimum = data.minimum_altitude_deg
        if not 0 < minimum <= MAX_ALTITUDE_DEG:
            return
        y = self.altitude_to_y(minimum)
        pen = QPen(MINIMUM_COLOR, 1.2, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        metrics = QFontMetricsF(painter.font())
        label = f"min {minimum:g}°"
        painter.drawText(QPointF(rect.right() - metrics.horizontalAdvance(label) - 4, y - 4), label)

    def _paint_curve(
        self,
        painter: QPainter,
        data: _PlotData,
        values: NDArray,
        color: QColor,
        width: float,
        *,
        dashed: bool = False,
    ) -> None:
        path = QPainterPath()
        drawing = False
        for when, altitude in zip(data.times, values, strict=True):
            if not isfinite(float(altitude)):
                drawing = False
                continue
            x = self.time_to_x(when)
            assert x is not None
            point = QPointF(x, self.altitude_to_y(float(altitude)))
            if drawing:
                path.lineTo(point)
            else:
                path.moveTo(point)
                drawing = True
        pen = QPen(color, width, Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    def _paint_now(self, painter: QPainter, data: _PlotData, rect: QRectF) -> None:
        if data.now is None or not data.times[0] <= data.now <= data.times[-1]:
            return
        x = self.time_to_x(data.now)
        assert x is not None
        painter.setPen(QPen(NOW_COLOR, 1.4))
        painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        metrics = QFontMetricsF(painter.font())
        label = "Now"
        left = min(x + 3, rect.right() - metrics.horizontalAdvance(label) - 2)
        painter.drawText(QPointF(left, rect.top() + metrics.ascent() + 2), label)

    def _paint_legend(self, painter: QPainter, data: _PlotData, rect: QRectF) -> None:
        metrics = QFontMetricsF(painter.font())
        entries = [(name, color, False) for name, _, color in data.curves]
        entries.append((f"Moon {percent(data.night.moon_illumination)}", MOON_COLOR, True))
        x, baseline = rect.left(), rect.top() - 7
        for index, (name, color, dashed) in enumerate(entries):
            width = 16 + 4 + metrics.horizontalAdvance(name)
            remaining = len(entries) - index - 1
            if x + width > rect.right() and index:
                painter.setPen(TEXT_COLOR)
                painter.drawText(QPointF(x, baseline), f"+{remaining + 1} more")
                break
            pen = QPen(color, 2.0, Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            line_y = baseline - metrics.ascent() / 3
            painter.drawLine(QPointF(x, line_y), QPointF(x + 16, line_y))
            painter.setPen(TEXT_COLOR)
            painter.drawText(
                QPointF(x + 20, baseline),
                metrics.elidedText(name, Qt.TextElideMode.ElideRight, rect.right() - x - 20),
            )
            x += width + 12

    def _paint_hover(self, painter: QPainter, rect: QRectF) -> None:
        point = self._hover
        text = self.hover_text()
        if point is None or not text:
            return
        painter.setPen(QPen(QColor(255, 255, 255, 120), 1, Qt.PenStyle.DotLine))
        painter.drawLine(QPointF(point.x(), rect.top()), QPointF(point.x(), rect.bottom()))
        painter.drawLine(QPointF(rect.left(), point.y()), QPointF(rect.right(), point.y()))
        metrics = QFontMetricsF(painter.font())
        lines = text.splitlines()
        width = max(metrics.horizontalAdvance(line) for line in lines) + 12
        height = metrics.height() * len(lines) + 8
        left = point.x() + 10 if point.x() + 10 + width <= rect.right() else point.x() - 10 - width
        top = min(max(point.y() - height - 8, rect.top() + 2), rect.bottom() - height - 2)
        box = QRectF(max(left, rect.left() + 2), top, width, height)
        painter.setPen(QPen(QColor(255, 255, 255, 50), 1))
        painter.setBrush(READOUT_BACKGROUND)
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(QColor("#dce5ee"))
        for index, line in enumerate(lines):
            painter.drawText(
                QPointF(
                    box.left() + 6, box.top() + 4 + metrics.ascent() + index * metrics.height()
                ),
                line,
            )


def _altitude_line(name: str, altitude_deg: float | None) -> str:
    return f"{name}: —" if altitude_deg is None else f"{name}: {altitude_deg:.0f}°"
