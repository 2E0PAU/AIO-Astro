"""Resolved discs on the sky chart: true orientation, phase, rings and surface markings.

Geometry comes from :mod:`aio_astro.sky.disc` as east/north sky offsets in arcseconds; a
:class:`SkyToScreen` maps them through the chart's local projection (including mirroring and
the horizon frame's rotation). Draw order for a planet: far half of the rings → night-side
disc → sunlit disc → markings (belts, Great Red Spot, polar caps) → night-side dimming and limb
darkening → moon shadows → near half of the rings. The Moon gets named features instead.
Markings other than rings, the GRS and lunar names are schematic and drawn faintly.
"""

from dataclasses import dataclass
from datetime import datetime

import numpy as np
from numpy.typing import NDArray
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)

from aio_astro.gui import atlas_style as style
from aio_astro.gui.atlas_symbols import LabelPlacer, draw_text
from aio_astro.sky import features
from aio_astro.sky.disc import (
    ARCSEC_PER_RAD,
    DiscGeometry,
    limb_outline,
    lit_outline,
    ring_outline,
    visible_region,
)
from aio_astro.sky.ephemeris import BodyPosition

DETAIL_MIN_RADIUS_PX = 6.0
"""Discs at least this large (true size) are drawn with orientation, rings and markings."""
MARKINGS_MIN_RADIUS_PX = 14.0
CRATER_RING_MIN_PX = 9.0
"""Craters are outlined once they are at least this many pixels across."""
LUNAR_LABEL_MIN_PX = 26.0
"""Lunar features are named once they are at least this many pixels across."""

RING_RGB = "#d9c9a3"
BELT_RGB = "#9a7457"
GRS_RGB = "#c9643f"
CAP_RGB = "#f4f6fa"
SATELLITE_RGB = "#ece4cf"
NIGHT_ALPHA = 200


@dataclass(frozen=True, slots=True, eq=False)
class SkyToScreen:
    """Affine map from east/north arcseconds about a body to screen pixels."""

    origin: QPointF
    matrix: NDArray[np.float64]  # (2, 2): screen − origin = matrix @ (east, north)

    @property
    def px_per_arcsec(self) -> float:
        return float(np.sqrt(abs(np.linalg.det(self.matrix))))

    def xy(self, offsets: NDArray) -> NDArray[np.float64]:
        offsets = np.atleast_2d(np.asarray(offsets, dtype=np.float64))
        if offsets.size == 0:
            return np.empty((0, 2))
        return offsets @ self.matrix.T + np.array([self.origin.x(), self.origin.y()])

    def point(self, east: float, north: float) -> QPointF:
        x, y = self.xy([[east, north]])[0]
        return QPointF(float(x), float(y))

    def polygon(self, offsets: NDArray) -> QPolygonF:
        return QPolygonF([QPointF(float(x), float(y)) for x, y in self.xy(offsets)])

    def path(self, offsets: NDArray) -> QPainterPath:
        path = QPainterPath()
        if len(offsets):
            path.addPolygon(self.polygon(offsets))
            path.closeSubpath()
        return path


def _ring_band(mapper: SkyToScreen, g: DiscGeometry, ring: features.Ring, front: bool):
    outer = ring_outline(g, ring.outer_km, front)
    inner = ring_outline(g, ring.inner_km, front)[::-1]
    return mapper.path(np.vstack([outer, inner]))


def _draw_rings(painter: QPainter, mapper: SkyToScreen, g: DiscGeometry, front: bool) -> None:
    rings = features.RINGS.get(g.name, ())
    if not rings:
        return
    tilt = features.ring_tilt(g)
    dim = 1.0 if tilt.lit_face_visible else 0.45
    painter.setPen(Qt.PenStyle.NoPen)
    for ring in rings:
        if ring.visual:
            alpha = int(255 * min(1.0, ring.brightness * dim))
            painter.setBrush(style.rgba(RING_RGB, alpha))
            painter.drawPath(_ring_band(mapper, g, ring, front))
        else:  # faint dust and narrow rings: an outline only
            arc = ring_outline(g, (ring.inner_km + ring.outer_km) / 2, front)
            pen = QPen(style.rgba(RING_RGB, 70), 0.8, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline(mapper.polygon(arc))
            painter.setPen(Qt.PenStyle.NoPen)


def _markings(painter: QPainter, mapper: SkyToScreen, g: DiscGeometry, when: datetime, grs) -> None:
    painter.setPen(Qt.PenStyle.NoPen)
    # Start on the far side so a band's closing seam is never on the visible face.
    far = g.central_meridian_deg + 180.0
    lon = (far + np.linspace(0.0, 360.0, 145)) % 360.0
    if g.name == "Jupiter":
        painter.setBrush(style.rgba(BELT_RGB, 120))
        for _, south, north in features.JUPITER_BELTS:
            lat = np.concatenate([np.full(lon.size, south), np.full(lon.size, north)])
            region = visible_region(g, lat, np.concatenate([lon, lon[::-1]]))
            painter.drawPath(mapper.path(region))
        latitude, longitude = features.grs_outline(g, grs, when)
        region = visible_region(g, latitude, longitude)
        if len(region):
            painter.setBrush(style.rgba(GRS_RGB, 200))
            painter.drawPath(mapper.path(region))
    elif g.name == "Mars":
        painter.setBrush(style.rgba(CAP_RGB, 230))
        for _, latitude, longitude in features.mars_caps():
            region = visible_region(g, latitude, longitude)
            painter.drawPath(mapper.path(region))


def draw_planet_disc(
    painter: QPainter,
    mapper: SkyToScreen,
    body: BodyPosition,
    *,
    when: datetime,
    grs: features.GreatRedSpot,
    markings: bool,
    shadows: list[tuple[float, float, float]],
) -> None:
    """A resolved planet. ``shadows`` are moon shadows (east″, north″, radius″) on the disc."""
    g = body.disc
    assert g is not None
    color = QColor(style.PLANET_COLORS.get(body.name, "#e0e0e0"))
    radius_px = g.apparent_radii_arcsec[0] * mapper.px_per_arcsec
    painter.save()
    _draw_rings(painter, mapper, g, front=False)
    outline = mapper.path(limb_outline(g))
    lit = mapper.path(lit_outline(g))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color.darker(420))
    painter.drawPath(outline)
    painter.setBrush(color)
    painter.drawPath(lit)
    painter.setClipPath(outline)
    if markings and radius_px >= MARKINGS_MIN_RADIUS_PX:
        _markings(painter, mapper, g, when, grs)
    night = outline.subtracted(lit)
    painter.setBrush(QColor(8, 10, 16, NIGHT_ALPHA))
    painter.drawPath(night)
    shade = QRadialGradient(mapper.origin, radius_px)
    shade.setColorAt(0.0, QColor(0, 0, 0, 0))
    shade.setColorAt(0.7, QColor(0, 0, 0, 25))
    shade.setColorAt(1.0, QColor(0, 0, 0, 110))
    painter.setBrush(QBrush(shade))
    painter.drawPath(outline)
    painter.setBrush(QColor(0, 0, 0, 235))
    for east, north, radius in shadows:
        r = max(1.6, radius * mapper.px_per_arcsec)
        painter.drawEllipse(mapper.point(east, north), r, r)
    painter.setClipping(False)
    _draw_rings(painter, mapper, g, front=True)
    painter.restore()


def draw_moon_disc(
    painter: QPainter,
    mapper: SkyToScreen,
    body: BodyPosition,
    *,
    names: bool,
    width: float,
    height: float,
) -> None:
    """The Moon with its true libration, phase and (when large enough) named features."""
    g = body.disc
    assert g is not None
    radius_px = g.apparent_radii_arcsec[0] * mapper.px_per_arcsec
    outline = mapper.path(limb_outline(g, 240))
    lit = mapper.path(lit_outline(g, 180))
    painter.save()
    glow = QRadialGradient(mapper.origin, radius_px * 1.6)
    strength = int(55 * (body.illuminated_fraction or 0.0))
    glow.setColorAt(0.6, QColor(230, 236, 255, strength))
    glow.setColorAt(1.0, QColor(230, 236, 255, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(glow))
    painter.drawEllipse(mapper.origin, radius_px * 1.6, radius_px * 1.6)
    painter.setBrush(QColor(58, 64, 78))
    painter.drawPath(outline)
    painter.setBrush(QColor("#ecebe1"))
    painter.drawPath(lit)
    painter.setClipPath(outline)
    if names:
        _lunar_features(painter, mapper, g, lit, width, height)
    painter.setClipping(False)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(220, 225, 235, 120), 0.8))
    painter.drawPath(outline)
    painter.restore()


def _lunar_features(
    painter: QPainter,
    mapper: SkyToScreen,
    g: DiscGeometry,
    lit: QPainterPath,
    width: float,
    height: float,
) -> None:
    scale = mapper.px_per_arcsec * ARCSEC_PER_RAD / g.distance_km  # px per km at the centre
    minimum_km = max(20.0, 6.0 / scale)
    views = features.lunar_views(g, minimum_km=minimum_km)
    centre = np.array([mapper.origin.x(), mapper.origin.y()])
    placer = LabelPlacer(width, height)
    italic = style.font(11)
    italic.setItalic(True)
    plain = style.font(10)
    metrics_italic, metrics_plain = QFontMetricsF(italic), QFontMetricsF(plain)
    shown = 0
    for view in views:
        feature = view.feature
        x, y = mapper.xy([[view.east_arcsec, view.north_arcsec]])[0]
        if not (-50 <= x <= width + 50 and -50 <= y <= height + 50):
            continue
        size_px = feature.diameter_km * scale
        lit_here = lit.contains(QPointF(x, y))
        if not feature.plain and size_px >= CRATER_RING_MIN_PX:
            radial = np.array([x, y]) - centre
            length = float(np.hypot(*radial))
            angle = float(np.degrees(np.arctan2(radial[1], radial[0]))) if length > 1 else 0.0
            painter.save()
            painter.translate(QPointF(x, y))
            painter.rotate(angle)
            alpha = 150 if lit_here else 60
            painter.setPen(QPen(QColor(90, 88, 80, alpha), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(0, 0), size_px / 2 * max(view.facing, 0.08), size_px / 2)
            painter.restore()
        if shown >= 160:
            continue
        if feature.plain and size_px < 60:
            continue
        if not feature.plain and size_px < LUNAR_LABEL_MIN_PX:
            continue
        font, metrics = (italic, metrics_italic) if feature.plain else (plain, metrics_plain)
        text = feature.name
        w = metrics.horizontalAdvance(text) + 4
        rect = QRectF(x - w / 2, y - 7, w, 14)
        if not placer.place([rect]):
            continue
        shown += 1
        painter.setFont(font)
        baseline = QPointF(rect.left() + 2, rect.bottom() - 3)
        if lit_here:  # dark text with a pale halo on the sunlit surface
            painter.setPen(QColor(236, 235, 225, 200))
            for dx, dy in ((-1.0, 0.0), (1.0, 0.0), (0.0, -1.0), (0.0, 1.0)):
                painter.drawText(baseline + QPointF(dx, dy), text)
            painter.setPen(QColor("#4a3f2e"))
            painter.drawText(baseline, text)
        else:
            draw_text(painter, baseline, text, QColor("#aeb6c6"))


def draw_satellite(painter: QPainter, center: QPointF, radius_px: float, eclipsed: bool) -> None:
    """A planetary moon: a small disc (hollow and grey while in its planet's shadow)."""
    painter.save()
    if eclipsed:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(150, 150, 160, 200), 1.0))
    else:
        painter.setPen(QPen(QColor(*style.HALO_RGBA), 1.2))
        painter.setBrush(QColor(SATELLITE_RGB))
    painter.drawEllipse(center, radius_px, radius_px)
    painter.restore()
