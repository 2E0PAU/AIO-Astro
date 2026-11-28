"""Sky-facing azimuthal chart projections and view navigation (numpy only).

Conventions (shared by the scene, renderer and planner):

* Unit vectors are float64 arrays of shape ``(N, 3)``.
* Equatorial frame: ICRS axes, ``v = (cos δ cos α, cos δ sin α, sin δ)`` with α = RA in degrees.
* Horizon frame: frame longitude is minus the azimuth (azimuth from north through east), so
  ``v = (cos h cos A, −cos h sin A, sin h)``. Both frames then share one sky-facing chart
  formula: east is drawn to the LEFT and the frame pole (north / zenith) is UP.
* A view is centred on frame longitude λ and latitude φ with the tangent basis
  ``c = (cos φ cos λ, cos φ sin λ, sin φ)``, ``e = (−sin λ, cos λ, 0)`` and
  ``n = (−sin φ cos λ, −sin φ sin λ, cos φ)``. For a direction ``v`` at angle θ from ``c`` and
  tangent direction ``d = (v·e, v·n) / |(v·e, v·n)|`` the plane radius is ``θ / (π/2)``
  (equidistant) or ``tan(θ/2)`` (stereographic); both are 1 at θ = 90°.
* Plane coordinates include the zoom: ``x = −zoom·r·d_u`` (east left) and ``y = −zoom·r·d_w``
  (pole up, because Qt's y axis points down). Screen pixels are
  ``(width/2, height/2) + (x, y)·base_radius`` with ``base_radius = min(width, height)/2 − 30``.

The default :class:`ViewState` (horizon frame, equidistant, azimuth 180°, altitude 90°, zoom 1)
reproduces the zenith-centred 0.7.0 chart mapping of :func:`aio_astro.sky.coordinates.project`
exactly.
"""

from dataclasses import dataclass, replace
from enum import StrEnum
from math import asin, atan2, cos, degrees, hypot, isfinite, pi, radians, sin

import numpy as np
from numpy.typing import ArrayLike, NDArray

MIN_ZOOM = 0.5
MAX_ZOOM = 60000.0  # ~15″ across: resolved planetary discs fill the chart
CHART_MARGIN_PX = 30.0
EQUIDISTANT_VISIBLE_DEG = 179.9
STEREOGRAPHIC_VISIBLE_DEG = 160.0
_POLE_TOLERANCE = 1e-12


class ViewFrame(StrEnum):
    HORIZON = "horizon"
    EQUATORIAL = "equatorial"


class Projection(StrEnum):
    STEREOGRAPHIC = "stereographic"
    EQUIDISTANT = "equidistant"


def _unit_vectors(lon_deg: ArrayLike, lat_deg: ArrayLike) -> NDArray[np.float64]:
    lon = np.radians(np.atleast_1d(np.asarray(lon_deg, dtype=np.float64)))
    lat = np.radians(np.atleast_1d(np.asarray(lat_deg, dtype=np.float64)))
    lon, lat = np.broadcast_arrays(lon, lat)
    cos_lat = np.cos(lat)
    return np.column_stack((cos_lat * np.cos(lon), cos_lat * np.sin(lon), np.sin(lat)))


def _lon_lat(vectors: ArrayLike) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    v = np.atleast_2d(np.asarray(vectors, dtype=np.float64))
    lon = np.degrees(np.arctan2(v[:, 1], v[:, 0]))
    lat = np.degrees(np.arctan2(v[:, 2], np.hypot(v[:, 0], v[:, 1])))
    return lon, lat


def radec_vectors(ra_deg: ArrayLike, dec_deg: ArrayLike) -> NDArray[np.float64]:
    """ICRS-axes unit vectors (N, 3) from right ascension and declination in degrees."""
    return _unit_vectors(ra_deg, dec_deg)


def radec(vectors: ArrayLike) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Right ascension in [0, 360) and declination in degrees from equatorial vectors."""
    lon, lat = _lon_lat(vectors)
    return np.mod(lon, 360.0) % 360.0, lat


def horizon_vectors(alt_deg: ArrayLike, az_deg: ArrayLike) -> NDArray[np.float64]:
    """Horizon-frame unit vectors (N, 3); frame longitude is minus the azimuth."""
    return _unit_vectors(-np.asarray(az_deg, dtype=np.float64), alt_deg)


def altaz(vectors: ArrayLike) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Altitude and azimuth in [0, 360) degrees from horizon-frame vectors."""
    lon, lat = _lon_lat(vectors)
    return lat, np.mod(-lon, 360.0) % 360.0


def _to_frame_lon(frame: ViewFrame, center_lon_deg: float) -> float:
    return -center_lon_deg if frame == ViewFrame.HORIZON else center_lon_deg


def _from_frame_lon(frame: ViewFrame, lon_deg: float) -> float:
    return -lon_deg if frame == ViewFrame.HORIZON else lon_deg


@dataclass(frozen=True, slots=True)
class ViewState:
    """Chart centre (azimuth/altitude or RA/Dec degrees), projection and zoom."""

    frame: ViewFrame = ViewFrame.HORIZON
    projection: Projection = Projection.EQUIDISTANT
    center_lon_deg: float = 180.0
    center_lat_deg: float = 90.0
    zoom: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "frame", ViewFrame(self.frame))
        object.__setattr__(self, "projection", Projection(self.projection))
        values = (self.center_lon_deg, self.center_lat_deg, self.zoom)
        if not all(isfinite(value) for value in values):
            raise ValueError("View centre and zoom must be finite")
        if not -90.0 <= self.center_lat_deg <= 90.0:
            raise ValueError("View centre latitude must be in [-90, 90] degrees")
        if not MIN_ZOOM <= self.zoom <= MAX_ZOOM:
            raise ValueError(f"Zoom must be in [{MIN_ZOOM:g}, {MAX_ZOOM:g}]")
        lon = float(self.center_lon_deg) % 360.0
        object.__setattr__(self, "center_lon_deg", 0.0 if lon == 360.0 else lon)
        object.__setattr__(self, "center_lat_deg", float(self.center_lat_deg))
        object.__setattr__(self, "zoom", float(self.zoom))

    @property
    def frame_lon_deg(self) -> float:
        """Centre longitude in the frame convention (minus azimuth for the horizon frame)."""
        return _to_frame_lon(self.frame, self.center_lon_deg)

    def center_vector(self) -> NDArray[np.float64]:
        """Unit vector (3,) of the view centre in frame coordinates."""
        return _unit_vectors(self.frame_lon_deg, self.center_lat_deg)[0]


def clamp_zoom(zoom: float) -> float:
    """Limit a zoom factor to the supported range."""
    return min(MAX_ZOOM, max(MIN_ZOOM, float(zoom)))


def basis(view: ViewState) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
    """Tangent basis (centre c, east e, pole-ward n) of the view, each shape (3,)."""
    return _basis(view.frame_lon_deg, view.center_lat_deg)


def _basis(
    frame_lon_deg: float, lat_deg: float
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
    lam, phi = radians(frame_lon_deg), radians(lat_deg)
    c = np.array([cos(phi) * cos(lam), cos(phi) * sin(lam), sin(phi)])
    e = np.array([-sin(lam), cos(lam), 0.0])
    n = np.array([-sin(phi) * cos(lam), -sin(phi) * sin(lam), cos(phi)])
    return c, e, n


def _radius(theta_rad: NDArray[np.float64], projection: Projection) -> NDArray[np.float64]:
    if projection == Projection.EQUIDISTANT:
        return theta_rad / (pi / 2)
    return np.tan(theta_rad / 2)


def _theta(radius: NDArray[np.float64], projection: Projection) -> NDArray[np.float64]:
    if projection == Projection.EQUIDISTANT:
        return radius * (pi / 2)
    return 2 * np.arctan(radius)


def _visible_limit_rad(projection: Projection) -> float:
    if projection == Projection.EQUIDISTANT:
        return radians(EQUIDISTANT_VISIBLE_DEG)
    return radians(STEREOGRAPHIC_VISIBLE_DEG)


def project(vectors: ArrayLike, view: ViewState) -> tuple[NDArray[np.float64], NDArray[np.bool_]]:
    """Plane coordinates (N, 2) including zoom, and a mask of drawable directions."""
    v = np.atleast_2d(np.asarray(vectors, dtype=np.float64))
    c, e, n = basis(view)
    along = v @ c
    u, w = v @ e, v @ n
    rho = np.hypot(u, w)
    theta = np.arctan2(rho, along)
    radius = _radius(theta, view.projection)
    with np.errstate(invalid="ignore", divide="ignore"):
        scale = np.where(rho > 0, view.zoom * radius / np.where(rho > 0, rho, 1.0), 0.0)
    xy = np.column_stack((-scale * u, -scale * w))
    visible = (theta < _visible_limit_rad(view.projection)) & np.all(np.isfinite(xy), axis=1)
    return xy, visible


def unproject(xy: ArrayLike, view: ViewState) -> tuple[NDArray[np.float64], NDArray[np.bool_]]:
    """Frame unit vectors (N, 3) for plane coordinates, and a mask of valid points.

    Equidistant points are valid inside plane radius ``2·zoom`` (θ ≤ 180°); every finite
    stereographic point is valid. Rows of invalid points are NaN.
    """
    p = np.atleast_2d(np.asarray(xy, dtype=np.float64))
    c, e, n = basis(view)
    px, py = -p[:, 0] / view.zoom, -p[:, 1] / view.zoom
    radius = np.hypot(px, py)
    theta = _theta(radius, view.projection)
    with np.errstate(invalid="ignore", divide="ignore"):
        safe = np.where(radius > 0, radius, 1.0)
        du, dw = np.where(radius > 0, px / safe, 0.0), np.where(radius > 0, py / safe, 0.0)
    sin_t = np.sin(theta)
    vectors = np.cos(theta)[:, None] * c + (sin_t * du)[:, None] * e + (sin_t * dw)[:, None] * n
    valid = np.all(np.isfinite(vectors), axis=1)
    if view.projection == Projection.EQUIDISTANT:
        valid &= theta <= pi
    vectors[~valid] = np.nan
    return vectors, valid


def _place(
    sky: NDArray[np.float64], anchor_xy: tuple[float, float], view: ViewState, zoom: float
) -> tuple[float, float, bool] | None:
    """Frame centre (λ, φ degrees) placing ``sky`` at ``anchor_xy`` in a pole-up view.

    Returns ``None`` when the anchor lies outside the projection. ``exact`` is ``False`` when the
    pole-up constraint makes the placement unreachable; the centre is then the closest
    attainable one (the right bearing, clamped latitude).

    Solves the spherical triangle (pole, centre, sky point) for the pole-up view: the sky point
    lies at angle θ from the centre with plane bearing given by the anchor direction.
    """
    ax, ay = float(anchor_xy[0]), float(anchor_xy[1])
    plane_radius = hypot(ax, ay) / zoom
    theta = float(_theta(np.array(plane_radius), view.projection))
    if not isfinite(theta) or theta > pi:
        return None
    sky_lon, sky_lat = (float(value[0]) for value in _lon_lat(sky))
    at_pole = hypot(float(sky[0]), float(sky[1])) <= _POLE_TOLERANCE
    if plane_radius == 0.0:
        return (view.frame_lon_deg if at_pole else sky_lon), sky_lat, True
    du, dw = -ax / (plane_radius * zoom), -ay / (plane_radius * zoom)
    # z-component of the sky point: sin φ_s = cos θ sin φ + sin θ d_w cos φ.
    a, b = cos(theta), sin(theta) * dw
    amplitude, offset = hypot(a, b), atan2(b, a)
    ratio = sin(radians(sky_lat)) / amplitude
    attainable = abs(ratio) <= 1.0 + 1e-9
    base = asin(max(-1.0, min(1.0, ratio)))
    old = np.stack(basis(view))
    st = sin(theta)
    best: tuple[float, float, float, bool] | None = None
    for value in (base - offset, pi - base - offset):
        value = (value + pi) % (2 * pi) - pi
        exact = attainable and abs(value) <= pi / 2 + 1e-9
        phi = max(-pi / 2, min(pi / 2, value))
        # Longitude: place the sky point for a centre at λ = 0, then rotate about the pole.
        x0 = a * cos(phi) - st * dw * sin(phi)
        y0 = st * du
        if at_pole or hypot(x0, y0) <= _POLE_TOLERANCE:
            lam = view.frame_lon_deg
        else:
            lam = sky_lon - degrees(atan2(y0, x0))
        # Prefer exact placements, then the least rotation of the chart (no flips).
        alignment = float(np.sum(old * np.stack(_basis(lam, degrees(phi)))))
        key = (exact, alignment)
        if best is None or key > (best[3], best[2]):
            best = (lam, degrees(phi), alignment, exact)
    assert best is not None
    return best[0], best[1], best[3]


def _with_center(view: ViewState, frame_lon_deg: float, lat_deg: float, zoom: float) -> ViewState:
    return replace(
        view,
        center_lon_deg=_from_frame_lon(view.frame, frame_lon_deg) % 360.0,
        center_lat_deg=max(-90.0, min(90.0, lat_deg)),
        zoom=zoom,
    )


def angle_per_plane_unit_rad(view: ViewState) -> float:
    """Angular change at the view centre per unit plane coordinate, in radians."""
    slope = pi / 2 if view.projection == Projection.EQUIDISTANT else 2.0
    return slope / view.zoom


def _grab(
    view: ViewState, anchor_xy: tuple[float, float], dx: float, dy: float
) -> tuple[float, float] | None:
    """Exact frame centre moving the sky point under ``anchor_xy`` by (dx, dy), if attainable."""
    vectors, valid = unproject([anchor_xy], view)
    if not valid[0]:
        return None
    sky = vectors[0]
    if hypot(float(sky[0]), float(sky[1])) > _POLE_TOLERANCE:
        placed = _place(sky, (anchor_xy[0] + dx, anchor_xy[1] + dy), view, view.zoom)
        return None if placed is None or not placed[2] else (placed[0], placed[1])
    # The grabbed point is the pole: horizontal motion spins the chart about it.
    spin = float(np.sign(sky[2])) * degrees(dx * angle_per_plane_unit_rad(view))
    placed = _place(sky, (anchor_xy[0], anchor_xy[1] + dy), view, view.zoom)
    if placed is None or not placed[2]:
        return view.frame_lon_deg + spin, view.center_lat_deg
    return placed[0] + spin, placed[1]


def pan(
    view: ViewState, dx: float, dy: float, anchor_xy: tuple[float, float] = (0.0, 0.0)
) -> ViewState:
    """Drag the sky by a plane-coordinate delta so it follows the cursor ("grab").

    The sky point under ``anchor_xy`` (the drag start; default the view centre) moves to
    ``anchor_xy + (dx, dy)``. When the pole-up chart cannot place that point exactly, the view
    centre is dragged instead; a drag that would carry the centre over the frame pole clamps
    the latitude to ±90° and keeps the longitude. Grabbing the pole itself turns horizontal
    motion into a spin about it, so a centre-anchored drag still works at the zenith.
    """
    if not (isfinite(dx) and isfinite(dy)):
        raise ValueError("Pan delta must be finite")
    if dx == 0.0 and dy == 0.0:
        return view
    anchors = [(float(anchor_xy[0]), float(anchor_xy[1]))]
    if anchors[0] != (0.0, 0.0):
        anchors.append((0.0, 0.0))
    for anchor in anchors:
        result = _grab(view, anchor, dx, dy)
        if result is not None:
            return _with_center(view, result[0], result[1], view.zoom)
    # Dragging down pulls the upper (north/zenith) pole towards the centre; stop on it.
    towards_north = view.center_lat_deg >= 0.0 if dy == 0.0 else dy > 0.0
    return _with_center(view, view.frame_lon_deg, 90.0 if towards_north else -90.0, view.zoom)


def zoom_about(view: ViewState, factor: float, anchor_xy: tuple[float, float]) -> ViewState:
    """Zoom by ``factor`` (clamped) keeping the sky point under ``anchor_xy`` fixed.

    Close to the frame pole a zoom-out can make that exact placement impossible for a pole-up
    chart; whichever of the nearest attainable centre or the unchanged centre keeps the
    anchored point closer to the cursor is then used.
    """
    if not isfinite(factor) or factor <= 0:
        raise ValueError("Zoom factor must be positive and finite")
    zoom = clamp_zoom(view.zoom * factor)
    if zoom == view.zoom:
        return view
    plain = replace(view, zoom=zoom)
    vectors, valid = unproject([anchor_xy], view)
    if not valid[0]:
        return plain
    placed = _place(vectors[0], anchor_xy, view, zoom)
    if placed is None:
        return plain
    moved = _with_center(view, placed[0], placed[1], zoom)
    if placed[2]:
        return moved
    target = np.asarray(anchor_xy, dtype=np.float64)

    def miss(candidate: ViewState) -> float:
        xy, visible = project(vectors, candidate)
        return float(np.hypot(*(xy[0] - target))) if visible[0] else float("inf")

    return moved if miss(moved) <= miss(plain) else plain


def center_on(view: ViewState, vector: ArrayLike, zoom: float | None = None) -> ViewState:
    """Centre the view on a frame vector (3,), optionally with a new (clamped) zoom.

    At the frame pole the current longitude is kept so the chart does not rotate.
    """
    v = np.asarray(vector, dtype=np.float64).reshape(3)
    norm = float(np.linalg.norm(v))
    if not isfinite(norm) or norm == 0.0:
        raise ValueError("Cannot centre on a zero or non-finite vector")
    v = v / norm
    lon, lat = (float(value[0]) for value in _lon_lat(v))
    if hypot(float(v[0]), float(v[1])) <= _POLE_TOLERANCE:
        lon = view.frame_lon_deg
    return _with_center(view, lon, lat, view.zoom if zoom is None else clamp_zoom(zoom))


def base_radius_px(width_px: float, height_px: float) -> float:
    """Pixels per unit plane coordinate for a chart of the given size (at least 1 px)."""
    return max(min(width_px, height_px) / 2 - CHART_MARGIN_PX, 1.0)


def plane_to_screen(xy: ArrayLike, width_px: float, height_px: float) -> NDArray[np.float64]:
    """Screen pixel positions (N, 2) of plane coordinates."""
    p = np.atleast_2d(np.asarray(xy, dtype=np.float64))
    return p * base_radius_px(width_px, height_px) + (width_px / 2, height_px / 2)


def screen_to_plane(points_px: ArrayLike, width_px: float, height_px: float) -> NDArray[np.float64]:
    """Plane coordinates (N, 2) of screen pixel positions."""
    p = np.atleast_2d(np.asarray(points_px, dtype=np.float64))
    return (p - (width_px / 2, height_px / 2)) / base_radius_px(width_px, height_px)


def field_diameter_deg(view: ViewState, width_px: float, height_px: float) -> float:
    """Angular size in degrees across the short side of the chart (at most 360°)."""
    half = (min(width_px, height_px) / 2) / base_radius_px(width_px, height_px)
    theta = float(_theta(np.array(half / view.zoom), view.projection))
    return min(360.0, 2 * degrees(theta))


def plane_scale_px_per_deg(view: ViewState, base_radius: float) -> float:
    """Screen pixels per degree at the view centre, for scale bars and FOV frames."""
    return base_radius * radians(1.0) / angle_per_plane_unit_rad(view)


def parallactic_angle_deg(
    ha_deg: ArrayLike, dec_deg: ArrayLike, latitude_deg: ArrayLike
) -> NDArray[np.float64]:
    """Parallactic angle q = atan2(sin H, tan φ cos δ − sin δ cos H) in degrees.

    Positive west of the meridian; it is the position angle (east of north) of the zenith.
    """
    h = np.radians(np.asarray(ha_deg, dtype=np.float64))
    d = np.radians(np.asarray(dec_deg, dtype=np.float64))
    phi = np.radians(np.asarray(latitude_deg, dtype=np.float64))
    q = np.arctan2(np.sin(h), np.tan(phi) * np.cos(d) - np.sin(d) * np.cos(h))
    return np.degrees(q)
