"""Interactive sky-atlas viewport; astronomy and rendering live in separate modules.

Mouse: left-drag pans (the sky follows the cursor), the wheel or a trackpad pinch zooms about the
cursor, a double-click centres on the object or point and zooms ×2 (Shift: ×0.5) and a right-click
opens the object's menu or, on empty sky, a chart-position menu. Keyboard: arrows pan, +/− zoom,
0 or Home resets the view and C centres the selection.
"""

import logging
from contextlib import suppress
from dataclasses import dataclass, replace
from math import hypot

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QKeyEvent,
    QMouseEvent,
    QNativeGestureEvent,
    QPainter,
    QPaintEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from aio_astro.domain.models import Target
from aio_astro.domain.optics import OpticalTrain
from aio_astro.gui.atlas_style import LABEL_RGB, OUTSIDE_RGB
from aio_astro.gui.atlas_symbols import draw_info_card
from aio_astro.gui.chart_render import FOV_FILL, ChartRenderer
from aio_astro.sky.catalog import CatalogObject
from aio_astro.sky.projection import (
    Projection,
    ViewFrame,
    ViewState,
    altaz,
    center_on,
    pan,
    radec,
    radec_vectors,
    screen_to_plane,
    zoom_about,
)
from aio_astro.sky.scene import SkyScene

WHEEL_NOTCH_FACTOR = 1.2
"""Zoom factor per 120-unit mouse-wheel notch; trackpad deltas scale continuously."""
KEY_ZOOM_FACTOR = 1.25
KEY_PAN_FRACTION = 0.12
"""Arrow keys move the sky by this fraction of the chart's short side."""
DRAG_THRESHOLD_PX = 3.0


_log = logging.getLogger(__name__)
PAINT_ERROR_LOG_LIMIT = 32
"""Distinct paint errors logged per chart; later new errors are counted but not logged."""


class PaintErrorLog:
    """Logs each distinct paint error once (with its traceback), so a failure repeated on
    every repaint does not flood the log."""

    def __init__(self, limit: int = PAINT_ERROR_LOG_LIMIT) -> None:
        self.limit = limit
        self.seen: set[str] = set()
        self.suppressed = 0

    def report(self, error: BaseException) -> bool:
        """Log ``error`` unless an identical one was logged before; returns whether it was."""
        key = f"{type(error).__qualname__}: {error}"
        if key in self.seen:
            return False
        if len(self.seen) >= self.limit:
            self.suppressed += 1
            return False
        self.seen.add(key)
        _log.error("Sky chart paint failed", exc_info=error)
        return True


def _paint_error_text(error: BaseException) -> str:
    detail = str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__
    if len(detail) > 120:
        detail = detail[:117] + "…"
    return f"The sky chart could not be drawn ({detail}). Details are in the log."


def _draw_paint_error(painter: QPainter, rect: QRectF, message: str) -> None:
    """Replace whatever was half drawn with a plain message; resets painter state first."""
    painter.resetTransform()
    painter.setClipping(False)
    painter.setOpacity(1.0)
    painter.fillRect(rect, QColor(*OUTSIDE_RGB))
    painter.setPen(QColor(LABEL_RGB["hud"]))
    painter.drawText(
        rect.adjusted(24, 24, -24, -24),
        Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
        message,
    )


@dataclass(frozen=True, slots=True)
class ChartPosition:
    """Sky coordinates under the cursor: ICRS RA/Dec and geometric Alt/Az, degrees."""

    ra_deg: float
    dec_deg: float
    alt_deg: float
    az_deg: float


class SkyChart(QWidget):
    selected = Signal(object)
    context_requested = Signal(object, object)
    sky_context_requested = Signal(object, object)  # Target "Chart position", global QPoint
    view_changed = Signal(float)
    view_state_changed = Signal(object)  # ViewState
    hovered = Signal(object)  # CatalogObject | None
    cursor_moved = Signal(object)  # ChartPosition | None

    def __init__(self) -> None:
        super().__init__()
        self.renderer = ChartRenderer()
        self._press: tuple[QPointF, ViewState, tuple[float, float]] | None = None
        self._dragged = False
        self._hover: CatalogObject | None = None
        self._hover_point = QPointF()
        self._paint_errors = PaintErrorLog()
        self.paint_error: str | None = None
        """Message shown in place of the chart after the last paint failed, else None."""
        self.setMinimumSize(420, 420)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

    # --- State ----------------------------------------------------------------------------

    @property
    def scene(self) -> SkyScene | None:
        return self.renderer.scene

    @property
    def view(self) -> ViewState:
        return self.renderer.view

    @property
    def zoom(self) -> float:
        return self.renderer.view.zoom

    def set_scene(self, scene: SkyScene) -> None:
        self.renderer.set_scene(scene)
        if self._hover is not None:
            self._hover = self.renderer.lookup(self._hover.identifier)
        self.update()

    def set_highlight(self, obj: CatalogObject) -> None:
        self.renderer.highlight = obj.identifier
        self.update()

    def set_view(self, view: ViewState) -> None:
        """Show ``view``; emits the view signals when it changed."""
        if view == self.renderer.view:
            return
        self.renderer.view = view
        self.view_changed.emit(view.zoom)
        self.view_state_changed.emit(view)
        self.update()

    def set_frame(self, frame: ViewFrame | str) -> None:
        """Switch between horizon and equatorial frames keeping the same sky point centred."""
        self.set_view(self.renderer.converted_view(ViewFrame(frame)))

    def set_projection(self, projection: Projection | str) -> None:
        self.set_view(replace(self.view, projection=Projection(projection)))

    def reset_view(self) -> None:
        """Whole sky centred on the zenith at zoom 1 (keeps the frame and projection)."""
        self.set_view(self.renderer.home_view())

    # --- Centring -------------------------------------------------------------------------

    def center_on(self, obj: CatalogObject) -> None:
        """Centre an object, zooming in to at least 3× (the 0.7 behaviour)."""
        vector = self.renderer.frame_vector(obj)
        if vector is not None:
            self.set_view(center_on(self.view, vector, max(self.view.zoom, 3.0)))

    def center_on_field(self, points) -> None:
        """Centre and frame an ICRS outline given as (N, 2) RA/Dec degrees."""
        radec_points = np.asarray(points, dtype=np.float64).reshape(-1, 2)
        if not len(radec_points) or self.scene is None:
            return
        icrs = radec_vectors(radec_points[:, 0], radec_points[:, 1])
        mean = icrs.sum(axis=0)
        if np.linalg.norm(mean) < 1e-9:
            return
        mean /= np.linalg.norm(mean)
        span_deg = float(np.degrees(np.arccos(np.clip(icrs @ mean, -1.0, 1.0)).max())) * 2
        port = self.renderer.viewport(self.width(), self.height())
        frame_centre = port.from_icrs(mean[None, :])[0]
        zoom = self.renderer.zoom_for_field(max(span_deg * 2.5, 0.05), self.width(), self.height())
        self.set_view(center_on(self.view, frame_centre, max(zoom, 3.0)))

    def zoom_to_fov(self, train: OpticalTrain) -> None:
        """Centre the frame anchor and zoom so the train's longer side fills ~70 % of the
        chart's short side."""
        if self.scene is None:
            return
        port = self.renderer.viewport(self.width(), self.height())
        anchor = self.renderer.fov_anchor_vectors(port)
        if anchor is None:
            return
        icrs, exact = anchor
        vector = exact if exact is not None and self.view.frame == ViewFrame.HORIZON else None
        if vector is None:
            vector = port.from_icrs(icrs[None, :])[0]
        longest = max(train.fov_width_deg, train.fov_height_deg)
        scale = FOV_FILL * min(self.width(), self.height()) / longest
        zoom = self.renderer.zoom_for_scale(scale, self.width(), self.height())
        self.set_view(center_on(self.view, vector, zoom))

    def screen_position(self, obj: CatalogObject) -> QPointF | None:
        """Widget position of an object in the current view (None when not drawable)."""
        return self.renderer.screen_position(obj, self.width(), self.height())

    def sky_position(self, point: QPointF) -> ChartPosition | None:
        """RA/Dec and Alt/Az under a widget point, or None off the sky."""
        sky = self.renderer.sky_at(point, self.width(), self.height())
        if sky is None:
            return None
        icrs, horizon = sky
        ra, dec = radec(icrs[None, :])
        alt, az = altaz(horizon[None, :])
        return ChartPosition(float(ra[0]), float(dec[0]), float(alt[0]), float(az[0]))

    # --- Painting -------------------------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:
        """Paint the chart; no exception may escape while the painter is active.

        An exception leaving ``paintEvent`` with a live QPainter crashes the macOS backing
        store on flush, so drawing errors are logged (once per distinct error) and shown as a
        short message in the widget instead, and the painter is always ended.
        """
        painter = QPainter(self)
        try:
            try:
                self.renderer.paint(painter, self.rect())
                if self._hover is not None and self._press is None:
                    draw_info_card(
                        painter,
                        self._hover_point,
                        self._hover.target.name,
                        self.renderer.describe(self._hover),
                        QRectF(self.rect()),
                    )
                self.paint_error = None
            except Exception as error:  # Must never escape paintEvent.
                self.paint_error = _paint_error_text(error)
                # Nothing from an earlier view may be clicked, hovered or offered in a menu.
                self.renderer.clear_hits()
                self._hover = None
                self._paint_errors.report(error)
                _draw_paint_error(painter, QRectF(self.rect()), self.paint_error)
        except Exception as error:  # Reporting or drawing the message failed: never re-raise.
            with suppress(Exception):
                self._paint_errors.report(error)
        finally:
            painter.end()

    # --- Mouse ---------------------------------------------------------------------------

    def _plane(self, point: QPointF) -> tuple[float, float]:
        x, y = screen_to_plane([(point.x(), point.y())], self.width(), self.height())[0]
        return float(x), float(y)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = (event.position(), self.view, self._plane(event.position()))
            self._dragged = False
            self.setFocus(Qt.FocusReason.MouseFocusReason)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        position = event.position()
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            start, view, anchor = self._press
            if hypot(*(position - start).toTuple()) > DRAG_THRESHOLD_PX:
                self._dragged = True
            if self._dragged:
                x, y = self._plane(position)
                self.set_view(pan(view, x - anchor[0], y - anchor[1], anchor_xy=anchor))
            return
        self._update_hover(position)
        self.cursor_moved.emit(self.sky_position(position))

    def _hit(self, point: QPointF):
        """Object under ``point``; nothing while the chart shows a paint error."""
        return None if self.paint_error is not None else self.renderer.hit(point)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._dragged and (obj := self._hit(event.position())):
                self.selected.emit(obj)
            self._press = None
            self._update_hover(event.position())

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        factor = 0.5 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 2.0
        obj = self.renderer.hit(event.position())
        vector = self.renderer.frame_vector(obj) if obj is not None else None
        if vector is None:
            sky = self.renderer.sky_at(event.position(), self.width(), self.height())
            if sky is None:
                return
            port = self.renderer.viewport(self.width(), self.height())
            vector = port.from_icrs(sky[0][None, :])[0]
        self.set_view(center_on(self.view, vector, self.view.zoom * factor))

    def leaveEvent(self, event: QEvent) -> None:
        if self._hover is not None:
            self._hover = None
            self.hovered.emit(None)
            self.update()
        self.cursor_moved.emit(None)

    def _update_hover(self, position: QPointF) -> None:
        obj = self._hit(position)
        changed = (obj is None) != (self._hover is None) or (
            obj is not None and self._hover is not None and obj.identifier != self._hover.identifier
        )
        moved = obj is not None and position != self._hover_point
        self._hover, self._hover_point = obj, position
        if changed:
            self.hovered.emit(obj)
        if changed or moved:
            self.update()

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if self.paint_error is not None:
            return  # The chart shows only an error message: offer no targets.
        point = QPointF(event.pos())
        if obj := self.renderer.hit(point):
            self.selected.emit(obj)
            self.context_requested.emit(obj, event.globalPos())
            return
        position = self.sky_position(point)
        if position is not None:
            target = Target("Chart position", (position.ra_deg / 15.0) % 24.0, position.dec_deg)
            self.sky_context_requested.emit(target, event.globalPos())

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta:
            factor = WHEEL_NOTCH_FACTOR ** (delta / 120.0)
        else:
            factor = WHEEL_NOTCH_FACTOR ** (event.pixelDelta().y() / 60.0)
        if factor != 1.0:
            self._zoom_about(factor, event.position())
        event.accept()

    def event(self, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.NativeGesture
            and isinstance(event, QNativeGestureEvent)
            and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture
        ):
            factor = 1.0 + event.value()
            if factor > 0:
                self._zoom_about(factor, event.position())
            return True
        return super().event(event)

    def _zoom_about(self, factor: float, position: QPointF) -> None:
        self.set_view(zoom_about(self.view, factor, self._plane(position)))

    # --- Keyboard -------------------------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        step = KEY_PAN_FRACTION * min(self.width(), self.height())
        moves = {
            Qt.Key.Key_Left: (step, 0.0),
            Qt.Key.Key_Right: (-step, 0.0),
            Qt.Key.Key_Up: (0.0, step),
            Qt.Key.Key_Down: (0.0, -step),
        }
        centre = QPointF(self.width() / 2, self.height() / 2)
        if key in moves:
            dx, dy = moves[key]
            start = self._plane(centre)
            end = self._plane(centre + QPointF(dx, dy))
            self.set_view(pan(self.view, end[0] - start[0], end[1] - start[1]))
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self._zoom_about(KEY_ZOOM_FACTOR, centre)
        elif key in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            self._zoom_about(1 / KEY_ZOOM_FACTOR, centre)
        elif key in (Qt.Key.Key_0, Qt.Key.Key_Home):
            self.reset_view()
        elif key == Qt.Key.Key_C:
            obj = self.renderer.lookup(self.renderer.highlight)
            if obj is not None:
                self.center_on(obj)
        else:
            super().keyPressEvent(event)
            return
        event.accept()
