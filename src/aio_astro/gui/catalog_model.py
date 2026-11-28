"""A short search result list backed by the complete catalog, with no per-star widgets.

Matching Sun/Moon/planet stand-ins are listed first, then catalog rows by index.
"""

from PySide6.QtCore import QAbstractListModel, QModelIndex, Qt

from aio_astro.gui.atlas_symbols import BODY_PREFIX
from aio_astro.sky.catalog import CatalogObject
from aio_astro.sky.scene import SkyScene


class CatalogModel(QAbstractListModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.scene: SkyScene | None = None
        self.indices: list[int] = []
        self.bodies: list[CatalogObject] = []
        self._body_altitudes: dict[str, float] = {}

    def replace(
        self, scene: SkyScene, indices: list[int], bodies: list[CatalogObject] | None = None
    ) -> None:
        """Show ``bodies`` (body stand-ins) followed by catalog rows ``indices``."""
        self.beginResetModel()
        self.scene, self.indices = scene, indices
        self.bodies = list(bodies or ())
        self._body_altitudes = {
            f"{BODY_PREFIX}{body.name}": body.altitude_deg for body in scene.bodies
        }
        self.endResetModel()

    def rowCount(self, parent: QModelIndex | None = None) -> int:
        if parent is not None and parent.isValid():
            return 0
        return len(self.bodies) + len(self.indices)

    def object_at(self, row: int) -> tuple[CatalogObject, float | None]:
        """Object and altitude (degrees, at the scene time) of a list row."""
        if row < len(self.bodies):
            obj = self.bodies[row]
            return obj, self._body_altitudes.get(obj.identifier)
        index = self.indices[row - len(self.bodies)]
        return self.scene.objects[index], float(self.scene.altitudes[index])

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or self.scene is None:
            return None
        obj, altitude = self.object_at(index.row())
        if role == Qt.ItemDataRole.DisplayRole:
            return obj.target.name if altitude is None else f"{obj.target.name}   {altitude:+.1f}°"
        if role == Qt.ItemDataRole.UserRole:
            return obj
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{obj.kind} · {obj.identifier}"
        return None
