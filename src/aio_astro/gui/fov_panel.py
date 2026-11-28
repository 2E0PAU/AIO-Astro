"""Field-of-view frame selection and the optical-train editor.

The panel holds the user's optical trains, lets them tick the ones drawn as frames on
the atlas and edits trains through ``TrainEditor``. Persistence is the controller's job:
every user edit emits ``trains_edited`` with the complete list.
"""

from math import ceil

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from aio_astro.domain.optics import (
    DEFAULT_TRAINS,
    MAX_BINNING,
    MAX_FACTOR,
    MAX_NAME_LENGTH,
    MAX_NOTES_LENGTH,
    MIN_FACTOR,
    MODIFIER_PRESETS,
    NO_MODIFIER,
    SENSOR_PRESETS,
    TELESCOPE_PRESETS,
    FocalModifier,
    Mounting,
    OpticalTrain,
    SensorSpec,
    TelescopeSpec,
    TrainPurpose,
)
from aio_astro.gui.fov_frame import (
    FRAME_COLORS,
    FovFrame,
    format_angle,
    format_fov,
    mounting_text,
)

ANCHOR_SELECTED = "selected"
ANCHOR_VIEW = "view"
ANCHOR_MOUNT = "mount"
ANCHOR_MODES = (
    ("Selected target", ANCHOR_SELECTED),
    ("View centre", ANCHOR_VIEW),
    ("Mount pointing", ANCHOR_MOUNT),
)
PURPOSE_LABELS = {
    TrainPurpose.DEEP_SKY: "Deep sky",
    TrainPurpose.PLANETARY: "Planetary",
    TrainPurpose.GENERAL: "General",
}
MOUNTING_LABELS = {Mounting.EQUATORIAL: "Equatorial", Mounting.ALT_AZ: "Alt-az"}
CUSTOM = "Custom"

# Rule-of-thumb sampling bands, documented in the hints themselves.
DEEP_SKY_SEEING_ARCSEC = (2.0, 4.0)  # typical portable-site seeing, FWHM
SAMPLES_PER_FWHM = (2.0, 3.0)  # pixels across the seeing disc
PLANETARY_RATIO_PER_UM = (3.0, 5.0)  # lucky-imaging f/ratio per µm of pixel pitch

# The dark theme's default check indicator is nearly invisible on the list background. A
# ticked box is amber with a dark tick (drawn by ``CheckTickDelegate``), which stays distinct
# from the blue selection highlight.
CHECKED_FILL = "#f2b134"
CHECK_TICK = "#10161f"
_INDICATOR_STYLE = f"""
    QListWidget::indicator {{ width: 13px; height: 13px; border: 1px solid #6f87a1;
                             border-radius: 3px; background: #0d131c; }}
    QListWidget::indicator:checked,
    QListWidget::indicator:checked:selected {{ background: {CHECKED_FILL};
                                              border-color: {CHECK_TICK}; }}
    QListWidget::indicator:unchecked:selected {{ background: #0d131c; border-color: #dfe8f2; }}
"""
FRAMES_HINT = "Tick a train, select a target, then Zoom to frame."
_TRAIN_ROLE = Qt.ItemDataRole.UserRole
_COLOR_ROLE = Qt.ItemDataRole.UserRole + 1


def sampling_hint(train: OpticalTrain) -> str:
    """Rule-of-thumb sampling advice for the train's purpose (not a measurement)."""
    if train.purpose is TrainPurpose.PLANETARY:
        pixel_um = train.sensor.pixel_um * train.binning
        low, high = (factor * pixel_um for factor in PLANETARY_RATIO_PER_UM)
        ratio = train.focal_ratio
        if ratio < low:
            verdict = "undersampled for planetary detail; a Barlow or Powermate would help"
        elif ratio > high:
            verdict = "oversampled; expect a dim image for the extra image scale"
        else:
            verdict = "well matched for planetary lucky imaging"
        return (
            f"Planetary: f/{ratio:.1f} vs about f/{low:.1f}–f/{high:.1f} for "
            f"{pixel_um:g} µm pixels — {verdict}"
        )
    scale = train.pixel_scale_arcsec
    finest = DEEP_SKY_SEEING_ARCSEC[0] / SAMPLES_PER_FWHM[1]
    coarsest = DEEP_SKY_SEEING_ARCSEC[1] / SAMPLES_PER_FWHM[0]
    seeing = f"{DEEP_SKY_SEEING_ARCSEC[0]:g}–{DEEP_SKY_SEEING_ARCSEC[1]:g}″ seeing"
    if scale < finest:
        unbinned = scale / train.binning
        binning = min(MAX_BINNING, ceil(finest / unbinned))
        advice = f"; try {binning}×{binning} binning" if binning > train.binning else ""
        return f"{scale:.2f}″/px is oversampled for {seeing}{advice}"
    if scale > coarsest:
        return f"{scale:.2f}″/px is undersampled for {seeing}; stars may look square (wide field)"
    return f"{scale:.2f}″/px is well sampled for {seeing}"


def train_brief(train: OpticalTrain) -> str:
    """Two-line optics summary for the selected-train readout (full text in the tooltip)."""
    nominal = " (nominal)" if train.nominal else ""
    return (
        f"{train.effective_focal_length_mm:.0f} mm{nominal} · f/{train.focal_ratio:.2f} · "
        f"{train.pixel_scale_arcsec:.2f}″/px · FOV {format_fov(train)}\n"
        f"{PURPOSE_LABELS[train.purpose]} · {MOUNTING_LABELS[train.mounting]} mounting"
    )


def train_summary(train: OpticalTrain, *, notes: bool = True) -> str:
    """Multi-line description for tooltips and the editor readout."""
    modifier = "" if train.modifier.factor == 1.0 else f" · {train.modifier.name}"
    nominal = " (nominal)" if train.nominal else ""
    lines = [
        train.name,
        f"{train.telescope.name}{modifier} · {train.sensor.name}",
        f"Effective focal length {train.effective_focal_length_mm:.0f} mm{nominal} · "
        f"f/{train.focal_ratio:.2f} · {train.telescope.aperture_mm:g} mm aperture",
        f"{train.pixel_scale_arcsec:.2f}″/px at bin {train.binning} · "
        f"{train.width_px_binned} × {train.height_px_binned} px",
        f"FOV {format_fov(train)} (diagonal {format_angle(train.fov_diagonal_deg)})",
        f"{PURPOSE_LABELS[train.purpose]} · {mounting_text(train.mounting)}",
    ]
    if train.nominal:
        lines.append(
            "Nominal factor: it depends on spacing — confirm the scale with a plate solve."
        )
    if notes and train.notes:
        lines.append(train.notes)
    return "\n".join(lines)


def swatch(color: QColor, size_px: int = 14) -> QIcon:
    """Square colour icon with a thin outline for the train list."""
    pixmap = QPixmap(size_px, size_px)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setPen(QColor("#0d131c"))
    painter.setBrush(color)
    painter.drawRoundedRect(1, 1, size_px - 2, size_px - 2, 3, 3)
    painter.end()
    return QIcon(pixmap)


class CheckTickDelegate(QStyledItemDelegate):
    """Draw a tick mark inside ticked check boxes (the stylesheet only fills the box)."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        super().paint(painter, option, index)
        if index.data(Qt.ItemDataRole.CheckStateRole) != Qt.CheckState.Checked.value:
            return
        view = QStyleOptionViewItem(option)
        self.initStyleOption(view, index)
        widget = option.widget
        style = widget.style() if widget is not None else QApplication.style()
        box = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemCheckIndicator, view, widget
        ).toRectF()
        if box.isEmpty():
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(CHECK_TICK), max(1.6, box.width() / 6.5))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        w, h, x, y = box.width(), box.height(), box.x(), box.y()
        painter.drawPolyline(
            [
                QPointF(x + 0.22 * w, y + 0.52 * h),
                QPointF(x + 0.42 * w, y + 0.72 * h),
                QPointF(x + 0.78 * w, y + 0.28 * h),
            ]
        )
        painter.restore()


class FovPanel(QGroupBox):
    """Tick optical trains to draw their sensor frames; add, edit and remove trains."""

    frames_changed = Signal()
    zoom_requested = Signal(object)  # OpticalTrain
    trains_edited = Signal(object)  # every train, after a user edit, for persistence

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Field-of-view frames", parent)
        self._updating = False
        self.trains = QListWidget()
        self.trains.setToolTip("Tick a train to draw its frame on the atlas")
        self.trains.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.trains.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.trains.setMinimumHeight(170)
        self.trains.setStyleSheet(_INDICATOR_STYLE)
        self.trains.setItemDelegate(CheckTickDelegate(self.trains))
        self.trains.itemChanged.connect(self._item_changed)
        self.trains.currentItemChanged.connect(lambda *_: self._refresh())
        self.trains.itemDoubleClicked.connect(lambda _item: self._edit())
        self.details = QLabel("Select an optical train")
        self.details.setObjectName("muted")
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.rotation = QDoubleSpinBox()
        self.rotation.setRange(0, 360)
        self.rotation.setDecimals(1)
        self.rotation.setSingleStep(5)
        self.rotation.setWrapping(True)
        self.rotation.setSuffix("°")
        self.rotation.setToolTip(
            "Equatorial trains: position angle of the frame's height axis, east of north.\n"
            "Alt-az trains: angle from the vertical, so the frame turns with the sky."
        )
        self.rotation.valueChanged.connect(lambda _value: self.frames_changed.emit())
        self.anchor = QComboBox()
        for label, mode in ANCHOR_MODES:
            self.anchor.addItem(label, mode)
        self.anchor.setToolTip("Where the frames are centred on the chart")
        self.anchor.currentIndexChanged.connect(lambda _index: self.frames_changed.emit())
        self.zoom = QPushButton("Zoom to frame")
        self.zoom.clicked.connect(self._zoom)
        self.add = QPushButton("New…")
        self.add.clicked.connect(self._add)
        self.edit = QPushButton("Edit…")
        self.edit.clicked.connect(self._edit)
        self.remove = QPushButton("Remove")
        self.remove.clicked.connect(self._remove)
        self.reset = QPushButton("Restore defaults")
        self.reset.clicked.connect(self._reset)

        form = QFormLayout()
        form.addRow("Frame angle (PA)", self.rotation)
        form.addRow("Centre on", self.anchor)
        buttons = QGridLayout()
        buttons.addWidget(self.zoom, 0, 0, 1, 2)
        buttons.addWidget(self.add, 1, 0)
        buttons.addWidget(self.edit, 1, 1)
        buttons.addWidget(self.remove, 2, 0)
        buttons.addWidget(self.reset, 2, 1)
        layout = QVBoxLayout(self)
        self.hint = QLabel(FRAMES_HINT)
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        layout.addWidget(self.trains, 1)
        layout.addWidget(self.details)
        layout.addLayout(form)
        layout.addLayout(buttons)
        self._refresh()

    # Public API ---------------------------------------------------------------------------

    def set_trains(self, trains) -> None:
        """Show ``trains``; ticks are kept for trains whose names survive."""
        checked = {frame.train.name for frame in self.frames()}
        current = self.current_train()
        self._updating = True
        try:
            self.trains.clear()
            for index, train in enumerate(trains):
                item = self._item(train, QColor(FRAME_COLORS[index % len(FRAME_COLORS)]))
                item.setCheckState(
                    Qt.CheckState.Checked if train.name in checked else Qt.CheckState.Unchecked
                )
                self.trains.addItem(item)
                if current is not None and train.name == current.name:
                    self.trains.setCurrentItem(item)
        finally:
            self._updating = False
        self._refresh()
        self.frames_changed.emit()

    def optical_trains(self) -> tuple[OpticalTrain, ...]:
        """Every train in list order (``trains`` is the list widget itself)."""
        return tuple(item.data(_TRAIN_ROLE) for item in self._items())

    def frames(self) -> list[FovFrame]:
        """Ticked trains with their colours, in list order."""
        return [
            FovFrame(item.data(_TRAIN_ROLE), QColor(item.data(_COLOR_ROLE)))
            for item in self._items()
            if item.checkState() == Qt.CheckState.Checked
        ]

    def current_train(self) -> OpticalTrain | None:
        """The highlighted train, ticked or not."""
        item = self.trains.currentItem()
        return None if item is None else item.data(_TRAIN_ROLE)

    def ticked_names(self) -> tuple[str, ...]:
        """Names of the ticked trains, in list order."""
        return tuple(frame.train.name for frame in self.frames())

    def restore(self, ticked, angle_deg: float, anchor: str) -> None:
        """Re-apply a remembered selection: ticks by train name, frame angle and anchor.

        Names that no longer exist are ignored; an anchor that is unavailable now (mount
        pointing without a mount) falls back to the selected target.
        """
        wanted = set(ticked)
        self._updating = True
        try:
            for item in self._items():
                item.setCheckState(
                    Qt.CheckState.Checked
                    if item.data(_TRAIN_ROLE).name in wanted
                    else Qt.CheckState.Unchecked
                )
            if self.trains.currentItem() is None:
                first = next(
                    (i for i in self._items() if i.checkState() == Qt.CheckState.Checked), None
                )
                if first is not None:
                    self.trains.setCurrentItem(first)
            self.rotation.blockSignals(True)
            self.rotation.setValue(angle_deg % 360.0)
            self.rotation.blockSignals(False)
            index = self.anchor.findData(anchor)
            item = self.anchor.model().item(index) if index >= 0 else None
            if item is None or not item.isEnabled():
                index = self.anchor.findData(ANCHOR_SELECTED)
            self.anchor.blockSignals(True)
            self.anchor.setCurrentIndex(index)
            self.anchor.blockSignals(False)
        finally:
            self._updating = False
        self._refresh()
        self.frames_changed.emit()

    def anchor_mode(self) -> str:
        """``"selected"``, ``"view"`` or ``"mount"``."""
        return self.anchor.currentData()

    def rotation_deg(self) -> float:
        """Frame angle in degrees, in [0, 360)."""
        return self.rotation.value() % 360.0

    def set_mount_available(self, available: bool) -> None:
        """Enable "Mount pointing" only while a mount position is known."""
        index = self.anchor.findData(ANCHOR_MOUNT)
        item = self.anchor.model().item(index)
        item.setEnabled(available)
        item.setToolTip("" if available else "Connect a mount to centre frames on its pointing")
        if not available and self.anchor_mode() == ANCHOR_MOUNT:
            self.anchor.setCurrentIndex(self.anchor.findData(ANCHOR_SELECTED))

    # Internals ----------------------------------------------------------------------------

    def _items(self) -> list[QListWidgetItem]:
        return [self.trains.item(row) for row in range(self.trains.count())]

    def _item(self, train: OpticalTrain, color: QColor) -> QListWidgetItem:
        item = QListWidgetItem(train.name)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self._update_item(item, train, color)
        return item

    def _update_item(self, item: QListWidgetItem, train: OpticalTrain, color: QColor) -> None:
        item.setText(train.name)
        item.setData(_TRAIN_ROLE, train)
        item.setData(_COLOR_ROLE, color.name())
        item.setIcon(swatch(color))
        item.setToolTip(train_summary(train))

    def _next_color(self) -> QColor:
        used = {item.data(_COLOR_ROLE) for item in self._items()}
        for name in FRAME_COLORS:
            if name not in used:
                return QColor(name)
        return QColor(FRAME_COLORS[self.trains.count() % len(FRAME_COLORS)])

    def _item_changed(self, _item: QListWidgetItem) -> None:
        if not self._updating:
            self.frames_changed.emit()

    def _refresh(self) -> None:
        train = self.current_train()
        for button in (self.zoom, self.edit, self.remove):
            button.setEnabled(train is not None)
        self.details.setText("Select an optical train" if train is None else train_brief(train))
        self.details.setToolTip("" if train is None else train_summary(train))

    def _names(self, excluding: str | None = None) -> set[str]:
        return {train.name for train in self.optical_trains() if train.name != excluding}

    def _zoom(self) -> None:
        item = self.trains.currentItem()
        if item is None:
            return
        if item.checkState() != Qt.CheckState.Checked:
            item.setCheckState(Qt.CheckState.Checked)  # Emits frames_changed.
        self.zoom_requested.emit(item.data(_TRAIN_ROLE))

    def _add(self) -> None:
        template = self.current_train()
        train = self._run_editor(template, self._names(), new=True)
        if train is None:
            return
        self._updating = True
        try:
            item = self._item(train, self._next_color())
            item.setCheckState(Qt.CheckState.Checked)
            self.trains.addItem(item)
            self.trains.setCurrentItem(item)
        finally:
            self._updating = False
        self._edited()

    def _edit(self) -> None:
        item = self.trains.currentItem()
        if item is None:
            return
        original = item.data(_TRAIN_ROLE)
        train = self._run_editor(original, self._names(excluding=original.name), new=False)
        if train is None or train == original:
            return
        self._updating = True
        try:
            self._update_item(item, train, QColor(item.data(_COLOR_ROLE)))
        finally:
            self._updating = False
        self._edited()

    def _remove(self) -> None:
        item = self.trains.currentItem()
        if item is None:
            return
        name = item.data(_TRAIN_ROLE).name
        if not self._confirm("Remove optical train", f"Remove the optical train {name!r}?"):
            return
        self._updating = True
        try:
            self.trains.takeItem(self.trains.row(item))
        finally:
            self._updating = False
        self._edited()

    def _reset(self) -> None:
        if self._confirm(
            "Restore default trains",
            "Replace every optical train with the built-in defaults? "
            "Custom trains and edits will be lost.",
        ):
            self.set_trains(DEFAULT_TRAINS)
            self.trains_edited.emit(self.optical_trains())

    def _edited(self) -> None:
        self._refresh()
        self.frames_changed.emit()
        self.trains_edited.emit(self.optical_trains())

    def _run_editor(
        self, train: OpticalTrain | None, taken: set[str], *, new: bool
    ) -> OpticalTrain | None:
        """Show the modal editor; returns the accepted train (tests replace this)."""
        editor = TrainEditor(train, taken, new=new, parent=self)
        if editor.exec() != QDialog.DialogCode.Accepted:
            return None
        return editor.result_train

    def _confirm(self, title: str, text: str) -> bool:
        """Ask before a destructive change (tests replace this method)."""
        answer = QMessageBox.question(self, title, text)
        return answer == QMessageBox.StandardButton.Yes


class TrainEditor(QDialog):
    """Edit one optical train from presets or custom values with a live readout."""

    def __init__(
        self,
        train: OpticalTrain | None = None,
        taken_names=(),
        *,
        new: bool | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        new = train is None if new is None else new
        self.setWindowTitle("New optical train" if new else "Edit optical train")
        self._taken = {name.strip() for name in taken_names}
        self._updating = False
        self.result_train: OpticalTrain | None = None

        self.name = QLineEdit()
        self.name.setMaxLength(MAX_NAME_LENGTH)
        self.name.setPlaceholderText("Generated from the components when left blank")
        self.mounting = QComboBox()
        for mounting, label in MOUNTING_LABELS.items():
            self.mounting.addItem(label, mounting)
        self.mounting_hint = QLabel()
        self.mounting_hint.setObjectName("muted")
        self.mounting_hint.setWordWrap(True)
        self.purpose = QComboBox()
        for purpose, label in PURPOSE_LABELS.items():
            self.purpose.addItem(label, purpose)

        self.telescope_preset = _preset_combo(TELESCOPE_PRESETS)
        self.telescope_name = QLineEdit()
        self.telescope_name.setMaxLength(MAX_NAME_LENGTH)
        self.aperture = _double(1, 5000, 1, " mm")
        self.focal_length = _double(1, 50000, 1, " mm")

        self.modifier_preset = _preset_combo(MODIFIER_PRESETS)
        self.modifier_name = QLineEdit()
        self.modifier_name.setMaxLength(MAX_NAME_LENGTH)
        self.factor = _double(MIN_FACTOR, MAX_FACTOR, 3, "×")
        self.factor.setSingleStep(0.05)
        self.factor.setToolTip("Below 1 for a reducer, above 1 for a Barlow; 1 for none")
        self.nominal = QCheckBox("Nominal factor (depends on spacing)")

        self.sensor_preset = _preset_combo(SENSOR_PRESETS)
        self.sensor_name = QLineEdit()
        self.sensor_name.setMaxLength(MAX_NAME_LENGTH)
        self.width_px = _integer(1, 100_000, " px")
        self.height_px = _integer(1, 100_000, " px")
        self.pixel_um = _double(0.1, 50, 3, " µm")
        self.colour = QCheckBox("One-shot colour (Bayer) sensor")
        self.binning = _integer(1, MAX_BINNING, "")
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("Optional, e.g. spacing, mount or adapter details")
        self.notes.setFixedHeight(70)

        self.readout = QLabel()
        self.readout.setWordWrap(True)
        self.readout.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.error = QLabel()
        self.error.setObjectName("error")
        self.error.setWordWrap(True)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        general = QFormLayout()
        general.addRow("Name", self.name)
        general.addRow("Purpose", self.purpose)
        general.addRow("Mounting", self.mounting)
        general.addRow("", self.mounting_hint)
        telescope = _group(
            "Telescope",
            ("Preset", self.telescope_preset),
            ("Name", self.telescope_name),
            ("Aperture", self.aperture),
            ("Focal length", self.focal_length),
        )
        modifier = _group(
            "Reducer / Barlow",
            ("Preset", self.modifier_preset),
            ("Name", self.modifier_name),
            ("Factor", self.factor),
            ("", self.nominal),
        )
        sensor = _group(
            "Camera sensor",
            ("Preset", self.sensor_preset),
            ("Name", self.sensor_name),
            ("Width", self.width_px),
            ("Height", self.height_px),
            ("Pixel size", self.pixel_um),
            ("", self.colour),
            ("Binning", self.binning),
        )
        columns = QHBoxLayout()
        left = QVBoxLayout()
        left.addWidget(telescope)
        left.addWidget(modifier)
        columns.addLayout(left)
        columns.addWidget(sensor)
        layout = QVBoxLayout(self)
        layout.addLayout(general)
        layout.addLayout(columns)
        layout.addWidget(QLabel("Notes"))
        layout.addWidget(self.notes)
        layout.addWidget(self.readout)
        layout.addWidget(self.error)
        layout.addWidget(self.buttons)

        self._fill(train or _starter_train())
        if new:
            self._updating = True
            self.name.clear()
            self._updating = False
        self.telescope_preset.currentIndexChanged.connect(self._telescope_preset)
        self.modifier_preset.currentIndexChanged.connect(self._modifier_preset)
        self.sensor_preset.currentIndexChanged.connect(self._sensor_preset)
        for line in (self.name, self.telescope_name, self.modifier_name, self.sensor_name):
            line.textChanged.connect(self._changed)
        for spin in (
            self.aperture,
            self.focal_length,
            self.factor,
            self.width_px,
            self.height_px,
            self.pixel_um,
            self.binning,
        ):
            spin.valueChanged.connect(self._changed)
        for box in (self.nominal, self.colour):
            box.toggled.connect(self._changed)
        for combo in (self.mounting, self.purpose):
            combo.currentIndexChanged.connect(self._changed)
        self.notes.textChanged.connect(self._changed)
        self._changed()

    def train(self) -> OpticalTrain:
        """The train described by the fields; raises ValueError naming what to fix."""
        telescope = TelescopeSpec(
            self.telescope_name.text(), self.aperture.value(), self.focal_length.value()
        )
        modifier = FocalModifier(
            self.modifier_name.text(), self.factor.value(), self.nominal.isChecked()
        )
        sensor = SensorSpec(
            self.sensor_name.text(),
            self.width_px.value(),
            self.height_px.value(),
            self.pixel_um.value(),
            self.colour.isChecked(),
        )
        name = self.name.text().strip() or _component_name(telescope, modifier, sensor)
        if name in self._taken:
            raise ValueError(f"An optical train named {name!r} already exists; choose another")
        notes = self.notes.toPlainText().strip()
        if len(notes) > MAX_NOTES_LENGTH:
            raise ValueError(f"Notes must be at most {MAX_NOTES_LENGTH} characters")
        return OpticalTrain(
            name,
            telescope,
            sensor,
            modifier,
            self.binning.value(),
            self.purpose.currentData(),
            notes,
            self.mounting.currentData(),
        )

    def accept(self) -> None:
        try:
            self.result_train = self.train()
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        super().accept()

    # Internals ----------------------------------------------------------------------------

    def _fill(self, train: OpticalTrain) -> None:
        self._updating = True
        try:
            self.name.setText(train.name)
            _select(self.purpose, train.purpose)
            _select(self.mounting, train.mounting)
            self._set_telescope(train.telescope)
            self._set_modifier(train.modifier)
            self._set_sensor(train.sensor)
            self.binning.setValue(train.binning)
            self.notes.setPlainText(train.notes)
        finally:
            self._updating = False

    def _set_telescope(self, telescope: TelescopeSpec) -> None:
        self.telescope_name.setText(telescope.name)
        self.aperture.setValue(telescope.aperture_mm)
        self.focal_length.setValue(telescope.focal_length_mm)

    def _set_modifier(self, modifier: FocalModifier) -> None:
        self.modifier_name.setText(modifier.name)
        self.factor.setValue(modifier.factor)
        self.nominal.setChecked(modifier.nominal)

    def _set_sensor(self, sensor: SensorSpec) -> None:
        self.sensor_name.setText(sensor.name)
        self.width_px.setValue(sensor.width_px)
        self.height_px.setValue(sensor.height_px)
        self.pixel_um.setValue(sensor.pixel_um)
        self.colour.setChecked(sensor.colour)

    def _apply_preset(self, combo: QComboBox, setter) -> None:
        preset = combo.currentData()
        if self._updating or preset is None:
            return
        self._updating = True
        try:
            setter(preset)
        finally:
            self._updating = False
        self._changed()

    def _telescope_preset(self, _index: int) -> None:
        self._apply_preset(self.telescope_preset, self._set_telescope)

    def _modifier_preset(self, _index: int) -> None:
        self._apply_preset(self.modifier_preset, self._set_modifier)

    def _sensor_preset(self, _index: int) -> None:
        self._apply_preset(self.sensor_preset, self._set_sensor)

    def _sync_presets(self) -> None:
        """Point each preset combo at the preset matching the fields, else "Custom"."""
        try:
            components = (
                TelescopeSpec(
                    self.telescope_name.text(), self.aperture.value(), self.focal_length.value()
                ),
                FocalModifier(
                    self.modifier_name.text(), self.factor.value(), self.nominal.isChecked()
                ),
                SensorSpec(
                    self.sensor_name.text(),
                    self.width_px.value(),
                    self.height_px.value(),
                    self.pixel_um.value(),
                    self.colour.isChecked(),
                ),
            )
        except ValueError:
            components = (None, None, None)
        for combo, component in zip(
            (self.telescope_preset, self.modifier_preset, self.sensor_preset),
            components,
            strict=True,
        ):
            index = max(_find(combo, component), 0) if component is not None else 0
            if combo.currentIndex() != index:
                combo.blockSignals(True)
                combo.setCurrentIndex(index)
                combo.blockSignals(False)

    def _changed(self, *_args) -> None:
        if self._updating:
            return
        self._sync_presets()
        self.mounting_hint.setText(mounting_text(self.mounting.currentData()))
        try:
            train = self.train()
        except ValueError as exc:
            self.readout.setText("")
            self.error.setText(str(exc))
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            return
        self.error.setText("")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
        self.readout.setText(f"{train_summary(train, notes=False)}\n{sampling_hint(train)}")


def _starter_train() -> OpticalTrain:
    return OpticalTrain(
        "New train", TELESCOPE_PRESETS[0], SENSOR_PRESETS[0], NO_MODIFIER, purpose="deep-sky"
    )


def _component_name(telescope: TelescopeSpec, modifier: FocalModifier, sensor: SensorSpec) -> str:
    parts = [telescope.name]
    if modifier.factor != 1.0:
        parts.append(modifier.name)
    parts.append(sensor.name)
    return " + ".join(parts)[:MAX_NAME_LENGTH].strip()


def _preset_combo(presets) -> QComboBox:
    combo = QComboBox()
    combo.addItem(CUSTOM, None)
    for preset in presets:
        combo.addItem(preset.name, preset)
    return combo


def _find(combo: QComboBox, value: object) -> int:
    """Row whose item data equals ``value`` by Python equality, else -1."""
    return next((row for row in range(combo.count()) if combo.itemData(row) == value), -1)


def _select(combo: QComboBox, value: object) -> None:
    index = _find(combo, value)
    if index >= 0:
        combo.setCurrentIndex(index)


def _double(minimum: float, maximum: float, decimals: int, suffix: str) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(minimum, maximum)
    spin.setDecimals(decimals)
    spin.setSuffix(suffix)
    return spin


def _integer(minimum: int, maximum: int, suffix: str) -> QSpinBox:
    spin = QSpinBox()
    spin.setRange(minimum, maximum)
    spin.setSuffix(suffix)
    return spin


def _group(title: str, *rows: tuple[str, QWidget]) -> QGroupBox:
    box = QGroupBox(title)
    form = QFormLayout(box)
    for label, widget in rows:
        form.addRow(label, widget)
    return box
