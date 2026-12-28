"""Dialog that lists emails and queue jobs that failed or are waiting."""

from typing import Any, Callable, Dict, List

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QTextEdit, QVBoxLayout
)

from .. import icons, theme
from ...core.server_status import STUCK_LIMIT
from ..widgets.background import run_in_background
from ..widgets.overview_page import format_duration

STATES = {
    'exception': "Failed", 'failed': "Failed", 'outgoing': "Waiting", 'pending': "Waiting", 'enqueued': "Waiting",
}


class StuckWorkDialog(QDialog):
    """Lists stuck work of a connection, with the details of the selected row."""

    COLUMNS = ("Type", "State", "Created", "What", "To / Channel", "Error")

    def __init__(self, name: str, load: Callable[[], List[Dict[str, Any]]], parent=None):
        """
        Args:
            name: Name of the connection
            load: Gets the items, see get_stuck_work(). Used in the background.
        """
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(f"Stuck Work - {name}")
        self.resize(1000, 600)
        self._load = load
        self._items: List[Dict[str, Any]] = []

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self.summary_label = QLabel()
        self.summary_label.setTextFormat(Qt.TextFormat.PlainText)
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setWordWrap(False)
        header = self.table.horizontalHeader()
        for column in range(3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in range(3, len(self.COLUMNS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._show_details)

        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setProperty('kind', 'log')
        self.details.setPlaceholderText("Select a row to see its details")

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.table)
        splitter.addWidget(self.details)
        splitter.setSizes([340, 200])
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter, 1)

        buttons = QHBoxLayout()
        self.refresh_btn = QPushButton("Refresh")
        icons.set_icon(self.refresh_btn, 'refresh')
        self.refresh_btn.setAutoDefault(False)
        self.refresh_btn.clicked.connect(self.load)
        buttons.addWidget(self.refresh_btn)
        buttons.addStretch()
        close_btn = QPushButton("Close")
        icons.set_icon(close_btn, 'close')
        close_btn.setAutoDefault(False)
        close_btn.clicked.connect(self.close)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)
        self.load()

    def load(self):
        """Read the list in the background."""
        self.refresh_btn.setEnabled(False)
        self.summary_label.setText("Reading the list...")
        run_in_background(self, self._load, self._show_items)

    def _show_items(self, items, error: str):
        self.refresh_btn.setEnabled(True)
        self._items = items or []
        self.table.setRowCount(0)
        self.table.setRowCount(len(self._items))
        for row, item in enumerate(self._items):
            state = STATES.get(item['state'], item['state'])
            values = (
                "Email" if item['kind'] == 'email' else "Queue job", state, self._age(item),
                self._title(item), item['target'] or "", self._first_line(item['error']),
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(" ".join(value.split()))
                if column in (1, 5) and state == "Failed":
                    cell.setForeground(QColor(theme.color('error')))
                self.table.setItem(row, column, cell)
        self._show_details()

        if error:
            self.summary_label.setText(f"The list could not be read: {error}")
            return
        text = f"{len(self._items)} failed or waiting, newest first." if self._items else "Nothing is stuck."
        for kind, name in (('email', "emails"), ('job', "queue jobs")):
            if sum(item['kind'] == kind for item in self._items) >= STUCK_LIMIT:
                text += f" Only {STUCK_LIMIT} {name} are listed."
        self.summary_label.setText(text + " Handle them in Odoo. This list only reads.")

    @staticmethod
    def _title(item) -> str:
        return item['title'] or ("(no subject)" if item['kind'] == 'email' else "(no name)")

    @staticmethod
    def _age(item) -> str:
        return "" if item['age'] is None else f"{format_duration(item['age'])} ago"

    @staticmethod
    def _first_line(text) -> str:
        return next((line.strip() for line in (text or "").splitlines() if line.strip()), "")

    def _show_details(self):
        """Show everything about the selected row."""
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self.details.clear()
            return
        item = self._items[rows[0].row()]
        parts = [
            self._title(item),
            f"{STATES.get(item['state'], item['state'])}, created {self._age(item) or 'at an unknown time'}",
        ]
        if item['target']:
            parts.append(f"{'To' if item['kind'] == 'email' else 'Channel'}: {item['target']}")
        parts += [f"\n{text.strip()}" for text in (item['error'], item['details']) if text and text.strip()]
        self.details.setPlainText("\n".join(parts))
