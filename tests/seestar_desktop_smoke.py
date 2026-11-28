"""Seestar presets, solve height, field-rotation advice and exposure ladder in real Qt.

Uses a local Alpaca peer that reports the Seestar S30 Pro telephoto name and limits; it
never contacts actual hardware. Optional second argument: a folder for screenshots.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

import httpx
import numpy as np
from astropy.io import fits
from imaging_peer import ImagingPeer
from PySide6.QtWidgets import QApplication
from qasync import QEventLoop

from aio_astro.adapters.alpaca.client import AlpacaClient
from aio_astro.domain.models import Target
from aio_astro.domain.optics import DEFAULT_TRAINS
from aio_astro.gui.controller import Controller
from aio_astro.gui.theme import apply_theme
from aio_astro.gui.window import MainWindow
from aio_astro.services import accessories, equipment

SEESTAR_NAME = "Seestar S30P-PCD Telephoto Camera"
ALT_AZ, EQ = "Seestar S30 Pro", "Seestar S30 Pro · EQ mode (wedge)"
SEESTAR_HEIGHT = next(t for t in DEFAULT_TRAINS if t.name == ALT_AZ).fov_height_deg
# Circumpolar from the default planning site (51.48° N): always 46–57° high near north,
# so the advisory has a short, time-independent limit (a few seconds).
NGC188 = Target("NGC 188", 0.7987, 85.244)


def star_field(width=160, height=120, stars=40, seed=3):
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[:height, :width]
    image = rng.normal(1300, 8, (height, width))
    for _ in range(stars):
        sx, sy = rng.uniform(12, width - 12), rng.uniform(12, height - 12)
        image += rng.uniform(800, 6000) * np.exp(-((x - sx) ** 2 + (y - sy) ** 2) / 4.0)
    data = np.clip(image, 0, 65535).astype(np.uint16)
    return data.T.tolist()  # Alpaca ImageArray is [x][y]


def main() -> None:
    assert os.environ.get("AIO_ASTRO_CONFIG_DIR"), "Set AIO_ASTRO_CONFIG_DIR (never real config)"
    output = Path(sys.argv[1])
    shots = Path(sys.argv[2]) if len(sys.argv) > 2 else output
    shots.mkdir(parents=True, exist_ok=True)
    peer = ImagingPeer()
    peer.camera.update(name=SEESTAR_NAME, gain=80, offset=0, offsetmin=0, offsetmax=0)
    peer.image_array = star_field()
    # Like the real Seestar: exposure timing properties are NotImplemented (1024).
    for name in ("lastexposurestarttime", "lastexposureduration"):
        peer.errors[("GET", "camera", name)] = 1024

    def client(endpoint):
        return AlpacaClient(endpoint, transport=httpx.MockTransport(peer.handle))

    accessories.AlpacaClient = equipment.AlpacaClient = client
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)
    window = MainWindow()
    controller = Controller(window)
    window.show()
    failures = []
    presets = window.imaging.presets

    def camera_puts():
        return [c for kind, c, _ in peer.writes if kind == "camera" and c != "connected"]

    def shot(name):
        app.processEvents()
        assert window.size().width() == 1180 and window.size().height() == 900
        assert window.grab().save(str(shots / f"seestar-{name}.png"))

    async def finish_imaging():
        await controller.imaging._task
        await asyncio.sleep(0)

    async def connect_camera():
        window.equipment.source.setCurrentIndex(1)
        window.equipment.endpoint.setCurrentText("http://alpaca.test")
        await controller._camera_connect()

    def choose(preset):
        # A user's choice emits activated, even when the same preset is chosen again.
        row = presets.index_of(preset)
        presets.combo.setCurrentIndex(row)
        presets.combo.activated.emit(row)

    def select_train(name):
        fov = window.sky.fov_panel
        rows = [fov.trains.item(row) for row in range(fov.trains.count())]
        fov.trains.setCurrentItem(next(item for item in rows if item.text() == name))
        assert fov.current_train().name == name

    async def workflow() -> None:
        try:
            await controller._initialize_sky()
            imaging, capture, solving = window.imaging, window.capture, window.plate_solving
            presets, camera, auxiliary = imaging.presets, imaging.camera, imaging.accessories
            assert presets.isHidden()  # no camera: no presets
            assert solving.fov.value() == 1.0
            await connect_camera()
            # Seestar telephoto connected: 13 presets, all inside the reported limits.
            assert not presets.isHidden()
            assert presets.combo.count() == 14
            model = presets.combo.model()
            assert all(model.item(row).isEnabled() for row in range(1, 14))
            # The untouched 1° default becomes the Seestar train's portrait height.
            assert abs(solving.fov.value() - SEESTAR_HEIGHT) < 1e-3, solving.fov.value()
            assert 3.9 < solving.fov.value() < 4.0
            assert "Seestar telephoto camera connected" in window.log.toPlainText()
            assert "portrait" in solving.fov_hint.text()
            assert camera_puts() == []

            # Choosing a preset fills pending edits only: no write reaches the camera.
            eq60 = next(p for p in presets.presets if p.exposure_s == 60)
            choose(eq60)
            assert camera.gain.number.value() == 200 and peer.camera["gain"] == 80
            assert capture.seconds.value() == 60
            # Choosing the same preset again after manual edits restores its values.
            camera.gain.number.setValue(100)
            capture.seconds.setValue(30)
            choose(eq60)
            assert camera.gain.number.value() == 200 and capture.seconds.value() == 60
            assert camera.apply.isEnabled() and camera.dirty
            assert not capture.start.isEnabled() and not imaging.ladder.start.isEnabled()
            assert "connect the filter wheel" in presets.notes.text()
            assert camera_puts() == []
            auxiliary.connect_devices.click()
            await finish_imaging()
            assert auxiliary.filter.currentText() == "IR"
            solve2 = next(p for p in presets.presets if p.name == "Plate solve / centring")
            choose(solve2)
            assert solving.center_exposure.value() == 2
            assert capture.seconds.value() == 60  # a solve preset fills the pointing exposure
            assert auxiliary.filter.currentText() == "LP" and auxiliary.dirty
            assert "filter LP" in presets.notes.text()
            assert camera_puts() == []
            assert not any(kind == "filterwheel" and c == "position" for kind, c, _ in peer.writes)
            window.tabs.setCurrentWidget(imaging)
            shot("presets")
            # Explicit Apply sends the gain once and reads it back; Apply filter moves the wheel.
            camera.apply.click()
            await finish_imaging()
            assert camera_puts() == ["gain"] and peer.camera["gain"] == 200
            assert not camera.dirty
            assert presets.combo.currentData() == solve2  # still shown after readback
            auxiliary.select_filter.click()
            await finish_imaging()
            assert peer.position == 2 and auxiliary.filter_current.text() == "Reported filter: LP"
            assert capture.start.isEnabled() and imaging.ladder.start.isEnabled()

            # Presets beyond driver-reported limits are disabled with the reason.
            peer.camera["exposuremax"] = 200
            camera.refresh.click()
            await finish_imaging()
            unavailable = [
                presets.combo.itemData(row).exposure_s
                for row in range(1, presets.combo.count())
                if not model.item(row).isEnabled()
            ]
            assert sorted(unavailable) == [240, 300, 300]
            assert "unavailable" in presets.combo.itemText(presets.combo.count() - 1)
            assert capture.seconds.maximum() == 200
            peer.camera["exposuremax"] = 2000
            camera.refresh.click()
            await finish_imaging()

            # Field-rotation advice: alt-az train + target, at the actual current time.
            capture.seconds.setValue(60)
            select_train(ALT_AZ)
            capture.set_target(NGC188)
            await controller.rotation._task
            await asyncio.sleep(0)
            advice = capture.rotation_label.text()
            assert not capture.rotation_label.isHidden()
            assert advice.startswith("Alt-az field rotation at NGC 188 now: ≤ "), advice
            assert "keeps corner smear ≤ 1 px" in advice
            limit = controller.rotation.limit.max_exposure_s
            assert 1 < limit < 30, limit
            assert not capture.rotation_warning.isHidden()
            assert "exceeds this limit" in capture.rotation_warning.text()
            assert capture.seconds.value() == 60  # advisory only
            assert "alt-az: field rotates" in capture.train_label.text()
            window.tabs.setCurrentWidget(capture)
            shot("capture-rotation")
            capture.seconds.setValue(1)
            assert capture.rotation_warning.isHidden()
            select_train(EQ)
            assert capture.rotation_label.isHidden()
            assert "equatorial: no field rotation" in capture.train_label.text()
            # "Use optical train" sets the solve height from the Frames selection.
            gt71 = next(t for t in DEFAULT_TRAINS if t.name.startswith("GT71"))
            select_train(gt71.name)
            solving.use_train.click()
            assert abs(solving.fov.value() - gt71.fov_height_deg) < 1e-3
            assert "from selected optical train 'GT71" in solving.status.text()
            window.tabs.setCurrentWidget(solving)
            shot("plate-solving")

            # Exposure ladder: applied gain/filter, labelled frames, never live stacked.
            select_train(ALT_AZ)
            window.live_stack.enabled.setChecked(True)
            capture.output.setText(str(output))
            ladder = imaging.ladder
            ladder.steps.setText("3, 1, 2")
            assert ladder.total.text() == "3 frames · 6 s of exposure"
            before = len(camera_puts())
            ladder.start.click()
            assert not camera.isEnabled() and not presets.isEnabled()
            assert not ladder.start.isEnabled() and ladder.cancel.isEnabled()
            assert not ladder.warning.isHidden()  # alt-az train selected
            assert not capture.start.isEnabled()
            await controller._sequence
            await asyncio.sleep(0)
            assert camera_puts()[before:] == ["startexposure"] * 3  # no setting writes
            assert ladder.table.rowCount() == 3
            assert [ladder.table.item(r, 0).text() for r in range(3)] == ["1 s", "2 s", "3 s"]
            assert ladder.recommended_s == 3
            assert "Recommended: 3 s" in ladder.recommendation.text()
            assert "not a guarantee" in ladder.recommendation.text()
            folders = list((output / "exposure-test").iterdir())
            assert len(folders) == 1
            report = json.loads((folders[0] / "exposure-ladder.json").read_text())
            assert report["status"] == "complete" and report["instrument"] == SEESTAR_NAME
            assert {s["gain"] for s in report["steps"]} == {200}
            assert {s["filter"] for s in report["steps"]} == {"LP"}
            assert any("alt-az" in note for note in report["notes"])
            for path in folders[0].glob("*.fits"):
                with fits.open(path) as hdus:
                    assert hdus[0].header["OBSPURP"] == "EXPOSURE_TEST"
                    assert hdus[0].header["OBJECT"] == "NGC 188"
            assert window.live_stack.history.rowCount() == 0
            assert controller.live_stack.stack.accepted == 0
            assert camera.isEnabled() and ladder.use.isEnabled()
            window.tabs.setCurrentWidget(imaging)
            imaging.ensureWidgetVisible(ladder.recommendation)
            shot("ladder")
            ladder.use.click()
            assert capture.seconds.value() == 3 and peer.camera["gain"] == 200

            # During a normal capture the recommendation and the target are locked.
            peer.camera["imageready"] = False
            peer.started.clear()
            capture.start.click()
            await asyncio.wait_for(peer.started.wait(), 5)
            assert not ladder.use.isEnabled() and not capture.clear_target.isEnabled()
            controller.ladder.use_recommended()
            assert capture.seconds.value() == 3 and capture.target == NGC188
            capture.cancel.click()
            await asyncio.gather(controller._sequence, return_exceptions=True)
            await asyncio.sleep(0)
            assert ladder.use.isEnabled() and capture.clear_target.isEnabled()

            # Cancel: the exposure is aborted and the partial report kept.
            peer.camera["imageready"] = False
            peer.started.clear()
            ladder.steps.setText("1, 2")
            ladder.start.click()
            await asyncio.wait_for(peer.started.wait(), 5)
            assert not capture.clear_target.isEnabled() and not ladder.use.isEnabled()
            ladder.cancel.click()
            await asyncio.gather(controller._sequence, return_exceptions=True)
            await asyncio.sleep(0)
            assert "abortexposure" in camera_puts()
            assert "cancelled" in ladder.status.text()
            peer.camera["imageready"] = True
            cancelled = [
                json.loads(p.read_text())
                for p in (output / "exposure-test").glob("*/exposure-ladder.json")
            ]
            assert sorted(r["status"] for r in cancelled) == ["cancelled", "complete"]
            assert ladder.start.isEnabled()

            # A connected mount must report tracking before the ladder exposes.
            await controller.equipment.connect_mount()
            await controller.equipment.mount.set_tracking(False)
            await controller.mount.refresh()
            exposures = len(peer.exposures)
            ladder.start.click()
            await asyncio.gather(controller._sequence, return_exceptions=True)
            await asyncio.sleep(0)
            assert "tracking off" in window.error.text(), window.error.text()
            assert len(peer.exposures) == exposures
            await controller.equipment.disconnect_mount()
            controller.mount.state = None
            controller._update_capture_actions()

            # A user-entered solve height is kept when the Seestar connects again.
            await controller._camera_disconnect()
            assert presets.isHidden()
            solving.fov.setValue(2.5)
            await connect_camera()
            assert solving.fov.value() == 2.5
            assert "kept at 2.5°" in window.log.toPlainText()
            window.close()
        except BaseException as exc:
            failures.append(exc)
            controller.close()

    with loop:
        loop.create_task(workflow())
        loop.run_forever()
    if failures:
        raise failures[0]
    print("Seestar presets, solve height, rotation advice and exposure ladder passed")


if __name__ == "__main__":
    main()
