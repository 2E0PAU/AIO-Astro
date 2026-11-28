"""Field-of-view frame descriptions shared by the frame panel and the atlas renderer."""

from dataclasses import dataclass

from PySide6.QtGui import QColor

from aio_astro.domain.optics import Mounting, OpticalTrain

FRAME_COLORS = (
    "#f2c14e",
    "#6fd3ff",
    "#ff7a90",
    "#9be564",
    "#c59bff",
    "#ffa65c",
    "#5fe0c6",
    "#f06bff",
)
"""Distinct outline colours that stay legible on a dark sky, assigned in list order.

There is one per default optical train, so the defaults never share a colour."""


@dataclass(frozen=True)
class FovFrame:
    """One optical train drawn as a sensor rectangle in ``color`` on the chart.

    Frames compare by value; they are not hashable because ``QColor`` is not.
    """

    train: OpticalTrain
    color: QColor


def frame_color(index: int) -> QColor:
    """Palette colour for the ``index``-th frame, cycling through ``FRAME_COLORS``."""
    return QColor(FRAME_COLORS[index % len(FRAME_COLORS)])


def format_angle(degrees: float, unit_deg: float | None = None) -> str:
    """Compact angle: degrees from 1°, arcminutes from 1′, otherwise arcseconds.

    ``unit_deg`` picks the unit from another angle, so paired values share one unit.
    """
    scale = degrees if unit_deg is None else unit_deg
    if scale >= 1.0:
        return f"{degrees:.2f}°"
    if scale * 60.0 >= 1.0:
        return f"{degrees * 60.0:.1f}′"
    return f"{degrees * 3600.0:.0f}″"


def format_fov(train: OpticalTrain) -> str:
    """Field of view as ``width × height`` in one unit, e.g. ``4.00° × 2.68°``."""
    unit = max(train.fov_width_deg, train.fov_height_deg)
    return f"{format_angle(train.fov_width_deg, unit)} × {format_angle(train.fov_height_deg, unit)}"


def frame_label(train: OpticalTrain) -> str:
    """Single-line chart label: name, field of view and binned pixel scale."""
    nominal = " (nominal)" if train.nominal else ""
    return f"{train.name} · {format_fov(train)} · {train.pixel_scale_arcsec:.2f}″/px{nominal}"


def mounting_text(mounting: Mounting) -> str:
    """How the frame angle is interpreted for this mounting."""
    if Mounting(mounting) is Mounting.ALT_AZ:
        return (
            "Alt-az: the field rotates on the sky; the frame angle is measured from the "
            "vertical (towards the zenith)"
        )
    return "Equatorial: the frame angle is a fixed sky position angle, east of north"
