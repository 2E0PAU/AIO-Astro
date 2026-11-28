"""Hardware-command targets: Sun refusal, solar avoidance, actual-UTC recomputation and sync.

These run without a Qt application: the GUI controllers are exercised through stub owners
and fake mounts, so they do not depend on the time of day the suite runs.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from aio_astro.adapters.simulated_mount import SimulatedMount
from aio_astro.domain.errors import DeviceError
from aio_astro.domain.models import Observatory, Target
from aio_astro.domain.mount import EquatorialSystem, MountStatus
from aio_astro.gui.atlas_symbols import body_object
from aio_astro.gui.mount_controller import SUN_REFUSAL, MountController, hardware_target
from aio_astro.gui.preparation_controller import PreparationController
from aio_astro.gui.sky import SYNC_CHART_POSITION_REASON, chart_position_object
from aio_astro.services.mount import MountControl
from aio_astro.services.solar_safety import (
    SOLAR_AVOIDANCE_DEG,
    angular_separation_deg,
    solar_refusal,
)
from aio_astro.sky.catalog import CatalogObject
from aio_astro.sky.ephemeris import body_position, body_target
from aio_astro.sky.mount_coordinates import for_mount
from aio_astro.sky.scene import target_at
from aio_astro.sky.search import CatalogIndex

LONDON = Observatory(51.4769, 0.0, 46.0)
MOUNT_SITE = Observatory(-33.9, 151.2, 10.0)  # The mount reports a different site.
DAY = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)  # The Sun is ~19° up in London.
NIGHT = datetime(2026, 11, 18, 1, 0, tzinfo=UTC)
BARNARD = CatalogObject(
    Target("Barnard's Star", 17.963472, 4.693391), "Star", 9.5, "TEST:Barnard", (), None,
    -798.58, 10328.12,
)  # fmt: skip


class FakeMount:
    """Records every call; the status reports ``site`` and never moves."""

    name = "Fake mount"
    simulated = True

    def __init__(self, site: Observatory = MOUNT_SITE) -> None:
        self.site = site
        self.calls: list[str] = []

    async def status(self) -> MountStatus:
        self.calls.append("status")
        return MountStatus(
            Target("Mount", 1.0, 20.0),
            EquatorialSystem.J2000,
            self.site,
            False,
            False,
            True,
            datetime.now(UTC),
        )

    async def slew(self, coordinates) -> None:
        self.calls.append("slew")

    async def sync(self, coordinates) -> None:
        self.calls.append("sync")


def stub_mount_controller(mount):
    logs: list[str] = []
    return SimpleNamespace(
        equipment=SimpleNamespace(mount=mount),
        log=logs.append,
        panel=SimpleNamespace(minimum_altitude=SimpleNamespace(value=lambda: 10.0)),
        _motion_poll=False,
        refresh=None,
    )


def sun_object(when=DAY):
    return body_object(body_position("Sun", LONDON, when))


# --- Name refusal (independent of the Sun's altitude) ---------------------------------------


async def test_hardware_target_refuses_the_sun_without_touching_the_mount():
    for when in (DAY, NIGHT):
        mount = FakeMount()
        with pytest.raises(DeviceError) as caught:
            await hardware_target(sun_object(when), mount)
        assert str(caught.value) == SUN_REFUSAL
        assert mount.calls == []


@pytest.mark.parametrize("sync", [False, True])
async def test_mount_controller_point_refuses_the_sun_by_name(sync):
    for when in (DAY, NIGHT):
        mount = FakeMount()
        with pytest.raises(DeviceError) as caught:
            await MountController.point(stub_mount_controller(mount), sun_object(when), sync=sync)
        assert str(caught.value) == SUN_REFUSAL
        assert mount.calls == []


async def test_sync_to_a_mouse_picked_chart_position_is_refused():
    mount = FakeMount()
    position = chart_position_object(Target("Chart position", 5.5, 20.0))
    with pytest.raises(DeviceError) as caught:
        await MountController.point(stub_mount_controller(mount), position, sync=True)
    assert str(caught.value) == SYNC_CHART_POSITION_REASON
    assert mount.calls == []


# --- Solar avoidance at the service level -------------------------------------------------


def _offset(target: Target, degrees: float, name: str) -> Target:
    return Target(name, target.ra_hours, target.dec_degrees + degrees)


@pytest.mark.parametrize("sync", [False, True])
@pytest.mark.parametrize(("offset", "name"), [(0.05, "Chart position"), (5.0, "Catalog star")])
async def test_mount_control_refuses_targets_near_the_current_sun(offset, name, sync):
    mount = SimulatedMount(LONDON, slew_seconds=0)
    await mount.connect()
    before = (await mount.status()).coordinates
    sun = body_target("Sun", LONDON, DAY)
    target = _offset(sun, offset, name)
    assert body_position("Sun", LONDON, DAY).altitude_deg > 10  # Above the slew limit.
    with pytest.raises(DeviceError, match="from the Sun"):
        await MountControl(mount, clock=lambda: DAY).point(target, sync=sync)
    assert (await mount.status()).coordinates == before
    with pytest.raises(DeviceError) as caught:
        await MountControl(mount, clock=lambda: DAY).point(Target("Sun", 1.0, 2.0))
    assert str(caught.value) == SUN_REFUSAL


async def test_mount_control_allows_targets_beyond_the_solar_limit():
    mount = SimulatedMount(LONDON, slew_seconds=0)
    await mount.connect()
    sun = body_target("Sun", LONDON, DAY)
    polaris = Target("Polaris", 2.5303, 89.2641)
    assert angular_separation_deg(polaris, sun) > SOLAR_AVOIDANCE_DEG
    assert solar_refusal(polaris, sun) is None
    await MountControl(mount, clock=lambda: DAY).point(polaris)
    assert (await mount.status()).coordinates.dec_degrees > 85


async def test_centring_correction_near_the_sun_is_refused():
    mount = SimulatedMount(LONDON, slew_seconds=0)
    await mount.connect()
    sun = body_target("Sun", LONDON, DAY)
    desired = _offset(sun, 3.0, "Near Sun")
    measured = _offset(sun, 3.2, "Measured field")
    mount._state = replace(mount._state, coordinates=for_mount(measured, await mount.status()))
    reference = await mount.status()
    control = MountControl(mount, clock=lambda: DAY)
    with pytest.raises(DeviceError, match="from the Sun"):
        await control.correct(desired, measured, reference, maximum_correction_deg=2)
    assert (await mount.status()).coordinates == reference.coordinates


# --- Recomputation at the actual UTC for the mount's own site ------------------------------


async def test_hardware_target_recomputes_the_moon_for_the_mount_site():
    mount = FakeMount()
    result = await hardware_target(
        body_object(body_position("Moon", LONDON, NIGHT)), mount, clock=lambda: NIGHT
    )
    expected = body_target("Moon", MOUNT_SITE, NIGHT)
    planning = body_target("Moon", LONDON, NIGHT)
    assert angular_separation_deg(result, expected) <= 0.01
    assert angular_separation_deg(result, planning) > 0.3
    assert mount.calls == ["status"]


async def test_hardware_target_recomputes_a_spacecraft_for_the_mount_site_and_now():
    # JWST is 1.5 million km away: a site on the other side of Earth moves it ~0.4°.
    mount = FakeMount()
    planned = body_object(body_position("JWST", LONDON, NIGHT - timedelta(hours=6)))
    result = await hardware_target(planned, mount, clock=lambda: NIGHT)
    expected = body_target("JWST", MOUNT_SITE, NIGHT)
    assert result.name == "JWST"
    assert angular_separation_deg(result, expected) <= 1e-6
    assert angular_separation_deg(result, body_target("JWST", LONDON, NIGHT)) > 0.1
    assert mount.calls == ["status"]


async def test_hardware_target_applies_proper_motion_at_now():
    mount = FakeMount()
    before = datetime.now(UTC)
    result = await hardware_target(BARNARD, mount)
    expected = target_at(BARNARD, before)
    assert angular_separation_deg(result, expected) * 3600 < 0.01
    assert angular_separation_deg(result, BARNARD.target) * 3600 > 60
    assert mount.calls == []


def preparation(mount, *, index=None, clock=NIGHT):
    owner = SimpleNamespace(
        equipment=SimpleNamespace(mount=mount),
        sky=SimpleNamespace(index=index),
    )
    return PreparationController(owner, clock=lambda: clock)


async def test_preparation_recomputes_a_stale_moon_for_the_mount_site_and_now():
    stale = body_target("Moon", LONDON, NIGHT - timedelta(days=2))
    controller = preparation(FakeMount())
    result = await controller.actual_target(stale)
    expected = body_target("Moon", MOUNT_SITE, NIGHT)
    assert angular_separation_deg(result, expected) <= 0.01
    assert angular_separation_deg(result, stale) > 0.3


async def test_preparation_applies_catalog_proper_motion_and_keeps_unknown_targets():
    index = CatalogIndex([BARNARD])
    controller = preparation(FakeMount(), index=index)
    result = await controller.actual_target(BARNARD.target)
    assert angular_separation_deg(result, target_at(BARNARD, NIGHT)) * 3600 < 0.01
    assert angular_separation_deg(result, BARNARD.target) * 3600 > 60
    custom = Target("Custom field", 3.0, 60.0)
    assert await controller.actual_target(custom) == custom


async def test_preparation_refuses_the_sun_and_targets_near_it():
    mount = FakeMount(LONDON)
    controller = preparation(mount, clock=DAY)
    with pytest.raises(DeviceError) as caught:
        await controller.actual_target(Target("Sun", 15.5, -19.0))
    assert str(caught.value) == SUN_REFUSAL
    near = _offset(body_target("Sun", LONDON, DAY), 4.0, "Near Sun")
    with pytest.raises(DeviceError, match="from the Sun"):
        await controller.actual_target(near)


def test_centring_settings_refuse_a_sun_capture_target():
    owner = SimpleNamespace(
        equipment=SimpleNamespace(mount=FakeMount(), focus=SimpleNamespace(focuser=None)),
        window=SimpleNamespace(
            plate_solving=None, capture=SimpleNamespace(target=Target("Sun", 15.5, -19.0))
        ),
        plate_solving=SimpleNamespace(busy=False),
        focus=SimpleNamespace(ready=False),
    )
    with pytest.raises(DeviceError) as caught:
        PreparationController(owner).snapshot(autofocus=False, centering=True)
    assert str(caught.value) == SUN_REFUSAL
