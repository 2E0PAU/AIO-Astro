"""Colours, sizes and level-of-detail rules of the sky atlas.

Everything here is presentation policy: how bright a star disc is drawn, which colour a layer
uses, how many grid lines a field gets and which objects appear at a given zoom. No value in
this module is astronomical data; the renderer combines these rules with the scene's measured
positions, magnitudes and sizes. Numeric helpers are vectorised with numpy.
"""

from dataclasses import dataclass
from math import log2

import numpy as np
from numpy.typing import ArrayLike, NDArray
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPen

# --- Sky, ground and Milky Way ------------------------------------------------------------

# Sky colour (RGB) against the Sun's geometric altitude in degrees: night navy through the
# astronomical, nautical and civil twilight blues to a muted daytime blue that keeps white
# stars and labels legible.
SKY_KEYS_DEG = np.array([-90.0, -18.0, -12.0, -6.0, 0.0, 8.0, 90.0])
SKY_KEYS_RGB = np.array(
    [
        (5, 9, 18),
        (5, 9, 18),
        (9, 17, 34),
        (20, 37, 68),
        (44, 72, 116),
        (56, 98, 152),
        (62, 112, 170),
    ],
    dtype=np.float64,
)
OUTSIDE_RGB = (3, 5, 9)
"""Beyond the edge of the projection (equidistant charts past the antipode)."""

HORIZON_GLOW_RGB = np.array((18.0, 24.0, 34.0))
"""Added near the horizon at night (skyglow), fading out about 25° up."""
HORIZON_GLOW_SCALE_DEG = 11.0

MILKY_WAY_RGB = np.array((82.0, 94.0, 118.0))
"""Peak Milky Way glow (soft blue-grey) added to a night sky."""
MILKY_WAY_LEVELS = np.array([0.0, 0.14, 0.3, 0.5, 0.74, 1.0], dtype=np.float32)
"""Relative glow of the five attributed texture levels (level 0 is no glow)."""
MILKY_WAY_BLUR_PX = 1.4
"""Gaussian blur (texture pixels, 0.25° each) that turns the level map into a smooth glow."""

GROUND_TOP_RGB = np.array((30.0, 36.0, 30.0))
GROUND_BOTTOM_RGB = np.array((11.0, 14.0, 12.0))
GROUND_DAY_RGB = np.array((52.0, 60.0, 46.0))
GROUND_ALPHA = 246
GROUND_BELOW_ALPHA = 70
"""Ground tint used when objects below the horizon are shown."""
RASTER_SHORT_SIDE_PX = 270
"""Short side of the inverse-projected sky/ground raster, upscaled smoothly when drawn."""


def sky_rgb(sun_altitude_deg: float) -> NDArray[np.float64]:
    """Background sky colour (RGB floats 0–255) for a solar altitude in degrees."""
    alt = float(np.clip(sun_altitude_deg, -90.0, 90.0))
    return np.array([np.interp(alt, SKY_KEYS_DEG, SKY_KEYS_RGB[:, i]) for i in range(3)])


def night_fraction(sun_altitude_deg: float) -> float:
    """1 in astronomical darkness, 0 in daylight; how strongly faint glows show."""
    return float(np.clip((-sun_altitude_deg - 2.0) / 14.0, 0.0, 1.0))


def ground_rgb(depth_deg: NDArray, sun_altitude_deg: float) -> NDArray[np.float64]:
    """Ground colour (N, 3) for depths below the horizon in degrees (0 at the horizon)."""
    t = np.clip(np.asarray(depth_deg, dtype=np.float32) / 30.0, 0.0, 1.0)[:, None]
    top = GROUND_TOP_RGB + (GROUND_DAY_RGB - GROUND_TOP_RGB) * (
        1 - night_fraction(sun_altitude_deg)
    )
    return top * (1 - t) + GROUND_BOTTOM_RGB * t


# --- Lines ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LineStyle:
    """Pen of one chart line layer."""

    color: str
    width_px: float
    alpha: int = 255
    dash: tuple[float, ...] = ()

    def pen(self) -> QPen:
        color = QColor(self.color)
        color.setAlpha(self.alpha)
        pen = QPen(color, self.width_px)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        if self.dash:
            pen.setDashPattern(list(self.dash))
        return pen


LINE_STYLES = {
    # Widths of 1 px use Qt's fast antialiased line path; wider pens are kept opaque.
    "galactic": LineStyle("#9a86d0", 1.0, 150, (6.0, 4.0)),
    "equatorial_grid": LineStyle("#3a6790", 1.0, 120),
    "altaz_grid": LineStyle("#5b7a4e", 1.0, 120),
    "ecliptic": LineStyle("#d7a24a", 1.0, 200, (7.0, 4.0)),
    "boundaries": LineStyle("#7d8faa", 1.0, 95, (2.0, 3.0)),
    "constellations": LineStyle("#5f8bb8", 1.0, 175),
    "horizon": LineStyle("#9fb98e", 1.5),
    "footprint": LineStyle("#f1a456", 1.6, 255, (5.0, 3.0)),
}

GRID_LABEL_RGB = {"equatorial_grid": "#7fa6c9", "altaz_grid": "#93ad84"}

# Grid spacings: declination/altitude in degrees and right ascension in hours.
LATITUDE_STEPS_DEG = (
    30.0,
    20.0,
    15.0,
    10.0,
    5.0,
    2.0,
    1.0,
    0.5,
    20 / 60,
    15 / 60,
    10 / 60,
    5 / 60,
    2 / 60,
    1 / 60,
    30 / 3600,
    15 / 3600,
    10 / 3600,
    5 / 3600,
)
RA_STEPS_H = (
    2.0,
    1.0,
    0.5,
    20 / 60,
    10 / 60,
    5 / 60,
    2 / 60,
    1 / 60,
    30 / 3600,
    20 / 3600,
    10 / 3600,
    5 / 3600,
    2 / 3600,
    1 / 3600,
)
AZIMUTH_STEPS_DEG = (45.0, 30.0, 15.0, 10.0) + LATITUDE_STEPS_DEG[3:]
GRID_LINES_ACROSS = 6.0
"""Aim for about this many grid lines across the short side of the chart."""


def grid_step(span_deg: float, steps: tuple[float, ...]) -> float:
    """Largest step (same unit as ``steps``) giving at least GRID_LINES_ACROSS lines in span."""
    target = span_deg / GRID_LINES_ACROSS
    chosen = steps[0]
    for step in steps:
        if step < target:
            break
        chosen = step
    return chosen


def ra_grid_step_deg(field_deg: float, center_dec_deg: float, pole_visible: bool) -> float:
    """RA spacing (degrees) giving similar on-sky spacing to the declination grid."""
    if pole_visible:
        return 15.0 if field_deg < 60.0 else 30.0
    cos_dec = max(np.cos(np.radians(center_dec_deg)), 0.05)
    return grid_step(field_deg / cos_dec / 15.0, RA_STEPS_H) * 15.0


def format_ra(ra_deg: float, step_deg: float) -> str:
    """Right-ascension grid label with the precision the spacing needs, e.g. ``5h30m``."""
    total_s = round((ra_deg % 360.0) / 15.0 * 3600.0) % 86400
    hours, rest = divmod(total_s, 3600)
    minutes, seconds = divmod(rest, 60)
    if step_deg / 15.0 * 3600.0 < 60.0:
        return f"{hours}h{minutes:02d}m{seconds:02d}s"
    if step_deg >= 15.0:
        return f"{hours}h"
    return f"{hours}h{minutes:02d}m"


def format_latitude(value_deg: float, step_deg: float, signed: bool = True) -> str:
    """Declination or altitude grid label, e.g. ``+40°``, ``−5°30′`` or ``12°10′30″``."""
    sign = "−" if value_deg < 0 else ("+" if signed and value_deg > 0 else "")
    total_s = round(abs(value_deg) * 3600.0)
    degrees_, rest = divmod(total_s, 3600)
    minutes, seconds = divmod(rest, 60)
    if step_deg * 3600.0 < 60.0:
        return f"{sign}{degrees_}°{minutes:02d}′{seconds:02d}″"
    if step_deg < 1.0:
        return f"{sign}{degrees_}°{minutes:02d}′"
    return f"{sign}{degrees_}°"


def format_azimuth(az_deg: float, step_deg: float) -> str:
    """Azimuth grid label in degrees from north through east."""
    return format_latitude(az_deg % 360.0, step_deg, signed=False)


# --- Stars ---------------------------------------------------------------------------------

STAR_MIN_DIAMETER_PX = 1.3
STAR_MAX_DIAMETER_PX = 13.0
STAR_HALO_MAGNITUDE = 1.5
"""Stars brighter than this get a soft halo."""

# Subtle B−V tint: blue-white hot stars to orange cool stars (RGB).
_BV_KEYS = np.array([-0.4, 0.0, 0.35, 0.65, 1.0, 1.45, 2.0])
_BV_RGB = np.array(
    [
        (166, 192, 255),
        (204, 218, 255),
        (238, 240, 252),
        (255, 247, 232),
        (255, 226, 190),
        (255, 202, 150),
        (255, 182, 128),
    ],
    dtype=np.float64,
)
STAR_COLOUR_BINS = np.array([-0.15, 0.15, 0.45, 0.8, 1.15, 1.6])
"""Upper B−V edges of the colour groups the renderer batches stars into."""
UNKNOWN_BV = 0.5


def star_diameter_px(magnitude: ArrayLike, limit: float) -> NDArray[np.float64]:
    """Disc diameter in pixels: a smooth function of how far a star is above the limit."""
    depth = np.clip(limit - np.asarray(magnitude, dtype=np.float64), 0.0, 13.0)
    diameter = STAR_MIN_DIAMETER_PX + 0.62 * depth + 0.045 * depth**2
    return np.minimum(diameter, STAR_MAX_DIAMETER_PX)


def star_alpha(magnitude: ArrayLike, limit: float) -> NDArray[np.float64]:
    """Opacity 0–1: stars fade in over the last 1.5 magnitudes above the limit."""
    depth = limit - np.asarray(magnitude, dtype=np.float64)
    return np.clip(0.45 + 0.55 * depth / 1.5, 0.45, 1.0)


def star_rgb(color_index: ArrayLike) -> NDArray[np.float64]:
    """Star colour (N, 3) from B−V; NaN (unknown) gives a neutral white."""
    bv = np.asarray(color_index, dtype=np.float64)
    bv = np.where(np.isfinite(bv), bv, UNKNOWN_BV)
    return np.column_stack([np.interp(bv, _BV_KEYS, _BV_RGB[:, i]) for i in range(3)])


def star_colour_group(color_index: ArrayLike) -> NDArray[np.intp]:
    """Colour group index per star (0..len(STAR_COLOUR_BINS)) for batched drawing."""
    bv = np.asarray(color_index, dtype=np.float64)
    bv = np.where(np.isfinite(bv), bv, UNKNOWN_BV)
    return np.searchsorted(STAR_COLOUR_BINS, bv)


def star_group_rgb() -> NDArray[np.float64]:
    """Representative colour of each star colour group."""
    edges = np.concatenate(([-0.3], STAR_COLOUR_BINS, [1.9]))
    return star_rgb((edges[:-1] + edges[1:]) / 2)


# --- Deep sky, bodies and markers -----------------------------------------------------------

DSO_COLORS = {
    "galaxy": "#ff8e8e",
    "open_cluster": "#f2d36b",
    "globular": "#ffb46a",
    "planetary": "#6fe3d1",
    "nebula": "#83dc9b",
    "dark_nebula": "#97a3b3",
    "snr": "#ff9fd0",
    "double_star": "#cdd8ea",
    "asterism": "#d8c48c",
    "catalogued_star": "#c3cede",
    "other": "#a8b6c6",
}
DSO_MIN_RADIUS_PX = 4.5
"""Glyph radius of a deep-sky object too small to draw at its true size."""

PLANET_COLORS = {
    "Mercury": "#c9bba8",
    "Venus": "#fff1c8",
    "Mars": "#ff8a5c",
    "Jupiter": "#f3dcb4",
    "Saturn": "#ead18c",
    "Uranus": "#9fe3e8",
    "Neptune": "#7fa3ff",
}
PLANET_GLYPH_RADIUS_PX = {
    "Mercury": 3.2,
    "Venus": 5.0,
    "Mars": 4.0,
    "Jupiter": 5.2,
    "Saturn": 4.6,
    "Uranus": 3.2,
    "Neptune": 3.0,
}
SUN_GLYPH_RADIUS_PX = 8.0
SPACECRAFT_RGB = "#c9a8ff"
SPACECRAFT_GLYPH_RADIUS_PX = 4.5
"""Spacecraft are points: a small diamond-and-cross marker, never a disc."""
MOON_GLYPH_RADIUS_PX = 8.0
SATELLITE_GLYPH_RADIUS_PX = 2.2
"""Planetary moons: a small dot, larger only once their true disc is bigger."""

SELECTION_RGB = "#ffc66b"
MOUNT_RGB = "#7ee6ec"
LABEL_RGB = {
    "star": "#d6dfeb",
    "star_muted": "#8796a8",
    "dso": "#b7e3d4",
    "body": "#ffe7b0",
    "spacecraft": "#d4bbff",
    "satellite": "#e6dcc2",
    "constellation": "#7590ad",
    "cardinal": "#d8e8c8",
    "hud": "#a9bccf",
}
HALO_RGBA = (2, 6, 12, 200)


def font(size_px: int, *, bold: bool = False, spacing_pct: float = 100.0) -> QFont:
    """Chart font in pixels (system UI face), optionally bold or letter-spaced."""
    result = QFont()
    result.setPixelSize(size_px)
    result.setBold(bold)
    if spacing_pct != 100.0:
        result.setLetterSpacing(QFont.SpacingType.PercentageSpacing, spacing_pct)
    result.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return result


def rgba(color: str, alpha: int = 255) -> QColor:
    """QColor from a hex string with an explicit alpha."""
    result = QColor(color)
    result.setAlpha(alpha)
    return result


# --- Level of detail ------------------------------------------------------------------------

LABEL_CAP = 170
"""Most object labels drawn in one paint (selection and bodies are always labelled)."""
DSO_DRAW_CAP = 2500
STAR_DRAW_CAP = 16000


def star_magnitude_limit(detail_zoom: float, cap: float) -> float:
    """Faintest star drawn at a given detail zoom (1 = whole sky), never beyond ``cap``."""
    return min(cap, 5.6 + 1.7 * log2(max(1.0, detail_zoom)))


def dso_magnitude_limit(detail_zoom: float, cap: float) -> float:
    """Faintest deep-sky object drawn at a given detail zoom, never beyond ``cap``."""
    return min(cap, 6.5 + 2.8 * log2(max(1.0, detail_zoom)))


def star_label_limit(detail_zoom: float) -> float:
    """Faintest named star labelled at a given detail zoom."""
    return 1.6 + 1.7 * log2(max(1.0, detail_zoom))


def dso_label_limit(detail_zoom: float) -> float:
    """Faintest deep-sky object labelled at a given detail zoom."""
    return 5.5 + 1.6 * log2(max(1.0, detail_zoom))


SCALE_STEPS_DEG = (
    90.0, 60.0, 45.0, 30.0, 20.0, 10.0, 5.0, 2.0, 1.0,
    30 / 60, 20 / 60, 10 / 60, 5 / 60, 2 / 60, 1 / 60,
    30 / 3600, 20 / 3600, 10 / 3600, 5 / 3600, 2 / 3600, 1 / 3600,
)  # fmt: skip


def nice_scale_deg(max_deg: float) -> float:
    """Largest round angle (degrees) in SCALE_STEPS_DEG not exceeding ``max_deg`` (0 if none)."""
    return next((step for step in SCALE_STEPS_DEG if step <= max_deg), 0.0)


def format_scale(angle_deg: float) -> str:
    """Scale-bar label in the largest whole unit, e.g. ``5°``, ``20′`` or ``30″``."""
    if angle_deg >= 1.0 - 1e-9:
        return f"{angle_deg:g}°"
    if angle_deg * 60.0 >= 1.0 - 1e-9:
        return f"{angle_deg * 60.0:.0f}′"
    return f"{angle_deg * 3600.0:.0f}″"


def format_field(angle_deg: float) -> str:
    """Field diameter for the HUD: whole degrees when wide, else one decimal or arc-minutes."""
    if angle_deg >= 20.0:
        return f"{angle_deg:.0f}°"
    if angle_deg >= 1.0:
        return f"{angle_deg:.1f}°"
    if angle_deg * 60.0 >= 1.0:
        return f"{angle_deg * 60.0:.1f}′"
    return f"{angle_deg * 3600.0:.0f}″"
