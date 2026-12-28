"""Page that backs up one connection and restores that backup to another one."""

from typing import Callable, List, Optional

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QCheckBox, QComboBox

from .. import theme
from ...db.odoo_connection_manager import is_same_database
from .environment import database_text
from .operation_page import LIVE_WARNING, OperationPage


class BackupRestorePage(OperationPage):
    """Lets the user choose the destination and shows what gets replaced there."""

    start_requested = pyqtSignal(int, dict)  # Destination connection id, options for both steps

    def __init__(self, source: dict, load: Callable, parent=None):
        """
        Args:
            source: Connection to copy from
            load: Returns (backup directory, connections that allow restores)
        """
        super().__init__("Start Backup && Restore", 'sync', parent)
        self._source = source
        self._load = load
        self._directory = ""
        self._destinations: List[dict] = []

        self.dest_combo = QComboBox()
        self.dest_combo.setPlaceholderText("Choose a connection...")
        self.dest_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.dest_combo.currentIndexChanged.connect(self._show_plan)
        self._add_options_row(self._label("Restore to", 'muted'), self.dest_combo)

        self.type_combo = QComboBox()
        self.type_combo.addItems(['Full Backup & Restore', 'Database Only', 'Filestore Only'])
        self.type_combo.currentIndexChanged.connect(self._show_plan)
        self.neutralize_check = QCheckBox("Neutralize destination after restore")
        self.neutralize_check.setToolTip("Turns off emails, scheduled actions and payments in the restored database")
        self.neutralize_check.setChecked(True)
        self.neutralize_check.toggled.connect(self._show_plan)
        self._add_options_row(self.type_combo, self.neutralize_check)
        self.main_layout.addStretch()

    def refresh(self):
        """Reload the connections, keeping the chosen one."""
        chosen = self.dest_combo.currentData()
        self._directory, destinations = self._load()
        order = list(theme.ENVIRONMENTS)
        self._destinations = sorted(
            (i for i in destinations if i['id'] != self._source['id']),
            key=lambda i: (-order.index(theme.environment(i)), i['name'].lower()),
        )
        self.dest_combo.blockSignals(True)
        self.dest_combo.clear()
        for instance in self._destinations:
            environment = theme.ENVIRONMENTS[theme.environment(instance)]
            self.dest_combo.addItem(f"{instance['name']}  ({environment}, {database_text(instance)})", instance['id'])
        # Nothing is chosen at first, so a database is never replaced by default
        self.dest_combo.setCurrentIndex(self.dest_combo.findData(chosen) if chosen is not None else -1)
        self.dest_combo.blockSignals(False)
        self._show_plan()

    def _destination(self) -> Optional[dict]:
        """Get the chosen connection."""
        index = self.dest_combo.currentIndex()
        return self._destinations[index] if index >= 0 else None

    def _get_options(self) -> dict:
        """Get the options for both steps."""
        operation_type = self.type_combo.currentText()
        return {
            'neutralize': self.neutralize_check.isChecked(),
            # Without files in the backup, the existing files are left alone
            'db_only': operation_type == 'Database Only' or (
                operation_type != 'Filestore Only' and not self._source.get('filestore_path')
            ),
            'filestore_only': operation_type == 'Filestore Only',
        }

    def _find_problem(self, destination: Optional[dict], options: dict) -> Optional[str]:
        """Get the reason why this cannot start."""
        if not self._destinations:
            return "No other connection allows restores. Edit a connection to allow them."
        if destination is None:
            return "Choose the connection that will be replaced."
        if is_same_database(self._source, destination):
            return f"{destination['name']} uses the same database as {self._source['name']}, so there is nothing to copy."
        if not self._directory.strip():
            return "Set a backup directory in Settings first."
        if options['filestore_only']:
            for instance in (self._source, destination):
                if not instance.get('filestore_path'):
                    return f"{instance['name']} has no filestore path. Edit the connection to add it."
        return None

    def _show_plan(self, *_):
        """Describe what will be copied and replaced."""
        destination, options = self._destination(), self._get_options()
        source_text = database_text(self._source)
        self.title_label.setText(
            f"{source_text}  →  {database_text(destination)}" if destination else f"Copy {source_text} to..."
        )
        self.neutralize_check.setEnabled(not options['filestore_only'])

        problem = self._find_problem(destination, options)
        if destination and not problem:
            self.source_label.setText(f"{self._source['name']} is only read. {destination['name']} is replaced.")
        self.source_label.setVisible(bool(destination and not problem))
        self.plan_label.setText(problem or self._describe_plan(destination, options))
        self.start_btn.setVisible(problem is None)

        warnings = []
        if problem is None:
            if theme.environment(destination) == 'production':
                warnings.append(f"{destination['name']} is a production connection.")
            if not options['filestore_only'] and not options['neutralize']:
                warnings.append(LIVE_WARNING)
        self.warning_label.setText("\n".join(warnings))
        self.warning_label.setVisible(bool(warnings))
        self._fit_card()

    def _describe_plan(self, destination: dict, options: dict) -> str:
        """List what gets replaced and what stays."""
        path = destination.get('filestore_path')
        database = f"Database {database_text(destination)}"
        files = f"Files of {destination.get('db_name')} in {path}"
        replaces_files = bool(path) and not options['db_only']
        return self._list_plan(
            (f"Will be permanently replaced on {destination['name']}:",
             ([] if options['filestore_only'] else [database]) + ([files] if replaces_files else [])),
            ("Stays as it is:",
             ([database] if options['filestore_only'] else []) + ([files] if path and not replaces_files else [])),
            ("Also saved on this computer:", [f"The backup file, in {self._directory}"]),
        )

    def _start(self):
        """Ask for the start, unless the connections changed meanwhile."""
        self.refresh()
        destination, options = self._destination(), self._get_options()
        if self._find_problem(destination, options) is None:
            self.start_requested.emit(destination['id'], options)
