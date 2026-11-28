"""Sky-atlas renderer: projects a prepared :class:`SkyScene` through a :class:`ViewState`.

The renderer performs no Astropy transforms and no I/O. Every position comes from the scene: catalog
objects and Solar-System bodies keep their exact per-object horizon vectors, while lines, labels,
the Milky Way and the chart frame conversions use the scene's fitted horizon↔ICRS rotation.

Paint order (back to front): sky raster (twilight tint, skyglow, Milky Way) → galactic equator →
equatorial and alt/az grids → ecliptic → constellation boundaries → constellation figures →
ground and horizon → constellation names → deep-sky glyphs → stars → selection, cardinal, grid
and object labels → Sun, Moon and planets → solved footprint → FOV frames → mount crosshair →
selection reticle → FOV labels → HUD (frame, projection, field, zoom, scale bar, compass).

Labels are placed greedily by priority (selection, horizon cardinals, FOV frames, bodies, grid,
constellations, then objects by brightness) so the most useful text wins any collision.

Culling and projection are vectorised: each paint selects candidates with numpy masks and only
the survivors (bounded by the draw caps in :mod:`aio_astro.gui.atlas_style`) reach Python loops.
"""

import re
from dataclasses import dataclass, replace
from functools import cache
from math import atan2, cos, degrees, hypot, pi, radians, sin

import numpy as np
import shiboken6
from numpy.typing import NDArray
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QImage, QPainter, QPen, QPolygonF

from aio_astro.domain.models import Target
from aio_astro.domain.optics import Mounting, OpticalTrain
from aio_astro.gui import atlas_style as style
from aio_astro.gui.atlas_symbols import (
    BODY_PREFIX,
    Glyph,
    LabelPlacer,
    body_object,
    draw_compass,
    draw_deep_sky,
    draw_moon,
    draw_mount_marker,
    draw_planet,
    draw_reticle,
    draw_spacecraft,
    draw_star_halo,
    draw_sun,
    draw_text,
    glyph_color,
    glyph_for,
    label_candidates,
    reticle_rects,
    screen_angle_deg,
)
from aio_astro.gui.fov_frame import FovFrame, frame_label
from aio_astro.gui.planet_render import (
    DETAIL_MIN_RADIUS_PX,
    SkyToScreen,
    draw_moon_disc,
    draw_planet_disc,
    draw_satellite,
)
from aio_astro.sky.catalog import CatalogObject
from aio_astro.sky.coordinates import Horizontal
from aio_astro.sky.ephemeris import BodyPosition
from aio_astro.sky.features import DEFAULT_GRS, GreatRedSpot
from aio_astro.sky.projection import (
    Projection,
    ViewFrame,
    ViewState,
    altaz,
    angle_per_plane_unit_rad,
    base_radius_px,
    basis,
    center_on,
    clamp_zoom,
    field_diameter_deg,
    horizon_vectors,
    plane_scale_px_per_deg,
    plane_to_screen,
    project,
    radec_vectors,
    screen_to_plane,
    unproject,
)
from aio_astro.sky.satellites import KIND as SATELLITE_KIND
from aio_astro.sky.scene import SkyScene, milky_way_texture
from aio_astro.sky.spacecraft import KIND as SPACECRAFT_KIND

HIT_RADIUS_PX = 14.0
FOV_EDGE_SAMPLES = 24
FOV_FILL = 0.7
"""Zoom to frame: the frame's longer side fills this fraction of the chart's short side."""
RETICLE_MAX_RADIUS_PX = 48.0
"""Objects drawn larger than this get a small centre reticle instead of enclosing brackets."""
BODY_RESERVE_MAX_PX = 60.0
"""Discs up to this radius are kept clear of labels; larger ones fill too much of the chart."""
FOV_LABEL_MIN_PX = 18.0
"""Frames smaller than this on screen are drawn without a label or "up" notch."""
FOV_MARKER_MIN_PX = FOV_LABEL_MIN_PX
"""Frames too small for their label also get a marker box this size and a short name."""
FOV_MARKER_NAME_CHARS = 24
_OFFSET_RAD = 1e-4
_LAYER_ORDER = ("galactic", "ecliptic", "boundaries", "constellations")
_CARDINALS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
_CATALOG_NAME_PREFIXES = ("HIP ", "HD ", "HR ", "Gl ", "GJ ", "HYG")


# --- Small numeric helpers ---------------------------------------------------------------------


def polygon(points: NDArray) -> QPolygonF:
    """QPolygonF filled from an (N, 2) array through a shared buffer (no per-point objects)."""
    data = np.ascontiguousarray(points, dtype=np.float64).reshape(-1, 2)
    result = QPolygonF()
    result.resize(len(data))
    if len(data):
        buffer = shiboken6.VoidPtr(result.data(), data.nbytes, True)
        np.frombuffer(buffer, np.float64).reshape(-1, 2)[:] = data
    return result


def polylines(
    xy: NDArray, keep: NDArray, max_jump_px: float, breaks: NDArray | None = None
) -> list[NDArray]:
    """Runs of consecutive kept points, split at projection jumps and at ``breaks``.

    ``breaks[i]`` true means points ``i`` and ``i + 1`` belong to different paths.
    """
    if len(xy) < 2:
        return []
    step = np.hypot(*np.diff(xy, axis=0).T)
    good = keep[:-1] & keep[1:] & (step <= max_jump_px)
    if breaks is not None:
        good &= ~breaks
    edges = np.diff(np.concatenate(([0], good.astype(np.int8), [0])))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    return [xy[s : e + 1] for s, e in zip(starts, ends, strict=True)]


def tangent_basis(vectors: NDArray) -> tuple[NDArray, NDArray]:
    """Unit east and north tangent vectors (N, 3) at equatorial directions (N, 3)."""
    v = np.atleast_2d(vectors)
    rho = np.hypot(v[:, 0], v[:, 1])
    safe = np.where(rho > 1e-12, rho, 1.0)
    east = np.column_stack((-v[:, 1] / safe, v[:, 0] / safe, np.zeros(len(v))))
    east[rho <= 1e-12] = (0.0, 1.0, 0.0)
    north = np.cross(v, east)
    return east, north


def _normalise(vectors: NDArray) -> NDArray:
    return vectors / np.linalg.norm(vectors, axis=-1, keepdims=True)


def _align(source: NDArray, target: NDArray) -> NDArray:
    """Smallest rotation matrix taking unit vector ``source`` onto ``target`` (Rodrigues)."""
    axis = np.cross(source, target)
    s, c = float(np.linalg.norm(axis)), float(np.dot(source, target))
    if s < 1e-15:
        return np.eye(3)
    k = axis / s
    kx = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + s * kx + (1 - c) * (kx @ kx)


def frame_corners(
    anchor_icrs: NDArray, train: OpticalTrain, position_angle_deg: float, samples: int
) -> NDArray:
    """Densified sensor outline (K, 3) on the sphere, ICRS axes, closed (first = last).

    The rectangle is laid out in the gnomonic tangent plane at the anchor, which is exactly how
    a flat sensor images the sky: the half-sides are ``tan(fov/2)``. ``position_angle_deg`` is
    the PA (east of north) of the frame's +height axis; +width lies at PA − 90° (west when the
    frame is north-up, as in a normal sky-facing image).
    """
    a = _normalise(np.asarray(anchor_icrs, dtype=np.float64).reshape(3))
    east, north = (vector[0] for vector in tangent_basis(a[None, :]))
    pa = radians(position_angle_deg)
    up = cos(pa) * north + sin(pa) * east
    right = sin(pa) * north - cos(pa) * east
    half_w = np.tan(np.radians(train.fov_width_deg) / 2)
    half_h = np.tan(np.radians(train.fov_height_deg) / 2)
    t = np.linspace(-1.0, 1.0, samples, endpoint=False)
    edges = [
        np.column_stack((t, np.full_like(t, 1.0))),  # top: left → right
        np.column_stack((np.full_like(t, 1.0), -t)),  # right: top → bottom
        np.column_stack((-t, np.full_like(t, -1.0))),  # bottom: right → left
        np.column_stack((np.full_like(t, -1.0), t)),  # left: bottom → top
    ]
    plane = np.concatenate(edges + [np.array([[-1.0, 1.0]])])
    points = a + (plane[:, 0] * half_w)[:, None] * right + (plane[:, 1] * half_h)[:, None] * up
    return _normalise(points)


@cache
def _milky_way_glow() -> NDArray[np.float32]:
    """Smoothed Milky Way intensity 0..1 with one wrapped RA column for bilinear lookup."""
    from scipy.ndimage import gaussian_filter

    levels = style.MILKY_WAY_LEVELS[np.asarray(milky_way_texture())]
    glow = gaussian_filter(levels, style.MILKY_WAY_BLUR_PX, mode=("nearest", "wrap"))
    glow = np.concatenate((glow, glow[:, :1]), axis=1).astype(np.float32)
    glow.flags.writeable = False
    return glow


def milky_way_intensity(ra_deg: NDArray, dec_deg: NDArray) -> NDArray[np.float32]:
    """Bilinear Milky Way glow 0..1 at ICRS directions (texture rows Dec +90→−90, RA −180→180)."""
    glow = _milky_way_glow()
    rows, cols = glow.shape[0], glow.shape[1] - 1
    r = np.clip((90.0 - dec_deg) / 180.0 * rows - 0.5, 0, rows - 1)
    c = np.mod(np.mod(ra_deg + 180.0, 360.0) / 360.0 * cols - 0.5, cols)
    # np.mod of a tiny negative value rounds to exactly ``cols``; that is column 0 again.
    c = np.where(c >= cols, c - cols, c)
    r0, c0 = r.astype(np.intp), np.minimum(c.astype(np.intp), cols - 1)
    r1 = np.minimum(r0 + 1, rows - 1)
    fr, fc = (r - r0).astype(np.float32), np.clip(c - c0, 0.0, 1.0).astype(np.float32)
    top = glow[r0, c0] * (1 - fc) + glow[r0, c0 + 1] * fc
    bottom = glow[r1, c0] * (1 - fc) + glow[r1, c0 + 1] * fc
    return top * (1 - fr) + bottom * fr


# --- Per-paint geometry -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class Viewport:
    """One paint's view, size and frame conversions (row vectors: ``out = vectors @ matrix``)."""

    view: ViewState
    width: float
    height: float
    radius_px: float
    icrs_to_frame: NDArray  # (3, 3)
    frame_to_horizon: NDArray  # (3, 3)

    @property
    def px_per_deg(self) -> float:
        return plane_scale_px_per_deg(self.view, self.radius_px)

    @property
    def detail_zoom(self) -> float:
        """Zoom in equidistant terms (1 = whole sky) for level-of-detail rules."""
        return (pi / 2) / angle_per_plane_unit_rad(self.view)

    def screen(self, frame_vectors: NDArray) -> tuple[NDArray, NDArray]:
        """Screen pixels (N, 2) and drawable mask of frame-coordinate unit vectors."""
        xy, visible = project(frame_vectors, self.view)
        return plane_to_screen(xy, self.width, self.height), visible

    def from_icrs(self, vectors: NDArray) -> NDArray:
        return np.atleast_2d(vectors) @ self.icrs_to_frame

    def to_icrs(self, frame_vectors: NDArray) -> NDArray:
        return np.atleast_2d(frame_vectors) @ self.icrs_to_frame.T

    def to_horizon(self, frame_vectors: NDArray) -> NDArray:
        return np.atleast_2d(frame_vectors) @ self.frame_to_horizon

    def offset_direction(self, icrs: NDArray, tangent: NDArray) -> NDArray:
        """Unit screen directions (N, 2) of small ICRS tangent offsets at ``icrs`` (N, 3)."""
        base, _ = self.screen(self.from_icrs(icrs))
        moved, _ = self.screen(self.from_icrs(_normalise(icrs + _OFFSET_RAD * tangent)))
        delta = moved - base
        length = np.hypot(delta[:, 0], delta[:, 1])
        return delta / np.where(length > 0, length, 1.0)[:, None]

    def visible_radius_deg(self) -> float:
        """Angle from the view centre to the farthest chart corner (180 when unbounded)."""
        corners = screen_to_plane(
            [(0, 0), (self.width, 0), (0, self.height), (self.width, self.height)],
            self.width,
            self.height,
        )
        vectors, valid = unproject(corners, self.view)
        if not valid.all():
            return 180.0
        cosine = np.clip(vectors @ self.view.center_vector(), -1.0, 1.0)
        return float(np.degrees(np.arccos(cosine.min())))


@dataclass(frozen=True, slots=True, eq=False)
class _Catalog:
    """Per-object arrays extracted once per catalog tuple."""

    objects: tuple[CatalogObject, ...]
    by_id: dict[str, int]
    is_star: NDArray
    magnitude: NDArray  # NaN when unknown
    glyph: NDArray  # Glyph codes
    major_arcmin: NDArray  # NaN when unknown
    minor_arcmin: NDArray
    position_angle_deg: NDArray
    color_index: NDArray


def _catalog_arrays(objects: tuple[CatalogObject, ...]) -> _Catalog:
    def column(values) -> NDArray:
        return np.array([np.nan if v is None else v for v in values], dtype=np.float64)

    glyphs = {}
    codes = np.empty(len(objects), dtype=np.int8)
    for index, obj in enumerate(objects):
        code = glyphs.get(obj.kind)
        if code is None:
            code = glyphs[obj.kind] = int(glyph_for(obj.kind))
        codes[index] = code
    return _Catalog(
        objects=objects,
        by_id={obj.identifier: index for index, obj in enumerate(objects)},
        is_star=codes == int(Glyph.STAR),
        magnitude=column(obj.magnitude for obj in objects),
        glyph=codes,
        major_arcmin=column(obj.major_arcmin for obj in objects),
        minor_arcmin=column(obj.minor_arcmin for obj in objects),
        position_angle_deg=column(obj.position_angle_deg for obj in objects),
        color_index=column(obj.color_index for obj in objects),
    )


@dataclass(frozen=True, slots=True, eq=False)
class FovOutline:
    """A frame outline as drawn: screen polyline pieces and the label position."""

    frame: FovFrame
    pieces: tuple[NDArray, ...]  # each (K, 2) screen px
    position_angle_deg: float  # sky PA of the +height axis actually used
    anchor_px: NDArray | None  # (2,) screen position of the frame centre


@dataclass(slots=True)
class _Label:
    rect: QRectF
    text: str
    color: QColor
    font_px: int
    bold: bool = False
    spacing_pct: float = 100.0
    centred: bool = False


@dataclass(frozen=True, slots=True)
class _BodyDraw:
    obj: CatalogObject
    x: float
    y: float
    radius_px: float
    body: BodyPosition


@dataclass(slots=True)
class _Drawn:
    """Visible catalog survivors of one paint (screen order, arrays aligned)."""

    indices: NDArray
    xy: NDArray
    radius_px: NDArray


class ChartRenderer:
    """Paints a scene; holds the view and layer state shared with :class:`SkyChart`."""

    def __init__(self) -> None:
        self.scene: SkyScene | None = None
        self.by_id: dict[str, int] = {}
        self.highlight = ""
        self.view = ViewState()
        self.show_milky_way = True
        self.show_constellations = True
        self.show_grid = True  # equatorial grid
        self.show_below = False
        self.show_boundaries = True
        self.show_ecliptic = True
        self.show_galactic = False
        self.show_altaz_grid = True
        self.show_labels = True
        self.show_deep_sky = True
        self.show_planets = True
        self.show_spacecraft = True
        self.show_satellites = True
        self.show_surface = True  # planet markings and lunar names on resolved discs
        self.grs: GreatRedSpot = DEFAULT_GRS
        self.show_ground = True
        self.show_fov = True
        self.star_limit = 10.0
        self.dso_limit = 14.0
        self.mount_position: Horizontal | None = None
        self.mount_target: Target | None = None
        self.solved_footprint: NDArray | None = None  # (N, 2) ICRS RA/Dec degrees
        self.fov_frames: list[FovFrame] = []
        self.fov_rotation_deg = 0.0
        self.fov_anchor: Target | None = None
        self.fov_follow_view = False
        self._catalog: _Catalog | None = None
        self._bodies: tuple[BodyPosition, ...] = ()
        self._body_objects: dict[str, CatalogObject] = {}
        self._raster_key: tuple | None = None
        self._raster: tuple[QImage, QImage | None] | None = None
        self._layers: dict[str, tuple[NDArray, NDArray]] = {}
        self._layers_key: tuple | None = None
        self._drawn = _Drawn(np.empty(0, dtype=np.intp), np.empty((0, 2)), np.empty(0))
        self._drawn_bodies: list[tuple[CatalogObject, float, float, float]] = []
        self._star_limit_now = self.star_limit
        self.last_paint_s = 0.0

    # --- Scene ----------------------------------------------------------------------------

    def set_scene(self, scene: SkyScene) -> None:
        """Adopt a new scene atomically; per-object arrays are reused while the catalog is
        unchanged.

        Every derived value is built before anything is assigned, so a scene that fails to
        convert leaves the renderer exactly as it was, and ``scene`` is assigned last.
        """
        catalog = self._catalog
        same_catalog = catalog is not None and catalog.objects is scene.objects
        if not same_catalog:
            catalog = _catalog_arrays(scene.objects)
        bodies = tuple(scene.bodies)
        body_objects = {f"{BODY_PREFIX}{body.name}": body_object(body) for body in bodies}
        # Until the next paint, hit testing uses the last drawn positions with the new objects.
        drawn_bodies = [
            (body_objects[obj.identifier], x, y, radius)
            for obj, x, y, radius in self._drawn_bodies
            if obj.identifier in body_objects
        ]
        # Commit: only plain assignments from here on.
        self._catalog = catalog
        self.by_id = catalog.by_id
        self._bodies = bodies
        self._body_objects = body_objects
        self._raster_key = None
        self._raster = None
        self._layers_key = None
        if not same_catalog:
            # Hit-test rows index the old catalog; they are rebuilt by the next paint.
            self._drawn = _Drawn(np.empty(0, dtype=np.intp), np.empty((0, 2)), np.empty(0))
        self._drawn_bodies = drawn_bodies
        self.scene = scene

    def clear_hits(self) -> None:
        """Forget drawn positions, so nothing is hit-tested until a paint succeeds."""
        self._drawn = _Drawn(np.empty(0, dtype=np.intp), np.empty((0, 2)), np.empty(0))
        self._drawn_bodies = []

    def body(self, name: str) -> BodyPosition | None:
        return next((body for body in self._bodies if body.name == name), None)

    def body_objects(self) -> tuple[CatalogObject, ...]:
        """Selectable stand-ins for the scene's Sun, Moon and planets."""
        return tuple(self._body_objects.values())

    def lookup(self, identifier: str) -> CatalogObject | None:
        """Catalog object or body stand-in by identifier."""
        if identifier in self._body_objects:
            return self._body_objects[identifier]
        index = self.by_id.get(identifier)
        return None if index is None or self.scene is None else self.scene.objects[index]

    # --- Geometry -------------------------------------------------------------------------

    def viewport(self, width: float, height: float, view: ViewState | None = None) -> Viewport:
        view = self.view if view is None else view
        rotation = np.eye(3) if self.scene is None else np.asarray(self.scene.horizon_to_icrs)
        if view.frame == ViewFrame.HORIZON:
            icrs_to_frame, frame_to_horizon = rotation, np.eye(3)
        else:
            icrs_to_frame, frame_to_horizon = np.eye(3), rotation
        return Viewport(
            view, float(width), float(height), base_radius_px(width, height), icrs_to_frame,
            frame_to_horizon,
        )  # fmt: skip

    def frame_vector(self, obj: CatalogObject, view: ViewState | None = None) -> NDArray | None:
        """Exact frame-coordinate direction (3,) of a catalog object or body, if known."""
        view = self.view if view is None else view
        horizon = view.frame == ViewFrame.HORIZON
        if obj.identifier.startswith(BODY_PREFIX):
            body = self.body(obj.identifier[len(BODY_PREFIX) :])
            if body is None:
                return None
            return _body_vectors((body,), horizon)[0]
        index = self.by_id.get(obj.identifier)
        if self.scene is not None and index is not None:
            source = self.scene.horizon_xyz if horizon else self.scene.icrs_xyz
            return np.array(source[index])
        if self.scene is None:
            return None
        icrs = radec_vectors(obj.target.ra_hours * 15.0, obj.target.dec_degrees)
        return self.viewport(1, 1, view).from_icrs(icrs)[0]

    def screen_position(self, obj: CatalogObject, width: float, height: float) -> QPointF | None:
        """Screen point of an object in the current view, or None when not drawable."""
        vector = self.frame_vector(obj)
        if vector is None:
            return None
        xy, visible = self.viewport(width, height).screen(vector[None, :])
        return QPointF(*xy[0]) if visible[0] else None

    def sky_at(self, point: QPointF, width: float, height: float):
        """(ICRS vector, horizon vector) under a screen point, or None outside the sky."""
        if self.scene is None:
            return None
        port = self.viewport(width, height)
        plane = screen_to_plane([(point.x(), point.y())], width, height)
        vectors, valid = unproject(plane, port.view)
        if not valid[0]:
            return None
        return port.to_icrs(vectors)[0], port.to_horizon(vectors)[0]

    def zoom_for_field(
        self, field_deg: float, width: float, height: float, view: ViewState | None = None
    ) -> float:
        """Zoom showing ``field_deg`` across the chart's short side in ``view``'s projection
        (default: the current view), clamped to the allowed range."""
        projection = (self.view if view is None else view).projection
        half = (min(width, height) / 2) / base_radius_px(width, height)
        theta = radians(max(min(field_deg, 359.0), 1e-6)) / 2
        if projection == Projection.EQUIDISTANT:
            return clamp_zoom(half * (pi / 2) / theta)
        return clamp_zoom(half / np.tan(min(theta, radians(170)) / 2))

    def zoom_for_scale(
        self, px_per_deg: float, width: float, height: float, view: ViewState | None = None
    ) -> float:
        """Zoom giving ``px_per_deg`` at the view centre in ``view``'s projection (default: the
        current view), clamped to the allowed range."""
        unit = angle_per_plane_unit_rad(replace(self.view if view is None else view, zoom=1.0))
        return clamp_zoom(px_per_deg * unit / (base_radius_px(width, height) * radians(1.0)))

    def converted_view(self, frame: ViewFrame) -> ViewState:
        """The current view in another frame, keeping the same sky point centred."""
        if frame == self.view.frame:
            return self.view
        target = replace(self.view, frame=frame)
        if self.scene is None:
            return replace(target, center_lon_deg=180.0, center_lat_deg=90.0)
        old = self.viewport(1, 1)
        new = self.viewport(1, 1, target)
        centre = new.from_icrs(old.to_icrs(self.view.center_vector()[None, :]))[0]
        return center_on(target, centre)

    def home_view(self) -> ViewState:
        """Whole-sky view for the current frame and projection: the zenith, zoom 1."""
        if self.view.frame == ViewFrame.HORIZON or self.scene is None:
            return ViewState(ViewFrame.HORIZON, self.view.projection)
        zenith = np.asarray(self.scene.horizon_to_icrs)[:, 2]
        return center_on(ViewState(ViewFrame.EQUATORIAL, self.view.projection), zenith, 1.0)

    # --- Hit testing ----------------------------------------------------------------------

    def hit(self, point: QPointF) -> CatalogObject | None:
        """Nearest drawn object or body under ``point`` (screen px), if within reach."""
        if self.scene is None:
            return None
        best: tuple[float, CatalogObject] | None = None
        drawn = self._drawn
        if len(drawn.indices):
            distance = np.hypot(drawn.xy[:, 0] - point.x(), drawn.xy[:, 1] - point.y())
            reach = np.maximum(HIT_RADIUS_PX, np.minimum(drawn.radius_px, 30.0))
            score = distance / reach
            nearest = int(score.argmin())
            if score[nearest] <= 1.0:
                best = (float(score[nearest]), self.scene.objects[drawn.indices[nearest]])
        # Bodies win over nearby catalog objects. A spacecraft beats the Sun, Moon or a planet
        # only when clearly closer, so Juno sitting on Jupiter does not steal Jupiter's click
        # (it separates when zoomed in, and search always finds it).
        natural = False
        for obj, x, y, radius in self._drawn_bodies:
            score = hypot(x - point.x(), y - point.y()) / max(HIT_RADIUS_PX, radius)
            probe = obj.kind in (SPACECRAFT_KIND, SATELLITE_KIND)
            margin = -0.25 if probe and natural else 0.25
            if score <= 1.0 and (best is None or score <= best[0] + margin):
                best, natural = (score, obj), not probe
        return best[1] if best else None

    # --- Descriptions ---------------------------------------------------------------------

    def describe(self, obj: CatalogObject) -> list[str]:
        """Hover-card lines: kind, magnitude, size, alt/az and RA/Dec of an object."""
        lines: list[str] = []
        if obj.identifier.startswith(BODY_PREFIX):
            body = self.body(obj.identifier[len(BODY_PREFIX) :])
            if body is None:
                return [obj.kind]
            if body.kind == SPACECRAFT_KIND:
                detail = [body.kind, distance_text(body.distance_km)]
                if body.light_time_s is not None:
                    detail.append(f"light time {light_time_text(body.light_time_s)}")
            elif body.kind == SATELLITE_KIND:
                detail = [f"Moon of {body.parent}"]
                if body.magnitude is not None:
                    detail.append(f"about mag {body.magnitude:.1f}")
                status = body.view.status if body.view is not None else None
                if status is not None:
                    detail.append({"transit": "in transit", "occulted": "hidden behind "
                                   f"{body.parent}", "eclipsed": "eclipsed"}[status])  # fmt: skip
            else:
                detail = [body.kind, f"{body.angular_diameter_arcsec:.1f}″ diameter"]
            if body.illuminated_fraction is not None:
                detail.append(f"{body.illuminated_fraction * 100:.0f}% lit")
            lines.append(" · ".join(detail))
            lines.append(f"Alt {body.altitude_deg:+.1f}° · Az {body.azimuth_deg:.1f}°")
            lines.append(_radec_text(body.ra_deg, body.dec_deg) + " (topocentric)")
            return lines
        detail = [obj.kind]
        detail.append(f"mag {obj.magnitude:.1f}" if obj.magnitude is not None else "mag unknown")
        if obj.major_arcmin:
            size = f"{obj.major_arcmin:.1f}′"
            if obj.minor_arcmin:
                size += f" × {obj.minor_arcmin:.1f}′"
            detail.append(size)
        if obj.constellation:
            detail.append(obj.constellation)
        lines.append(" · ".join(detail))
        index = self.by_id.get(obj.identifier)
        if self.scene is not None and index is not None:
            alt, az = self.scene.altitudes[index], self.scene.azimuths[index]
            lines.append(f"Alt {alt:+.1f}° · Az {az:.1f}°")
        lines.append(_radec_text(obj.target.ra_hours * 15.0, obj.target.dec_degrees) + " ICRS")
        return lines

    # --- FOV frames ----------------------------------------------------------------------------

    def fov_anchor_vectors(self, port: Viewport) -> tuple[NDArray, NDArray | None] | None:
        """ICRS anchor (3,) and, when known exactly, its horizon vector (3,)."""
        if self.scene is None:
            return None
        if not self.fov_follow_view:
            selected = self.lookup(self.highlight) if self.highlight else None
            if selected is not None and (
                self.fov_anchor is None or self.fov_anchor == selected.target
            ):
                if selected.identifier.startswith(BODY_PREFIX):
                    body = self.body(selected.identifier[len(BODY_PREFIX) :])
                    if body is not None:
                        return _body_vectors((body,), False)[0], _body_vectors((body,), True)[0]
                index = self.by_id[selected.identifier]
                return np.array(self.scene.icrs_xyz[index]), np.array(self.scene.horizon_xyz[index])
            if self.fov_anchor is not None:
                target = self.fov_anchor
                return radec_vectors(target.ra_hours * 15.0, target.dec_degrees)[0], None
        return port.to_icrs(port.view.center_vector()[None, :])[0], None

    def fov_position_angle_deg(self, train: OpticalTrain, anchor_icrs: NDArray) -> float:
        """Sky PA of the frame's +height axis: fixed for equatorial, parallactic for alt-az."""
        angle = self.fov_rotation_deg
        if Mounting(train.mounting) is Mounting.ALT_AZ and self.scene is not None:
            zenith = np.asarray(self.scene.horizon_to_icrs)[:, 2]
            east, north = (vector[0] for vector in tangent_basis(anchor_icrs[None, :]))
            angle += degrees(atan2(float(zenith @ east), float(zenith @ north)))
        return angle % 360.0

    def fov_outlines(self, width: float, height: float) -> list[FovOutline]:
        """Screen outlines of the enabled FOV frames for a chart of the given size."""
        if self.scene is None or not self.show_fov or not self.fov_frames:
            return []
        port = self.viewport(width, height)
        anchor = self.fov_anchor_vectors(port)
        if anchor is None:
            return []
        icrs, exact_horizon = anchor
        fix = np.eye(3)
        if port.view.frame == ViewFrame.HORIZON and exact_horizon is not None:
            fix = _align(port.from_icrs(icrs[None, :])[0], exact_horizon)
        anchor_frame = port.from_icrs(icrs[None, :]) @ fix.T
        anchor_xy, anchor_visible = port.screen(anchor_frame)
        outlines = []
        for frame in self.fov_frames:
            pa = self.fov_position_angle_deg(frame.train, icrs)
            corners = frame_corners(icrs, frame.train, pa, FOV_EDGE_SAMPLES)
            vectors = port.from_icrs(corners) @ fix.T
            xy, visible = port.screen(vectors)
            pieces = polylines(xy, visible, max(width, height) * 4)
            outlines.append(
                FovOutline(frame, tuple(pieces), pa, anchor_xy[0] if anchor_visible[0] else None)
            )
        return outlines

    # --- Painting -------------------------------------------------------------------------

    def paint(self, painter: QPainter, rect: QRect) -> None:
        """Paint the whole chart into ``rect`` (widget coordinates)."""
        from time import perf_counter

        started = perf_counter()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        width, height = rect.width(), rect.height()
        # A paint that fails part-way must not leave the previous view's positions hittable.
        self.clear_hits()
        if self.scene is None or width < 2 or height < 2:
            painter.fillRect(rect, QColor(*style.OUTSIDE_RGB))
            painter.setPen(QColor(style.LABEL_RGB["hud"]))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Loading the offline sky catalog…")
            return
        port = self.viewport(width, height)
        sky, ground = self._rasters(port)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(QRectF(0, 0, width, height), sky)
        placer = LabelPlacer(width, height)
        for reserved in self._hud_areas(port):
            placer.reserve(reserved)
        grid_labels = self._draw_lines(painter, port)
        if ground is not None:
            painter.drawImage(QRectF(0, 0, width, height), ground)
        horizon_labels = self._draw_horizon(painter, port)
        drawn = self._visible_catalog(port)
        bodies = self._visible_bodies(port)
        selection = self._selection(port, drawn, bodies)
        if selection is not None:
            for reserved in reticle_rects(*selection):
                placer.reserve(reserved)
        labels: list[_Label] = []
        for item in [self._selected_label(port, selection)] + horizon_labels:
            if item is not None and placer.place([item.rect]):
                labels.append(item)
        outlines = self.fov_outlines(width, height)
        fov_labels = self._fov_labels(outlines, placer, width, height)
        body_labels = self._body_labels(bodies, placer)
        labels += [item for item in grid_labels if placer.place([item.rect])]
        constellation_labels = self._constellation_labels(port, placer)
        object_labels = self._object_labels(port, drawn, placer)
        for item in constellation_labels:
            self._draw_label(painter, item)
        self._draw_deep_sky(painter, port, drawn)
        self._draw_stars(painter, drawn)
        for item in labels + object_labels:
            self._draw_label(painter, item)
        self._draw_bodies(painter, port, bodies)
        for item in body_labels:
            self._draw_label(painter, item)
        self._draw_footprint(painter, port)
        self._draw_fov(painter, outlines)
        self._draw_fov_markers(painter, outlines)
        self._draw_mount(painter, port)
        if selection is not None:
            draw_reticle(painter, *selection)
        for item in fov_labels:
            self._draw_label(painter, item)
        self._draw_hud(painter, port)
        self._drawn = drawn
        self._drawn_bodies = [(b.obj, b.x, b.y, b.radius_px) for b in bodies]
        self.last_paint_s = perf_counter() - started

    # --- Raster layers -----------------------------------------------------------------

    def _rasters(self, port: Viewport) -> tuple[QImage, QImage | None]:
        scene = self.scene
        assert scene is not None
        ground_mode = 0 if not self.show_ground else (1 if self.show_below else 2)
        key = (
            id(scene), port.view, port.width, port.height, self.show_milky_way, ground_mode,
        )  # fmt: skip
        if key == self._raster_key and self._raster is not None:
            return self._raster
        scale = style.RASTER_SHORT_SIDE_PX / min(port.width, port.height)
        columns = max(2, round(port.width * scale))
        rows = max(2, round(port.height * scale))
        vectors, valid = _raster_vectors(port, columns, rows)
        horizon = vectors @ port.frame_to_horizon.astype(np.float32)
        alt = np.degrees(np.arcsin(np.clip(horizon[:, 2], -1.0, 1.0)))
        sun = scene.sun_altitude_deg
        night = style.night_fraction(sun)
        cell_deg = max((port.width / columns) / max(port.px_per_deg, 1e-9), 1e-9)
        coverage = np.where(valid, np.clip(-alt / cell_deg + 0.5, 0.0, 1.0), 0.0)
        # Only sky that can show through needs the skyglow and Milky Way terms.
        open_sky = valid & ((coverage < 1.0) | (ground_mode != 2))
        rgb = np.empty((len(vectors), 3), dtype=np.float32)
        rgb[:] = style.OUTSIDE_RGB
        rgb[valid] = style.sky_rgb(sun)
        glow = np.exp(-np.maximum(alt[open_sky], 0.0) / style.HORIZON_GLOW_SCALE_DEG)
        rgb[open_sky] += (style.HORIZON_GLOW_RGB * (0.35 + 0.65 * night))[None, :] * glow[:, None]
        if self.show_milky_way and night > 0:
            icrs = vectors[open_sky] @ port.icrs_to_frame.T.astype(np.float32)
            ra = np.degrees(np.arctan2(icrs[:, 1], icrs[:, 0]))
            dec = np.degrees(np.arcsin(np.clip(icrs[:, 2], -1.0, 1.0)))
            intensity = milky_way_intensity(ra, dec) * night
            rgb[open_sky] += style.MILKY_WAY_RGB[None, :].astype(np.float32) * intensity[:, None]
        sky = _image(rgb, np.full(len(vectors), 255, dtype=np.float32), columns, rows)
        ground = None
        if ground_mode:
            covered = coverage > 0
            ground_rgb = np.zeros((len(vectors), 3), dtype=np.float32)
            ground_rgb[covered] = style.ground_rgb(-alt[covered], sun)
            peak = style.GROUND_BELOW_ALPHA if ground_mode == 1 else style.GROUND_ALPHA
            ground = _image(ground_rgb, coverage * peak, columns, rows)
        self._raster_key, self._raster = key, (sky, ground)
        return self._raster

    # --- Lines -------------------------------------------------------------------------

    def _layer_vectors(self, port: Viewport) -> dict[str, tuple[NDArray, NDArray]]:
        scene = self.scene
        assert scene is not None
        key = (id(scene), port.view.frame)
        if key != self._layers_key:
            horizon = port.view.frame == ViewFrame.HORIZON
            layers: dict[str, tuple[NDArray, NDArray]] = {}
            for layer in _LAYER_ORDER:
                paths = [path for path in scene.paths if path.layer == layer]
                if not paths:
                    continue
                vectors = np.concatenate([p.horizon_xyz if horizon else p.icrs_xyz for p in paths])
                breaks = np.zeros(len(vectors) - 1, dtype=bool)
                ends = np.cumsum([len(p.icrs_xyz) for p in paths])[:-1]
                breaks[ends - 1] = True
                layers[layer] = (vectors, breaks)
            self._layers, self._layers_key = layers, key
        return self._layers

    def _stroke(
        self,
        painter: QPainter,
        port: Viewport,
        frame_vectors: NDArray,
        pen: QPen,
        breaks: NDArray | None = None,
        above_only: bool = False,
    ) -> None:
        xy, visible = port.screen(frame_vectors)
        if above_only:
            visible &= port.to_horizon(frame_vectors)[:, 2] >= -1e-9
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for piece in polylines(xy, visible, self._max_jump(port), breaks):
            painter.drawPolyline(polygon(piece))

    @staticmethod
    def _max_jump(port: Viewport) -> float:
        return 0.35 * port.view.zoom * port.radius_px

    def _draw_lines(self, painter: QPainter, port: Viewport) -> list[_Label]:
        layers = self._layer_vectors(port)
        labels: list[_Label] = []
        flags = {
            "galactic": self.show_galactic,
            "ecliptic": self.show_ecliptic,
            "boundaries": self.show_boundaries,
            "constellations": self.show_constellations,
        }
        if flags["galactic"] and "galactic" in layers:
            self._stroke(
                painter, port, *layers["galactic"][:1], style.LINE_STYLES["galactic"].pen()
            )
        if self.show_grid:
            labels += self._draw_graticule(painter, port, equatorial=True)
        if self.show_altaz_grid and port.view.frame == ViewFrame.HORIZON:
            labels += self._draw_graticule(painter, port, equatorial=False)
        for layer in ("ecliptic", "boundaries", "constellations"):
            if flags[layer] and layer in layers:
                vectors, breaks = layers[layer]
                self._stroke(painter, port, vectors, style.LINE_STYLES[layer].pen(), breaks)
        return labels

    def _draw_graticule(self, painter: QPainter, port: Viewport, equatorial: bool) -> list[_Label]:
        """Adaptive grid lines in the equatorial (RA/Dec) or horizon (Alt/Az) frame."""
        key = "equatorial_grid" if equatorial else "altaz_grid"
        # Grid-frame rows → view-frame rows: ``frame = grid @ to_frame``.
        to_frame = port.icrs_to_frame if equatorial else port.frame_to_horizon.T
        centre = port.view.center_vector() @ to_frame.T
        ground_hides = self.show_ground and not self.show_below
        grid = _graticule(
            centre,
            port.visible_radius_deg(),
            field_diameter_deg(port.view, port.width, port.height),
            equatorial,
            above_horizon_only=not equatorial and ground_hides,
        )
        painter.setPen(style.LINE_STYLES[key].pen())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        label_color = QColor(style.GRID_LABEL_RGB[key])
        labels: list[_Label] = []
        inset = 4.0
        jump = self._max_jump(port)
        for meridian, value, vectors in grid.lines:
            frame_vectors = vectors @ to_frame
            xy, visible = port.screen(frame_vectors)
            for piece in polylines(xy, visible, jump):
                painter.drawPolyline(polygon(piece))
            if not self.show_labels:
                continue
            inside = visible & (xy[:, 0] >= inset) & (xy[:, 0] <= port.width - inset)
            inside &= (xy[:, 1] >= inset) & (xy[:, 1] <= port.height - inset)
            if ground_hides:
                inside &= port.to_horizon(frame_vectors)[:, 2] >= -1e-9
            if equatorial:
                prefer = ("bottom", "top", "other", "start") if meridian else ("left", "right")
                text = (
                    style.format_ra(value, grid.lon_step_deg)
                    if meridian
                    else style.format_latitude(value, grid.lat_step_deg)
                )
            else:
                prefer = ("start", "bottom", "top", "other") if meridian else ("right", "left")
                text = (
                    style.format_azimuth(-value, grid.lon_step_deg)
                    if meridian
                    else style.format_latitude(value, grid.lat_step_deg, signed=False)
                )
            anchor = _label_anchor(xy, inside, visible, prefer, port.width, port.height, inset)
            if anchor is not None:
                labels.append(
                    _edge_label(anchor, text, label_color, port.width, port.height, inset)
                )
        return labels

    # --- Horizon ---------------------------------------------------------------------------

    def _draw_horizon(self, painter: QPainter, port: Viewport) -> list[_Label]:
        az = np.linspace(0.0, 360.0, 1441)
        reach = port.visible_radius_deg()
        if reach < 20.0:
            centre = port.to_horizon(port.view.center_vector()[None, :])[0]
            alt_c, az_c = (float(v[0]) for v in altaz(centre[None, :]))
            if abs(alt_c) > reach + 1.0:
                return []
            span = min(180.0, reach / max(cos(radians(min(abs(alt_c), 89.0))), 1e-3) + reach)
            az = np.linspace(az_c - span, az_c + span, 1441)
        horizon = horizon_vectors(np.zeros(len(az)), az)
        frame_vectors = horizon @ port.frame_to_horizon.T
        self._stroke(painter, port, frame_vectors, style.LINE_STYLES["horizon"].pen())
        labels: list[_Label] = []
        if not self.show_labels and port.view.frame == ViewFrame.EQUATORIAL:
            return labels
        metrics = QFontMetricsF(style.font(13, bold=True))
        depth = min(1.0, max(reach / 40.0, 1e-4))
        for index, name in enumerate(_CARDINALS):
            azimuth = index * 45.0
            points = horizon_vectors([0.0, -depth], [azimuth, azimuth])
            xy, visible = port.screen(points @ port.frame_to_horizon.T)
            if not visible[0]:
                continue
            direction = xy[1] - xy[0]
            length = hypot(*direction)
            direction = direction / length if length > 0 else np.array([0.0, 1.0])
            size = 13 if len(name) == 1 else 11
            width = metrics.horizontalAdvance(name) * (1.0 if len(name) == 1 else 0.85)
            centre = xy[0] + direction * 13.0
            rect = QRectF(centre[0] - width / 2 - 1, centre[1] - 8, width + 2, 16)
            labels.append(
                _Label(rect, name, QColor(style.LABEL_RGB["cardinal"]), size, True, centred=True)
            )
        return labels

    # --- Catalog objects -------------------------------------------------------------------

    def _visible_catalog(self, port: Viewport) -> _Drawn:
        scene, cat = self.scene, self._catalog
        assert scene is not None and cat is not None
        empty = _Drawn(np.empty(0, dtype=np.intp), np.empty((0, 2)), np.empty(0))
        if not len(cat.objects):
            return empty
        zoom = port.detail_zoom
        star_limit = style.star_magnitude_limit(zoom, self.star_limit)
        dso_limit = style.dso_magnitude_limit(zoom, self.dso_limit)
        # Unknown DSO magnitudes appear once the deep-sky detail limit reaches its cap.
        dso_mag = np.where(np.isnan(cat.magnitude), self.dso_limit, cat.magnitude)
        star_mag = np.where(np.isnan(cat.magnitude), star_limit, cat.magnitude)
        wanted = np.where(cat.is_star, star_mag <= star_limit, dso_mag <= dso_limit)
        if not self.show_deep_sky:
            wanted &= cat.is_star
        if not self.show_below:
            wanted &= scene.altitudes >= 0
        selected = self.by_id.get(self.highlight)
        if selected is not None:
            wanted[selected] = True
        frame_xyz = scene.horizon_xyz if port.view.frame == ViewFrame.HORIZON else scene.icrs_xyz
        candidates = np.flatnonzero(wanted)
        reach = radians(min(port.visible_radius_deg() + 2.0, 180.0))
        if reach < pi:
            # Widen per object by its semi-major axis, so a large outline (LMC, SMC) stays
            # drawn while the view is inside it but away from its centre.
            extent = np.radians(
                np.where(cat.is_star[candidates], 0.0, np.nan_to_num(cat.major_arcmin[candidates]))
                / 120.0
            )
            limit = np.cos(np.minimum(reach + extent, pi))
            near = frame_xyz[candidates] @ port.view.center_vector() >= limit
            candidates = candidates[near]
        if not len(candidates):
            return empty
        xy, visible = port.screen(frame_xyz[candidates])
        major_px = np.nan_to_num(cat.major_arcmin[candidates]) / 120.0 * port.px_per_deg
        major_px = np.where(cat.is_star[candidates], 0.0, major_px)
        margin = 12.0 + np.minimum(major_px, 4 * max(port.width, port.height))
        visible &= (xy[:, 0] >= -margin) & (xy[:, 0] <= port.width + margin)
        visible &= (xy[:, 1] >= -margin) & (xy[:, 1] <= port.height + margin)
        keep = np.flatnonzero(visible)
        indices, xy, major_px = candidates[keep], xy[keep], major_px[keep]
        # Brightest first under the caps, so the faintest objects drop out on crowded charts.
        order = np.argsort(np.where(np.isnan(cat.magnitude[indices]), 99.0, cat.magnitude[indices]))
        stars = order[cat.is_star[indices[order]]][: style.STAR_DRAW_CAP]
        dsos = order[~cat.is_star[indices[order]]][: style.DSO_DRAW_CAP]
        chosen = np.concatenate((dsos, stars))
        if selected is not None and selected in indices and selected not in indices[chosen]:
            chosen = np.append(chosen, np.flatnonzero(indices == selected)[:1])
        indices, xy, major_px = indices[chosen], xy[chosen], major_px[chosen]
        mag = cat.magnitude[indices]
        star_mask = cat.is_star[indices]
        radius = np.where(
            star_mask,
            style.star_diameter_px(np.nan_to_num(mag, nan=star_limit), star_limit) / 2,
            np.maximum(major_px, style.DSO_MIN_RADIUS_PX),
        )
        self._star_limit_now = star_limit
        return _Drawn(indices, xy, radius)

    def _draw_deep_sky(self, painter: QPainter, port: Viewport, drawn: _Drawn) -> None:
        cat = self._catalog
        assert cat is not None
        mask = ~cat.is_star[drawn.indices]
        if not mask.any():
            return
        rows = np.flatnonzero(mask)
        indices = drawn.indices[rows]
        icrs = np.asarray(self.scene.icrs_xyz)[indices]
        east, north = tangent_basis(icrs)
        pa = np.radians(np.nan_to_num(cat.position_angle_deg[indices]))
        axis = np.cos(pa)[:, None] * north + np.sin(pa)[:, None] * east
        directions = port.offset_direction(icrs, axis)
        major = np.nan_to_num(cat.major_arcmin[indices]) / 120.0 * port.px_per_deg
        minor = np.nan_to_num(cat.minor_arcmin[indices]) / 120.0 * port.px_per_deg
        colors = {}
        # Largest first so small glyphs stay visible on top of big outlines.
        for row in np.argsort(-major):
            code = Glyph(int(cat.glyph[indices[row]]))
            color = colors.get(code)
            if color is None:
                color = colors[code] = glyph_color(code)
            x, y = drawn.xy[rows[row]]
            oriented = not np.isnan(cat.position_angle_deg[indices[row]])
            angle = screen_angle_deg(QPointF(*directions[row])) if oriented else None
            radius = draw_deep_sky(
                painter, code, QPointF(x, y), float(major[row]), float(minor[row]), angle, color
            )
            drawn.radius_px[rows[row]] = radius

    def _draw_stars(self, painter: QPainter, drawn: _Drawn) -> None:
        cat = self._catalog
        assert cat is not None
        mask = cat.is_star[drawn.indices]
        if not mask.any():
            return
        rows = np.flatnonzero(mask)
        indices = drawn.indices[rows]
        limit = self._star_limit_now
        mag = np.nan_to_num(cat.magnitude[indices], nan=limit)
        radius = drawn.radius_px[rows]
        alpha_level = np.round(style.star_alpha(mag, limit) * 4).astype(int)
        group = style.star_colour_group(cat.color_index[indices])
        group_rgb = style.star_group_rgb()
        halo = np.flatnonzero(mag < style.STAR_HALO_MAGNITUDE)
        for row in halo[np.argsort(-mag[halo])]:
            x, y = drawn.xy[rows[row]]
            r, g, b = group_rgb[group[row]]
            draw_star_halo(
                painter, QPointF(x, y), radius[row] * 3.4, QColor(int(r), int(g), int(b))
            )
        painter.setPen(Qt.PenStyle.NoPen)
        dark = QColor(*style.HALO_RGBA)
        # Faint to bright; a dark rim separates brighter discs from lines behind them.
        order = np.lexsort((group, -mag))
        current = None
        colors: dict[tuple[int, int], QColor] = {}
        for row in order:
            x, y = drawn.xy[rows[row]]
            r = float(radius[row])
            if r > 1.6:
                painter.setBrush(dark)
                painter.drawEllipse(QPointF(x, y), r + 1.0, r + 1.0)
                current = None
            key = (int(group[row]), int(alpha_level[row]))
            if key != current:
                color = colors.get(key)
                if color is None:
                    red, green, blue = group_rgb[key[0]]
                    color = QColor(int(red), int(green), int(blue), int(key[1] / 4 * 255))
                    colors[key] = color
                painter.setBrush(color)
                current = key
            painter.drawEllipse(QPointF(x, y), r, r)

    # --- Labels -------------------------------------------------------------------------------

    def _object_labels(self, port: Viewport, drawn: _Drawn, placer: LabelPlacer) -> list[_Label]:
        cat, scene = self._catalog, self.scene
        assert cat is not None and scene is not None
        if not self.show_labels or not len(drawn.indices):
            return []
        zoom = port.detail_zoom
        star_cut = style.star_label_limit(zoom)
        dso_cut = style.dso_label_limit(zoom)
        mag = cat.magnitude[drawn.indices]
        stars = cat.is_star[drawn.indices]
        inside = (drawn.xy[:, 0] >= 0) & (drawn.xy[:, 0] <= port.width)
        inside &= (drawn.xy[:, 1] >= 0) & (drawn.xy[:, 1] <= port.height)
        known = np.nan_to_num(mag, nan=99.0)
        eligible = inside & np.where(stars, known <= star_cut, known <= dso_cut + 1.5)
        rows = np.flatnonzero(eligible)
        priority = known[rows] + np.where(stars[rows], 0.0, -1.0)
        labels: list[_Label] = []
        regular, small = QFontMetricsF(style.font(11)), QFontMetricsF(style.font(10))
        for row in rows[np.argsort(priority)]:
            if placer.count >= style.LABEL_CAP:
                break
            index = int(drawn.indices[row])
            if cat.by_id.get(self.highlight) == index:
                continue
            obj = scene.objects[index]
            text, rank = _label_text(
                obj, bool(stars[row]), float(known[row]), star_cut, dso_cut, zoom
            )
            if not text:
                continue
            size = 10 if rank == 2 else 11
            metrics = small if rank == 2 else regular
            width = metrics.horizontalAdvance(text) + 2
            radius = min(float(drawn.radius_px[row]), 26.0)
            center = QPointF(*drawn.xy[row])
            rect = placer.place(label_candidates(center, radius, width, size + 3))
            if rect is None:
                continue
            if stars[row]:
                color = QColor(style.LABEL_RGB["star_muted" if rank == 2 else "star"])
            else:
                color = glyph_color(Glyph(int(cat.glyph[index]))).lighter(112)
            labels.append(_Label(rect, text, color, size))
        return labels

    def _constellation_labels(self, port: Viewport, placer: LabelPlacer) -> list[_Label]:
        scene = self.scene
        assert scene is not None
        if not self.show_constellations or not scene.labels:
            return []
        horizon = port.view.frame == ViewFrame.HORIZON
        vectors = np.array([lab.horizon_xyz if horizon else lab.icrs_xyz for lab in scene.labels])
        above = np.array([lab.horizon_xyz[2] for lab in scene.labels]) >= 0.0
        xy, visible = port.screen(vectors)
        if not self.show_below:
            visible &= above
        size = 11 if port.detail_zoom < 3 else 13
        metrics = QFontMetricsF(style.font(size, spacing_pct=135))
        color = QColor(style.LABEL_RGB["constellation"])
        labels = []
        for row in np.flatnonzero(visible):
            x, y = xy[row]
            if not (0 <= x <= port.width and 0 <= y <= port.height):
                continue
            text = scene.labels[row].name.upper()
            width = metrics.horizontalAdvance(text) + 2
            rect = QRectF(x - width / 2, y - 8, width, 16)
            if placer.free(rect):
                placer.reserve(rect)
                labels.append(_Label(rect, text, color, size, False, 135, centred=True))
        return labels

    def _selection(self, port: Viewport, drawn: _Drawn, bodies: list[_BodyDraw]):
        """Screen point and reticle radius of the highlighted object, if drawn."""
        if not self.highlight:
            return None
        for item in bodies:
            if item.obj.identifier == self.highlight:
                return QPointF(item.x, item.y), item.radius_px
        index = self.by_id.get(self.highlight)
        if index is None or not len(drawn.indices):
            return None
        rows = np.flatnonzero(drawn.indices == index)
        if not len(rows):
            return None
        radius = float(drawn.radius_px[rows[0]])
        if radius > RETICLE_MAX_RADIUS_PX:
            # Its true-size outline already shows the extent: mark the catalogued centre.
            radius = 6.0
        return QPointF(*drawn.xy[rows[0]]), radius

    def _selected_label(
        self, port: Viewport, selection: tuple[QPointF, float] | None
    ) -> _Label | None:
        obj = self.lookup(self.highlight) if selection is not None else None
        if obj is None:
            return None
        position, radius = selection
        name = obj.target.name
        text = name if len(name) <= 48 else name.split(" · ")[0]
        metrics = QFontMetricsF(style.font(12, bold=True))
        width = metrics.horizontalAdvance(text) + 4
        corner = max(radius + 5.0, 10.0)
        rect = QRectF(position.x() + corner + 4, position.y() - corner - 14, width, 16)
        rect.moveLeft(min(rect.left(), port.width - width - 4))
        rect.moveTop(max(rect.top(), 4.0))
        return _Label(rect, text, QColor(style.SELECTION_RGB), 12, True)

    @staticmethod
    def _draw_label(painter: QPainter, label: _Label) -> None:
        painter.setFont(style.font(label.font_px, bold=label.bold, spacing_pct=label.spacing_pct))
        metrics = QFontMetricsF(painter.font())
        rect = label.rect
        if label.centred:
            x = rect.center().x() - metrics.horizontalAdvance(label.text) / 2
        else:
            x = rect.left() + 1
        baseline = rect.center().y() + (metrics.ascent() - metrics.descent()) / 2
        draw_text(painter, QPointF(x, baseline), label.text, label.color)

    # --- Bodies ---------------------------------------------------------------------------

    def _visible_bodies(self, port: Viewport) -> list[_BodyDraw]:
        """Drawable Sun, Moon, planets, their moons and spacecraft with screen positions."""
        shown = self.show_planets or self.show_spacecraft or self.show_satellites
        if not shown or not self._bodies:
            return []
        horizon = port.view.frame == ViewFrame.HORIZON
        xy, visible = port.screen(_body_vectors(self._bodies, horizon))
        result: list[_BodyDraw] = []
        moons: list[_BodyDraw] = []
        for row, body in enumerate(self._bodies):
            if not visible[row] or (not self.show_below and body.altitude_deg < -0.5):
                continue
            probe = body.kind == SPACECRAFT_KIND
            moon = body.kind == SATELLITE_KIND
            flag = self.show_spacecraft if probe else self.show_satellites if moon else None
            if not (self.show_planets if flag is None else flag):
                continue
            if moon and body.view is not None and body.view.occulted:
                continue  # behind its planet
            x, y = (float(v) for v in xy[row])
            true_radius = body.angular_diameter_arcsec / 7200.0 * port.px_per_deg
            if probe:
                glyph = style.SPACECRAFT_GLYPH_RADIUS_PX
            elif moon:
                glyph = style.SATELLITE_GLYPH_RADIUS_PX
            elif body.name == "Sun":
                glyph = style.SUN_GLYPH_RADIUS_PX
            elif body.name == "Moon":
                glyph = style.MOON_GLYPH_RADIUS_PX
            else:
                glyph = style.PLANET_GLYPH_RADIUS_PX.get(body.name, 3.0)
            radius = max(glyph, true_radius)
            if not (-radius <= x <= port.width + radius and -radius <= y <= port.height + radius):
                if not (body.disc is not None and true_radius > max(port.width, port.height)):
                    continue  # a huge disc (the Moon zoomed in) may cover the chart off-centre
            obj = self._body_objects[f"{BODY_PREFIX}{body.name}"]
            (moons if moon else result).append(_BodyDraw(obj, x, y, radius, body))
        parents = {item.body.name: item for item in result}
        for item in moons:
            parent = parents.get(item.body.parent or "")
            if parent is None:
                continue
            gap = hypot(item.x - parent.x, item.y - parent.y)
            resolved = parent.radius_px >= DETAIL_MIN_RADIUS_PX
            on_disc = item.body.view is not None and item.body.view.transit
            if gap < parent.radius_px + item.radius_px + 3 and not (resolved and on_disc):
                continue  # merged with the planet at this zoom
            result.append(item)
        return result

    def _body_labels(self, bodies: list[_BodyDraw], placer: LabelPlacer) -> list[_Label]:
        """Body names, placed after reserving every disc so no label covers a planet."""
        if not self.show_labels:
            return []
        for item in bodies:
            if item.radius_px <= BODY_RESERVE_MAX_PX:
                r = item.radius_px + 2.0
                placer.reserve(QRectF(item.x - r, item.y - r, 2 * r, 2 * r))
        metrics = QFontMetricsF(style.font(12, bold=True))
        labels = []
        for item in bodies:
            if item.obj.identifier == self.highlight:
                continue
            width = metrics.horizontalAdvance(item.body.name) + 4
            center = QPointF(item.x, item.y)
            rect = placer.place(label_candidates(center, min(item.radius_px, 60.0), width, 16))
            if rect is not None:
                kind = item.body.kind
                key = {SPACECRAFT_KIND: "spacecraft", SATELLITE_KIND: "satellite"}.get(kind, "body")
                color = QColor(style.LABEL_RGB[key])
                small = key != "body"
                labels.append(_Label(rect, item.body.name, color, 11 if small else 12, not small))
        return labels

    def _sky_to_screen(self, port: Viewport, item: _BodyDraw) -> SkyToScreen:
        """Local east/north-arcsecond → screen map at a body (follows mirroring and frame)."""
        icrs = radec_vectors(item.body.ra_deg, item.body.dec_deg)
        east, north = tangent_basis(icrs)
        step = 1e-5  # radians
        base, _ = port.screen(port.from_icrs(icrs))
        columns = []
        for tangent in (east, north):
            moved, _ = port.screen(port.from_icrs(_normalise(icrs + step * tangent)))
            columns.append((moved[0] - base[0]) / (step * 206264.80624709636))
        return SkyToScreen(QPointF(item.x, item.y), np.column_stack(columns))

    def _draw_bodies(self, painter: QPainter, port: Viewport, bodies: list[_BodyDraw]) -> None:
        when = self.scene.when if self.scene is not None else None
        # Moon shadows on their planet, including moons merged with the planet at this zoom.
        shadows: dict[str, list[tuple[float, float, float]]] = {}
        for body in self._bodies if self.show_satellites else ():
            view = body.view
            if view is None or view.shadow_east_arcsec is None:
                continue
            shadows.setdefault(body.parent or "", []).append(
                (view.shadow_east_arcsec, view.shadow_north_arcsec or 0.0,
                 body.angular_diameter_arcsec / 2)
            )  # fmt: skip
        for item in sorted(bodies, key=lambda entry: -entry.body.distance_km):
            body, center = item.body, QPointF(item.x, item.y)
            true_radius = body.angular_diameter_arcsec / 7200.0 * port.px_per_deg
            if body.disc is not None and true_radius >= DETAIL_MIN_RADIUS_PX and when is not None:
                mapper = self._sky_to_screen(port, item)
                if body.name == "Moon":
                    draw_moon_disc(
                        painter, mapper, body, names=self.show_surface,
                        width=port.width, height=port.height,
                    )  # fmt: skip
                else:
                    draw_planet_disc(
                        painter, mapper, body, when=when, grs=self.grs,
                        markings=self.show_surface, shadows=shadows.get(body.name, []),
                    )  # fmt: skip
                continue
            limb = None
            if body.bright_limb_angle_deg is not None:
                icrs = radec_vectors(body.ra_deg, body.dec_deg)
                east, north = tangent_basis(icrs)
                angle = radians(body.bright_limb_angle_deg)
                direction = port.offset_direction(icrs, cos(angle) * north + sin(angle) * east)[0]
                limb = degrees(atan2(direction[1], direction[0]))
            if body.kind == SPACECRAFT_KIND:
                draw_spacecraft(painter, center, item.radius_px)
            elif body.kind == SATELLITE_KIND:
                eclipsed = body.view is not None and body.view.eclipsed
                draw_satellite(painter, center, item.radius_px, eclipsed)
            elif body.name == "Sun":
                draw_sun(painter, center, item.radius_px)
            elif body.name == "Moon":
                draw_moon(painter, center, item.radius_px, body.illuminated_fraction, limb)
            else:
                draw_planet(
                    painter, center, item.radius_px, body.name, body.illuminated_fraction, limb
                )

    # --- Overlays ---------------------------------------------------------------------------

    def _draw_footprint(self, painter: QPainter, port: Viewport) -> None:
        if self.solved_footprint is None or not len(self.solved_footprint):
            return
        points = np.asarray(self.solved_footprint, dtype=np.float64)
        icrs = radec_vectors(points[:, 0], points[:, 1])
        if len(icrs) > 2 and not np.allclose(icrs[0], icrs[-1]):
            icrs = np.vstack((icrs, icrs[:1]))
        self._stroke(painter, port, port.from_icrs(icrs), style.LINE_STYLES["footprint"].pen())

    @staticmethod
    def _draw_fov(painter: QPainter, outlines: list[FovOutline]) -> None:
        """Sensor outlines (dashed when the focal length is nominal) with an "up" notch."""
        for outline in outlines:
            color = QColor(outline.frame.color)
            nominal = outline.frame.train.nominal
            for pen_color, pen_width in ((QColor(*style.HALO_RGBA), 3.4), (color, 1.6)):
                pen = QPen(pen_color, pen_width)
                pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
                if nominal:
                    pen.setDashPattern([6.0, 4.0])
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                for piece in outline.pieces:
                    painter.drawPolyline(polygon(piece))
            notch = _fov_notch(outline)
            if notch is not None:
                painter.setPen(QPen(QColor(*style.HALO_RGBA), 1.0))
                painter.setBrush(color)
                painter.drawPolygon(polygon(notch))

    @staticmethod
    def _draw_fov_markers(painter: QPainter, outlines: list[FovOutline]) -> None:
        """Frames too small to see (e.g. at whole-sky zoom): a minimum-size box and name."""
        font = style.font(11, bold=True)
        metrics = QFontMetricsF(font)
        painter.setFont(font)
        row = 0
        for outline in outlines:
            box = fov_marker_rect(outline)
            if box is None:
                continue
            color = QColor(outline.frame.color)
            for pen_color, pen_width in ((QColor(*style.HALO_RGBA), 3.4), (color, 1.6)):
                painter.setPen(QPen(pen_color, pen_width))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(box)
            text = fov_marker_text(outline.frame.train)
            x = box.right() + 5.0
            y = box.top() + row * (metrics.height() + 1.0)
            rect = QRectF(x, y, metrics.horizontalAdvance(text) + 4.0, metrics.height())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(*style.HALO_RGBA))
            painter.drawRoundedRect(rect.adjusted(-2, 0, 2, 0), 3, 3)
            painter.setPen(color)
            painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
            row += 1

    def _fov_labels(
        self, outlines: list[FovOutline], placer: LabelPlacer, width: float, height: float
    ) -> list[_Label]:
        """Frame labels (name · field · ″/px) placed clear of frame edges, notches and labels.

        Each label prefers the outside of its frame's top-left corner, lifted above the notch
        if they would touch, then the other corners, then the inside of the frame; a spot that
        crosses no frame line wins over one that does. The frame edges and notches are then
        reserved, so the object labels placed later stay off the frame lines.
        """
        if not self.show_labels:
            return []
        shown = [o for o in outlines if o.pieces and _outline_span_px(o) >= FOV_LABEL_MIN_PX]
        lines = LabelPlacer(width, height)
        notches: list[QRectF | None] = []
        for outline in shown:
            for piece in outline.pieces:
                for rect in _polyline_rects(piece, width, height):
                    lines.reserve(rect)
            notch = _fov_notch(outline)
            notch_rect = None
            if notch is not None:
                low, high = notch.min(axis=0) - 2, notch.max(axis=0) + 2
                notch_rect = QRectF(*low, *(high - low))
                lines.reserve(notch_rect)
            notches.append(notch_rect)
        metrics = QFontMetricsF(style.font(11, bold=True))
        labels = []
        h = 15.0
        for outline, notch_rect in zip(shown, notches, strict=True):
            text = frame_label(outline.frame.train)
            w = metrics.horizontalAdvance(text) + 4
            points = np.concatenate(outline.pieces)
            left, top = points.min(axis=0)
            right, bottom = points.max(axis=0)
            above = top - h - 4
            spots = [
                (left, above),
                (right - w, above),
                (left, bottom + 4),
                (right - w, bottom + 4),
                (left + 6, top + 5),
                (left + 6, bottom - h - 5),
            ]
            candidates = []
            for x, y in spots:
                rect = QRectF(
                    float(np.clip(x, 4.0, max(width - w - 4.0, 4.0))),
                    float(np.clip(y, 4.0, max(height - h - 4.0, 4.0))),
                    w,
                    h,
                )
                if y == above and notch_rect is not None and rect.intersects(notch_rect):
                    rect.moveBottom(notch_rect.top() - 1.0)
                candidates.append(rect)
            clear = [rect for rect in candidates if lines.free(rect)]
            rect = placer.place(clear) or placer.place(candidates)
            if rect is not None:
                labels.append(_Label(rect, text, QColor(outline.frame.color), 11, True))
        for rect in lines.reserved():
            placer.reserve(rect)
        return labels

    def _draw_mount(self, painter: QPainter, port: Viewport) -> None:
        vector = None
        altitude = None
        horizon = port.view.frame == ViewFrame.HORIZON
        if self.mount_position is not None:
            altitude = self.mount_position.altitude
        if horizon and self.mount_position is not None:
            vector = horizon_vectors(self.mount_position.altitude, self.mount_position.azimuth)
        elif self.mount_target is not None:
            target = self.mount_target
            vector = port.from_icrs(radec_vectors(target.ra_hours * 15.0, target.dec_degrees))
            if altitude is None:
                altitude = float(np.degrees(np.arcsin(port.to_horizon(vector)[0, 2])))
        elif self.mount_position is not None:
            h = horizon_vectors(self.mount_position.altitude, self.mount_position.azimuth)
            vector = h @ port.frame_to_horizon.T
        if vector is None or (not self.show_below and altitude is not None and altitude < 0):
            return
        xy, visible = port.screen(vector)
        if not visible[0]:
            return
        point = QPointF(*xy[0])
        draw_mount_marker(painter, point)
        painter.setFont(style.font(11, bold=True))
        draw_text(painter, point + QPointF(16, 18), "Mount now", QColor(style.MOUNT_RGB))

    @staticmethod
    def _hud_areas(port: Viewport) -> list[QRectF]:
        """Screen areas kept free of labels: HUD line, scale bar and compass."""
        return [
            QRectF(0, port.height - 28, min(430.0, port.width), 28),
            QRectF(port.width - 0.3 * port.width - 24, port.height - 34, 0.3 * port.width + 24, 34),
            QRectF(port.width - 100, 0, 100, 100),
        ]

    def _draw_hud(self, painter: QPainter, port: Viewport) -> None:
        field = field_diameter_deg(port.view, port.width, port.height)
        frame = "Horizon" if port.view.frame == ViewFrame.HORIZON else "Equatorial"
        text = (
            f"{frame} · {port.view.projection.value.capitalize()} · "
            f"{style.format_field(field)} field · {port.view.zoom:.1f}×"
        )
        painter.setFont(style.font(11))
        hud = QColor(style.LABEL_RGB["hud"])
        draw_text(painter, QPointF(12, port.height - 12), text, hud)
        # Scale bar, bottom right.
        px_per_deg = port.px_per_deg
        if field <= 140.0:
            length_deg = style.nice_scale_deg(0.22 * port.width / px_per_deg)
            if length_deg > 0:
                length = length_deg * px_per_deg
                right, base = port.width - 16, port.height - 16
                painter.setPen(QPen(QColor(*style.HALO_RGBA), 4))
                painter.drawLine(QPointF(right - length, base), QPointF(right, base))
                pen = QPen(hud, 1.5)
                painter.setPen(pen)
                painter.drawLine(QPointF(right - length, base), QPointF(right, base))
                for x in (right - length, right):
                    painter.drawLine(QPointF(x, base - 4), QPointF(x, base + 4))
                label = style.format_scale(length_deg)
                metrics = QFontMetricsF(painter.font())
                draw_text(
                    painter,
                    QPointF(right - length / 2 - metrics.horizontalAdvance(label) / 2, base - 7),
                    label,
                    hud,
                )
        # Compass at the view centre: celestial north and east directions on screen.
        centre = port.to_icrs(port.view.center_vector()[None, :])
        east, north = tangent_basis(centre)
        directions = port.offset_direction(np.vstack((centre, centre)), np.vstack((north, east)))
        if np.all(np.isfinite(directions)):
            origin = QPointF(port.width - 52, 52)
            draw_compass(painter, origin, QPointF(*directions[0]), QPointF(*directions[1]))


# --- Module helpers ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class _Grid:
    lat_step_deg: float
    lon_step_deg: float
    lines: list[tuple[bool, float, NDArray]]  # (is meridian, lon or lat value, grid vectors)


def _graticule(
    centre: NDArray, reach_deg: float, field_deg: float, equatorial: bool, above_horizon_only: bool
) -> _Grid:
    """Grid lines covering a view of angular radius ``reach_deg`` around ``centre`` (grid frame).

    Meridians run south→north so their first point is the low (horizon) end; the alt/az grid
    stops meridians one step short of the zenith and omits the horizon circle itself.
    """
    lon_c, lat_c = (float(v[0]) for v in _lon_lat(centre[None, :]))
    pole_visible = abs(lat_c) + reach_deg >= 89.0
    lat_step = style.grid_step(field_deg, style.LATITUDE_STEPS_DEG)
    if equatorial:
        lon_step = style.ra_grid_step_deg(field_deg, lat_c, pole_visible)
    elif pole_visible:
        lon_step = 15.0 if field_deg < 60 else 30.0
    else:
        cos_lat = max(cos(radians(lat_c)), 0.05)
        lon_step = style.grid_step(field_deg / cos_lat, style.AZIMUTH_STEPS_DEG)
    lat_lo, lat_hi = max(-90.0, lat_c - reach_deg), min(90.0, lat_c + reach_deg)
    whole_circle = pole_visible or reach_deg >= 90.0
    if whole_circle:
        lon_lo, lon_hi = lon_c - 180.0, lon_c + 180.0
        lons = np.arange(0.0, 360.0 - 1e-9, lon_step)
    else:
        ratio = sin(radians(reach_deg)) / max(cos(radians(lat_c)), 1e-9)
        half = degrees(np.arcsin(min(1.0, ratio)))
        lon_lo, lon_hi = lon_c - half - lon_step, lon_c + half + lon_step
        lons = np.arange(np.ceil(lon_lo / lon_step) * lon_step, lon_hi + 1e-9, lon_step)
    sample = max(min(reach_deg / 60.0, 1.0), 1e-6)
    lines: list[tuple[bool, float, NDArray]] = []
    bottom = max(lat_lo, 0.0) if above_horizon_only else lat_lo
    top = lat_hi if equatorial else min(lat_hi, 90.0 - lat_step)
    if top > bottom:
        count = int(np.clip((top - bottom) / sample, 2, 2000))
        lats = np.linspace(bottom, top, count)
        for lon in lons:
            lines.append((True, float(lon), radec_vectors(np.full(count, lon), lats)))
    for lat in np.arange(np.ceil(lat_lo / lat_step) * lat_step, lat_hi + 1e-9, lat_step):
        if abs(lat) >= 90.0 - 1e-9 or (not equatorial and abs(lat) < 1e-9):
            continue
        count = int(np.clip((lon_hi - lon_lo) * max(cos(radians(lat)), 0.02) / sample, 8, 3000))
        lon_values = np.linspace(lon_lo, lon_hi, count)
        lines.append((False, float(lat), radec_vectors(lon_values, np.full(count, lat))))
    return _Grid(lat_step, lon_step, lines)


def _raster_vectors(port: Viewport, columns: int, rows: int) -> tuple[NDArray, NDArray]:
    """Frame unit vectors (float32, rows × columns cell centres) and a validity mask.

    A float32 version of :func:`aio_astro.sky.projection.unproject` for the background raster.
    """
    radius = np.float32(port.radius_px * port.view.zoom)
    xs = (np.arange(columns, dtype=np.float32) + 0.5) * (port.width / columns) - port.width / 2
    ys = (np.arange(rows, dtype=np.float32) + 0.5) * (port.height / rows) - port.height / 2
    px, py = np.meshgrid(-xs / radius, -ys / radius)
    px, py = px.ravel(), py.ravel()
    r = np.hypot(px, py)
    if port.view.projection == Projection.EQUIDISTANT:
        theta = r * np.float32(pi / 2)
        valid = theta <= np.float32(pi)
    else:
        theta = 2 * np.arctan(r)
        valid = np.ones(len(r), dtype=bool)
    safe = np.where(r > 0, r, np.float32(1.0))
    sin_t = np.sin(theta) / safe
    c, e, n = (axis.astype(np.float32) for axis in basis(port.view))
    vectors = np.cos(theta)[:, None] * c + (sin_t * px)[:, None] * e + (sin_t * py)[:, None] * n
    vectors[~valid] = (0.0, 0.0, 1.0)
    return vectors, valid


def _outline_span_px(outline: FovOutline) -> float:
    """Longest screen extent of a frame outline in pixels."""
    points = np.concatenate(outline.pieces)
    return float(np.ptp(points, axis=0).max())


def _polyline_rects(
    points: NDArray, width: float, height: float, step_px: float = 24.0, pad_px: float = 2.0
) -> list[QRectF]:
    """Small on-screen boxes (at most ``step_px`` long) covering a polyline, so labels can
    be kept off the line whatever its orientation."""
    if len(points) < 2:
        return []
    lengths = np.hypot(*np.diff(points, axis=0).T)
    pieces = np.maximum(np.ceil(lengths / step_px).astype(int), 1)
    starts = np.repeat(points[:-1], pieces, axis=0)
    deltas = np.repeat(np.diff(points, axis=0) / pieces[:, None], pieces, axis=0)
    fraction = np.concatenate([np.arange(n) for n in pieces])[:, None]
    a = starts + deltas * fraction
    b = a + deltas
    low = np.minimum(a, b) - pad_px
    high = np.maximum(a, b) + pad_px
    onscreen = (high[:, 0] >= 0) & (high[:, 1] >= 0) & (low[:, 0] <= width) & (low[:, 1] <= height)
    return [
        QRectF(float(x0), float(y0), float(x1 - x0), float(y1 - y0))
        for (x0, y0), (x1, y1) in zip(low[onscreen], high[onscreen], strict=True)
    ]


def fov_marker_rect(outline: FovOutline) -> QRectF | None:
    """Minimum-size marker box around a frame drawn under ``FOV_MARKER_MIN_PX``, else None.

    The box keeps the frame's aspect (long side ``FOV_MARKER_MIN_PX``) and is centred on the
    frame anchor, so a ticked frame stays visible at whole-sky zoom.
    """
    if outline.anchor_px is None:
        return None
    if outline.pieces and _outline_span_px(outline) >= FOV_MARKER_MIN_PX:
        return None
    train = outline.frame.train
    width, height = train.fov_width_deg, train.fov_height_deg
    scale = FOV_MARKER_MIN_PX / max(width, height, 1e-12)
    w, h = max(width * scale, 6.0), max(height * scale, 6.0)
    x, y = (float(value) for value in outline.anchor_px)
    return QRectF(x - w / 2, y - h / 2, w, h)


def fov_marker_text(train: OpticalTrain) -> str:
    """Short marker label: the train name, shortened to ``FOV_MARKER_NAME_CHARS``."""
    name = train.name
    if len(name) <= FOV_MARKER_NAME_CHARS:
        return name
    return name[: FOV_MARKER_NAME_CHARS - 1].rstrip() + "…"


def _fov_notch(outline: FovOutline) -> NDArray | None:
    """Triangle (3, 2) on the midpoint of the frame's +height edge, pointing outwards.

    The first outline edge is the top (+height) edge, so the notch shows which way is "up" on
    the sensor. None when the frame is too small on screen or its top edge is cut off.
    """
    if not outline.pieces or _outline_span_px(outline) < FOV_LABEL_MIN_PX:
        return None
    top = outline.pieces[0]
    if len(top) <= FOV_EDGE_SAMPLES:
        return None
    mid = top[FOV_EDGE_SAMPLES // 2]
    outward = mid - np.concatenate(outline.pieces).mean(axis=0)
    outward = outward / max(hypot(*outward), 1e-9)
    side = np.array([-outward[1], outward[0]]) * 4.5
    return np.array([mid + side, mid + outward * 7.0, mid - side])


def _image(rgb: NDArray, alpha: NDArray, columns: int, rows: int) -> QImage:
    data = np.empty((rows, columns, 4), dtype=np.uint8)
    data[..., :3] = np.clip(rgb, 0, 255).reshape(rows, columns, 3)
    data[..., 3] = np.clip(alpha, 0, 255).reshape(rows, columns)
    image = QImage(data.data, columns, rows, columns * 4, QImage.Format.Format_RGBA8888)
    return image.copy()


def _lon_lat(vectors: NDArray) -> tuple[NDArray, NDArray]:
    lon = np.degrees(np.arctan2(vectors[:, 1], vectors[:, 0]))
    lat = np.degrees(np.arctan2(vectors[:, 2], np.hypot(vectors[:, 0], vectors[:, 1])))
    return lon, lat


def _body_vectors(bodies: tuple[BodyPosition, ...], horizon: bool) -> NDArray:
    if horizon:
        return horizon_vectors([b.altitude_deg for b in bodies], [b.azimuth_deg for b in bodies])
    return radec_vectors([b.ra_deg for b in bodies], [b.dec_deg for b in bodies])


AU_KM = 149_597_870.7  # IAU 2012 Resolution B2


def distance_text(distance_km: float) -> str:
    """``152.3 AU`` beyond 0.1 AU, else ``1,523,000 km``."""
    if distance_km >= 0.1 * AU_KM:
        return f"{distance_km / AU_KM:,.2f} AU"
    return f"{distance_km:,.0f} km"


def light_time_text(seconds: float) -> str:
    """``23 h 41 m``, ``8 m 20 s`` or ``5.1 s``."""
    if seconds >= 3600:
        hours, rest = divmod(round(seconds / 60), 60)
        return f"{hours} h {rest:02d} m"
    if seconds >= 60:
        minutes, rest = divmod(round(seconds), 60)
        return f"{minutes} m {rest:02d} s"
    return f"{seconds:.1f} s"


def _radec_text(ra_deg: float, dec_deg: float) -> str:
    ra_s = round((ra_deg % 360.0) / 15.0 * 3600.0 * 10) / 10 % 86400
    hours, rest = divmod(ra_s, 3600)
    minutes, seconds = divmod(rest, 60)
    sign = "−" if dec_deg < 0 else "+"
    dec_s = round(abs(dec_deg) * 3600.0)
    d, rest = divmod(dec_s, 3600)
    m, s = divmod(rest, 60)
    return (
        f"RA {int(hours):02d}h{int(minutes):02d}m{seconds:04.1f}s · Dec {sign}{d}°{m:02d}′{s:02d}″"
    )


_GREEK = {
    "Alp": "α", "Bet": "β", "Gam": "γ", "Del": "δ", "Eps": "ε", "Zet": "ζ", "Eta": "η",
    "The": "θ", "Iot": "ι", "Kap": "κ", "Lam": "λ", "Mu": "μ", "Nu": "ν", "Xi": "ξ",
    "Omi": "ο", "Pi": "π", "Rho": "ρ", "Sig": "σ", "Tau": "τ", "Ups": "υ", "Phi": "φ",
    "Chi": "χ", "Psi": "ψ", "Ome": "ω",
}  # fmt: skip
_SUPERSCRIPT = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_DESIGNATION = re.compile(r"^(\d+)?([A-Z][a-z]{1,2})?(\d)?\s+([A-Z][A-Za-z]{2})$")


def star_label(name: str) -> tuple[str, int]:
    """Display form and rank of a star name: 0 proper name, 1 Bayer/Flamsteed, 2 catalogue.

    HYG designations such as ``35Nu And``, ``41The1Ori`` or ``81Pi 2Cyg`` become ``ν And``,
    ``θ¹ Ori`` and ``π² Cyg``.
    """
    compact = " ".join(name.split())
    if compact.startswith(_CATALOG_NAME_PREFIXES):
        return compact, 2
    # HYG pads two-letter Greek abbreviations before the index: "81Pi 2Cyg", "Nu 1Col".
    joined = re.sub(r"^(\d*[A-Z][a-z]{1,2}) (\d)(?=[A-Z])", r"\1\2", compact)
    match = _DESIGNATION.match(joined) or _DESIGNATION.match(
        re.sub(r"^(\d*[A-Z][a-z]{1,2}\d?)([A-Z][A-Za-z]{2})$", r"\1 \2", joined)
    )
    if match is None:
        return compact, 0
    flamsteed, letter, index, constellation = match.groups()
    if letter in _GREEK:
        return f"{_GREEK[letter]}{(index or '').translate(_SUPERSCRIPT)} {constellation}", 1
    if flamsteed and not letter:
        return f"{flamsteed} {constellation}", 1
    return compact, 0


def _label_text(
    obj: CatalogObject, star: bool, magnitude: float, star_cut: float, dso_cut: float, zoom: float
) -> tuple[str, int]:
    """Label text and rank (0 primary, 1 secondary, 2 muted), or "" when not labelled yet."""
    if star:
        text, rank = star_label(obj.target.name)
        cut = (star_cut, star_cut - 1.5, star_cut - 4.5)[rank]
        return (text, rank) if magnitude <= cut else ("", rank)
    parts = obj.target.name.split(" · ")
    messier = parts[0][:1] == "M" and parts[0][1:2].isdigit()
    if not messier and magnitude > dso_cut:
        return "", 0
    text = parts[0]
    if zoom >= 6 and len(parts) > 1 and not any(ch.isdigit() for ch in parts[-1]):
        text = f"{parts[0]} {parts[-1]}"
    return text, 0


def _label_anchor(
    xy: NDArray,
    inside: NDArray,
    visible: NDArray,
    prefer: tuple[str, ...],
    width: float,
    height: float,
    inset: float,
) -> tuple[NDArray, str] | None:
    """Where a grid line's label goes, by preference: a screen-edge crossing ("bottom", "top",
    "left", "right"), the line's own first point ("start", e.g. an azimuth line's horizon end)
    or another exit such as the horizon ("other"); else its lowest on-screen point."""
    if not inside.any():
        return None
    candidates: list[tuple[NDArray, str]] = []
    if inside[0]:
        candidates.append((xy[0], "start"))
    for i in np.flatnonzero(inside[:-1] != inside[1:]):
        inner, outer = (i, i + 1) if inside[i] else (i + 1, i)
        edge = "other"
        if visible[outer]:
            ox, oy = xy[outer]
            if oy > height - inset:
                edge = "bottom"
            elif oy < inset:
                edge = "top"
            elif ox < inset:
                edge = "left"
            elif ox > width - inset:
                edge = "right"
        candidates.append((xy[inner], edge))
    for wanted in prefer:
        matches = [point for point, edge in candidates if edge == wanted]
        if matches:
            return max(matches, key=lambda point: point[1]), wanted
    rows = np.flatnonzero(inside)
    return xy[rows[np.argmax(xy[rows, 1])]], "other"


def _edge_label(
    anchor: tuple[NDArray, str], text: str, color: QColor, width: float, height: float, inset: float
) -> _Label:
    point, edge = anchor
    metrics = QFontMetricsF(style.font(10))
    w = metrics.horizontalAdvance(text) + 4
    h = 13.0
    x, y = float(point[0]), float(point[1])
    if edge == "bottom":
        rect = QRectF(x - w / 2, height - inset - h - 2, w, h)
    elif edge == "top":
        rect = QRectF(x - w / 2, inset + 2, w, h)
    elif edge == "left":
        rect = QRectF(inset + 2, y - h / 2, w, h)
    elif edge == "right":
        rect = QRectF(width - inset - w - 2, y - h / 2, w, h)
    elif edge == "start":
        rect = QRectF(x - w / 2, y - h - 3, w, h)
    else:
        rect = QRectF(x + 3, y - h - 1, w, h)
    rect.moveLeft(min(max(rect.left(), inset), width - inset - w))
    rect.moveTop(min(max(rect.top(), inset), height - inset - h))
    return _Label(rect, text, color, 10)
