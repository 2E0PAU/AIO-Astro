"""Composition for camera capabilities, presets, the exposure ladder and accessories."""

from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from aio_astro.gui.accessories import AccessoryPanel
from aio_astro.gui.camera_settings import CameraSettingsPanel
from aio_astro.gui.exposure_ladder import ExposureLadderPanel
from aio_astro.gui.exposure_presets import ExposurePresetPanel


class ImagingPanel(QScrollArea):
    def __init__(self) -> None:
        super().__init__()
        self.setWidgetResizable(True)
        self.presets = ExposurePresetPanel()
        self.camera = CameraSettingsPanel()
        self.accessories = AccessoryPanel()
        self.ladder = ExposureLadderPanel()
        content = QWidget()
        row = QHBoxLayout()
        for panels in ((self.camera,), (self.presets, self.accessories)):
            column = QVBoxLayout()
            for panel in panels:
                column.addWidget(panel)
            column.addStretch()
            row.addLayout(column, 1)
        layout = QVBoxLayout(content)
        layout.addLayout(row)
        layout.addWidget(self.ladder)
        layout.addStretch()
        self.setWidget(content)
