from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from time import perf_counter

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord
from astropy.time import Time

from aio_astro.domain.models import Observatory, Target
from aio_astro.domain.optics import DEFAULT_TRAINS, TrainPurpose
from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.catalog import CatalogObject, load_catalog
from aio_astro.sky.ephemeris import Darkness, body_position, body_target, night_for
from aio_astro.sky.planner import (
    ALL_CATEGORIES,
    MINIMUM_HOURS,
    PLAN_MARGIN,
    PLAN_STEP,
    NightPlan,
    PlannedTarget,
    PlanRequest,
    TargetCategory,
    TargetGroup,
    altitude_curve,
    altitude_score,
    brightness_score,
    category,
    framing_score,
    group,
    is_messier_or_caldwell,
    moon_penalty,
    plan_night,
    visibility_score,
)

LONDON = Observatory(latitude=51.48, longitude=0.0, elevation_m=46.0)
LONDON_TZ = "Europe/London"
EVENING = date(2026, 11, 17)
TRAINS = {train.name: train for train in DEFAULT_TRAINS}
GT71 = TRAINS["GT71 + 0.8× reducer + ASI2600MC Pro"]
SEESTAR = TRAINS["Seestar S30 Pro"]
PLANETARY = TRAINS['LX200 10" + Powermate 2.5× + ASI662MC']


def request(**changes) -> PlanRequest:
    values = {"site": LONDON, "timezone": LONDON_TZ, "evening_date": EVENING} | changes
    return PlanRequest(**values)


def by_identifier(plan: NightPlan, identifier: str) -> PlannedTarget:
    return next(item for item in plan.targets if item.obj and item.obj.identifier == identifier)


def by_body(plan: NightPlan, name: str) -> PlannedTarget:
    return next(item for item in plan.targets if item.body == name)


def catalog_object(identifier: str) -> CatalogObject:
    return next(obj for obj in load_catalog() if obj.identifier == identifier)


def astropy_altitudes(target: Target, site: Observatory, times) -> np.ndarray:
    location = EarthLocation.from_geodetic(
        site.longitude * u.deg, site.latitude * u.deg, site.elevation_m * u.m
    )
    when = Time([moment.timestamp() for moment in times], format="unix", scale="utc")
    coords = SkyCoord(ra=target.ra_hours * 15 * u.deg, dec=target.dec_degrees * u.deg)
    with offline_astrometry():
        frame = AltAz(obstime=when, location=location, pressure=0 * u.hPa)
        return coords.transform_to(frame).alt.deg


@pytest.fixture(scope="module")
def gt71_plan() -> NightPlan:
    return plan_night(request(train=GT71), load_catalog())


@pytest.fixture(scope="module")
def planetary_plan() -> NightPlan:
    return plan_night(request(train=PLANETARY), load_catalog())


def test_categories_follow_catalog_kinds() -> None:
    def kind(name: str) -> TargetCategory | None:
        return category(CatalogObject(Target("x", 0, 0), name, None))

    assert kind("Galaxy") is TargetCategory.GALAXY
    for name in ("Galaxy pair", "Galaxy triplet", "Galaxy group"):
        assert kind(name) is TargetCategory.GALAXY
    for name in ("HII region", "Emission nebula", "Cluster + nebula"):
        assert kind(name) is TargetCategory.EMISSION_NEBULA
    for name in ("Nebula", "Reflection nebula", "Dark nebula"):
        assert kind(name) is TargetCategory.NEBULA
    assert kind("Supernova remnant") is TargetCategory.SUPERNOVA_REMNANT
    assert kind("Planetary nebula") is TargetCategory.PLANETARY_NEBULA
    assert kind("Open cluster") is TargetCategory.OPEN_CLUSTER
    assert kind("Asterism") is TargetCategory.OPEN_CLUSTER
    assert kind("Globular cluster") is TargetCategory.GLOBULAR_CLUSTER
    for name in ("Star", "Catalogued star", "Double star", "Nova", "Other"):
        assert kind(name) is None
    assert kind("Planet") is TargetCategory.PLANET
    assert kind("Moon") is TargetCategory.MOON


def test_groups_and_display_order() -> None:
    assert [item.value for item in TargetGroup] == ["Solar system", "Deep sky"]
    assert [item.value for item in TargetCategory] == [
        "Moon",
        "Planets",
        "Galaxies",
        "Emission nebulae",
        "Nebulae",
        "Planetary nebulae",
        "Supernova remnants",
        "Open clusters",
        "Globular clusters",
    ]
    assert group(TargetCategory.MOON) is group(TargetCategory.PLANET) is TargetGroup.SOLAR_SYSTEM
    deep = [item for item in TargetCategory if item not in (TargetCategory.MOON, "Planets")]
    assert all(group(item) is TargetGroup.DEEP_SKY for item in deep)
    # Categories come from OpenNGC types only: M8 is typed "Neb", M42 "Cl+N", M1 "SNR".
    assert category(catalog_object("NGC6523")) is TargetCategory.NEBULA
    assert category(catalog_object("NGC1976")) is TargetCategory.EMISSION_NEBULA
    assert category(catalog_object("NGC1952")) is TargetCategory.SUPERNOVA_REMNANT


def test_messier_and_caldwell_aliases() -> None:
    assert is_messier_or_caldwell(catalog_object("NGC0224"))  # M31
    assert is_messier_or_caldwell(catalog_object("C014"))  # Double Cluster
    assert is_messier_or_caldwell(catalog_object("Mel022"))  # M45
    assert not is_messier_or_caldwell(catalog_object("NGC0869"))
    assert not is_messier_or_caldwell(CatalogObject(Target("x", 0, 0), "Galaxy", 9, "Cl399"))


def test_request_validation_and_coercion() -> None:
    plan_request = request(darkness="nautical", categories={"Galaxies", TargetCategory.MOON})
    assert plan_request.darkness is Darkness.NAUTICAL
    assert plan_request.categories == {TargetCategory.GALAXY, TargetCategory.MOON}
    assert request().categories == ALL_CATEGORIES
    assert request(minimum_altitude_deg=30).minimum_altitude_deg == 30.0
    for changes in (
        {"timezone": ""},
        {"timezone": "Mars/Olympus"},
        {"evening_date": datetime(2026, 11, 17, tzinfo=UTC)},
        {"darkness": "pitch"},
        {"categories": {"Comets"}},
        {"minimum_altitude_deg": -1.0},
        {"minimum_altitude_deg": float("nan")},
        {"minimum_altitude_deg": True},
        {"magnitude_limit": float("inf")},
        {"limit": 0},
        {"limit": 2.0},
        {"train": "GT71"},
    ):
        with pytest.raises(ValueError):
            request(**changes)


def test_scoring_components() -> None:
    assert visibility_score(3.0, 12.0, 25)[0] == pytest.approx(17.5)
    assert visibility_score(3.0, 4.0, 25)[0] == pytest.approx(26.25)
    assert visibility_score(9.0, 12.0, 25)[0] == pytest.approx(35.0)
    assert "Up 3.0 h above 25°" in visibility_score(3.0, 12.0, 25)[1]
    assert altitude_score(70.0, 25.0)[0] == pytest.approx(20.0)
    assert altitude_score(47.5, 25.0)[0] == pytest.approx(10.0)
    assert altitude_score(20.0, 25.0)[0] == 0.0
    assert altitude_score(80.0, 75.0)[0] == pytest.approx(10.0)  # top moves to min + 10°

    assert brightness_score(3.0, None, 11.0)[0] == 20.0
    assert brightness_score(7.5, None, 11.0)[0] == pytest.approx(12.0)
    assert brightness_score(12.0, None, 11.0)[0] == 4.0
    assert brightness_score(None, 20.0, 11.0)[0] == 16.0
    assert brightness_score(None, 22.0, 11.0)[0] == pytest.approx(9.0)
    assert brightness_score(None, 25.0, 11.0)[0] == 2.0
    points, reason = brightness_score(None, None, 11.0)
    assert points == 8.0 and "Magnitude unknown" in reason
    assert brightness_score(None, None, 11.0, body=True)[0] == 20.0


def test_framing_component_rules() -> None:
    short = min(GT71.fov_width_deg, GT71.fov_height_deg) * 60
    deep = TargetCategory.GALAXY

    def fill_points(fill: float) -> float:
        return framing_score(GT71, deep, fill * short)[0]

    assert fill_points(0.3) == pytest.approx(25.0)
    assert fill_points(0.85) == pytest.approx(25.0)
    assert fill_points(0.15) == pytest.approx(25 * 0.5**0.6)
    assert fill_points(1.225) == pytest.approx(15.0)
    assert fill_points(1.6) == pytest.approx(5.0)
    points, reason, fill, diameter = framing_score(GT71, deep, 3 * short)
    assert points == 5.0 and "mosaic" in reason and fill == pytest.approx(3.0)
    assert diameter is None
    assert framing_score(GT71, deep, None)[:1] == (10.0,)
    assert framing_score(None, deep, 30.0)[0] == 12.5

    planetary_points, planetary_reason, *_ = framing_score(PLANETARY, deep, 1.0)
    assert planetary_points <= 5.0 and "planetary train" in planetary_reason

    jupiter_arcsec = 40.0
    points, _, _, diameter = framing_score(
        PLANETARY, TargetCategory.PLANET, None, disc_arcsec=jupiter_arcsec
    )
    assert diameter == pytest.approx(jupiter_arcsec / PLANETARY.pixel_scale_arcsec)
    assert 120 <= diameter <= 700 and points == 25.0
    small, _, _, small_px = framing_score(GT71, TargetCategory.PLANET, None, disc_arcsec=40.0)
    assert small_px < 20 and small <= 5.0
    general = replace(GT71, purpose=TrainPurpose.GENERAL)
    assert framing_score(general, TargetCategory.PLANET, None, disc_arcsec=40.0)[0] > small
    moon, moon_reason, *_ = framing_score(PLANETARY, TargetCategory.MOON, None, disc_arcsec=1800)
    assert moon == 5.0 and "mosaic" in moon_reason


def test_moon_penalty_rules() -> None:
    assert moon_penalty(TargetCategory.GALAXY, 1.0, 0.0, 30.0)[0] == pytest.approx(25.0)
    assert moon_penalty(TargetCategory.NEBULA, 0.5, 35.0, 30.0)[0] == pytest.approx(6.25)
    assert moon_penalty(TargetCategory.OPEN_CLUSTER, 1.0, 0.0, 30.0)[0] == pytest.approx(10.0)
    assert moon_penalty(TargetCategory.GALAXY, 1.0, 80.0, 30.0)[0] == 0.0
    below, reason = moon_penalty(TargetCategory.GALAXY, 1.0, 5.0, -3.0)
    assert below == 0.0 and "below the horizon" in reason
    assert moon_penalty(TargetCategory.PLANET, 1.0, 5.0, 30.0) == (0.0, None)


def test_london_gt71_plan_includes_showpieces(gt71_plan: NightPlan) -> None:
    plan = gt71_plan
    counts = {item: 0 for item in TargetCategory}
    for item in plan.targets:
        counts[item.category] += 1
    assert max(counts.values()) == 10  # default limit is per category
    assert counts[TargetCategory.GALAXY] == counts[TargetCategory.OPEN_CLUSTER] == 10
    identifiers = {item.obj.identifier for item in plan.targets if item.obj}
    assert {"NGC0224", "Mel022", "C014"} <= identifiers  # M31, M45, Double Cluster
    assert "NGC7000" in identifiers  # North America Nebula (HII region)
    scores = [item.score for item in plan.targets]
    assert scores == sorted(scores, reverse=True)
    assert plan.notes == ()
    night = plan.night
    assert night.dark_start is not None and night.dark_end is not None
    for item in plan.targets:
        assert 0 <= item.score <= 100
        assert item.hours_above_minimum >= MINIMUM_HOURS
        assert item.window_start is not None and item.window_end is not None
        assert night.dark_start <= item.window_start <= item.best_time <= item.window_end
        assert item.window_end <= night.dark_end
        span = (item.window_end - item.window_start).total_seconds() / 3600
        assert item.hours_above_minimum <= span + 1e-6
        assert item.max_altitude_deg >= 25
        assert len(item.reasons) >= 4 and item.altitude_deg.shape == (len(plan.times),)

    m31 = by_identifier(plan, "NGC0224")
    assert m31.category is TargetCategory.GALAXY and m31.kind == "Galaxy"
    assert m31.magnitude == pytest.approx(3.44) and m31.major_arcmin == pytest.approx(177.83)
    short_arcmin = min(GT71.fov_width_deg, GT71.fov_height_deg) * 60
    assert m31.fov_fill == pytest.approx(177.83 / short_arcmin)
    assert m31.planet_diameter_px is None
    assert m31.target == m31.obj.target
    assert m31.moon_separation_deg is not None
    assert any("Moon" in reason for reason in m31.reasons)
    # M31 culminates high from London in the evening of mid-November.
    assert 75 < m31.max_altitude_deg < 81
    assert m31.hours_above_minimum > 8


def test_grouped_results(gt71_plan: NightPlan) -> None:
    grouped = gt71_plan.grouped()
    assert [entry[0] for entry in grouped] == [TargetGroup.SOLAR_SYSTEM, TargetGroup.DEEP_SKY]
    order = list(TargetCategory)
    flattened = []
    for target_group, categories in grouped:
        positions = [order.index(entry[0]) for entry in categories]
        assert positions == sorted(positions)
        for target_category, members in categories:
            assert members and group(target_category) is target_group
            assert all(item.category is target_category for item in members)
            assert [item.score for item in members] == sorted(
                (item.score for item in members), reverse=True
            )
            flattened.extend(members)
    assert sorted(map(id, flattened)) == sorted(map(id, gt71_plan.targets))
    galaxies_only = plan_night(request(categories={TargetCategory.GALAXY}, limit=3), load_catalog())
    assert [(g, [c for c, _ in cats]) for g, cats in galaxies_only.grouped()] == [
        (TargetGroup.DEEP_SKY, [TargetCategory.GALAXY])
    ]


def test_plan_timeline(gt71_plan: NightPlan) -> None:
    plan, night = gt71_plan, gt71_plan.night
    assert plan.times[0] == night.sunset - PLAN_MARGIN
    assert plan.times[-1] == night.sunrise + PLAN_MARGIN
    steps = {b - a for a, b in zip(plan.times, plan.times[1:], strict=False)}
    assert max(steps) == PLAN_STEP
    assert all(moment.tzinfo is not None for moment in plan.times)
    assert plan.sun_altitude_deg.shape == plan.moon_altitude_deg.shape == (len(plan.times),)
    assert plan.sun_altitude_deg[0] > 0 > plan.sun_altitude_deg[len(plan.times) // 2]


def test_plan_curves_match_astropy(gt71_plan: NightPlan) -> None:
    m45 = by_identifier(gt71_plan, "Mel022")
    expected = astropy_altitudes(m45.target, LONDON, gt71_plan.times)
    assert np.max(np.abs(m45.altitude_deg - expected)) < 0.1


def test_altitude_curve_matches_astropy() -> None:
    rng = np.random.default_rng(7)
    times = [
        datetime(2026, 11, 17, 17, 0, tzinfo=UTC) + timedelta(minutes=37 * i) for i in range(20)
    ]
    for site in (LONDON, Observatory(-33.9, 151.2, 50.0)):
        for ra, dec in zip(rng.uniform(0, 24, 8), rng.uniform(-80, 85, 8), strict=True):
            target = Target("Random", float(ra), float(dec))
            curve = altitude_curve(target, site, times)
            assert curve.shape == (len(times),)
            assert np.max(np.abs(curve - astropy_altitudes(target, site, times))) < 0.1
    assert altitude_curve(Target("x", 1, 2), LONDON, []).shape == (0,)
    with pytest.raises(ValueError):
        altitude_curve(Target("x", 1, 2), LONDON, [datetime(2026, 11, 17)])


def test_seestar_train_framing() -> None:
    plan = plan_night(request(train=SEESTAR), load_catalog())
    m31 = by_identifier(plan, "NGC0224")
    short_arcmin = min(SEESTAR.fov_width_deg, SEESTAR.fov_height_deg) * 60
    assert m31.fov_fill == pytest.approx(177.83 / short_arcmin)
    assert 1.2 < m31.fov_fill < 1.4
    assert any(reason.startswith("Fills 132%") for reason in m31.reasons)
    assert {"Mel022", "C014"} <= {item.obj.identifier for item in plan.targets if item.obj}


def test_planetary_train_ranks_planets(planetary_plan: NightPlan) -> None:
    plan = planetary_plan
    top = [item.body for item in plan.targets[:5]]
    assert "Jupiter" in top and "Saturn" in top
    jupiter = by_body(plan, "Jupiter")
    assert jupiter.category is TargetCategory.PLANET and jupiter.obj is None
    assert jupiter.magnitude is None  # no invented planet magnitudes
    assert 200 < jupiter.planet_diameter_px < 300
    assert jupiter.major_arcmin == jupiter.minor_arcmin
    assert 30 < jupiter.major_arcmin * 60 < 50
    expected = body_target("Jupiter", LONDON, jupiter.best_time)
    assert jupiter.target.ra_hours == pytest.approx(expected.ra_hours, abs=1e-9)
    assert jupiter.target.dec_degrees == pytest.approx(expected.dec_degrees, abs=1e-9)
    assert not any("Moon" in reason for reason in jupiter.reasons)
    # The plan curve tracks the ephemeris: compare with an independent Astropy altitude.
    index = plan.times.index(min(plan.times, key=lambda t: abs(t - jupiter.best_time)))
    position = body_position("Jupiter", LONDON, plan.times[index])
    assert jupiter.altitude_deg[index] == pytest.approx(position.altitude_deg, abs=1e-6)
    deep_sky = [item for item in plan.targets if item.obj is not None]
    assert deep_sky and all(any("planetary train" in r for r in item.reasons) for item in deep_sky)
    assert any("nominal 2.5×" in note for note in plan.notes)


def test_moon_target_with_train() -> None:
    full = date(2026, 11, 24)
    plan = plan_night(
        request(evening_date=full, train=GT71, categories={TargetCategory.MOON}), load_catalog()
    )
    assert [item.body for item in plan.targets] == ["Moon"]
    moon = plan.targets[0]
    assert moon.category is TargetCategory.MOON and moon.kind == "Moon"
    assert moon.moon_separation_deg is None and moon.magnitude is None
    assert 700 < moon.planet_diameter_px < 900
    assert plan.night.moon_illumination > 0.95


def test_moon_penalty_reduces_galaxy_near_bright_moon() -> None:
    full = date(2026, 11, 24)
    night = night_for(LONDON, full, request().tz)
    middle = night.dark_start + (night.dark_end - night.dark_start) / 2
    moon = body_position("Moon", LONDON, middle)
    place = Target("Near Moon", moon.ra_deg / 15, moon.dec_deg + 15.0)
    far = Target("Far from Moon", (moon.ra_deg / 15 + 12) % 24, 55.0)

    def fixed(name: str, kind: str, target: Target) -> CatalogObject:
        return CatalogObject(target, kind, 8.0, name, (name,), major_arcmin=20.0)

    objects = [
        fixed("TEST-GALAXY", "Galaxy", place),
        fixed("TEST-CLUSTER", "Globular cluster", place),
        fixed("TEST-FAR", "Galaxy", far),
    ]
    plan = plan_night(request(evening_date=full, categories=ALL_CATEGORIES), objects)
    galaxy, cluster = by_identifier(plan, "TEST-GALAXY"), by_identifier(plan, "TEST-CLUSTER")
    assert galaxy.moon_separation_deg == pytest.approx(15.0, abs=3.0)
    penalty = 25 * plan.night.moon_illumination * (70 - galaxy.moon_separation_deg) / 70
    assert penalty > 15
    assert cluster.score - galaxy.score == pytest.approx(0.6 * penalty, abs=1e-6)
    assert any(reason.startswith("Moon ") and "lit" in reason for reason in galaxy.reasons)
    far_galaxy = by_identifier(plan, "TEST-FAR")
    assert far_galaxy.moon_separation_deg > 70
    assert far_galaxy.reasons[-1].endswith("(−0.0)")  # more than 70° away: no penalty


def test_filters_dedupe_and_magnitude_rules() -> None:
    catalog = load_catalog()
    galaxies = plan_night(
        request(train=GT71, categories={TargetCategory.GALAXY}, limit=100), catalog
    )
    assert galaxies.targets
    assert all(item.category is TargetCategory.GALAXY for item in galaxies.targets)

    bright = plan_night(request(magnitude_limit=5.0, limit=500), catalog)
    for item in bright.targets:
        if item.obj is not None:
            faint = item.obj.magnitude is None or item.obj.magnitude > 5.0
            assert not faint or is_messier_or_caldwell(item.obj)
    m76 = catalog_object("NGC0650")
    assert m76.magnitude is None or m76.magnitude > 5.0
    assert "NGC0650" in {item.obj.identifier for item in bright.targets if item.obj}
    assert by_identifier(bright, "C014").magnitude is None  # Caldwell with unknown magnitude

    m31 = catalog_object("NGC0224")
    star = next(obj for obj in catalog if obj.kind == "Star")
    plan = plan_night(
        request(categories=ALL_CATEGORIES - {TargetCategory.PLANET}), [m31, m31, star]
    )
    names = [item.name for item in plan.targets]
    assert names.count(m31.target.name) == 1
    assert star.target.name not in names
    none = plan_night(request(categories=frozenset()), catalog)
    assert none.targets == () and "No target categories selected" in none.notes


def test_limit_and_minimum_altitude() -> None:
    plan = plan_night(request(train=GT71, limit=5, minimum_altitude_deg=60.0), load_catalog())
    per_category = [item.category for item in plan.targets]
    assert max(per_category.count(item) for item in set(per_category)) == 5
    assert all(item.max_altitude_deg >= 60 for item in plan.targets)
    assert all("above 60°" in item.reasons[0] for item in plan.targets)


def test_summer_night_without_astronomical_darkness() -> None:
    site = Observatory(52.0, 0.0, 0.0)
    plan = plan_night(
        request(site=site, evening_date=date(2026, 6, 21), train=GT71), load_catalog()
    )
    assert plan.night.achieved is Darkness.NAUTICAL
    assert "No astronomical darkness tonight; using nautical" in plan.notes
    assert plan.targets
    assert all(item.hours_above_minimum <= plan.night.dark_hours + 1e-6 for item in plan.targets)


def test_distant_site_in_home_zone_plans_the_whole_night_with_a_zone_note() -> None:
    sydney = Observatory(-33.9, 151.2, 10.0)
    plan = plan_night(
        PlanRequest(sydney, LONDON_TZ, date(2026, 11, 18), train=GT71), load_catalog()[:2000]
    )
    assert plan.night.sunset is not None and plan.night.dark_hours > 6.5
    assert not any("does not rise or set" in note for note in plan.notes)
    assert any("from the site's solar time" in note for note in plan.notes)


def test_polar_day_has_no_targets() -> None:
    tromso = Observatory(69.65, 18.96, 10.0)
    plan = plan_night(
        PlanRequest(tromso, "Europe/Oslo", date(2026, 6, 21)),
        load_catalog(),
    )
    assert plan.night.achieved is None and plan.targets == ()
    assert any("no darkness" in note for note in plan.notes)
    assert len(plan.times) > 100 and plan.sun_altitude_deg.min() > 0


def test_full_catalog_performance(gt71_plan: NightPlan) -> None:
    catalog = load_catalog()
    started = perf_counter()
    plan = plan_night(request(train=SEESTAR, magnitude_limit=12.0), catalog)
    elapsed = perf_counter() - started
    assert plan.targets
    assert elapsed < 2.5, f"planning took {elapsed:.2f} s"
