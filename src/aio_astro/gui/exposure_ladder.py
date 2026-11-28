"""Exposure-ladder controls and results; the workflow is owned by the controller."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from aio_astro.services.exposure_ladder import (
    DEFAULT_STEPS_S,
    STATEMENT,
    LadderReport,
    pedestal_adu,
)

COLUMNS = ("Exposure", "Stars", "HFR", "Eccentricity", "Background", "Above pedestal", "Saturated")
EXPLANATION = (
    "Captures one test frame per step with the gain and filter that are applied now (it never "
    "changes them), measures the stars, and recommends the longest step whose stars stay as "
    "round, sharp and numerous as the first, without saturating. Frames are saved as "
    "EXPOSURE_TEST under <Save FITS to>/exposure-test and never enter the live stack."
)


def _number(value: float | None, pattern: str) -> str:
    return "—" if value is None else format(value, pattern)


class ExposureLadderPanel(QGroupBox):
    def __init__(self) -> None:
        super().__init__("Find my longest exposure · exposure ladder")
        self.steps = QLineEdit(", ".join(f"{value:g}" for value in DEFAULT_STEPS_S))
        self.steps.setToolTip(
            "Seconds, shortest first; steps beyond the driver's limits are clamped to them"
        )
        self.total = QLabel()
        self.total.setObjectName("muted")
        self.start = QPushButton("Run exposure ladder")
        self.start.setObjectName("primary")
        self.start.setEnabled(False)
        self.cancel = QPushButton("Cancel ladder")
        self.cancel.setEnabled(False)
        self.use = QPushButton("Use recommended exposure")
        self.use.setEnabled(False)
        self.use.setToolTip("Fills the Capture exposure only; nothing is sent to the camera")
        self.status = QLabel("Connect a camera and Apply its settings first")
        self.status.setWordWrap(True)
        self.warning = QLabel()
        self.warning.setObjectName("error")
        self.warning.setWordWrap(True)
        self.warning.hide()
        self.table = QTableWidget(0, len(COLUMNS) + 1)
        self.table.setHorizontalHeaderLabels([*COLUMNS, "Result"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        for column in range(len(COLUMNS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(COLUMNS), QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(200)
        self.recommendation = QLabel("No ladder run yet")
        self.recommendation.setWordWrap(True)
        self.report = QLabel()
        self.report.setObjectName("muted")
        self.report.setWordWrap(True)
        self.report.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        explanation = QLabel(EXPLANATION)
        explanation.setWordWrap(True)
        explanation.setObjectName("muted")
        form = QFormLayout()
        steps_row = QHBoxLayout()
        steps_row.addWidget(self.steps, 1)
        steps_row.addWidget(self.total)
        form.addRow("Steps (seconds)", steps_row)
        actions = QHBoxLayout()
        actions.addWidget(self.start)
        actions.addWidget(self.cancel)
        actions.addStretch()
        actions.addWidget(self.use)
        layout = QVBoxLayout(self)
        layout.addWidget(explanation)
        layout.addLayout(form)
        layout.addLayout(actions)
        layout.addWidget(self.warning)
        layout.addWidget(self.status)
        layout.addWidget(self.table)
        layout.addWidget(self.recommendation)
        layout.addWidget(self.report)
        self.recommended_s: float | None = None

    def set_warning(self, text: str | None) -> None:
        self.warning.setText(text or "")
        self.warning.setVisible(bool(text))

    def clear_results(self) -> None:
        self.table.setRowCount(0)
        self.recommended_s = None
        self.use.setEnabled(False)
        self.recommendation.setText("Running · results appear after each frame is measured")
        self.report.clear()

    def show_report(self, report: LadderReport) -> None:
        """Fill the table and recommendation from the latest measurements."""
        pedestal = pedestal_adu(report.measurements)
        verdicts = report.evaluation.verdicts
        self.table.setRowCount(len(report.measurements))
        for row, step in enumerate(report.measurements):
            verdict = verdicts[row] if row < len(verdicts) else None
            values = (
                f"{step.exposure_s:g} s",
                str(step.stars),
                _number(step.hfr_px, ".2f"),
                _number(step.eccentricity, ".2f"),
                f"{step.background_adu:.0f}",
                _number(None if pedestal is None else step.background_adu - pedestal, ".0f"),
                _number(step.saturated_fraction, ".4%"),
                (
                    "—"
                    if verdict is None
                    else "Pass"
                    if verdict.passed
                    else "Fail: " + "; ".join(verdict.reasons)
                ),
            )
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                if column < len(COLUMNS):
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                if step.path is not None:
                    item.setToolTip(str(step.path))
                self.table.setItem(row, column, item)
        self.recommended_s = report.recommended_exposure_s
        simulated = "SIMULATED camera · " if report.simulated else ""
        if report.evaluation.reference_problem:
            text = report.evaluation.reference_problem
        elif self.recommended_s is not None:
            text = (
                f"{simulated}Recommended: {self.recommended_s:g} s — the longest step that "
                f"passed. {STATEMENT}"
            )
        else:
            text = f"{simulated}No step passed yet."
        if report.status not in ("running", "complete"):
            text += f"\nLadder {report.status}; every saved frame is kept."
        self.recommendation.setText(text)
        self.use.setEnabled(self.recommended_s is not None)
        self.report.setText(f"Report: {report.path}" if report.measurements else "")
