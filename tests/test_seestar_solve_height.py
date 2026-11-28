"""Automatic plate-solving image height for the Seestar telephoto, without a Qt window."""

from types import SimpleNamespace

import pytest

from aio_astro.domain.optics import (
    ASI2600MC_PRO,
    DEFAULT_TRAINS,
    GT71,
    SEESTAR_IMX585,
    SEESTAR_S30_PRO,
    OpticalTrain,
    SensorSpec,
)
from aio_astro.gui.plate_solving import DEFAULT_IMAGE_HEIGHT_DEG
from aio_astro.gui.plate_solving_controller import (
    PlateSolvingController,
    is_seestar_train,
    seestar_train,
)

SEESTAR = "Seestar S30P-PCD Telephoto Camera"
PORTRAIT = next(t for t in DEFAULT_TRAINS if is_seestar_train(t))
LANDSCAPE = OpticalTrain(
    "Seestar, datasheet orientation",
    SEESTAR_S30_PRO,
    SensorSpec("IMX585", SEESTAR_IMX585.height_px, SEESTAR_IMX585.width_px, 2.9),
)


class Value:
    def __init__(self, value):
        self._value = value

    def value(self):
        return self._value

    def setValue(self, value):  # noqa: N802 - Qt spelling
        self._value = value


def controller(trains=DEFAULT_TRAINS):
    """The controller's height logic with stand-ins for its Qt widgets."""
    logs = []
    owner = PlateSolvingController.__new__(PlateSolvingController)
    owner.panel = SimpleNamespace(
        fov=Value(DEFAULT_IMAGE_HEIGHT_DEG),
        status=SimpleNamespace(setText=lambda text: None),
        database=SimpleNamespace(currentData=lambda: "d80"),
    )
    owner.sky = SimpleNamespace(
        panel=SimpleNamespace(fov_panel=SimpleNamespace(optical_trains=lambda: list(trains)))
    )
    owner.busy, owner._auto_height = False, None
    owner.log, owner.show_error = logs.append, logs.append
    return owner, logs


def test_a_landscape_seestar_train_never_sets_the_failing_height():
    assert LANDSCAPE.fov_height_deg == pytest.approx(2.243, abs=1e-3)
    assert not is_seestar_train(LANDSCAPE)
    assert seestar_train([LANDSCAPE, *DEFAULT_TRAINS]) == PORTRAIT
    owner, _logs = controller([LANDSCAPE, *DEFAULT_TRAINS])
    owner.camera_connected(SEESTAR)
    assert 3.9 < owner.panel.fov.value() < 4.0


def test_another_camera_does_not_inherit_the_seestar_height():
    owner, logs = controller()
    owner.camera_connected(SEESTAR)
    assert owner.panel.fov.value() == pytest.approx(PORTRAIT.fov_height_deg)
    owner.camera_connected("ZWO ASI2600MC Pro")
    assert owner.panel.fov.value() == DEFAULT_IMAGE_HEIGHT_DEG
    assert "reset" in logs[-1] and "Use optical train" in logs[-1]
    # The Seestar again: the restored default is replaced once more.
    owner.camera_connected(SEESTAR)
    assert owner.panel.fov.value() == pytest.approx(PORTRAIT.fov_height_deg)


def test_a_height_the_user_changed_is_kept_for_another_camera():
    owner, _logs = controller()
    owner.camera_connected(SEESTAR)
    gt71 = OpticalTrain("GT71", GT71, ASI2600MC_PRO).fov_height_deg
    owner.panel.fov.setValue(gt71)
    owner.camera_connected("ZWO ASI2600MC Pro")
    assert owner.panel.fov.value() == gt71
