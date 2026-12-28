"""Page with an overview of a connection's database server."""

import threading
from typing import Callable, List

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSplitter,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget
)

from .. import icons, theme
from ...core.backup_restore import format_file_size
from ...db.odoo_connection_manager import is_same_database
from .environment import database_text

_UNIT_BYTES = {'B': 1, 'kB': 1024, '8kB': 8192, 'MB': 1024 ** 2, 'GB': 1024 ** 3}


def format_setting(value: str, unit: str) -> str:
    """Write a PostgreSQL setting for people, such as "128.0 MB" for 16384 times 8kB."""
    if unit in _UNIT_BYTES and value.isdigit():
        return format_file_size(int(value) * _UNIT_BYTES[unit])
    return f"{value} {unit}".strip()


class _TaskSignals(QObject):
    """Brings the result of a background task to the main thread."""
    finished = pyqtSignal(object, str)  # Result, error message


class DatabasePage(QWidget):
    """Tests the connection and lists the databases and settings of the server.

    Nothing is read from the server until the user asks for it.
    """

    def __init__(self, instance: dict, run_tool: Callable, load_instances: Callable, parent=None):
        """
        Args:
            instance: The connection
            run_tool: Calls a function with an OdooBench and the configuration of the
                connection, and returns its result. Used in the background.
            load_instances: Returns all connections
        """
        super().__init__(parent)
        self._instance = instance
        self._run_tool = run_tool
        self._load_instances = load_instances

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 10, 6, 6)
        layout.setSpacing(12)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(self._label(database_text(instance), 'heading'))
        self.status_label = self._label("Nothing loaded yet", 'muted')
        titles.addWidget(self.status_label)
        header.addLayout(titles, 1)
        self.test_btn = QPushButton("Test Connection")
        icons.set_icon(self.test_btn, 'test')
        self.test_btn.clicked.connect(self.test_connection)
        header.addWidget(self.test_btn)
        self.load_btn = QPushButton("Load Overview")
        self.load_btn.setProperty('kind', 'accent')
        icons.set_icon(self.load_btn, 'refresh')
        self.load_btn.clicked.connect(self.load_overview)
        header.addWidget(self.load_btn)
        layout.addLayout(header)

        # Result of a test, or what went wrong
        self.result_card, result_layout = self._card(QVBoxLayout)
        self.result_title = self._label("", 'heading')
        result_layout.addWidget(self.result_title)
        self.result_label = self._label("")
        self.result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        result_layout.addWidget(self.result_label)
        self.result_card.hide()
        layout.addWidget(self.result_card)

        self.empty_label = self._label(
            "Load the overview to see the PostgreSQL version, the databases on this server and its settings.\n"
            "This only reads. Nothing on the server is changed.", 'muted',
        )
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_label, 1)

        self.overview = self._create_overview()
        self.overview.hide()
        layout.addWidget(self.overview, 1)

    @staticmethod
    def _label(text: str, kind: str = None) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        if kind:
            label.setProperty('kind', kind)
        return label

    @staticmethod
    def _card(layout_class) -> tuple:
        card = QFrame()
        card.setObjectName("card")
        layout = layout_class(card)
        layout.setContentsMargins(16, 12, 14, 12)
        return card, layout

    def _create_overview(self) -> QWidget:
        """Create the part that shows what was read from the server."""
        overview = QWidget()
        overview.setObjectName("page")
        layout = QVBoxLayout(overview)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        card, grid = self._card(QGridLayout)
        grid.setHorizontalSpacing(24)
        self.facts = {}
        for column, name in enumerate(("PostgreSQL", "Server", "Database size", "Databases")):
            grid.addWidget(self._label(name, 'caption'), 0, column)
            self.facts[name] = self._label("", 'heading')
            grid.addWidget(self.facts[name], 1, column)
            grid.setColumnStretch(column, 1)
        layout.addWidget(card)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        self.databases_table = self._create_table(("Database", "Size", "Connections"))
        self.settings_table = self._create_table(("Setting", "Value"))
        splitter.addWidget(self.databases_table)
        splitter.addWidget(self.settings_table)
        splitter.setSizes([560, 440])
        layout.addWidget(splitter, 1)
        return overview

    @staticmethod
    def _create_table(columns) -> QTableWidget:
        table = QTableWidget()
        table.setColumnCount(len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        theme.style_table(table)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        return table

    @staticmethod
    def _fill(table: QTableWidget, rows: List[tuple], tooltips: List[str] = None):
        """Replace the rows of a table."""
        table.verticalHeader().setDefaultSectionSize(table.fontMetrics().height() + 16)
        table.setRowCount(0)
        table.setRowCount(len(rows))
        for row, texts in enumerate(rows):
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                item.setToolTip(tooltips[row] if tooltips else text)
                table.setItem(row, column, item)

    # ==================== Tasks ====================

    def _run(self, status: str, task: Callable, show: Callable):
        """Run a task in the background, so the window keeps working, then show its result."""
        self.test_btn.setEnabled(False)
        self.load_btn.setEnabled(False)
        previous_status = self.status_label.text()
        self.status_label.setText(status)

        # Not owned by this page, because its tab can be closed meanwhile
        signals = _TaskSignals(self.window())

        def work():
            result, error = None, ""
            try:
                result = self._run_tool(task)
            except Exception as e:
                error = str(e) or type(e).__name__
            try:
                signals.finished.emit(result, error)
            except RuntimeError:
                pass  # The window was closed

        def finish(result, error):
            self.test_btn.setEnabled(True)
            self.load_btn.setEnabled(True)
            self.status_label.setText(previous_status)
            if error:
                self._show_result("Could not reach the database", error, 'error')
            else:
                show(result)

        self._finish = finish
        signals.finished.connect(self._on_finished)
        signals.finished.connect(signals.deleteLater)
        threading.Thread(target=work, daemon=True).start()

    def _on_finished(self, result, error: str):
        self._finish(result, error)

    def _show_result(self, title: str, text: str, color: str):
        self.result_title.setText(title)
        self.result_title.setStyleSheet(f"color: {theme.color(color)};")
        self.result_label.setText(text)
        self.result_card.show()

    def test_connection(self):
        """Test everything that backups and restores need."""
        def show(result):
            success, message = result
            if success:
                self._show_result("Connection works", message, 'success')
            else:
                self._show_result("Connection failed", message, 'error')

        self._run("Testing the connection...", lambda bench, config: bench.test_connection(config), show)

    def load_overview(self):
        """Read the version, databases and settings."""
        def read(bench, config):
            return bench.get_pg_version(config), bench.get_database_sizes(config), bench.get_pg_settings(config)

        self._run("Loading...", read, self._show_overview)

    def _show_overview(self, result):
        version, databases, settings = result
        name = self._instance.get('db_name')
        size = dict(databases).get(name)
        self.facts["PostgreSQL"].setText(version.partition(' (')[0].partition(' on ')[0].replace("PostgreSQL ", "") or "-")
        self.facts["PostgreSQL"].setToolTip(version)
        self.facts["Server"].setText(
            f"{self._instance.get('db_host') or 'localhost'}:{self._instance.get('db_port') or 5432}"
        )
        missing = "Unknown" if name in dict(databases) else "Not found"
        self.facts["Database size"].setText(missing if size is None else format_file_size(size))
        self.facts["Databases"].setText(str(len(databases)))

        instances = self._load_instances()
        self._fill(self.databases_table, [
            (
                database, "Unknown" if size is None else format_file_size(size),
                ", ".join(i['name'] for i in instances if is_same_database(i, {**self._instance, 'db_name': database})),
            )
            for database, size in databases
        ])
        self._fill(
            self.settings_table, [(setting, format_setting(value, unit)) for setting, value, unit in settings],
            [f"{setting} = {value} {unit}".strip() for setting, value, unit in settings],
        )
        self.empty_label.hide()
        self.result_card.hide()
        self.overview.show()
        self.status_label.setText("Overview loaded")
        self.load_btn.setText("Refresh")
