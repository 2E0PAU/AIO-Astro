"""Sky atlas workspace: search, tonight's targets, sites and frames beside the chart.

The panel only presents state and turns user actions into signals; catalog loading,
planning, persistence and every astronomy calculation run in ``SkyController`` threads.
Saved sites and the chart time are for planning only: mount commands always recompute
positions at the actual current UTC for the mount's own reported site.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from PySide6.QtCore import QDateTime, QPoint, Qt, QTimer, QTimeZone, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from aio_astro.domain.models import Observatory, Target
from aio_astro.domain.mount import MountStatus
from aio_astro.domain.optics import OpticalTrain
from aio_astro.domain.sites import ObservingSite
from aio_astro.gui.altitude_plot import AltitudePlot
from aio_astro.gui.atlas_symbols import BODY_PREFIX, is_body
from aio_astro.gui.catalog_model import CatalogModel
from aio_astro.gui.chart import ChartPosition, SkyChart
from aio_astro.gui.chart_render import distance_text, light_time_text
from aio_astro.gui.fov_frame import frame_color
from aio_astro.gui.fov_panel import ANCHOR_MOUNT, ANCHOR_VIEW, FovPanel
from aio_astro.gui.grs_dialog import GrsDialog
from aio_astro.gui.site_panel import SitePanel
from aio_astro.gui.tonight_panel import TonightPanel, local_clock
from aio_astro.services.solar_safety import SOLAR_AVOIDANCE_DEG, angular_separation_deg
from aio_astro.sky import satellites, spacecraft
from aio_astro.sky.body_notes import body_notes
from aio_astro.sky.catalog import CatalogObject
from aio_astro.sky.planner import PlannedTarget
from aio_astro.sky.projection import Projection, ViewFrame, ViewState
from aio_astro.sky.scene import SkyScene
from aio_astro.sky.search import CatalogIndex, normalize

if TYPE_CHECKING:
    from aio_astro.gui.sky_controller import ObjectNight
    from aio_astro.sky.coordinates import Horizontal

CHART_POSITION_KIND = "Chart position"
CHART_POSITION_PREFIX = "CHART:"
SUN_REASON = "The Sun is never a slew, sync or capture target"
SYNC_CHART_POSITION_REASON = "Sync needs a catalogued object or body you have centred"
NO_MOUNT_REASON = "Connect a mount in Mount control"
SITE_DEBOUNCE_MS = 400
TIME_DEBOUNCE_MS = 250
SEARCH_DEBOUNCE_MS = 180
SEARCH_LIMIT = 250
SIDEBAR_WIDTH_PX = 420
TONIGHT_TAB = 1
TONIGHT_WIDTH_PX = 660
"""Sidebar width requested while Tonight is shown (the chart keeps its minimum width)."""
TONIGHT_MIN_HEIGHT_PX = 640
"""Tonight's controls, night summary and ranked tree share one window height above this."""
"""Rows in the search list, bodies included."""
TIME_STEPS_MIN = (("−1 h", -60), ("−10 m", -10), ("Now", 0), ("+10 m", 10), ("+1 h", 60))
"""Time-bar buttons: label and step in minutes (0 returns to the live current time)."""

LAYERS = (
    ("show_milky_way", "Milky Way"),
    ("show_constellations", "Constellation lines"),
    ("show_boundaries", "Constellation boundaries"),
    ("show_labels", "Labels"),
    ("show_deep_sky", "Deep-sky objects"),
    ("show_planets", "Sun, Moon and planets"),
    ("show_satellites", "Planetary moons"),
    ("show_surface", "Planet and lunar detail"),
    ("show_spacecraft", "Spacecraft"),
    ("show_grid", "Equatorial grid (RA/Dec)"),
    ("show_altaz_grid", "Alt/az grid"),
    ("show_ecliptic", "Ecliptic"),
    ("show_galactic", "Galactic equator"),
    ("show_ground", "Ground"),
    ("show_below", "Below horizon"),
    ("show_fov", "FOV frames"),
)
"""Renderer flag and menu text of every chart layer, in menu order."""

FRAMES = ((ViewFrame.HORIZON, "Horizon"), (ViewFrame.EQUATORIAL, "Equatorial"))
PROJECTIONS = (
    (Projection.EQUIDISTANT, "Equidistant"),
    (Projection.STEREOGRAPHIC, "Stereographic"),
)


# --- Pure text helpers -------------------------------------------------------------------


def format_ra(ra_deg: float) -> str:
    """Right ascension as ``00h 42m 44.3s`` (input degrees)."""
    tenths = round((ra_deg % 360.0) / 15.0 * 36000) % (24 * 36000)
    hours, rest = divmod(tenths, 36000)
    minutes, rest = divmod(rest, 600)
    return f"{hours:02d}h {minutes:02d}m {rest / 10:04.1f}s"


def format_dec(dec_deg: float) -> str:
    """Declination as ``+41° 16′ 09″`` (input degrees)."""
    sign = "−" if dec_deg < 0 else "+"
    seconds = round(abs(dec_deg) * 3600)
    degrees, rest = divmod(seconds, 3600)
    minutes, rest = divmod(rest, 60)
    return f"{sign}{degrees:02d}° {minutes:02d}′ {rest:02d}″"


def body_name(obj: CatalogObject | None) -> str | None:
    """Sun/Moon/planet name of a body stand-in, else ``None``."""
    return obj.identifier[len(BODY_PREFIX) :] if is_body(obj) else None


def is_sun(obj: CatalogObject | None) -> bool:
    return body_name(obj) == "Sun"


def spacecraft_provenance(craft: spacecraft.Trajectory) -> str:
    """Where a probe's position comes from and how far the bundled table may be trusted."""
    data = spacecraft.spacecraft_data()
    return (
        f"JPL Horizons trajectory {craft.source} (fetched {data.fetched}, covers "
        f"{craft.start:%Y-%m-%d} to {craft.end:%Y-%m-%d}); bundled interpolation within "
        f"{max(craft.max_error_arcsec, 0.001):.3g}″ of Horizons. Brightness is not modelled."
    )


def chart_position_object(target: Target) -> CatalogObject:
    """Catalog stand-in for an arbitrary ICRS chart position (no proper motion)."""
    identifier = f"{CHART_POSITION_PREFIX}{target.ra_hours:.6f},{target.dec_degrees:+.6f}"
    return CatalogObject(target, CHART_POSITION_KIND, None, identifier=identifier)


def size_text(obj: CatalogObject) -> str:
    """Catalogued size and position angle, e.g. ``190.0′ × 60.0′ · PA 35°``; may be empty."""
    if not obj.major_arcmin:
        return ""
    text = f"{obj.major_arcmin:.1f}′"
    if obj.minor_arcmin:
        text += f" × {obj.minor_arcmin:.1f}′"
    if obj.position_angle_deg is not None:
        text += f" · PA {obj.position_angle_deg:.0f}°"
    return text


def cursor_text(position: ChartPosition | None) -> str:
    if position is None:
        return "Move over the chart for coordinates"
    return (
        f"RA {format_ra(position.ra_deg)} · Dec {format_dec(position.dec_deg)} · "
        f"Alt {position.alt_deg:+.1f}° · Az {position.az_deg:.1f}°"
    )


def object_night_text(result: ObjectNight, tz: ZoneInfo) -> str:
    """Rise, highest point and set for the night, local times in ``tz``."""
    if result.always_up:
        events = ["Above the horizon all night"]
    elif result.never_up:
        return "Below the horizon all night"
    else:
        events = sorted(
            (when, label)
            for when, label in ((result.rise, "Rises"), (result.setting, "Sets"))
            if when is not None
        )
        events = [f"{label} {local_clock(when, tz)}" for when, label in events]
    highest = "Transits" if result.culminates else "Highest"
    events.append(
        f"{highest} {local_clock(result.highest, tz)} at {result.highest_altitude_deg:.0f}°"
    )
    return " · ".join(events)


def _scroll(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    area.setWidget(widget)
    return area


def _muted(text: str = "", *, wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setObjectName("muted")
    label.setWordWrap(wrap)
    return label


class SkyPanel(QWidget):
    """The Sky atlas tab: sidebar [Search, Tonight, Site, Frames], toolbar, time bar, chart."""

    target_chosen = Signal(object)  # Target for capture metadata
    slew_requested = Signal(object)  # CatalogObject (bodies and chart positions included)
    sync_requested = Signal(object)
    site_changed = Signal()  # planning site or zone changed (debounced)
    horizon_changed = Signal()  # the site's horizon limit changed (no new scene needed)
    time_changed = Signal()  # chart time changed (debounced)
    selection_changed = Signal(object)  # CatalogObject
    grs_changed = Signal(object)  # GreatRedSpot entered by the user

    def __init__(self) -> None:
        super().__init__()
        self.current: CatalogObject | None = None
        self.index: CatalogIndex | None = None
        self._slew, self._sync, self._reason = False, False, NO_MOUNT_REASON
        # Object to centre once a scene for the requested chart time is shown.
        self._centre_pending: tuple[CatalogObject, datetime] | None = None
        self._sun_now: Target | None = None
        self._menu: QMenu | None = None
        self.chart = SkyChart()
        self.site_panel = SitePanel()
        self.latitude = self.site_panel.latitude
        self.longitude = self.site_panel.longitude
        self.elevation = self.site_panel.elevation
        self.fov_panel = FovPanel()
        self.fov_panel.set_mount_available(False)
        self.tonight = TonightPanel()
        self._site_timer = self._timer(SITE_DEBOUNCE_MS, self.site_changed.emit)
        self._time_timer = self._timer(TIME_DEBOUNCE_MS, self.time_changed.emit)
        self._search_timer = self._timer(SEARCH_DEBOUNCE_MS, self._filter)

        self.sidebar = QTabWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setDocumentMode(True)
        self.sidebar.addTab(self._search_tab(), "Search")
        self.tonight_scroll = _scroll(self.tonight)
        self.sidebar.addTab(self.tonight_scroll, "Tonight")
        self.sidebar.addTab(_scroll(self.site_panel), "Site")
        self.sidebar.addTab(_scroll(self.fov_panel), "Frames")
        self.sidebar.setMinimumWidth(340)
        self.sidebar.currentChanged.connect(self._sidebar_changed)
        self._sidebar_width = SIDEBAR_WIDTH_PX
        self._tonight_wide = False
        self._sized = False
        self._applied_site = self._site_key()
        # Long zone names would otherwise set the Site tab's minimum width.
        self.site_panel.timezone.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.site_panel.timezone.setMinimumContentsLength(10)
        # Room for the ranked tree and its plot; the tab scrolls on short windows.
        self.tonight.setMinimumHeight(TONIGHT_MIN_HEIGHT_PX)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(6)
        right_layout.addLayout(self._toolbar())
        right_layout.addLayout(self._time_bar())
        right_layout.addWidget(self.chart, 1)
        right_layout.addLayout(self._status_bar())
        self.timestamp = _muted("Loading the complete offline catalog…")
        self.solved_info = _muted()
        self.solved_info.hide()
        right_layout.addWidget(self.timestamp)
        right_layout.addWidget(self.solved_info)
        help_text = _muted(
            "Drag to pan · wheel or pinch to zoom · double-click to centre · right-click a "
            "target to slew, or to sync after centring it in the telescope. Mount commands "
            "always use current UTC and the mount's reported site."
        )
        right_layout.addWidget(help_text)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([SIDEBAR_WIDTH_PX, 1000])
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self.splitter)

        self._connect()
        self._apply_frames()
        self._update_local_time()

    # --- Construction --------------------------------------------------------------------

    def _timer(self, interval_ms: int, slot) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(interval_ms)
        timer.timeout.connect(slot)
        return timer

    def _search_tab(self) -> QWidget:
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find M31, NGC 7000, Vega, Jupiter, HIP 91262…")
        self.search.setClearButtonEnabled(True)
        self.summary = _muted()
        self.objects = QListView()
        self.objects.setUniformItemSizes(True)
        self.model = CatalogModel(self)
        self.objects.setModel(self.model)
        self.objects.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.details = QLabel("Select a star, deep-sky object or planet")
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.object_times = _muted()
        self.object_plot = AltitudePlot()
        self.object_plot.setMinimumHeight(130)
        self.object_plot.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.object_plot.setFixedHeight(150)
        self.object_plot.clear("Select an object to plot tonight's altitude")
        self.use_target = QPushButton("Use as planned capture target")
        self.use_target.setEnabled(False)
        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(8, 8, 8, 8)
        card_layout.addWidget(self.details)
        card_layout.addWidget(self.object_times)
        card_layout.addWidget(self.object_plot)
        card_layout.addWidget(self.use_target)
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.addWidget(self.search)
        layout.addWidget(self.summary)
        layout.addWidget(self.objects, 1)
        layout.addWidget(card)
        return tab

    def _toolbar(self) -> QHBoxLayout:
        self.frame = QComboBox()
        for frame, label in FRAMES:
            self.frame.addItem(label, frame.value)
        self.frame.setToolTip(
            "Horizon: alt-az, zenith up for the site. Equatorial: RA/Dec, north up, east left"
        )
        self.projection = QComboBox()
        for projection, label in PROJECTIONS:
            self.projection.addItem(label, projection.value)
        self.projection.setToolTip(
            "Equidistant keeps angles from the centre to scale; stereographic keeps shapes"
        )
        # Fusion size hints omit the theme's padding, which would clip the longest entry.
        self.frame.setMinimumWidth(110)
        self.projection.setMinimumWidth(140)
        self.layers = QToolButton()
        self.layers.setText("Layers")
        self.layers.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.layers.setToolTip("Choose which chart layers are drawn")
        layer_menu = QMenu(self.layers)
        self.layer_boxes: dict[str, QAction] = {}
        for attribute, label in LAYERS:
            action = layer_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(bool(getattr(self.chart.renderer, attribute)))
            action.toggled.connect(lambda value, key=attribute: self._layer(key, value))
            self.layer_boxes[attribute] = action
        self.layers.setMenu(layer_menu)
        self.magnitude = QDoubleSpinBox()
        self.magnitude.setRange(2, 16)
        self.magnitude.setDecimals(1)
        self.magnitude.setSingleStep(0.5)
        self.magnitude.setValue(self.chart.renderer.star_limit)
        self.magnitude.setPrefix("★ ≤ ")
        self.magnitude.setToolTip("Faintest star magnitude drawn when zoomed in")
        self.reset = QPushButton("Reset")
        self.reset.setToolTip("Whole sky centred on the zenith (0 or Home)")
        self.center = QPushButton("Centre")
        self.center.setToolTip("Centre the selected object (C)")
        self.center.setEnabled(False)
        self.zoom_frame = QPushButton("Zoom to frame")
        self.zoom_frame.setToolTip("Tick an optical train in Frames to zoom to its field")
        for button in (self.reset, self.center, self.zoom_frame):
            button.setObjectName("tool")
        row = QHBoxLayout()
        row.setSpacing(6)
        for widget in (
            self.frame,
            self.projection,
            self.layers,
            self.magnitude,
            self.reset,
            self.center,
            self.zoom_frame,
        ):
            row.addWidget(widget)
        row.addStretch()
        return row

    def _time_bar(self) -> QHBoxLayout:
        self.live = QCheckBox("Live")
        self.live.setToolTip("Show the sky at the current UTC, refreshed every 30 s")
        self.live.setChecked(True)
        self.date = QDateTimeEdit(QDateTime.currentDateTimeUtc())
        self.date.setTimeZone(QTimeZone.utc())
        self.date.setDisplayFormat("yyyy-MM-dd HH:mm 'UTC'")
        self.date.setCalendarPopup(True)
        self.date.setEnabled(False)
        self.date.setToolTip("Chart (planning) time in UTC; hardware always uses current UTC")
        self.time_steps: dict[int, QPushButton] = {}
        row = QHBoxLayout()
        row.setSpacing(4)
        row.addWidget(self.live)
        row.addWidget(self.date)
        for label, minutes in TIME_STEPS_MIN:
            button = QPushButton(label)
            button.setObjectName("step")
            button.setToolTip(
                "Return to the live current time"
                if minutes == 0
                else f"Move the chart time by {label.replace('−', 'minus ')}"
            )
            button.clicked.connect(lambda _=False, step=minutes: self.step_time(step))
            self.time_steps[minutes] = button
            row.addWidget(button)
        self.local_time = _muted(wrap=False)
        self.local_time.setToolTip("Chart time in the observing site's time zone")
        row.addWidget(self.local_time, 1)
        self.refresh = QPushButton("Refresh")
        self.refresh.setToolTip("Recalculate the sky for the site and chart time now")
        row.addWidget(self.refresh)
        return row

    def _status_bar(self) -> QHBoxLayout:
        self.cursor_info = _muted(cursor_text(None), wrap=False)
        self.hover_info = _muted(wrap=False)
        self.hover_info.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row = QHBoxLayout()
        row.addWidget(self.cursor_info, 1)
        row.addWidget(self.hover_info)
        return row

    def _connect(self) -> None:
        self.search.textChanged.connect(lambda: self._search_timer.start())
        self.objects.selectionModel().currentChanged.connect(self._selected_item)
        self.objects.customContextMenuRequested.connect(self._list_menu)
        self.use_target.clicked.connect(self._choose)
        chart = self.chart
        chart.selected.connect(self.select_object)
        chart.context_requested.connect(self._open_menu)
        chart.sky_context_requested.connect(self._open_sky_menu)
        chart.view_state_changed.connect(self._view_changed)
        chart.hovered.connect(self._hovered)
        chart.cursor_moved.connect(lambda position: self.cursor_info.setText(cursor_text(position)))
        self.frame.currentIndexChanged.connect(
            lambda _: chart.set_frame(ViewFrame(self.frame.currentData()))
        )
        self.projection.currentIndexChanged.connect(
            lambda _: chart.set_projection(Projection(self.projection.currentData()))
        )
        self.magnitude.valueChanged.connect(lambda value: self._layer("star_limit", value))
        self.reset.clicked.connect(chart.reset_view)
        self.center.clicked.connect(self.center_current)
        self.zoom_frame.clicked.connect(self._zoom_frame)
        self.live.toggled.connect(self._live_toggled)
        self.date.dateTimeChanged.connect(self._date_changed)
        site = self.site_panel
        site.edited.connect(self._site_edited)
        site.site_selected.connect(lambda _site: self._site_now())
        fov = self.fov_panel
        fov.frames_changed.connect(self._apply_frames)
        fov.trains.currentItemChanged.connect(lambda *_: self._update_zoom_frame())
        fov.zoom_requested.connect(self.zoom_to_train)
        tonight = self.tonight
        tonight.target_selected.connect(self.show_planned)
        tonight.target_activated.connect(self.show_planned_at_best_time)
        tonight.context_requested.connect(self._planned_menu)

    # --- Inputs --------------------------------------------------------------------------

    def inputs(self) -> tuple[Observatory, datetime]:
        """Planning site and chart time (aware UTC) for the next scene."""
        site = self.site_panel.observatory()
        when = (
            datetime.now(UTC)
            if self.live.isChecked()
            else datetime.fromtimestamp(self.date.dateTime().toSecsSinceEpoch(), UTC)
        )
        return site, when

    def timezone(self) -> ZoneInfo:
        """IANA zone of the observing site for local times."""
        return ZoneInfo(self.site_panel.timezone_name())

    def set_site(self, site: Observatory) -> None:
        """Show a location supplied by a profile or the mount (unsaved, manual entry)."""
        self.site_panel.set_observatory(site)
        self._site_now()

    def apply_site(self, site: ObservingSite) -> None:
        """Show a saved site and use it for the chart and planning."""
        self.site_panel.show_site(site)
        self._site_now()

    def set_trains(self, trains: tuple[OpticalTrain, ...]) -> None:
        """Offer ``trains`` for frames and Tonight's framing score."""
        self.fov_panel.set_trains(trains)
        self.tonight.set_trains(trains)

    def step_time(self, minutes: int) -> None:
        """Move the chart time by ``minutes``; 0 returns to the live current time."""
        if minutes == 0:
            if self.live.isChecked():
                self._time_timer.start()
            self.live.setChecked(True)
            return
        self.show_time(self.inputs()[1] + timedelta(minutes=minutes))

    def show_time(self, when: datetime) -> None:
        """Freeze the chart at ``when`` (aware) and request a refresh."""
        self.date.blockSignals(True)
        self.date.setDateTime(
            QDateTime.fromSecsSinceEpoch(int(round(when.timestamp())), QTimeZone.utc())
        )
        self.date.blockSignals(False)
        if self.live.isChecked():
            self.live.setChecked(False)  # Emits time_changed via _live_toggled.
        else:
            self._time_timer.start()
        self._update_local_time()

    def _live_toggled(self, checked: bool) -> None:
        self._centre_pending = None
        self.date.setEnabled(not checked)
        if checked:
            self._show_date(datetime.now(UTC))
        self._time_timer.start()

    def _date_changed(self, _value) -> None:
        self._centre_pending = None
        self._update_local_time()
        if not self.live.isChecked():
            self._time_timer.start()

    def _show_date(self, when: datetime) -> None:
        self.date.blockSignals(True)
        self.date.setDateTime(QDateTime.fromSecsSinceEpoch(int(when.timestamp()), QTimeZone.utc()))
        self.date.blockSignals(False)
        self._update_local_time(when)

    def _update_local_time(self, when: datetime | None = None) -> None:
        when = self.inputs()[1] if when is None else when
        zone = self.timezone()
        local = when.astimezone(zone)
        self.local_time.setText(f"{local:%a %H:%M} {local.tzname()}")
        self.local_time.setToolTip(
            f"Chart time {local:%Y-%m-%d %H:%M %Z} in {zone.key} (the observing site's zone)"
        )

    def _site_key(self) -> tuple[Observatory, str, float]:
        site = self.site_panel
        return site.observatory(), site.timezone_name(), site.horizon.value()

    def _site_edited(self) -> None:
        """Field edits: refresh (debounced) when the location or zone changed; a horizon
        limit change only marks Tonight's plan stale and redraws the selected curve."""
        key = self._site_key()
        if key == self._applied_site:
            return
        location_changed = key[:2] != self._applied_site[:2]
        self._applied_site = key
        if location_changed:
            self._site_updated()
            self._site_timer.start()
        else:
            self.tonight.mark_stale("Horizon limit changed")
            self.horizon_changed.emit()

    def _site_now(self) -> None:
        self._applied_site = self._site_key()
        self._site_updated()
        self._site_timer.stop()
        self.site_changed.emit()

    def _site_updated(self) -> None:
        self._update_local_time()
        self.tonight.set_timezone(self.site_panel.timezone_name())
        self.tonight.mark_stale("Site changed")

    # --- Scene and search ----------------------------------------------------------------

    def show_scene(self, scene: SkyScene, index: CatalogIndex) -> None:
        self.index = index
        self.chart.set_scene(scene)
        self._filter()
        if self.live.isChecked():
            self._show_date(scene.when)
        zone = self.timezone()
        local = scene.when.astimezone(zone)
        self.timestamp.setText(
            scene.when.strftime("Sky at %Y-%m-%d %H:%M:%S UTC")
            + f" · {local:%H:%M} {local.tzname()} local ({zone.key}) · offline catalog,"
            + " built-in ephemeris, bundled planetary moons and spacecraft trajectories"
        )
        if self.current is not None:
            refreshed = self.chart.renderer.lookup(self.current.identifier)
            self.select_object(refreshed or self.current)
        pending = self._centre_pending
        # Only the scene for the requested time may consume it; an older in-flight scene
        # leaves it for the follow-up refresh.
        if pending is not None and abs((scene.when - pending[1]).total_seconds()) <= 1.0:
            self._centre_pending = None
            obj = self.chart.renderer.lookup(pending[0].identifier) or pending[0]
            self.select_object(obj)
            self.chart.center_on(obj)

    def _filter(self) -> None:
        scene = self.chart.scene
        if self.index is None or scene is None:
            return
        query = self.search.text()
        key = normalize(query)
        bodies = [
            obj
            for obj in self.chart.renderer.body_objects()
            if not key or any(key in normalize(text) for text in (obj.target.name, *obj.aliases))
        ]
        indices = self.index.search(query, limit=SEARCH_LIMIT - len(bodies))
        self.model.replace(scene, indices, bodies)
        self.summary.setText(
            f"{len(indices) + len(bodies)} results · {len(self.index.objects):,} catalog "
            "objects plus the Sun, Moon, planets, their moons and spacecraft"
        )

    def _selected_item(self, current, _previous) -> None:
        if current.isValid():
            self.select_object(current.data(Qt.ItemDataRole.UserRole))

    def select_object(self, obj: CatalogObject) -> None:
        """Highlight ``obj`` in the chart and describe it in the details card."""
        changed = self.current is None or self.current.identifier != obj.identifier
        self.current = obj
        self.chart.set_highlight(obj)
        self.details.setText(self.describe(obj))
        self.use_target.setEnabled(self.can_use_current())
        self.use_target.setToolTip(self.sun_reason(obj))
        self.center.setEnabled(True)
        if changed:
            self.object_times.setText("Calculating tonight's altitudes…")
        self.selection_changed.emit(obj)

    def can_use_current(self) -> bool:
        """Whether the selection may become the planned capture target (never near the Sun)."""
        return self.current is not None and not self.sun_reason(self.current)

    def set_current_sun(self, sun: Target | None) -> None:
        """The Sun's direction at the actual current UTC (not chart time), for menu checks."""
        self._sun_now = sun
        if self.current is not None:
            self.use_target.setEnabled(self.can_use_current())
            self.use_target.setToolTip(self.sun_reason(self.current))

    def sun_reason(self, obj: CatalogObject) -> str:
        """Why ``obj`` may not be slewed to, synced on or captured near the Sun; else ``""``.

        A hint only: mount commands recheck against the Sun at the actual UTC.
        """
        if is_sun(obj):
            return SUN_REASON
        if (
            self._sun_now is not None
            and angular_separation_deg(obj.target, self._sun_now) < SOLAR_AVOIDANCE_DEG
        ):
            return f"Within {SOLAR_AVOIDANCE_DEG:g}° of the Sun's current position"
        return ""

    def describe(self, obj: CatalogObject) -> str:
        """Details-card text: identity, size, coordinates and position at chart time."""
        renderer = self.chart.renderer
        scene = self.chart.scene
        lines = [obj.target.name]
        name = body_name(obj)
        craft = spacecraft.find(name) if obj.kind == spacecraft.KIND and name else None
        if name is not None:
            body = renderer.body(name)
            detail = [obj.kind]
            if body is not None and craft is not None:
                detail.append(distance_text(body.distance_km))
                if body.light_time_s is not None:
                    detail.append(f"light time {light_time_text(body.light_time_s)}")
                if body.elongation_deg is not None:
                    detail.append(f"{body.elongation_deg:.0f}° from the Sun")
            elif body is not None:
                detail.append(f"{body.angular_diameter_arcsec:.1f}″ diameter")
                if body.illuminated_fraction is not None:
                    detail.append(f"{body.illuminated_fraction * 100:.0f} % lit")
                detail.append(f"{body.distance_km:,.0f} km")
            lines.append(" · ".join(detail))
            if craft is not None:
                lines.append(craft.description)
            if body is not None and scene is not None:
                zone = self.timezone()
                lines.extend(
                    body_notes(
                        body,
                        scene.when,
                        scene.site,
                        grs=renderer.grs,
                        moons=[b for b in scene.bodies if b.kind == satellites.KIND],
                        local=lambda moment: f"{local_clock(moment, zone)} {zone.key}",
                    )
                )
            ra_deg = body.ra_deg if body else obj.target.ra_hours * 15.0
            dec_deg = body.dec_deg if body else obj.target.dec_degrees
            frame = "Topocentric at chart time; slews recompute it at the actual UTC"
            if craft is not None:
                frame = (
                    "Topocentric, light-time corrected, at chart time; slews recompute it at "
                    f"the actual UTC\n{spacecraft_provenance(craft)}"
                )
            elif body is not None and body.parent is not None:
                frame = (
                    f"Topocentric: {body.parent}'s position plus the moon's light-time "
                    "corrected offset; slews recompute it at the actual UTC"
                )
            if body is not None and body.source:
                frame += f"\nPosition: {body.source}"
            altaz = (body.altitude_deg, body.azimuth_deg) if body else None
        else:
            detail = [obj.kind]
            detail.append(
                f"mag {obj.magnitude:.1f}" if obj.magnitude is not None else "mag unknown"
            )
            if size := size_text(obj):
                detail.append(size)
            if obj.constellation:
                detail.append(obj.constellation)
            lines.append(" · ".join(detail))
            ra_deg, dec_deg = obj.target.ra_hours * 15.0, obj.target.dec_degrees
            frame = (
                "Chart position (ICRS)"
                if obj.kind == CHART_POSITION_KIND
                else "ICRS catalog position (J2000 epoch)"
            )
            row = renderer.by_id.get(obj.identifier)
            altaz = (
                (float(scene.altitudes[row]), float(scene.azimuths[row]))
                if scene is not None and row is not None
                else None
            )
        lines.append(f"RA {format_ra(ra_deg)} ({ra_deg:.4f}°)")
        lines.append(f"Dec {format_dec(dec_deg)} ({dec_deg:+.4f}°)")
        lines.append(frame)
        if altaz is not None:
            lines.append(f"At chart time: Alt {altaz[0]:+.1f}° · Az {altaz[1]:.1f}°")
        return "\n".join(lines)

    def show_object_night(
        self, obj: CatalogObject, result: ObjectNight, tz: ZoneInfo, minimum_altitude_deg: float
    ) -> None:
        """Show tonight's altitude curve of ``obj`` if it is still selected."""
        if self.current is None or self.current.identifier != obj.identifier:
            return
        self.object_times.setText(f"Tonight: {object_night_text(result, tz)}")
        now = datetime.now(UTC)
        self.object_plot.set_plot(
            result.times,
            result.sun_altitude_deg,
            result.moon_altitude_deg,
            [(obj.target.name.split(" · ", 1)[0], result.altitude_deg, frame_color(1))],
            result.night,
            minimum_altitude_deg,
            tz,
            now if result.times[0] <= now <= result.times[-1] else None,
        )

    def show_object_night_error(self, obj: CatalogObject, message: str) -> None:
        if self.current is not None and self.current.identifier == obj.identifier:
            self.object_times.setText(message)
            self.object_plot.clear(message)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        """Give the sidebar its preferred width once the real panel width is known."""
        super().showEvent(event)
        if not self._sized:
            self._sized = True
            total = sum(self.splitter.sizes())
            self.splitter.setSizes([SIDEBAR_WIDTH_PX, max(total - SIDEBAR_WIDTH_PX, 0)])

    def _sidebar_changed(self, index: int) -> None:
        """Widen the sidebar for Tonight's ranked table; restore the width afterwards."""
        sizes = self.splitter.sizes()
        total = sum(sizes)
        if index == TONIGHT_TAB and not self._tonight_wide:
            self._tonight_wide, self._sidebar_width = True, sizes[0]
            width = max(sizes[0], TONIGHT_WIDTH_PX)
        elif index != TONIGHT_TAB and self._tonight_wide:
            self._tonight_wide = False
            width = min(sizes[0], self._sidebar_width)
        else:
            return
        self.splitter.setSizes([width, max(total - width, 0)])

    # --- Chart controls ------------------------------------------------------------------

    def center_current(self) -> None:
        if self.current is not None:
            self.chart.center_on(self.current)

    def centre_object(self, obj: CatalogObject) -> None:
        """Select ``obj`` and centre it in the chart."""
        self.select_object(obj)
        self.chart.center_on(obj)

    def _layer(self, attribute: str, value: bool | float) -> None:
        setattr(self.chart.renderer, attribute, value)
        self.chart.update()

    def _view_changed(self, view: ViewState) -> None:
        for combo, value in ((self.frame, view.frame), (self.projection, view.projection)):
            index = combo.findData(str(value))
            if index != combo.currentIndex():
                combo.blockSignals(True)
                combo.setCurrentIndex(index)
                combo.blockSignals(False)

    def _hovered(self, obj: CatalogObject | None) -> None:
        if obj is None:
            self.hover_info.setText("")
            return
        magnitude = f" · mag {obj.magnitude:.1f}" if obj.magnitude is not None else ""
        self.hover_info.setText(f"{obj.target.name.split(' · ', 1)[0]} · {obj.kind}{magnitude}")

    # --- Frames ----------------------------------------------------------------------------

    def _apply_frames(self) -> None:
        """Push the ticked frames, angle and anchor mode to the renderer."""
        renderer = self.chart.renderer
        renderer.fov_frames = self.fov_panel.frames()
        renderer.fov_rotation_deg = self.fov_panel.rotation_deg()
        mode = self.fov_panel.anchor_mode()
        renderer.fov_follow_view = mode == ANCHOR_VIEW
        renderer.fov_anchor = renderer.mount_target if mode == ANCHOR_MOUNT else None
        self._update_zoom_frame()
        self.chart.update()

    def _zoom_train(self) -> OpticalTrain | None:
        frames = [frame.train for frame in self.fov_panel.frames()]
        current = self.fov_panel.current_train()
        if current is not None and any(train.name == current.name for train in frames):
            return current
        return frames[0] if frames else None

    def _update_zoom_frame(self) -> None:
        train = self._zoom_train()
        self.zoom_frame.setEnabled(train is not None)
        self.zoom_frame.setToolTip(
            f"Zoom to the {train.name} frame"
            if train is not None
            else "Tick an optical train in Frames to zoom to its field"
        )

    def _zoom_frame(self) -> None:
        train = self._zoom_train()
        if train is not None:
            self.zoom_to_train(train)

    def zoom_to_train(self, train: OpticalTrain) -> None:
        """Show the frames layer and zoom the chart so ``train``'s field fills it."""
        self.layer_boxes["show_fov"].setChecked(True)
        self.chart.zoom_to_fov(train)

    # --- Mount ---------------------------------------------------------------------------

    def show_mount(
        self,
        status: MountStatus | None,
        mount_name: str,
        position: Horizontal | None,
        target: Target | None,
    ) -> None:
        """Latest mount state: chart marker, Read from mount and the mount frame anchor."""
        renderer = self.chart.renderer
        renderer.mount_position = position
        renderer.mount_target = target
        self.site_panel.set_mount_status(status, mount_name)
        self.fov_panel.set_mount_available(target is not None)
        if self.fov_panel.anchor_mode() == ANCHOR_MOUNT:
            renderer.fov_anchor = target
        self.chart.update()

    def set_mount_actions(self, slew: bool, sync: bool, reason: str = "") -> None:
        self._slew, self._sync, self._reason = slew, sync, reason

    # --- Tonight ---------------------------------------------------------------------------

    def planned_object(self, planned: PlannedTarget) -> CatalogObject:
        """Catalog object, or body stand-in, of a planned target."""
        if planned.obj is not None:
            return planned.obj
        identifier = f"{BODY_PREFIX}{planned.body}"
        found = self.chart.renderer.lookup(identifier)
        if found is not None:
            return found
        return CatalogObject(planned.target, planned.kind, None, identifier=identifier)

    def show_planned(self, planned: PlannedTarget) -> None:
        """Select a planned target and centre it in the atlas."""
        self.centre_object(self.planned_object(planned))

    def show_planned_at_best_time(self, planned: PlannedTarget) -> None:
        """Set the chart to the target's best time, then centre it once the sky is redrawn."""
        self.select_object(self.planned_object(planned))
        self.show_time(planned.best_time)
        when = datetime.fromtimestamp(round(planned.best_time.timestamp()), UTC)
        self._centre_pending = (self.current, when)

    def reveal_plan(self) -> None:
        """Scroll the Tonight tab to the night summary and the ranked results below it."""
        self.tonight_scroll.verticalScrollBar().setValue(self.tonight.results.y())

    def _planned_menu(self, planned: PlannedTarget, point: QPoint) -> None:
        self._open_menu(self.planned_object(planned), point, planned=planned)

    # --- Menus ---------------------------------------------------------------------------

    def target_menu(self, obj: CatalogObject, *, planned: PlannedTarget | None = None) -> QMenu:
        menu = QMenu(self)
        title = menu.addAction(obj.target.name)
        title.setEnabled(False)
        menu.addSeparator()
        sun_reason = self.sun_reason(obj)
        sun = bool(sun_reason)
        chart_position = obj.kind == CHART_POSITION_KIND
        for text, key, enabled, signal in (
            ("Slew telescope to target", "slew", self._slew and not sun, self.slew_requested),
            (
                "Sync mount to target (already centred)",
                "sync",
                self._sync and not sun and not chart_position,
                self.sync_requested,
            ),
        ):
            action = menu.addAction(text)
            action.setObjectName(key)
            action.setEnabled(enabled)
            action.triggered.connect(
                lambda checked=False, value=obj, callback=signal: callback.emit(value)
            )
        menu.addSeparator()
        use = menu.addAction("Use as planned capture target")
        use.setObjectName("use")
        use.setEnabled(not sun)
        use.triggered.connect(lambda: self.target_chosen.emit(obj.target))
        centre = menu.addAction("Centre in atlas")
        centre.setObjectName("centre")
        centre.triggered.connect(lambda: self.centre_object(obj))
        if body_name(obj) == "Jupiter":
            grs = menu.addAction("Great Red Spot position…")
            grs.setObjectName("grs")
            grs.triggered.connect(self.edit_grs)
        if planned is not None:
            local = local_clock(planned.best_time, self.timezone())
            best = menu.addAction(f"Show in atlas at best time ({local} local)")
            best.setObjectName("best_time")
            best.triggered.connect(lambda: self.show_planned_at_best_time(planned))
        reason = sun_reason or self._reason
        if reason:
            note = menu.addAction(reason)
            note.setObjectName("reason")
            note.setEnabled(False)
        if chart_position and not sun:
            note = menu.addAction(SYNC_CHART_POSITION_REASON)
            note.setObjectName("sync_reason")
            note.setEnabled(False)
        return menu

    def edit_grs(self) -> None:
        dialog = GrsDialog(self.chart.renderer.grs, self)
        if dialog.exec() == GrsDialog.DialogCode.Accepted:
            try:
                spot = dialog.spot()
            except ValueError as exc:
                self.timestamp.setText(str(exc))
                return
            self.grs_changed.emit(spot)

    def set_grs(self, spot) -> None:
        """Use ``spot`` for drawing and notes, and refresh the details card."""
        self.chart.renderer.grs = spot
        self.chart.update()
        if self.current is not None:
            self.select_object(self.chart.renderer.lookup(self.current.identifier) or self.current)

    def _open_menu(
        self, obj: CatalogObject, point: QPoint, *, planned: PlannedTarget | None = None
    ) -> None:
        self.select_object(obj)
        self._popup(self.target_menu(obj, planned=planned), point)

    def _open_sky_menu(self, target: Target, point: QPoint) -> None:
        obj = chart_position_object(target)
        menu = self.target_menu(obj)
        title = menu.actions()[0]
        title.setText(
            f"RA {format_ra(target.ra_hours * 15.0)} · Dec {format_dec(target.dec_degrees)}"
        )
        self._popup(menu, point)

    def _popup(self, menu: QMenu, point: QPoint) -> None:
        self._menu = menu
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(point)

    def _list_menu(self, point: QPoint) -> None:
        index = self.objects.indexAt(point)
        if index.isValid():
            self._open_menu(
                index.data(Qt.ItemDataRole.UserRole), self.objects.viewport().mapToGlobal(point)
            )

    def _choose(self) -> None:
        if self.can_use_current():
            self.target_chosen.emit(self.current.target)
