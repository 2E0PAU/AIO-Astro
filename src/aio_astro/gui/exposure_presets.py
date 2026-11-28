"""Evidence-backed exposure presets; choosing one only fills pending edits."""

from PySide6.QtCore import Signal
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QComboBox, QGroupBox, QLabel, QSizePolicy, QVBoxLayout

from aio_astro.domain.exposure_presets import ExposurePreset, PresetPurpose, problem
from aio_astro.domain.imaging import CameraControls

PLACEHOLDER = "Choose a preset to fill pending edits…"
APPLY_HINT = (
    "A preset never changes the camera by itself: it fills the pending gain (and filter), "
    "then press Apply camera settings and Apply filter. Gain is one camera setting, so "
    "centring, autofocus and the sequence all use the applied gain."
)
DESTINATION = {
    PresetPurpose.SCIENCE: "Capture exposure",
    PresetPurpose.PLATE_SOLVE: "Plate solving › Pointing exposure",
    PresetPurpose.AUTOFOCUS: "Focus › Exposure",
}


class ExposurePresetPanel(QGroupBox):
    chosen = Signal(object)  # ExposurePreset

    def __init__(self) -> None:
        super().__init__("Seestar exposure presets")
        self._presets: tuple[ExposurePreset, ...] = ()
        self._loading = False
        self.combo = QComboBox()
        self.combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.combo.setMinimumContentsLength(24)
        self.combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.notes = QLabel()
        self.notes.setWordWrap(True)
        self.hint = QLabel(APPLY_HINT)
        self.hint.setWordWrap(True)
        self.hint.setObjectName("muted")
        layout = QVBoxLayout(self)
        layout.addWidget(self.combo)
        layout.addWidget(self.notes)
        layout.addWidget(self.hint)
        # activated: every user choice, including choosing the same preset again.
        self.combo.activated.connect(self._selected)
        self.show_presets((), CameraControls())

    @property
    def presets(self) -> tuple[ExposurePreset, ...]:
        return self._presets

    def show_presets(self, presets, controls: CameraControls) -> None:
        """List ``presets``; those the camera cannot use are shown disabled with why."""
        previous, previous_notes = self.combo.currentData(), self.notes.text()
        self._loading = True
        try:
            self._presets = tuple(presets)
            self.combo.clear()
            self.combo.addItem(PLACEHOLDER, None)
            model = self.combo.model()
            assert isinstance(model, QStandardItemModel)
            unavailable = 0
            for preset in self._presets:
                reason = problem(preset, controls)
                text = preset.label if reason is None else f"{preset.label} — unavailable"
                self.combo.addItem(text, preset)
                item = model.item(self.combo.count() - 1)
                item.setToolTip(
                    f"{preset.evidence}\n{preset.mounting_note}"
                    + (f"\nUnavailable: {reason}" if reason else "")
                )
                if reason:
                    item.setEnabled(False)
                    unavailable += 1
            self.notes.setText(
                f"{len(self._presets)} presets for this camera"
                + (f" · {unavailable} outside the reported limits" if unavailable else "")
                + ". Hover a preset for its evidence."
            )
            # A refresh or Apply keeps showing the preset that was chosen, if still usable.
            row = self.index_of(previous) if isinstance(previous, ExposurePreset) else -1
            if row > 0 and model.item(row).isEnabled():
                self.combo.setCurrentIndex(row)
                self.notes.setText(previous_notes)
        finally:
            self._loading = False
        self.setVisible(bool(self._presets))

    def index_of(self, preset: ExposurePreset) -> int:
        """Combo row of ``preset`` (-1 when it is not listed)."""
        return next(
            (row for row in range(1, self.combo.count()) if self.combo.itemData(row) == preset),
            -1,
        )

    def is_available(self, preset: ExposurePreset) -> bool:
        index = self.index_of(preset)
        return index > 0 and self.combo.model().item(index).isEnabled()

    def describe(self, preset: ExposurePreset, filled: list[str], skipped: list[str]) -> None:
        """Show what a chosen preset filled, its evidence and what to press next."""
        lines = [
            f"{'EXPERIMENTAL · ' if preset.experimental else ''}{preset.evidence}",
            f"Mounting: {preset.mounting_note}.",
            "Filled (pending): " + ", ".join(filled) + ".",
        ]
        if skipped:
            lines.append("Not filled: " + "; ".join(skipped) + ".")
        self.notes.setText("\n".join(lines))

    def _selected(self, index: int) -> None:
        if self._loading or index <= 0:
            return
        preset = self.combo.itemData(index)
        if isinstance(preset, ExposurePreset) and self.combo.model().item(index).isEnabled():
            self.chosen.emit(preset)
