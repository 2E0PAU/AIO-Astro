"""Conventional atlas glyphs, Solar-System discs, markers and label placement for QPainter.

Glyphs follow common printed-atlas practice: galaxies are ellipses (true size and position angle
when large enough), open clusters dotted circles, globular clusters circles with a cross,
planetary nebulae circles with four ticks, bright nebulae rounded squares, dark nebulae dashed
squares, supernova remnants hollow circles and double stars dots with a bar. Every function draws
in screen pixels; callers supply positions, sizes and screen angles computed from the scene.
"""

from collections.abc import Sequence
from enum import IntEnum
from math import atan2, degrees, hypot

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

from aio_astro.domain.models import Target
from aio_astro.gui.atlas_style import (
    DSO_COLORS,
    DSO_MIN_RADIUS_PX,
    HALO_RGBA,
    MOUNT_RGB,
    PLANET_COLORS,
    SELECTION_RGB,
    SPACECRAFT_RGB,
    font,
    rgba,
)
from aio_astro.sky import spacecraft
from aio_astro.sky.catalog import CatalogObject
from aio_astro.sky.ephemeris import BodyPosition

BODY_PREFIX = "BODY:"


class Glyph(IntEnum):
    """Deep-sky symbol families (integer codes so the renderer can hold them in numpy)."""

    STAR = 0  # HYG stars: drawn as discs, not glyphs
    GALAXY = 1
    OPEN_CLUSTER = 2
    GLOBULAR = 3
    PLANETARY = 4
    NEBULA = 5
    CLUSTER_NEBULA = 6
    DARK_NEBULA = 7
    SNR = 8
    DOUBLE_STAR = 9
    ASTERISM = 10
    CATALOGUED_STAR = 11
    OTHER = 12


_GLYPHS = {
    "Star": Glyph.STAR,
    "Galaxy": Glyph.GALAXY,
    "Galaxy pair": Glyph.GALAXY,
    "Galaxy triplet": Glyph.GALAXY,
    "Galaxy group": Glyph.GALAXY,
    "Open cluster": Glyph.OPEN_CLUSTER,
    "Globular cluster": Glyph.GLOBULAR,
    "Planetary nebula": Glyph.PLANETARY,
    "Nebula": Glyph.NEBULA,
    "HII region": Glyph.NEBULA,
    "Emission nebula": Glyph.NEBULA,
    "Reflection nebula": Glyph.NEBULA,
    "Cluster + nebula": Glyph.CLUSTER_NEBULA,
    "Dark nebula": Glyph.DARK_NEBULA,
    "Supernova remnant": Glyph.SNR,
    "Double star": Glyph.DOUBLE_STAR,
    "Asterism": Glyph.ASTERISM,
    "Catalogued star": Glyph.CATALOGUED_STAR,
}

_GLYPH_COLORS = {
    Glyph.GALAXY: DSO_COLORS["galaxy"],
    Glyph.OPEN_CLUSTER: DSO_COLORS["open_cluster"],
    Glyph.GLOBULAR: DSO_COLORS["globular"],
    Glyph.PLANETARY: DSO_COLORS["planetary"],
    Glyph.NEBULA: DSO_COLORS["nebula"],
    Glyph.CLUSTER_NEBULA: DSO_COLORS["nebula"],
    Glyph.DARK_NEBULA: DSO_COLORS["dark_nebula"],
    Glyph.SNR: DSO_COLORS["snr"],
    Glyph.DOUBLE_STAR: DSO_COLORS["double_star"],
    Glyph.ASTERISM: DSO_COLORS["asterism"],
    Glyph.CATALOGUED_STAR: DSO_COLORS["catalogued_star"],
    Glyph.OTHER: DSO_COLORS["other"],
}

TRUE_SIZE_GLYPHS = frozenset(
    {Glyph.GALAXY, Glyph.NEBULA, Glyph.CLUSTER_NEBULA, Glyph.DARK_NEBULA, Glyph.SNR}
)
"""Glyphs drawn as the catalogued outline (major × minor at the position angle) when large."""


def glyph_for(kind: str) -> Glyph:
    """Symbol family of a catalog kind; unmapped kinds (Nova, Other, raw codes) use OTHER."""
    return _GLYPHS.get(kind, Glyph.OTHER)


def glyph_color(glyph: Glyph) -> QColor:
    return QColor(_GLYPH_COLORS.get(glyph, DSO_COLORS["other"]))


def body_object(body: BodyPosition) -> CatalogObject:
    """Selectable catalog stand-in for a Sun/Moon/planet/spacecraft at the scene instant.

    The target is the topocentric ICRS-axes direction for the scene time only; hardware
    commands must recompute it at the actual current UTC (``ephemeris.body_target``).
    """
    ra_hours = (body.ra_deg / 15.0) % 24.0
    if ra_hours >= 24.0:
        ra_hours = 0.0
    craft = spacecraft.find(body.name) if body.kind == spacecraft.KIND else None
    return CatalogObject(
        Target(body.name, ra_hours, max(-90.0, min(90.0, body.dec_deg))),
        kind=body.kind,
        magnitude=None,
        identifier=f"{BODY_PREFIX}{body.name}",
        aliases=() if craft is None else craft.aliases,
    )


def is_body(obj: CatalogObject | None) -> bool:
    return obj is not None and obj.identifier.startswith(BODY_PREFIX)


# --- Deep-sky glyphs -----------------------------------------------------------------------


def _pen(color: QColor, width: float, style: Qt.PenStyle = Qt.PenStyle.SolidLine) -> QPen:
    pen = QPen(color, width, style)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    return pen


def _dotted(color: QColor, width: float, pattern: Sequence[float]) -> QPen:
    pen = QPen(color, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setDashPattern(list(pattern))
    return pen


def draw_deep_sky(
    painter: QPainter,
    glyph: Glyph,
    center: QPointF,
    major_px: float,
    minor_px: float,
    angle_deg: float | None,
    color: QColor,
) -> float:
    """Draw one deep-sky glyph; returns the radius used (for hit testing and labels).

    ``major_px``/``minor_px`` are the true semi-axes on screen (0 when the size is unknown) and
    ``angle_deg`` the screen rotation of the major axis, clockwise from screen-up, or None when
    the catalog gives no position angle. An unoriented object drawn at true size is shown as a
    circle of its major axis rather than an ellipse in an invented orientation.
    """
    true_size = glyph in TRUE_SIZE_GLYPHS and major_px > DSO_MIN_RADIUS_PX
    if true_size and angle_deg is None:
        minor_px = major_px
    angle_deg = 0.0 if angle_deg is None else angle_deg
    radius = max(major_px, DSO_MIN_RADIUS_PX) if glyph in TRUE_SIZE_GLYPHS else DSO_MIN_RADIUS_PX
    if glyph in (Glyph.OPEN_CLUSTER, Glyph.GLOBULAR, Glyph.ASTERISM, Glyph.PLANETARY):
        radius = max(DSO_MIN_RADIUS_PX, min(major_px, 400.0))
    painter.save()
    painter.translate(center)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    width = 1.15
    if glyph == Glyph.GALAXY:
        a = max(major_px, DSO_MIN_RADIUS_PX)
        ratio = minor_px / major_px if major_px > 0 and minor_px > 0 else 0.5
        b = max(a * max(ratio, 0.2), 1.6) if true_size else a * max(min(ratio, 1.0), 0.42)
        painter.rotate(angle_deg)
        fill = QColor(color)
        fill.setAlpha(34 if true_size else 0)
        painter.setBrush(fill if true_size else Qt.BrushStyle.NoBrush)
        painter.setPen(_pen(color, width))
        painter.drawEllipse(QPointF(), b, a)
    elif glyph in (Glyph.NEBULA, Glyph.CLUSTER_NEBULA, Glyph.DARK_NEBULA):
        if true_size:
            a = major_px
            b = minor_px if minor_px > 0 else major_px
            painter.rotate(angle_deg)
        else:
            a = b = DSO_MIN_RADIUS_PX
        rect = QRectF(-b, -a, 2 * b, 2 * a)
        if glyph == Glyph.DARK_NEBULA:
            painter.setPen(_dotted(color, width, (3.0, 2.5)))
            painter.drawRect(rect)
        elif true_size:
            # Catalogued extent: a soft-edged ellipse reads as a cloud, unlike a big box.
            glow = QRadialGradient(QPointF(), 1.0)
            glow.setCoordinateMode(QRadialGradient.CoordinateMode.ObjectBoundingMode)
            glow.setCenter(0.5, 0.5)
            glow.setFocalPoint(0.5, 0.5)
            glow.setRadius(0.5)
            glow.setColorAt(0.0, rgba(color.name(), 40))
            glow.setColorAt(1.0, rgba(color.name(), 12))
            painter.setBrush(QBrush(glow))
            painter.setPen(_pen(rgba(color.name(), 210), width))
            painter.drawEllipse(rect)
        else:
            fill = QColor(color)
            fill.setAlpha(26)
            painter.setBrush(fill)
            painter.setPen(_pen(color, width))
            corner = min(a, b) * 0.38
            painter.drawRoundedRect(rect, corner, corner)
            if glyph == Glyph.CLUSTER_NEBULA:
                inner = min(a, b) * 0.62
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(_dotted(QColor(DSO_COLORS["open_cluster"]), 1.2, (0.1, 2.2)))
                painter.drawEllipse(QPointF(), inner, inner)
    elif glyph == Glyph.OPEN_CLUSTER:
        painter.setPen(_dotted(color, 1.5, (0.1, 2.3)))
        painter.drawEllipse(QPointF(), radius, radius)
    elif glyph == Glyph.ASTERISM:
        painter.setPen(_dotted(color, 1.2, (0.1, 3.2)))
        painter.drawEllipse(QPointF(), radius, radius)
        painter.drawEllipse(QPointF(), radius * 0.5, radius * 0.5)
    elif glyph == Glyph.GLOBULAR:
        fill = QColor(color)
        fill.setAlpha(40)
        painter.setBrush(fill)
        painter.setPen(_pen(color, width))
        painter.drawEllipse(QPointF(), radius, radius)
        painter.drawLine(QPointF(-radius, 0), QPointF(radius, 0))
        painter.drawLine(QPointF(0, -radius), QPointF(0, radius))
    elif glyph == Glyph.PLANETARY:
        inner = radius * 0.62
        painter.setPen(_pen(color, width))
        painter.drawEllipse(QPointF(), inner, inner)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            painter.drawLine(QPointF(dx * inner, dy * inner), QPointF(dx * radius, dy * radius))
    elif glyph == Glyph.SNR:
        painter.setPen(_pen(color, width))
        painter.drawEllipse(QPointF(), radius, radius)
        if radius > 8:
            painter.setPen(_pen(color, 0.8, Qt.PenStyle.DotLine))
            painter.drawEllipse(QPointF(), radius * 0.8, radius * 0.8)
    elif glyph == Glyph.DOUBLE_STAR:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(), 2.0, 2.0)
        painter.setPen(_pen(color, 1.1))
        painter.drawLine(QPointF(-radius, 0), QPointF(radius, 0))
        radius = DSO_MIN_RADIUS_PX
    elif glyph == Glyph.CATALOGUED_STAR:
        painter.setPen(_pen(color, 1.0))
        painter.drawEllipse(QPointF(), 2.6, 2.6)
        radius = 3.0
    else:
        painter.setPen(_pen(color, 1.1))
        r = DSO_MIN_RADIUS_PX * 0.8
        painter.drawLine(QPointF(-r, -r), QPointF(r, r))
        painter.drawLine(QPointF(-r, r), QPointF(r, -r))
    painter.restore()
    return radius


# --- Stars -----------------------------------------------------------------------------------


def draw_star_halo(painter: QPainter, center: QPointF, radius_px: float, color: QColor) -> None:
    """Soft glow around a very bright star."""
    gradient = QRadialGradient(center, radius_px)
    inner = QColor(color)
    inner.setAlpha(90)
    mid = QColor(color)
    mid.setAlpha(26)
    edge = QColor(color)
    edge.setAlpha(0)
    gradient.setColorAt(0.0, inner)
    gradient.setColorAt(0.35, mid)
    gradient.setColorAt(1.0, edge)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(gradient))
    painter.drawEllipse(center, radius_px, radius_px)


# --- Solar-System bodies ---------------------------------------------------------------------


def draw_sun(painter: QPainter, center: QPointF, radius_px: float) -> None:
    """Sun disc with a warm glow."""
    glow = QRadialGradient(center, radius_px * 3.2)
    glow.setColorAt(0.0, QColor(255, 236, 170, 160))
    glow.setColorAt(0.35, QColor(255, 210, 120, 60))
    glow.setColorAt(1.0, QColor(255, 200, 110, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(glow))
    painter.drawEllipse(center, radius_px * 3.2, radius_px * 3.2)
    disc = QRadialGradient(center, radius_px)
    disc.setColorAt(0.0, QColor("#fffbe8"))
    disc.setColorAt(0.8, QColor("#ffe9a6"))
    disc.setColorAt(1.0, QColor("#f7c96a"))
    painter.setBrush(QBrush(disc))
    painter.setPen(_pen(QColor("#ffdf8a"), 1.0))
    painter.drawEllipse(center, radius_px, radius_px)


def phase_path(radius_px: float, illuminated_fraction: float) -> QPainterPath:
    """Lit part of a disc in local coordinates with the bright limb towards +x.

    The terminator is the ellipse of semi-axis ``r·|2k − 1|`` along x (k = illuminated fraction):
    added to the bright half for a gibbous phase and removed from it for a crescent.
    """
    k = max(0.0, min(1.0, illuminated_fraction))
    r = radius_px
    half = QPainterPath()
    half.moveTo(0, -r)
    half.arcTo(QRectF(-r, -r, 2 * r, 2 * r), 90, -180)
    half.closeSubpath()
    semi = r * abs(2 * k - 1)
    if semi < 1e-3:
        return half
    terminator = QPainterPath()
    terminator.addEllipse(QPointF(), semi, r)
    return half.united(terminator) if k > 0.5 else half.subtracted(terminator)


def draw_phased_disc(
    painter: QPainter,
    center: QPointF,
    radius_px: float,
    lit: QColor,
    dark: QColor,
    illuminated_fraction: float | None,
    bright_limb_screen_deg: float | None,
) -> None:
    """Disc with its phase: ``bright_limb_screen_deg`` is the screen direction of the bright
    limb, measured clockwise from screen-right (Qt's rotation sense)."""
    painter.save()
    painter.translate(center)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(dark)
    painter.drawEllipse(QPointF(), radius_px, radius_px)
    if illuminated_fraction is None or bright_limb_screen_deg is None:
        painter.setBrush(lit)
        painter.drawEllipse(QPointF(), radius_px, radius_px)
    else:
        painter.rotate(bright_limb_screen_deg)
        painter.setBrush(lit)
        painter.drawPath(phase_path(radius_px, illuminated_fraction))
    painter.restore()


def draw_moon(
    painter: QPainter,
    center: QPointF,
    radius_px: float,
    illuminated_fraction: float | None,
    bright_limb_screen_deg: float | None,
) -> None:
    """Moon with its phase terminator and a faint earthshine disc."""
    glow = QRadialGradient(center, radius_px * 2.6)
    strength = int(70 * (illuminated_fraction if illuminated_fraction is not None else 1.0))
    glow.setColorAt(0.0, QColor(230, 236, 255, strength))
    glow.setColorAt(1.0, QColor(230, 236, 255, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(glow))
    painter.drawEllipse(center, radius_px * 2.6, radius_px * 2.6)
    draw_phased_disc(
        painter,
        center,
        radius_px,
        QColor("#f1f0e6"),
        QColor(58, 64, 78),
        illuminated_fraction,
        bright_limb_screen_deg,
    )
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen(QColor(220, 225, 235, 120), 0.8))
    painter.drawEllipse(center, radius_px, radius_px)


def draw_planet(
    painter: QPainter,
    center: QPointF,
    radius_px: float,
    name: str,
    illuminated_fraction: float | None,
    bright_limb_screen_deg: float | None,
) -> None:
    """Planet disc in its conventional colour; the phase is shown once the disc is resolved."""
    color = QColor(PLANET_COLORS.get(name, "#e0e0e0"))
    reach = radius_px + min(radius_px * 1.4, 9.0)
    halo = QRadialGradient(center, reach)
    halo.setColorAt(radius_px / reach * 0.8, rgba(color.name(), 90))
    halo.setColorAt(1.0, rgba(color.name(), 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(halo))
    painter.drawEllipse(center, reach, reach)
    if radius_px >= 6.0:
        draw_phased_disc(
            painter,
            center,
            radius_px,
            color,
            color.darker(420),
            illuminated_fraction,
            bright_limb_screen_deg,
        )
        shade = QRadialGradient(center, radius_px)
        shade.setColorAt(0.0, QColor(0, 0, 0, 0))
        shade.setColorAt(0.75, QColor(0, 0, 0, 20))
        shade.setColorAt(1.0, QColor(0, 0, 0, 90))
        painter.setBrush(QBrush(shade))
        painter.drawEllipse(center, radius_px, radius_px)
    else:
        painter.setBrush(color)
        painter.setPen(_pen(color.lighter(130), 0.8))
        painter.drawEllipse(center, radius_px, radius_px)


def draw_spacecraft(painter: QPainter, center: QPointF, radius_px: float) -> None:
    """A probe: hollow diamond with a centre dot (a point source of unknown brightness)."""
    color = QColor(SPACECRAFT_RGB)
    r = radius_px
    diamond = QPolygonF(
        [center + QPointF(0, -r), center + QPointF(r, 0), center + QPointF(0, r),
         center + QPointF(-r, 0)]
    )  # fmt: skip
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for pen in (_pen(QColor(*HALO_RGBA), 3.0), _pen(color, 1.3)):
        painter.setPen(pen)
        painter.drawPolygon(diamond)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(center, 1.3, 1.3)


# --- Markers -----------------------------------------------------------------------------------


def _reticle_size(radius_px: float) -> tuple[float, float]:
    """Half-size of the selection brackets' square and the length of each bracket arm."""
    r = max(radius_px + 5.0, 10.0)
    return r, min(max(r * 0.45, 5.0), 14.0)


def reticle_rects(center: QPointF, radius_px: float) -> list[QRectF]:
    """Screen areas covered by the four selection brackets (for label avoidance)."""
    r, arm = _reticle_size(radius_px)
    # Each bracket runs ``arm`` inwards from a corner of the square of half-size ``r``.
    lows = (-r, r - arm)
    return [
        QRectF(center.x() + x - 1.5, center.y() + y - 1.5, arm + 3.0, arm + 3.0)
        for x in lows
        for y in lows
    ]


def draw_reticle(painter: QPainter, center: QPointF, radius_px: float) -> None:
    """Selection brackets: four corner marks around the object."""
    r, arm = _reticle_size(radius_px)
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for pen in (_pen(QColor(*HALO_RGBA), 3.6), _pen(QColor(SELECTION_RGB), 1.6)):
        painter.setPen(pen)
        for sx in (-1, 1):
            for sy in (-1, 1):
                corner = center + QPointF(sx * r, sy * r)
                painter.drawLine(corner, corner - QPointF(sx * arm, 0))
                painter.drawLine(corner, corner - QPointF(0, sy * arm))
    painter.restore()


def draw_mount_marker(painter: QPainter, center: QPointF) -> None:
    """Telescope crosshair: ring with gapped cross hairs."""
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for pen in (_pen(QColor(*HALO_RGBA), 3.4), _pen(QColor(MOUNT_RGB), 1.5)):
        painter.setPen(pen)
        painter.drawEllipse(center, 11, 11)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            painter.drawLine(center + QPointF(dx * 5, dy * 5), center + QPointF(dx * 19, dy * 19))
    painter.restore()


def draw_compass(
    painter: QPainter, origin: QPointF, north: QPointF, east: QPointF, length_px: float = 26.0
) -> None:
    """N and E arrows from ``origin`` along unit screen directions ``north`` and ``east``."""
    painter.save()
    painter.setFont(font(11, bold=True))
    metrics = QFontMetricsF(painter.font())
    for direction, label, color in ((north, "N", "#e8eef6"), (east, "E", "#9fb3c8")):
        tip = origin + direction * length_px
        painter.setPen(_pen(QColor(*HALO_RGBA), 3.4))
        painter.drawLine(origin, tip)
        painter.setPen(_pen(QColor(color), 1.4))
        painter.drawLine(origin, tip)
        side = QPointF(-direction.y(), direction.x())
        head = QPolygonF(
            [
                tip + direction * 4,
                tip - direction * 4 + side * 3.5,
                tip - direction * 4 - side * 3.5,
            ]
        )
        painter.setBrush(QColor(color))
        painter.drawPolygon(head)
        text_at = tip + direction * 12
        width = metrics.horizontalAdvance(label)
        draw_text(
            painter,
            text_at + QPointF(-width / 2, metrics.ascent() / 2 - 1),
            label,
            QColor(color),
        )
    painter.restore()


# --- Text and labels ---------------------------------------------------------------------------


def draw_text(painter: QPainter, baseline: QPointF, text: str, color: QColor) -> None:
    """Text with a dark halo (four offset copies) so it reads over lines and the Milky Way."""
    painter.setPen(QColor(*HALO_RGBA))
    for dx, dy in ((-1.0, 0.0), (1.0, 0.0), (0.0, -1.0), (0.0, 1.0)):
        painter.drawText(baseline + QPointF(dx, dy), text)
    painter.setPen(color)
    painter.drawText(baseline, text)


class LabelPlacer:
    """Greedy collision avoidance on a coarse grid of occupied screen rectangles."""

    def __init__(self, width_px: float, height_px: float, cell_px: float = 40.0) -> None:
        self.width = width_px
        self.height = height_px
        self.cell = cell_px
        self._cells: dict[tuple[int, int], list[QRectF]] = {}
        self._reserved: list[QRectF] = []
        self.count = 0

    def _keys(self, rect: QRectF):
        x0, x1 = int(rect.left() // self.cell), int(rect.right() // self.cell)
        y0, y1 = int(rect.top() // self.cell), int(rect.bottom() // self.cell)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                yield x, y

    def free(self, rect: QRectF) -> bool:
        """Whether ``rect`` lies on screen and overlaps nothing reserved so far."""
        if rect.left() < 2 or rect.top() < 2:
            return False
        if rect.right() > self.width - 2 or rect.bottom() > self.height - 2:
            return False
        return not any(
            rect.intersects(other) for key in self._keys(rect) for other in self._cells.get(key, ())
        )

    def reserve(self, rect: QRectF) -> None:
        self._reserved.append(rect)
        for key in self._keys(rect):
            self._cells.setdefault(key, []).append(rect)

    def reserved(self) -> list[QRectF]:
        """Every rectangle reserved or placed so far, in order."""
        return list(self._reserved)

    def place(self, candidates: Sequence[QRectF]) -> QRectF | None:
        """Reserve and return the first free candidate rectangle, or None."""
        for rect in candidates:
            if self.free(rect):
                self.reserve(rect)
                self.count += 1
                return rect
        return None


def label_candidates(
    center: QPointF, radius_px: float, width_px: float, height_px: float
) -> list[QRectF]:
    """Label boxes right, left, above and below a symbol of ``radius_px``."""
    gap = radius_px + 3.0
    x, y = center.x(), center.y()
    return [
        QRectF(x + gap, y - height_px * 0.5 - 1, width_px, height_px),
        QRectF(x + gap * 0.7, y - gap * 0.7 - height_px, width_px, height_px),
        QRectF(x - gap - width_px, y - height_px * 0.5 - 1, width_px, height_px),
        QRectF(x + gap * 0.7, y + gap * 0.7, width_px, height_px),
        QRectF(x - width_px / 2, y - gap - height_px, width_px, height_px),
        QRectF(x - width_px / 2, y + gap, width_px, height_px),
    ]


def draw_info_card(
    painter: QPainter, anchor: QPointF, title: str, lines: Sequence[str], bounds: QRectF
) -> QRectF:
    """Hover card near ``anchor`` (kept inside ``bounds``); returns the card rectangle."""
    painter.save()
    title_font, body_font = font(13, bold=True), font(11)
    title_metrics, body_metrics = QFontMetricsF(title_font), QFontMetricsF(body_font)
    pad = 9.0
    width = max(
        [title_metrics.horizontalAdvance(title)]
        + [body_metrics.horizontalAdvance(line) for line in lines]
    )
    width = min(width + 2 * pad, max(bounds.width() - 8, 60.0))
    height = 2 * pad + title_metrics.height() + len(lines) * body_metrics.height() + 3
    x, y = anchor.x() + 16, anchor.y() + 18
    if x + width > bounds.right() - 4:
        x = anchor.x() - 16 - width
    if y + height > bounds.bottom() - 4:
        y = anchor.y() - 14 - height
    x = max(bounds.left() + 4, x)
    y = max(bounds.top() + 4, y)
    card = QRectF(x, y, width, height)
    painter.setPen(_pen(QColor(90, 120, 150, 200), 1.0))
    painter.setBrush(QColor(10, 18, 30, 228))
    painter.drawRoundedRect(card, 6, 6)
    painter.setFont(title_font)
    painter.setPen(QColor("#f2f6fb"))
    baseline = y + pad + title_metrics.ascent()
    painter.drawText(
        QPointF(x + pad, baseline),
        title_metrics.elidedText(title, Qt.TextElideMode.ElideRight, width - 2 * pad),
    )
    painter.setFont(body_font)
    painter.setPen(QColor("#a9bdd1"))
    baseline += title_metrics.descent() + 3 + body_metrics.ascent()
    for line in lines:
        painter.drawText(
            QPointF(x + pad, baseline),
            body_metrics.elidedText(line, Qt.TextElideMode.ElideRight, width - 2 * pad),
        )
        baseline += body_metrics.height()
    painter.restore()
    return card


def screen_angle_deg(direction: QPointF) -> float:
    """Qt rotation angle (clockwise from screen-up, degrees) of a screen direction."""
    return degrees(atan2(direction.x(), -direction.y()))


def unit(point: QPointF) -> QPointF:
    length = hypot(point.x(), point.y())
    return point / length if length > 0 else QPointF(0.0, -1.0)
