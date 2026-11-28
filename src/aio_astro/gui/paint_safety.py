"""Exception-safe custom painting for plot widgets.

An exception that leaves ``paintEvent`` while its QPainter is still active crashes the macOS
backing store when it flushes. :func:`paint_safely` always ends the painter, logs each
distinct error once and draws a short message in the widget instead of re-raising.
(The sky chart has its own equivalent in ``gui/chart.py``.)
"""

import logging
from collections.abc import Callable
from contextlib import suppress

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

_log = logging.getLogger(__name__)
LOG_LIMIT = 32
"""Distinct errors logged per widget; later new errors are only counted."""
MESSAGE_BACKGROUND = QColor("#0d131c")
MESSAGE_COLOR = QColor("#ffb58b")


class PaintErrorLog:
    """Logs each distinct paint error of one widget once, with its traceback."""

    def __init__(self, what: str, limit: int = LOG_LIMIT) -> None:
        self.what = what
        self.limit = limit
        self.seen: set[str] = set()
        self.suppressed = 0

    def report(self, error: BaseException) -> bool:
        """Log ``error`` unless an identical one was logged before; returns whether it was."""
        key = f"{type(error).__qualname__}: {error}"
        if key in self.seen:
            return False
        if len(self.seen) >= self.limit:
            self.suppressed += 1
            return False
        self.seen.add(key)
        _log.error("%s paint failed", self.what, exc_info=error)
        return True

    def message(self, error: BaseException) -> str:
        text = str(error).strip()
        detail = text.splitlines()[0] if text else type(error).__name__
        if len(detail) > 120:
            detail = detail[:117] + "…"
        return f"The {self.what.lower()} could not be drawn ({detail}). Details are in the log."


def paint_safely(
    widget: QWidget, draw: Callable[[QPainter], None], errors: PaintErrorLog
) -> str | None:
    """Run ``draw`` with a painter on ``widget``; returns the error message shown, if any."""
    painter = QPainter(widget)
    shown = None
    try:
        try:
            draw(painter)
        except Exception as error:  # Must never escape paintEvent.
            shown = errors.message(error)
            errors.report(error)
            painter.resetTransform()
            painter.setClipping(False)
            painter.setOpacity(1.0)
            rect = QRectF(widget.rect())
            painter.fillRect(rect, MESSAGE_BACKGROUND)
            painter.setPen(MESSAGE_COLOR)
            painter.drawText(
                rect.adjusted(12, 8, -12, -8),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                shown,
            )
    except Exception as error:  # Reporting or drawing the message failed: never re-raise.
        with suppress(Exception):
            errors.report(error)
    finally:
        painter.end()
    return shown
