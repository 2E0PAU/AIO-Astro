"""Exercise the Sky atlas end to end in a separate Qt process.

Run as ``sky_atlas_desktop_smoke.py <output dir>`` with ``AIO_ASTRO_CONFIG_DIR`` pointing at a
temporary directory: saved sites and trains are written only there. Screenshots
(``sky-atlas-*.png``) are saved to the output directory, and also copied to
``AIO_ASTRO_PREVIEW_DIR`` when that is set.
"""

import asyncio
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from PySide6.QtCore import QDate, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from qasync import QEventLoop

from aio_astro.domain.errors import DeviceError
from aio_astro.domain.sites import SiteSource
from aio_astro.gui.controller import Controller
from aio_astro.gui.mount_controller import SUN_REFUSAL, hardware_target
from aio_astro.gui.sky import SkyPanel
from aio_astro.gui.sky_controller import SkyController
from aio_astro.gui.theme import apply_theme
from aio_astro.gui.tonight_panel import short_name
from aio_astro.gui.window import MainWindow
from aio_astro.services.json_store import config_dir
from aio_astro.sky.ephemeris import body_target
from aio_astro.sky.projection import Projection, ViewFrame, radec_vectors

GT71 = "GT71 + 0.8× reducer + ASI2600MC Pro"
SIZES = ((1180, 900), (1440, 900))


def main() -> None:
    output = Path(sys.argv[1])
    previews = os.environ.get("AIO_ASTRO_PREVIEW_DIR")
    if previews:
        Path(previews).mkdir(parents=True, exist_ok=True)
    configured = os.environ.get("AIO_ASTRO_CONFIG_DIR", "")
    assert configured and config_dir() == Path(configured), "Set AIO_ASTRO_CONFIG_DIR"
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)
    window = MainWindow()
    controller = Controller(window)
    window.show()
    failures = []

    async def settle() -> None:
        """Wait for debounce timers and every task the controller launched."""
        for _ in range(4):
            await asyncio.sleep(0.45)
            pending = [task for task in controller._tasks if not task.done()]
            if pending:
                await asyncio.gather(*pending)
        assert window.error.isHidden(), window.error.text()

    async def shot(name: str) -> None:
        await asyncio.sleep(0.1)  # Let the event loop lay out and paint (no nested loop).
        path = output / f"sky-atlas-{name}.png"
        assert window.grab().save(str(path)), path
        if previews:
            await asyncio.to_thread(shutil.copy, path, Path(previews) / path.name)

    async def workflow() -> None:
        try:
            panel, sky = window.sky, controller.sky
            sites, chart = panel.site_panel, panel.chart
            window.tabs.setCurrentWidget(panel)
            await sky.load_library()
            await controller._refresh_sky()
            assert panel.fov_panel.trains.count() == 8 and panel.tonight.train.count() == 9
            assert not (config_dir() / "sites.json").exists()

            print("step: Two manual sites", flush=True)
            # Two manual sites, then a default that a fresh controller applies.
            for name, latitude, longitude, elevation in (
                ("Back garden", 51.4769, 0.0, 46.0),
                ("Dark site", 52.2, -1.5, 120.0),
            ):
                sites.name.setText(name)
                sites.latitude.setValue(latitude)
                sites.longitude.setValue(longitude)
                sites.elevation.setValue(elevation)
                sites.timezone.setEditText("Europe/London")
                sites.save.click()
                await settle()
            assert sites.sites.count() == 2 and sites.sites.currentData() == "Dark site"
            sites.make_default.click()
            await settle()
            assert sites.sites.currentText() == "★ Dark site"
            assert (config_dir() / "sites.json").exists()
            fresh_panel = SkyPanel()
            fresh = SkyController(fresh_panel, controller.launch, controller.log, print)
            await fresh.load_library()
            assert fresh_panel.site_panel.name.text() == "Dark site"
            assert fresh_panel.inputs()[0].latitude == 52.2
            assert fresh_panel.site_panel.sites.currentText() == "★ Dark site"
            await settle()
            assert fresh_panel.chart.scene is not None
            assert abs(fresh_panel.chart.scene.site.latitude - 52.2) < 1e-9

            print("step: A simulated mount", flush=True)
            # A simulated mount: Read from mount fills the fields; Save records provenance.
            window.mount.connect_device.click()
            await controller.mount._operation
            await settle()
            assert "keeps the saved site 'Dark site'" in window.log.toPlainText()
            assert chart.renderer.mount_position is not None
            assert chart.renderer.mount_target is not None
            assert sites.from_mount.isEnabled()
            sites.from_mount.click()
            mount_site_name = sites.name.text()
            assert mount_site_name == "Simulated mount site"
            sites.save.click()
            await settle()
            book = await asyncio.to_thread(sky.site_store.load)
            saved = book.sites[mount_site_name]
            assert saved.source is SiteSource.MOUNT and saved.mount_name == "Simulated mount"
            assert saved.captured_at is not None and saved.elevation_source in (
                "mount",
                "configured",
            )
            assert "Simulated mount" in sites.provenance.text()
            window.sky.sidebar.setCurrentIndex(2)
            await shot("site-1180")

            print("step: Back at the London", flush=True)
            # Back at the London site, plan 2026-11-17 for the GT71 train.
            sites.sites.activated.emit(sites.sites.findData("Back garden"))
            await settle()
            assert sites.name.text() == "Back garden"
            tonight = panel.tonight
            panel.sidebar.setCurrentIndex(1)
            tonight.evening.setDate(QDate(2026, 11, 17))
            tonight.train.setCurrentIndex(tonight.train.findText(GT71))
            tonight.calculate.click()
            await sky._plan_task
            plan = tonight.plan
            assert plan is not None and plan.request.train.name == GT71
            names = {short_name(target.name) for target in plan.targets}
            assert "M31" in names, sorted(names)
            assert any(target.body == "Jupiter" for target in plan.targets)
            m31_plan = next(target for target in plan.targets if short_name(target.name) == "M31")
            assert tonight.select_target(m31_plan)
            assert panel.current.identifier == m31_plan.obj.identifier
            await settle()
            assert "Tonight:" in panel.object_times.text()
            await shot("tonight-1180")

            print("step: Equatorial frame", flush=True)
            # Equatorial frame, stereographic projection, zoom and pan.
            panel.frame.setCurrentIndex(panel.frame.findData(ViewFrame.EQUATORIAL.value))
            assert chart.view.frame is ViewFrame.EQUATORIAL
            panel.projection.setCurrentIndex(
                panel.projection.findData(Projection.STEREOGRAPHIC.value)
            )
            assert chart.view.projection is Projection.STEREOGRAPHIC
            centre = QPointF(chart.width() / 2, chart.height() / 2)
            zoom = chart.zoom
            wheel = QWheelEvent(
                centre,
                chart.mapToGlobal(centre),
                QPoint(),
                QPoint(0, 240),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            QApplication.sendEvent(chart, wheel)
            assert chart.zoom > zoom * 1.4
            before = chart.view.center_vector()
            chart.setFocus()
            QTest.keyClick(chart, Qt.Key.Key_Left)
            assert not np.allclose(chart.view.center_vector(), before)
            QTest.keyClick(chart, Qt.Key.Key_Home)
            assert chart.zoom == 1.0

            print("step: FOV frames", flush=True)
            # FOV frames: tick the GT71 train on M31 and zoom to it.
            fov = panel.fov_panel
            row = next(i for i, train in enumerate(fov.optical_trains()) if train.name == GT71)
            item = fov.trains.item(row)
            item.setCheckState(Qt.CheckState.Checked)
            fov.trains.setCurrentItem(item)
            assert [frame.train.name for frame in chart.renderer.fov_frames] == [GT71]
            assert panel.zoom_frame.isEnabled()
            m31 = m31_plan.obj
            panel.select_object(m31)
            panel.zoom_frame.click()
            outlines = chart.renderer.fov_outlines(chart.width(), chart.height())
            assert len(outlines) == 1 and outlines[0].pieces
            points = np.vstack(outlines[0].pieces)
            span = max(np.ptp(points[:, 0]), np.ptp(points[:, 1]))
            assert 0.55 < span / min(chart.width(), chart.height()) < 0.9, span
            layer = panel.layer_boxes["show_fov"]
            layer.setChecked(False)
            assert chart.renderer.fov_outlines(chart.width(), chart.height()) == []
            layer.setChecked(True)
            panel.sidebar.setCurrentIndex(3)
            await shot("frames-1180")

            print("step: Bodies", flush=True)
            # Bodies: Jupiter is listed, selectable and hit-testable; the Sun is refused.
            panel.show_time(datetime(2026, 11, 18, 3, 0, tzinfo=UTC))
            await settle()
            assert chart.scene.when == datetime(2026, 11, 18, 3, 0, tzinfo=UTC)
            panel.frame.setCurrentIndex(panel.frame.findData(ViewFrame.HORIZON.value))
            chart.reset_view()
            panel.sidebar.setCurrentIndex(0)
            panel.search.setText("Jupiter")
            panel._filter()
            first = panel.model.index(0, 0)
            assert first.data(Qt.ItemDataRole.UserRole).identifier == "BODY:Jupiter"
            panel.objects.setCurrentIndex(first)
            jupiter = panel.current
            assert jupiter.identifier == "BODY:Jupiter" and panel.use_target.isEnabled()
            chart.repaint()
            point = chart.screen_position(jupiter)
            assert point is not None
            assert chart.renderer.hit(point).identifier == "BODY:Jupiter"
            now_target = await hardware_target(jupiter, controller.equipment.mount)
            status = await controller.equipment.mount.status()
            expected = body_target("Jupiter", status.site, datetime.now(UTC))
            separation = np.degrees(
                np.arccos(
                    np.clip(
                        radec_vectors(now_target.ra_hours * 15, now_target.dec_degrees)[0]
                        @ radec_vectors(expected.ra_hours * 15, expected.dec_degrees)[0],
                        -1,
                        1,
                    )
                )
            )
            assert separation < 0.01
            panel.use_target.click()
            assert window.capture.target.name == "Jupiter"
            await settle()
            await shot("search-jupiter-1180")
            sun = chart.renderer.lookup("BODY:Sun")
            actions = {action.objectName(): action for action in panel.target_menu(sun).actions()}
            assert not actions["slew"].isEnabled() and not actions["sync"].isEnabled()
            assert not actions["use"].isEnabled()
            panel.select_object(sun)
            assert not panel.use_target.isEnabled()
            try:
                await controller.mount.point(sun)
            except DeviceError as exc:
                # The name refusal itself, not the altitude limit (which also names the Sun).
                assert str(exc) == SUN_REFUSAL, str(exc)
            else:
                raise AssertionError("Slewing to the Sun must be refused")

            print("step: Screenshots of every", flush=True)
            # Screenshots of every sidebar tab at the reference window sizes.
            panel.search.setText("")
            panel.select_object(m31)
            panel.show_time(datetime(2026, 11, 17, 22, 0, tzinfo=UTC))
            await settle()
            for width, height in SIZES:
                window.resize(width, height)
                for index, name in enumerate(("search", "tonight", "site", "frames")):
                    panel.sidebar.setCurrentIndex(index)
                    await shot(f"{name}-{width}")
            panel.frame.setCurrentIndex(panel.frame.findData(ViewFrame.EQUATORIAL.value))
            panel.sidebar.setCurrentIndex(0)
            chart.center_on(m31)
            await shot("equatorial-m31-1440")
            window.mount.disconnect_device.click()
            await controller.mount._operation
            assert chart.renderer.mount_position is None
            assert not sites.from_mount.isEnabled()
            window.close()
        except BaseException as exc:
            failures.append(exc)
            controller.close()

    with loop:
        loop.create_task(workflow())
        loop.run_forever()
    if failures:
        raise failures[0]
    assert window.allow_close
    print("Sky atlas sites, mount provenance, views, frames, tonight and bodies passed")


if __name__ == "__main__":
    main()
