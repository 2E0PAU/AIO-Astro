"""Tonight's best targets: planning controls, grouped results and an altitude plot.

The panel never plans by itself. ``calculate_requested`` asks the controller to build a
request with :meth:`TonightPanel.request`, run :func:`aio_astro.sky.planner.plan_night` off
the GUI thread and hand the result to :meth:`TonightPanel.show_plan`. Times are shown in the
plan's explicit IANA zone; altitudes are geometric planning values, never pointing data.
"""

from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
from PySide6.QtCore import QDate, QModelIndex, QPoint, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QFont, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from aio_astro.domain.models import Observatory
from aio_astro.domain.optics import OpticalTrain
from aio_astro.domain.sites import is_valid_timezone
from aio_astro.gui.altitude_plot import AltitudePlot, percent
from aio_astro.gui.fov_frame import format_angle, frame_color
from aio_astro.gui.fov_panel import train_brief
from aio_astro.gui.site_panel import system_timezone_name
from aio_astro.sky.ephemeris import (
    MOONRISE_ALTITUDE_DEG,
    SUNRISE_ALTITUDE_DEG,
    Darkness,
    Night,
    tonight,
)
from aio_astro.sky.planner import (
    MAX_LIMIT,
    MAX_MINIMUM_ALTITUDE_DEG,
    NightPlan,
    PlannedTarget,
    PlanRequest,
    TargetCategory,
    TargetGroup,
    group,
)

COLUMNS = (
    "Rank",
    "Target",
    "Type",
    "Mag",
    "Size",
    "Best (local)",
    "Max alt",
    "Hours",
    "Moon",
    "Framing",
    "Score",
)
(
    COL_RANK,
    COL_TARGET,
    COL_TYPE,
    COL_MAG,
    COL_SIZE,
    COL_BEST,
    COL_MAX_ALT,
    COL_HOURS,
    COL_MOON,
    COL_FRAMING,
    COL_SCORE,
) = range(len(COLUMNS))
_NUMERIC = {COL_RANK, COL_MAG, COL_MAX_ALT, COL_HOURS, COL_MOON, COL_FRAMING, COL_SCORE}
_COLUMN_WIDTHS = (56, 160, 110, 44, 96, 74, 52, 44, 46, 60, 46)
"""Default widths (px); Target stretches to fill the rest of the tree."""
VISIBLE_ORDER = (COL_RANK, COL_TARGET, COL_SCORE, COL_MAX_ALT, COL_HOURS, COL_BEST)
"""Columns shown by default, in this on-screen order: the ranking fits a narrow sidebar."""
HIDDEN_BY_DEFAULT = (COL_TYPE, COL_MAG, COL_SIZE, COL_MOON, COL_FRAMING)
"""Shown from the header's context menu."""

TARGET_ROLE = Qt.ItemDataRole.UserRole
"""Leaf rows: the ``PlannedTarget``; category rows: the ``TargetCategory``."""
SORT_ROLE = Qt.ItemDataRole.UserRole + 1
"""Numeric or case-folded sort key; ``None`` sorts last in either direction."""
KIND_ROLE = Qt.ItemDataRole.UserRole + 2
""""group", "category" or "target"."""

DARKNESS_LABELS = {
    Darkness.ASTRONOMICAL: "Astronomical (Sun below −18°)",
    Darkness.NAUTICAL: "Nautical (Sun below −12°)",
    Darkness.CIVIL: "Civil (Sun below −6°)",
}
ANY_EQUIPMENT = "Any equipment"
DASH = "—"


# --- Text helpers (pure) ------------------------------------------------------------------


def short_name(name: str) -> str:
    """First designation of a display name: ``M31 · NGC 224 · …`` → ``M31``."""
    return name.split(" · ", 1)[0]


def format_duration(hours: float) -> str:
    """``11 h 19 m`` from decimal hours (rounded to the minute)."""
    minutes = round(hours * 60)
    return f"{minutes // 60} h {minutes % 60:02d} m"


def format_size(target: PlannedTarget) -> str:
    """Apparent size: ``major × minor`` in one unit, a single diameter, or a dash."""
    major, minor = target.major_arcmin, target.minor_arcmin
    if major is None:
        return DASH
    unit = major / 60.0
    if minor is None or minor == major:
        return format_angle(major / 60.0)
    return f"{format_angle(major / 60.0, unit)} × {format_angle(minor / 60.0, unit)}"


def framing_text(target: PlannedTarget) -> str:
    """Disc size in pixels for bodies, FOV fill for deep sky, dash without a train."""
    if target.planet_diameter_px is not None:
        return f"{target.planet_diameter_px:.0f} px"
    if target.fov_fill is not None:
        return percent(target.fov_fill)
    return DASH


def local_clock(when: datetime | None, tz: ZoneInfo) -> str:
    """``HH:MM`` in ``tz``, rounded to the nearest minute; a dash for ``None``."""
    if when is None:
        return DASH
    return f"{(when + timedelta(seconds=30)).astimezone(tz):%H:%M}"


def _moon_text(night: Night, tz: ZoneInfo) -> str:
    events = sorted(
        (when, label)
        for when, label in ((night.moonrise, "rises"), (night.moonset, "sets"))
        if when is not None
    )
    text = f"Moon {percent(night.moon_illumination)}"
    if events:
        return text + "".join(f" · {label} {local_clock(when, tz)}" for when, label in events)
    begin = night.sunset or night.samples[0]
    end = night.sunrise or night.samples[-1]
    seconds = np.array([when.timestamp() for when in night.samples])
    inside = (seconds >= begin.timestamp()) & (seconds <= end.timestamp())
    altitudes = night.moon_altitude_deg[inside] if inside.any() else night.moon_altitude_deg
    if np.all(altitudes >= MOONRISE_ALTITUDE_DEG):
        return text + " · up all night"
    return text + " · below the horizon all night"


def _sun_text(night: Night, tz: ZoneInfo) -> str:
    if night.sunset is not None:
        return f"Sunset {local_clock(night.sunset, tz)}"
    if float(np.max(night.sun_altitude_deg)) < SUNRISE_ALTITUDE_DEG:
        return "The Sun does not rise"
    if float(np.min(night.sun_altitude_deg)) > SUNRISE_ALTITUDE_DEG:
        return "The Sun does not set"
    return "No sunset between local solar noons"


def summary_text(night: Night, tz: ZoneInfo) -> str:
    """One-line almanac, e.g. ``Tue 17 Nov · Sunset 16:08 · Astronomical dark … · Moon 54 % …``."""
    parts = [f"{night.evening_date:%a} {night.evening_date.day} {night.evening_date:%b}"]
    parts.append(_sun_text(night, tz))
    level = night.dark_level
    if level is None or night.dark_start is None or night.dark_end is None:
        parts.append("No darkness (the Sun stays above −6°)")
    else:
        window = (
            f"{level.value.capitalize()} dark {local_clock(night.dark_start, tz)}–"
            f"{local_clock(night.dark_end, tz)} ({format_duration(night.dark_hours)})"
        )
        if level is not night.requested:
            window += f", no {night.requested.value} darkness"
        parts.append(window)
    parts.append(_moon_text(night, tz))
    parts.append(f"times {getattr(tz, 'key', str(tz))}")
    return " · ".join(parts)


def target_tooltip(target: PlannedTarget, tz: ZoneInfo, minimum_altitude_deg: float) -> str:
    """Every scoring reason plus the visibility window, for row tooltips."""
    lines = [f"{target.name} — {target.kind}", f"Score {target.score:.1f} / 100"]
    lines.extend(f"• {reason}" for reason in target.reasons)
    if target.window_start is not None and target.window_end is not None:
        lines.append(
            f"Above {minimum_altitude_deg:g}° in darkness {local_clock(target.window_start, tz)}–"
            f"{local_clock(target.window_end, tz)}; highest at {local_clock(target.best_time, tz)}"
        )
    if target.body is not None:
        lines.append("Planning position only: slews recompute the body at the actual time")
    return "\n".join(lines)


def plan_status(plan: NightPlan) -> str:
    """Result count line shown under the controls."""
    count = len(plan.targets)
    categories = len({target.category for target in plan.targets})
    train = plan.request.train
    equipment = train.name if train is not None else ANY_EQUIPMENT.lower()
    if not count:
        return f"No targets above {plan.request.minimum_altitude_deg:g}° for {equipment}"
    noun = "target" if count == 1 else "targets"
    return f"{count} {noun} in {categories} categories for {equipment}"


# --- Model ---------------------------------------------------------------------------------


def _item(text: str = "", sort: object = None, tooltip: str = "") -> QStandardItem:
    item = QStandardItem(text)
    item.setEditable(False)
    item.setData(sort, SORT_ROLE)
    if tooltip:
        item.setToolTip(tooltip)
    return item


class PlanTreeModel(QStandardItemModel):
    """Groups → categories → targets; leaves carry the ``PlannedTarget`` in ``TARGET_ROLE``."""

    def __init__(self, parent=None) -> None:
        super().__init__(0, len(COLUMNS), parent)
        self.setHorizontalHeaderLabels(list(COLUMNS))
        for column in _NUMERIC:
            self.setHeaderData(
                column,
                Qt.Orientation.Horizontal,
                Qt.AlignmentFlag.AlignRight,
                Qt.ItemDataRole.TextAlignmentRole,
            )
        self.plan: NightPlan | None = None

    def set_plan(self, plan: NightPlan | None, tz: ZoneInfo | None = None) -> None:
        """Replace the rows with ``plan`` (``None`` empties the model)."""
        self.removeRows(0, self.rowCount())
        self.plan = plan
        if plan is None:
            return
        tz = tz or plan.request.tz
        minimum = plan.request.minimum_altitude_deg
        for group_row, (target_group, categories) in enumerate(plan.grouped()):
            total = sum(len(members) for _, members in categories)
            group_item = self._heading(f"{target_group} · {total}", "group", group_row)
            group_item.setData(target_group, TARGET_ROLE)
            font = QFont(group_item.font())
            font.setBold(True)
            group_item.setFont(font)
            for category_row, (target_category, members) in enumerate(categories):
                category_item = self._heading(
                    f"{target_category} · {len(members)}", "category", category_row
                )
                category_item.setData(target_category, TARGET_ROLE)
                font = QFont(category_item.font())
                font.setWeight(QFont.Weight.DemiBold)
                category_item.setFont(font)
                for rank, target in enumerate(members, start=1):
                    category_item.appendRow(self._target_row(rank, target, tz, minimum))
                group_item.appendRow(self._padded(category_item))
            self.appendRow(self._padded(group_item))

    def _heading(self, text: str, kind: str, order: int) -> QStandardItem:
        item = _item(text, order)
        item.setData(kind, KIND_ROLE)
        return item

    @staticmethod
    def _padded(item: QStandardItem) -> list[QStandardItem]:
        return [item, *(_item() for _ in range(len(COLUMNS) - 1))]

    @staticmethod
    def _target_row(
        rank: int, target: PlannedTarget, tz: ZoneInfo, minimum: float
    ) -> list[QStandardItem]:
        moon = target.moon_separation_deg
        framing_key = (
            target.planet_diameter_px if target.planet_diameter_px is not None else target.fov_fill
        )
        cells = [
            (str(rank), rank),
            (target.name, target.name.casefold()),
            (target.kind, target.kind.casefold()),
            (DASH if target.magnitude is None else f"{target.magnitude:.1f}", target.magnitude),
            (format_size(target), target.major_arcmin),
            (local_clock(target.best_time, tz), target.best_time.timestamp()),
            (f"{target.max_altitude_deg:.0f}°", target.max_altitude_deg),
            (f"{target.hours_above_minimum:.1f} h", target.hours_above_minimum),
            (DASH if moon is None else f"{moon:.0f}°", moon),
            (framing_text(target), framing_key),
            (f"{target.score:.0f}", target.score),
        ]
        tooltip = target_tooltip(target, tz, minimum)
        row = []
        for column, (text, key) in enumerate(cells):
            item = _item(text, key, tooltip)
            item.setData(target, TARGET_ROLE)
            item.setData("target", KIND_ROLE)
            if column in _NUMERIC:
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.append(item)
        return row


class PlanSortProxy(QSortFilterProxyModel):
    """Sorts targets within each category; groups and categories keep display order."""

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:  # noqa: N802 - Qt
        descending = self.sortOrder() == Qt.SortOrder.DescendingOrder
        if left.data(KIND_ROLE) != "target" or right.data(KIND_ROLE) != "target":
            return left.row() > right.row() if descending else left.row() < right.row()
        a, b = left.data(SORT_ROLE), right.data(SORT_ROLE)
        if a is None or b is None:
            if a is None and b is None:
                return False
            return (a is None) == descending
        return a < b


# --- Panel --------------------------------------------------------------------------------


class TonightPanel(QWidget):
    """Controls, grouped ranking and the selected target's altitude through the night."""

    calculate_requested = Signal()
    target_selected = Signal(object)  # PlannedTarget (leaf rows only)
    target_activated = Signal(object)  # PlannedTarget, double-click or Enter
    context_requested = Signal(object, QPoint)  # PlannedTarget, global position

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        super().__init__(parent)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._timezone = system_timezone_name()
        self._trains: tuple[OpticalTrain, ...] = ()
        self._busy = False
        self._stale_reason: str | None = None
        self._plan: NightPlan | None = None
        self._plan_tz: ZoneInfo | None = None

        self.summary = QLabel("Choose an evening and press Find best targets.")
        self.summary.setWordWrap(True)
        self.notes = QLabel()
        self.notes.setObjectName("error")
        self.notes.setWordWrap(True)
        self.notes.hide()

        self.evening = QDateEdit()
        self.evening.setCalendarPopup(True)
        self.evening.setDisplayFormat("ddd d MMM yyyy")
        self.evening.setToolTip("Local date on which the night begins")
        self.today = QPushButton("Tonight")
        self.today.setToolTip("Plan the current or next night in the site's time zone")
        self.today.clicked.connect(self.show_tonight)
        self.darkness = QComboBox()
        for level, label in DARKNESS_LABELS.items():
            self.darkness.addItem(label, level)
        self.darkness.setToolTip(
            "Targets are ranked inside this darkness window; lighter levels are used "
            "automatically when the Sun never gets that low"
        )
        self.minimum_altitude = QDoubleSpinBox()
        self.minimum_altitude.setRange(0, MAX_MINIMUM_ALTITUDE_DEG)
        self.minimum_altitude.setDecimals(0)
        self.minimum_altitude.setSuffix("°")
        self.minimum_altitude.setValue(25)
        self.minimum_altitude.setToolTip("Lowest useful altitude above the horizon (geometric)")
        self.train = QComboBox()
        self.train.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.train.setMinimumContentsLength(14)
        self.train.addItem(ANY_EQUIPMENT, None)
        self.train.setToolTip("Optical train used to score framing; none scores every target alike")
        self.train.currentIndexChanged.connect(self._train_tooltip)
        self.magnitude_limit = QDoubleSpinBox()
        self.magnitude_limit.setRange(-5, 30)
        self.magnitude_limit.setDecimals(1)
        self.magnitude_limit.setSingleStep(0.5)
        self.magnitude_limit.setValue(11)
        self.magnitude_limit.setToolTip(
            "Faintest catalogued magnitude considered; Messier and Caldwell objects are "
            "always included"
        )
        self.count = QSpinBox()
        self.count.setRange(1, MAX_LIMIT)
        self.count.setValue(10)
        self.count.setToolTip("How many of the best targets to keep in each category")

        self.categories: dict[TargetCategory, QCheckBox] = {}
        self.category_toggles: dict[TargetGroup, tuple[QPushButton, QPushButton]] = {}
        categories_box = QGridLayout()
        categories_box.setHorizontalSpacing(10)
        categories_box.setVerticalSpacing(2)
        row = 0
        for target_group in TargetGroup:
            heading = QLabel(target_group.value)
            heading.setObjectName("muted")
            every, none = QPushButton("All"), QPushButton("None")
            for button in (every, none):
                button.setFlat(True)
                button.setStyleSheet("QPushButton { padding: 1px 6px; }")
            every.clicked.connect(lambda _=False, g=target_group: self.set_group_checked(g, True))
            none.clicked.connect(lambda _=False, g=target_group: self.set_group_checked(g, False))
            self.category_toggles[target_group] = (every, none)
            header = QHBoxLayout()
            header.addWidget(heading)
            header.addStretch()
            header.addWidget(every)
            header.addWidget(none)
            categories_box.addLayout(header, row, 0, 1, 2)
            row += 1
            members = [item for item in TargetCategory if group(item) is target_group]
            for index, target_category in enumerate(members):
                box = QCheckBox(target_category.value)
                box.setChecked(True)
                box.toggled.connect(self._categories_changed)
                self.categories[target_category] = box
                categories_box.addWidget(box, row + index // 2, index % 2)
            row += (len(members) + 1) // 2

        self.calculate = QPushButton("Find best targets")
        self.calculate.setObjectName("primary")
        self.calculate.setDefault(True)
        self.calculate.clicked.connect(self.calculate_requested)
        self.status = QLabel("")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)

        self.model = PlanTreeModel(self)
        self.proxy = PlanSortProxy(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortRole(SORT_ROLE)
        self.proxy.setDynamicSortFilter(False)
        self.tree = QTreeView()
        self.tree.setModel(self.proxy)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setIndentation(12)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(COL_RANK, Qt.SortOrder.AscendingOrder)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.activated.connect(self._activated)
        self.tree.selectionModel().currentChanged.connect(self._current_changed)
        self.proxy.layoutChanged.connect(self._apply_spans)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setMinimumSectionSize(32)
        for column, width in enumerate(_COLUMN_WIDTHS):
            self.tree.setColumnWidth(column, width)
        header.setSectionResizeMode(COL_TARGET, QHeaderView.ResizeMode.Stretch)
        for position, column in enumerate(VISIBLE_ORDER):
            header.moveSection(header.visualIndex(column), position)
        for column in HIDDEN_BY_DEFAULT:
            header.setSectionHidden(column, True)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._header_menu)
        header.setToolTip("Right-click to show or hide columns")
        self.plot = AltitudePlot()
        self.plot.clear("Find best targets to plot tonight's altitudes")

        controls = QGridLayout()
        controls.setHorizontalSpacing(8)
        controls.setVerticalSpacing(6)
        evening_row = QHBoxLayout()
        evening_row.addWidget(self.evening, 1)
        evening_row.addWidget(self.today)
        controls.addWidget(QLabel("Evening"), 0, 0)
        controls.addLayout(evening_row, 0, 1, 1, 3)
        controls.addWidget(QLabel("Darkness"), 1, 0)
        controls.addWidget(self.darkness, 1, 1, 1, 3)
        controls.addWidget(QLabel("Equipment"), 2, 0)
        controls.addWidget(self.train, 2, 1, 1, 3)
        controls.addWidget(QLabel("Min altitude"), 3, 0)
        controls.addWidget(self.minimum_altitude, 3, 1)
        controls.addWidget(QLabel("Mag limit"), 3, 2)
        controls.addWidget(self.magnitude_limit, 3, 3)
        controls.addWidget(QLabel("Per category"), 4, 0)
        controls.addWidget(self.count, 4, 1)
        controls.setColumnStretch(1, 1)
        controls.setColumnStretch(3, 1)

        top = QWidget()
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.addLayout(controls)
        top_layout.addLayout(categories_box)
        top_layout.addWidget(self.calculate)
        top_layout.addWidget(self.status)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.tree)
        splitter.addWidget(self.plot)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        # The night summary sits directly above the ranked tree, so revealing the results
        # keeps sunset, the dark window and the Moon in view.
        self.results = QWidget()
        results_layout = QVBoxLayout(self.results)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.addWidget(self.summary)
        results_layout.addWidget(self.notes)
        results_layout.addWidget(splitter, 1)
        layout = QVBoxLayout(self)
        layout.addWidget(top)
        layout.addWidget(self.results, 1)

        self.show_tonight()
        for signal in (
            self.evening.dateChanged,
            self.darkness.currentIndexChanged,
            self.minimum_altitude.valueChanged,
            self.train.currentIndexChanged,
            self.magnitude_limit.valueChanged,
            self.count.valueChanged,
        ):
            signal.connect(self._controls_changed)

    # --- Inputs -------------------------------------------------------------------------

    def set_timezone(self, tz_name: str) -> None:
        """Zone used by the Tonight button; keeps "tonight" if the evening still shows it."""
        if not is_valid_timezone(tz_name) or tz_name == self._timezone:
            return
        was_tonight = self.evening.date().toPython() == self._tonight()
        self._timezone = tz_name
        if was_tonight:
            self.show_tonight()

    def timezone_name(self) -> str:
        return self._timezone

    def _tonight(self) -> date:
        return tonight(self._clock(), ZoneInfo(self._timezone))

    def show_tonight(self) -> None:
        """Set the evening to the current or next night (before local noon: last night)."""
        self.evening.setDate(QDate(self._tonight()))

    def set_trains(self, trains: Iterable[OpticalTrain]) -> None:
        """Offer ``trains`` after "Any equipment", keeping the selection by name."""
        self._trains = tuple(trains)
        current = self.selected_train()
        name = None if current is None else current.name
        self.train.blockSignals(True)
        self.train.clear()
        self.train.addItem(ANY_EQUIPMENT, None)
        for train in self._trains:
            label = f"{train.name} (nominal)" if train.nominal else train.name
            self.train.addItem(label, train)
            self.train.setItemData(
                self.train.count() - 1, train_brief(train), Qt.ItemDataRole.ToolTipRole
            )
        index = next(
            (row for row, train in enumerate(self._trains, start=1) if train.name == name), 0
        )
        self.train.setCurrentIndex(index)
        self.train.blockSignals(False)
        self._train_tooltip()
        if index == 0 and name is not None:
            self._controls_changed()

    def selected_train(self) -> OpticalTrain | None:
        return self.train.currentData()

    def selected_darkness(self) -> Darkness:
        """Requested darkness (Qt returns the stored ``StrEnum`` as a plain string)."""
        return Darkness(self.darkness.currentData())

    def selected_categories(self) -> frozenset[TargetCategory]:
        return frozenset(item for item, box in self.categories.items() if box.isChecked())

    def set_group_checked(self, target_group: TargetGroup, checked: bool) -> None:
        """Tick or clear every category of one group (the All / None buttons)."""
        for target_category, box in self.categories.items():
            if group(target_category) is TargetGroup(target_group):
                box.setChecked(checked)

    def request(
        self,
        site: Observatory,
        tz_name: str,
        trains: Sequence[OpticalTrain] | None = None,
    ) -> PlanRequest:
        """Planning request from the controls (``ValueError`` with an actionable message).

        ``trains``, when given, refreshes the equipment list first so the request uses the
        latest definition of the selected train.
        """
        if trains is not None:
            self.set_trains(trains)
        self.set_timezone(tz_name)
        if not self.selected_categories():
            raise ValueError("Choose at least one target category")
        return PlanRequest(
            site=site,
            timezone=tz_name,
            evening_date=self.evening.date().toPython(),
            darkness=self.selected_darkness(),
            minimum_altitude_deg=self.minimum_altitude.value(),
            train=self.selected_train(),
            categories=self.selected_categories(),
            magnitude_limit=self.magnitude_limit.value(),
            limit=self.count.value(),
        )

    # --- Results ------------------------------------------------------------------------

    @property
    def plan(self) -> NightPlan | None:
        """The plan on display, or ``None``."""
        return self._plan

    def show_plan(self, plan: NightPlan, tz: ZoneInfo | str | None = None) -> None:
        """Display ``plan`` with local times in ``tz`` (default: the plan's zone); ends busy."""
        zone = plan.request.tz if tz is None else ZoneInfo(str(tz)) if isinstance(tz, str) else tz
        self._plan, self._plan_tz = plan, zone
        self.summary.setText(summary_text(plan.night, zone))
        self.notes.setText("\n".join(plan.notes))
        self.notes.setVisible(bool(plan.notes))
        self.model.set_plan(plan, zone)
        header = self.tree.header()
        self.proxy.sort(header.sortIndicatorSection(), header.sortIndicatorOrder())
        self.tree.expandAll()
        self._apply_spans()
        self._set_status(plan_status(plan) + " · select a row to plot its altitude")
        self._plot_selection(None)
        reason = self._stale_reason
        self.set_busy(False)
        if reason is not None:
            # The inputs changed while this plan was being calculated.
            self._set_status(f"{reason} — press Find best targets to update")

    @property
    def stale(self) -> bool:
        """Whether the plan on display no longer matches the inputs."""
        return self._stale_reason is not None

    def selected_target(self) -> PlannedTarget | None:
        """Target of the current row, or ``None`` for headings or no selection."""
        return self._target(self.tree.currentIndex())

    def select_target(self, target: PlannedTarget) -> bool:
        """Make ``target``'s row current (emits ``target_selected``); False if not shown."""
        for index in self._leaf_indexes():
            if index.data(TARGET_ROLE) is target:
                self.tree.setCurrentIndex(index)
                self.tree.scrollTo(index)
                return True
        return False

    def mark_stale(self, reason: str = "Settings changed") -> None:
        """Note that the plan on display (or being calculated) no longer matches the inputs."""
        if self._busy:
            self._stale_reason = reason  # Shown when the running plan arrives.
        elif self._plan is not None:
            self._stale_reason = reason
            self._set_status(f"{reason} — press Find best targets to update")

    def set_busy(self, busy: bool) -> None:
        """Disable Find while a plan is being computed."""
        self._busy = busy
        if busy:
            self._stale_reason = None
        self.calculate.setText("Finding targets…" if busy else "Find best targets")
        self._update_calculate()
        if busy:
            self._set_status("Ranking tonight's targets…")

    def show_error(self, message: str) -> None:
        """Show a planning failure under the controls; ends busy."""
        self.set_busy(False)
        self._set_status(message, error=True)

    # --- Internals ----------------------------------------------------------------------

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status.setObjectName("error" if error else "muted")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(text)

    def _update_calculate(self) -> None:
        self.calculate.setEnabled(not self._busy and bool(self.selected_categories()))

    def _categories_changed(self, *_args) -> None:
        self._update_calculate()
        if not self.selected_categories() and not self._busy:
            self._set_status("Choose at least one target category")
        else:
            self._controls_changed()
            if self._plan is None and not self._busy:
                self._set_status("")

    def _controls_changed(self, *_args) -> None:
        self.mark_stale()

    def _header_menu(self, point: QPoint) -> None:
        header = self.tree.header()
        menu = QMenu(self)
        for column, title in enumerate(COLUMNS):
            if column in (COL_RANK, COL_TARGET):
                continue
            action = menu.addAction(title)
            action.setCheckable(True)
            action.setChecked(not header.isSectionHidden(column))
            action.toggled.connect(
                lambda shown, value=column: header.setSectionHidden(value, not shown)
            )
        self._header_popup = menu
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(header.mapToGlobal(point))

    def _train_tooltip(self, *_args) -> None:
        train = self.selected_train()
        self.train.setToolTip(
            train_brief(train)
            if train is not None
            else "Optical train used to score framing; none scores every target alike"
        )

    def _leaf_indexes(self) -> list[QModelIndex]:
        leaves = []
        for group_row in range(self.proxy.rowCount()):
            group_index = self.proxy.index(group_row, 0)
            for category_row in range(self.proxy.rowCount(group_index)):
                category_index = self.proxy.index(category_row, 0, group_index)
                leaves.extend(
                    self.proxy.index(row, 0, category_index)
                    for row in range(self.proxy.rowCount(category_index))
                )
        return leaves

    def _apply_spans(self, *_args) -> None:
        for group_row in range(self.proxy.rowCount()):
            group_index = self.proxy.index(group_row, 0)
            self.tree.setFirstColumnSpanned(group_row, QModelIndex(), True)
            for category_row in range(self.proxy.rowCount(group_index)):
                self.tree.setFirstColumnSpanned(category_row, group_index, True)

    @staticmethod
    def _target(index: QModelIndex) -> PlannedTarget | None:
        if not index.isValid() or index.data(KIND_ROLE) != "target":
            return None
        return index.data(TARGET_ROLE)

    def _current_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        target = self._target(current)
        self._plot_selection(current)
        if target is not None:
            self.target_selected.emit(target)

    def _activated(self, index: QModelIndex) -> None:
        target = self._target(index)
        if target is not None:
            self.target_activated.emit(target)

    def _menu(self, position: QPoint) -> None:
        target = self._target(self.tree.indexAt(position))
        if target is not None:
            self.context_requested.emit(target, self.tree.viewport().mapToGlobal(position))

    def _plot_selection(self, index: QModelIndex | None) -> None:
        """Plot the selected target, or every target of a selected category, plus the Moon."""
        plan, zone = self._plan, self._plan_tz
        if plan is None or zone is None:
            return
        if len(plan.times) < 2:
            self.plot.clear("No night to plot for this date")
            return
        targets: list[PlannedTarget] = []
        if index is not None and index.isValid():
            target = self._target(index)
            if target is not None:
                targets = [target]
            elif index.siblingAtColumn(0).data(KIND_ROLE) == "category":
                category_index = index.siblingAtColumn(0)
                targets = [
                    self._target(self.proxy.index(row, 0, category_index))
                    for row in range(self.proxy.rowCount(category_index))
                ]
        curves = [
            (short_name(target.name), target.altitude_deg, frame_color(number))
            for number, target in enumerate(item for item in targets if item is not None)
        ]
        now = self._clock()
        self.plot.set_plot(
            plan.times,
            plan.sun_altitude_deg,
            plan.moon_altitude_deg,
            curves,
            plan.night,
            plan.request.minimum_altitude_deg,
            zone,
            now if plan.times[0] <= now <= plan.times[-1] else None,
        )
