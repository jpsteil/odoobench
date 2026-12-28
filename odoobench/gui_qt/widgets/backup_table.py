"""Table that lists backup files with friendly names."""

import os
from typing import Callable, List

from PyQt6.QtCore import QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt6.QtWidgets import (
    QAbstractItemView, QHeaderView, QPushButton, QStyle, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QWidget
)

from .. import icons, theme
from ...core.backup_restore import format_file_size
from ...core.backup_status import BackupFile, format_age

CONTENTS = {
    'full': "Database and files",
    'database': "Database only",
    'filestore': "Files only",
    'docker': "Docker export",
    None: "Unknown",
}

_SECOND_LINE = Qt.ItemDataRole.UserRole + 1
_SHARE = Qt.ItemDataRole.UserRole + 2  # Size compared to the largest file, from 0 to 1


class _BackupDelegate(QStyledItemDelegate):
    """Draws cells with a second line of small text, or a bar for the size."""

    LEFT = 10

    @staticmethod
    def _small_font(font) -> QFont:
        small_font = QFont(font)
        small_font.setPointSize(max(7, font.pointSize() - 2))
        return small_font

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.text = ""  # Drawn in paint()

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        metrics, small_metrics = QFontMetrics(option.font), QFontMetrics(self._small_font(option.font))
        width = max(
            metrics.horizontalAdvance(self._first_line(index)),
            small_metrics.horizontalAdvance(index.data(_SECOND_LINE) or ""),
            90 if index.data(_SHARE) is not None else 0,
        )
        size.setWidth(width + 2 * self.LEFT + 4)
        return size

    @staticmethod
    def _first_line(index) -> str:
        return index.data(Qt.ItemDataRole.UserRole) or index.data() or ""

    def paint(self, painter: QPainter, option, index):
        super().paint(painter, option, index)  # Background
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        small_font = self._small_font(option.font)
        metrics, small_metrics = QFontMetrics(option.font), QFontMetrics(small_font)
        second_line, share = index.data(_SECOND_LINE), index.data(_SHARE)

        second_height = small_metrics.height() if second_line else 6 if share is not None else 0
        left, width = option.rect.left() + self.LEFT, option.rect.width() - 2 * self.LEFT
        top = option.rect.top() + (option.rect.height() - metrics.height() - second_height) // 2
        elide = Qt.TextElideMode.ElideRight

        painter.setPen(QColor('white' if selected else theme.color('text')))
        painter.setFont(option.font)
        painter.drawText(
            QRect(left, top, width, metrics.height()), Qt.AlignmentFlag.AlignVCenter,
            metrics.elidedText(self._first_line(index), elide, width),
        )
        top += metrics.height()
        if second_line:
            painter.setFont(small_font)
            painter.setPen(QColor('white' if selected else theme.color('muted')))
            painter.drawText(
                QRect(left, top, width, small_metrics.height()), Qt.AlignmentFlag.AlignVCenter,
                small_metrics.elidedText(second_line, elide, width),
            )
        elif share is not None:
            bar = QRectF(left, top + 2, width, 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.color('accent_hover' if selected else 'hover')))
            painter.drawRoundedRect(bar, 2, 2)
            bar.setWidth(max(4.0, width * share))
            painter.setBrush(QColor('white' if selected else theme.color('accent')))
            painter.drawRoundedRect(bar, 2, 2)
        painter.restore()


class BackupTable(QTableWidget):
    """Lists backup files. Rows can end with a widget, such as a button."""

    COLUMNS = ("Backup", "Created", "Contents", "Size")

    def __init__(self, row_end: Callable = None, parent=None):
        """
        Args:
            row_end: Called with a BackupFile. Returns the widget at the end of its
                row or None.
        """
        super().__init__(parent)
        self.files: List[BackupFile] = []
        self._row_end = row_end
        columns = self.COLUMNS + (("",) if row_end else ())
        self.setColumnCount(len(columns))
        self.setHorizontalHeaderLabels(columns)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        if row_end:
            header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        theme.style_table(self)
        self.setItemDelegate(_BackupDelegate(self))
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)

    def show_files(self, files: List[BackupFile]):
        """Replace the list, keeping the selection. Does not report a changed selection."""
        selected = {f.backup.path for f in self.selected_files()}
        scroll_position = self.verticalScrollBar().value()
        blocked = self.blockSignals(True)
        self.clearSelection()
        self.files = files
        self._set_row_height()
        self.setRowCount(0)
        self.setRowCount(len(files))
        largest = max((f.backup.size for f in files), default=0)
        for row, f in enumerate(files):
            backup = f.backup
            cells = (
                # The text is the file name, so typing in the table finds it. The title is what shows.
                (os.path.basename(backup.path), {Qt.ItemDataRole.UserRole: f.title,
                                                 _SECOND_LINE: os.path.basename(backup.path)}),
                (format_age(backup.created), {_SECOND_LINE: f"{backup.created:%Y-%m-%d %H:%M}"}),
                (CONTENTS[backup.contents], {}),
                (format_file_size(backup.size), {_SHARE: backup.size / largest if largest else 0.0}),
            ) + ((("", {}),) if self._row_end else ())
            for column, (text, data) in enumerate(cells):
                item = QTableWidgetItem(text)
                for role, value in data.items():
                    item.setData(role, value)
                self.setItem(row, column, item)
            widget = self._row_end(f) if self._row_end else None
            if widget:
                self.setCellWidget(row, 4, widget)
        self.select(selected)
        self.blockSignals(blocked)
        self.verticalScrollBar().setValue(scroll_position)

    def _set_row_height(self):
        """Make room for two lines and a button in the current font."""
        height = self.fontMetrics().height() + QFontMetrics(_BackupDelegate._small_font(self.font())).height()
        if self._row_end:
            sample = QPushButton("Restore...", self)
            icons.set_icon(sample, 'restore')
            sample.ensurePolished()
            size = sample.sizeHint()
            sample.deleteLater()
            height = max(height, size.height())
            self.setColumnWidth(4, size.width() + 20)  # With the padding of table cells
        self.verticalHeader().setDefaultSectionSize(height + 14)

    def select(self, paths):
        """Select the files with these paths, and no others."""
        self.clearSelection()
        mode = self.selectionMode()
        self.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        for row, f in enumerate(self.files):
            if f.backup.path in paths:
                self.selectRow(row)
        self.setSelectionMode(mode)

    def selected_files(self) -> List[BackupFile]:
        """Get the selected files."""
        rows = sorted(index.row() for index in self.selectionModel().selectedRows())
        return [self.files[row] for row in rows]
