"""Observing-site editor: saved sites, manual entry and read-from-mount provenance.

The panel only edits values. Persistence happens in the controller through the
request signals, and the panel never talks to hardware: "Read from mount" copies the
latest mount status the controller handed over with ``set_mount_status``. A site read
from the mount keeps the driver's exact latitude/longitude and its capture time; any
later change to latitude or longitude turns it into a manual entry, and a changed
elevation is recorded as manually entered.
"""

from dataclasses import replace
from zoneinfo import available_timezones

from PySide6.QtCore import Qt, QTimeZone, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QCompleter,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from aio_astro.domain.models import Observatory
from aio_astro.domain.mount import MountStatus
from aio_astro.domain.sites import (
    MAX_HORIZON_ALTITUDE_DEG,
    MAX_SITE_NAME_LENGTH,
    ElevationSource,
    ObservingSite,
    SiteSource,
    is_valid_timezone,
    site_from_mount,
)
from aio_astro.services.sites import SiteBook, local_timezone_name

DEFAULT_MARK = "★ "
ELEVATION_TEXT = {
    ElevationSource.MANUAL.value: "elevation entered manually",
    ElevationSource.MOUNT.value: "elevation from mount",
    ElevationSource.CONFIGURED.value: "elevation configured (mount did not report)",
}
_NO_MOUNT_REASON = "Connect a mount in Mount control to read its reported site"


def system_timezone_name() -> str:
    """The system IANA zone from Qt, falling back to the Qt-free lookup."""
    name = bytes(QTimeZone.systemTimeZoneId().data()).decode("ascii", "replace")
    return name if is_valid_timezone(name) else local_timezone_name()


def format_dms(latitude_deg: float, longitude_deg: float) -> str:
    """Latitude/longitude as rounded sexagesimal, e.g. ``51°28′37″N 0°00′00″E``."""

    def part(value: float, positive: str, negative: str) -> str:
        total = round(abs(value) * 3600)
        degrees, rest = divmod(total, 3600)
        minutes, seconds = divmod(rest, 60)
        hemisphere = positive if value >= 0 or total == 0 else negative
        return f"{degrees}°{minutes:02d}′{seconds:02d}″{hemisphere}"

    return f"{part(latitude_deg, 'N', 'S')} {part(longitude_deg, 'E', 'W')}"


def provenance_text(site: ObservingSite, *, saved: bool = True) -> str:
    """Human-readable origin of the site's values, with an "(unsaved)" marker."""
    if site.source is SiteSource.MOUNT and site.captured_at is not None:
        when = site.captured_at.strftime("%Y-%m-%d %H:%M UTC")
        text = f"Read from {site.mount_name} at {when} · {ELEVATION_TEXT[site.elevation_source]}"
    else:
        text = "Manual entry"
    return text if saved else f"{text} (unsaved)"


class SitePanel(QGroupBox):
    """Choose, edit and save observing sites used for planning and the chart."""

    site_selected = Signal(object)  # ObservingSite chosen from the saved list
    edited = Signal()  # any user change to the fields
    save_requested = Signal(object)  # ObservingSite to add or replace by name
    delete_requested = Signal(str)  # saved site name
    default_requested = Signal(str)  # saved site name, or "" to clear the default
    from_mount_requested = Signal()  # emitted after the fields were filled from the mount

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Observing site", parent)
        self._book = SiteBook()
        self._origin: ObservingSite | None = None
        self._shown: tuple[float, float, float, float] | None = None
        self._shown_zone = ""
        self._suggested_name = ""
        self._mount_status: MountStatus | None = None
        self._mount_name = ""
        self._updating = False
        self._error = ""
        self._system_zone = system_timezone_name()

        self.sites = QComboBox()
        self.sites.setPlaceholderText("Unsaved site")
        self.sites.setToolTip(f"Saved sites; {DEFAULT_MARK.strip()} marks the start-up default")
        self.sites.activated.connect(self._activated)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Site name, e.g. Back garden")
        self.name.setMaxLength(MAX_SITE_NAME_LENGTH)
        self.latitude = _spin(-90, 90, 4, 51.4769, "°")
        self.latitude.setToolTip("Geodetic latitude, north positive")
        self.longitude = _spin(-180, 180, 4, 0.0, "°")
        self.longitude.setToolTip("Longitude, east positive")
        self.elevation = _spin(-500, 9000, 2, 46.0, " m")
        self.elevation.setToolTip("Height above sea level in metres")
        self.timezone = QComboBox()
        self.timezone.setEditable(True)
        self.timezone.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.timezone.addItems(sorted(available_timezones()))
        completer = QCompleter(self.timezone.model(), self.timezone)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.timezone.setCompleter(completer)
        self.timezone.setToolTip("IANA time zone used for local times in planning")
        self._set_timezone(self._system_zone)
        self.horizon = _spin(0, MAX_HORIZON_ALTITUDE_DEG, 1, 0.0, "°")
        self.horizon.setToolTip("Lowest usable altitude over local obstructions, for planning")
        self.dms = QLabel()
        self.dms.setObjectName("muted")
        self.dms.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.provenance = QLabel()
        self.provenance.setObjectName("muted")
        self.provenance.setWordWrap(True)
        self.message = QLabel()
        self.message.setObjectName("error")
        self.message.setWordWrap(True)
        self.message.hide()

        self.save = QPushButton("Save site")
        self.save.setObjectName("primary")
        self.save.clicked.connect(self._save)
        self.delete = QPushButton("Delete")
        self.delete.clicked.connect(self._delete)
        self.make_default = QPushButton("Set as default")
        self.make_default.clicked.connect(self._default)
        self.from_mount = QPushButton("Read from mount")
        self.from_mount.clicked.connect(self.read_from_mount)
        self.set_mount_status(None, "")

        form = QFormLayout()
        form.addRow("Saved sites", self.sites)
        form.addRow("Name", self.name)
        form.addRow("Latitude", self.latitude)
        form.addRow("Longitude (east +)", self.longitude)
        form.addRow("Elevation", self.elevation)
        form.addRow("", self.dms)
        form.addRow("Time zone", self.timezone)
        form.addRow("Horizon limit", self.horizon)
        buttons = QGridLayout()
        buttons.addWidget(self.save, 0, 0)
        buttons.addWidget(self.make_default, 0, 1)
        buttons.addWidget(self.from_mount, 1, 0)
        buttons.addWidget(self.delete, 1, 1)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.provenance)
        layout.addWidget(self.message)
        layout.addLayout(buttons)
        note = QLabel(
            "Saved sites set the planning and chart location only. Slews and syncs "
            "always use the mount's own reported site and the current UTC."
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()

        for spin in (self.latitude, self.longitude, self.elevation, self.horizon):
            spin.valueChanged.connect(self._changed)
        self.name.textChanged.connect(self._changed)
        self.timezone.editTextChanged.connect(self._changed)
        self._refresh()

    # Values -----------------------------------------------------------------------------

    def observatory(self) -> Observatory:
        """The location in the fields, keeping exact unedited saved or mount values."""
        return self._values()[0]

    def timezone_name(self) -> str:
        """The entered IANA zone, or the system zone while the entry is not valid."""
        text = self.timezone.currentText().strip()
        return text if is_valid_timezone(text) else self._system_zone

    def site(self) -> ObservingSite:
        """The site described by the fields; raises ValueError naming what to fix."""
        name = self.name.text().strip()
        if not name:
            raise ValueError("Enter a site name before saving, for example 'Back garden'")
        text = self.timezone.currentText().strip()
        if not is_valid_timezone(text):
            raise ValueError(
                f"Unknown time zone {text!r}; choose an IANA name such as Europe/London"
            )
        return self._build(name, text)

    # Updates from the controller ---------------------------------------------------------

    def set_book(self, book: SiteBook) -> None:
        """Replace the saved-site list; the fields are left as they are."""
        self._book = book
        self._updating = True
        try:
            self.sites.clear()
            for name in book.sites:
                mark = DEFAULT_MARK if name == book.default else ""
                self.sites.addItem(f"{mark}{name}", name)
        finally:
            self._updating = False
        self._refresh()

    def show_site(self, site: ObservingSite) -> None:
        """Fill every field from ``site`` (no ``edited`` signal)."""
        self._fill(site)
        self._clear_message()
        self._refresh()

    def set_observatory(self, observatory: Observatory) -> None:
        """Show a location supplied by a profile as an unsaved, unnamed manual entry.

        Profiles carry no name, zone or horizon, so those of the previously shown site are
        cleared (system zone, 0° horizon): Save then cannot silently replace that saved site.
        """
        self._updating = True
        try:
            self.name.clear()
            self.latitude.setValue(observatory.latitude)
            self.longitude.setValue(observatory.longitude)
            self.elevation.setValue(observatory.elevation_m)
            self.horizon.setValue(0.0)
            self._set_timezone(self._system_zone)
        finally:
            self._updating = False
        self._origin, self._shown = None, None
        self._refresh()

    def set_mount_status(self, status: MountStatus | None, mount_name: str) -> None:
        """Latest mount status, or ``None`` when no mount is connected."""
        self._mount_status = status
        self._mount_name = mount_name.strip() if isinstance(mount_name, str) else ""
        self.from_mount.setEnabled(status is not None)
        self.from_mount.setToolTip(
            _NO_MOUNT_REASON
            if status is None
            else f"Copy the site reported by {self._mount_name or 'the mount'}; then Save"
        )

    def show_error(self, message: str) -> None:
        """Show an actionable error, for example a failed save reported by the store."""
        self._error = message
        self._refresh()

    def read_from_mount(self) -> None:
        """Fill the fields from the latest mount status without saving anything."""
        status = self._mount_status
        if status is None:
            return
        mount_name = self._mount_name or "Mount"
        name = self.name.text().strip()
        if not name or name in self._book.sites or name == self._suggested_name:
            name = f"{mount_name} site"[:MAX_SITE_NAME_LENGTH].strip()
            self._suggested_name = name
        try:
            site = site_from_mount(name, status, mount_name, timezone=self.timezone_name())
        except ValueError as exc:
            self.show_error(f"Unable to use the mount's site: {exc}")
            return
        self._fill(replace(site, horizon_altitude_deg=self.horizon.value()))
        self._clear_message()
        self._refresh()
        self.edited.emit()
        self.from_mount_requested.emit()

    # Internals ----------------------------------------------------------------------------

    def _fill(self, site: ObservingSite) -> None:
        location = site.location
        self._updating = True
        try:
            self.name.setText(site.name)
            self.latitude.setValue(location.latitude)
            self.longitude.setValue(location.longitude)
            self.elevation.setValue(location.elevation_m)
            self.horizon.setValue(site.horizon_altitude_deg)
            self._set_timezone(site.timezone or self._system_zone)
        finally:
            self._updating = False
        self._origin = site
        self._shown = self._spins()
        self._shown_zone = self.timezone.currentText().strip()

    def _spins(self) -> tuple[float, float, float, float]:
        return (
            self.latitude.value(),
            self.longitude.value(),
            self.elevation.value(),
            self.horizon.value(),
        )

    def _values(self) -> tuple[Observatory, bool, bool, float]:
        """Location, whether lat/lon and elevation are unedited, and horizon (deg)."""
        latitude, longitude, elevation, horizon = values = self._spins()
        origin, shown = self._origin, self._shown
        if origin is None or shown is None:
            return Observatory(latitude, longitude, elevation), False, False, horizon
        kept = [value == before for value, before in zip(values, shown, strict=True)]
        location = origin.location
        observatory = Observatory(
            location.latitude if kept[0] else latitude,
            location.longitude if kept[1] else longitude,
            location.elevation_m if kept[2] else elevation,
        )
        return (
            observatory,
            kept[0] and kept[1],
            kept[2],
            origin.horizon_altitude_deg if kept[3] else horizon,
        )

    def _build(self, name: str, timezone: str) -> ObservingSite:
        location, same_position, same_elevation, horizon = self._values()
        origin = self._origin
        notes = origin.notes if origin is not None else ""
        if origin is not None and timezone == self._shown_zone:
            timezone = origin.timezone  # An unedited "" keeps meaning the system zone.
        if origin is not None and origin.source is SiteSource.MOUNT and same_position:
            return ObservingSite(
                name,
                location,
                timezone,
                SiteSource.MOUNT,
                origin.elevation_source if same_elevation else ElevationSource.MANUAL.value,
                origin.mount_name,
                origin.captured_at,
                horizon,
                notes,
            )
        return ObservingSite(name, location, timezone, horizon_altitude_deg=horizon, notes=notes)

    def _set_timezone(self, name: str) -> None:
        index = self.timezone.findText(name)
        if index >= 0:
            self.timezone.setCurrentIndex(index)
        self.timezone.setEditText(name)

    def _selected_name(self) -> str | None:
        value = self.sites.currentData()
        return value if isinstance(value, str) and value in self._book.sites else None

    def _activated(self, index: int) -> None:
        name = self.sites.itemData(index)
        site = self._book.sites.get(name) if isinstance(name, str) else None
        if site is not None:
            self.show_site(site)
            self.site_selected.emit(site)

    def _changed(self) -> None:
        if self._updating:
            return
        self._clear_message()
        self._refresh()
        self.edited.emit()

    def _clear_message(self) -> None:
        self._error = ""

    def _refresh(self) -> None:
        """Update the DMS readout, provenance, saved-site selection and buttons."""
        location = self.observatory()
        self.dms.setText(format_dms(location.latitude, location.longitude))
        name = self.name.text().strip()
        text = self.timezone.currentText().strip()
        zone_ok = is_valid_timezone(text)
        try:
            draft = self._build(name or "Unsaved site", text if zone_ok else self._system_zone)
        except ValueError as exc:  # Out-of-range values cannot pass the spin boxes.
            self.provenance.setText(str(exc))
            draft = None
        saved = bool(name) and zone_ok and self._book.sites.get(name) == draft
        if draft is not None:
            self.provenance.setText(provenance_text(draft, saved=saved))
        warning = self._error
        if not warning and not zone_ok:
            warning = (
                f"Unknown time zone {text!r}; local times use {self._system_zone} "
                "until it is corrected"
            )
        self.message.setText(warning)
        self.message.setVisible(bool(warning))
        index = self.sites.findData(name) if name in self._book.sites else -1
        if self.sites.currentIndex() != index:
            self._updating = True
            try:
                self.sites.setCurrentIndex(index)
            finally:
                self._updating = False
        selected = self._selected_name()
        self.delete.setEnabled(selected is not None)
        self.make_default.setEnabled(selected is not None)
        is_default = selected is not None and selected == self._book.default
        self.make_default.setText("Clear default" if is_default else "Set as default")
        self.save.setToolTip(
            f"Replace the saved site {name!r}"
            if name in self._book.sites
            else "Save these values as a new site"
        )

    def _save(self) -> None:
        try:
            site = self.site()
        except ValueError as exc:
            self.show_error(str(exc))
            return
        existing = self._book.sites.get(site.name)
        if (
            existing is not None
            and existing != site
            and not self._confirm(
                "Replace saved site",
                f"Replace the saved site {site.name!r} with the location, time zone and "
                "horizon shown? Its previous values will be lost.",
            )
        ):
            return
        self._clear_message()
        self._refresh()
        self.save_requested.emit(site)

    def _delete(self) -> None:
        name = self._selected_name()
        if name is not None and self._confirm(
            "Delete saved site", f"Delete the saved site {name!r}? This cannot be undone."
        ):
            self.delete_requested.emit(name)

    def _default(self) -> None:
        name = self._selected_name()
        if name is not None:
            self.default_requested.emit("" if name == self._book.default else name)

    def _confirm(self, title: str, text: str) -> bool:
        """Ask before a destructive change (tests replace this method)."""
        answer = QMessageBox.question(self, title, text)
        return answer == QMessageBox.StandardButton.Yes


def _spin(
    minimum: float, maximum: float, decimals: int, value: float, suffix: str
) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(minimum, maximum)
    spin.setDecimals(decimals)
    spin.setValue(value)
    spin.setSuffix(suffix)
    return spin
