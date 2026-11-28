"""Edit the Great Red Spot reference (System II longitude, date measured, drift)."""

from datetime import date

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from aio_astro.sky.features import DEFAULT_GRS, GreatRedSpot


class GrsDialog(QDialog):
    def __init__(self, spot: GreatRedSpot, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Great Red Spot position")
        intro = QLabel(
            "The Great Red Spot drifts in System II longitude. Enter a recent measurement "
            "(JUPOS, ALPO-Japan or the BAA Jupiter Section publish them) and its drift rate."
        )
        intro.setWordWrap(True)
        self.longitude = QDoubleSpinBox()
        self.longitude.setRange(0.0, 359.9)
        self.longitude.setDecimals(1)
        self.longitude.setSuffix("°")
        self.measured = QDateEdit()
        self.measured.setCalendarPopup(True)
        self.measured.setDisplayFormat("yyyy-MM-dd")
        self.drift = QDoubleSpinBox()
        self.drift.setRange(-10.0, 10.0)
        self.drift.setDecimals(2)
        self.drift.setSuffix("° per 30 days")
        self.source = QLineEdit()
        reset = QPushButton("Built-in default")
        reset.clicked.connect(lambda: self._show(DEFAULT_GRS))
        form = QFormLayout()
        form.addRow("System II longitude", self.longitude)
        form.addRow("Measured on", self.measured)
        form.addRow("Drift", self.drift)
        form.addRow("Source", self.source)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.addButton(reset, QDialogButtonBox.ButtonRole.ResetRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self._show(spot)

    def _show(self, spot: GreatRedSpot) -> None:
        self.longitude.setValue(spot.longitude_deg)
        when = spot.measured
        self.measured.setDate(QDate(when.year, when.month, when.day))
        self.drift.setValue(spot.drift_deg_per_30d)
        self.source.setText(spot.source)

    def spot(self) -> GreatRedSpot:
        when = self.measured.date()
        return GreatRedSpot(
            self.longitude.value() % 360.0,
            date(when.year(), when.month(), when.day()),
            self.drift.value(),
            self.source.text().strip() or "entered by the user",
        )
