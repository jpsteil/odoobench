"""Page that restores a backup to one connection."""

import os
from typing import Callable, List, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QMessageBox, QPushButton

from .. import icons
from ...core.backup_restore import format_file_size
from ...core.backup_status import BackupFile, describe_backup, format_age, list_backups
from .backup_table import CONTENTS, BackupTable
from .environment import database_text
from .operation_page import LIVE_WARNING, OperationPage


class RestorePage(OperationPage):
    """Lets the user choose a backup and shows what restoring it replaces."""

    start_requested = pyqtSignal(object, dict)  # BackupFile, options for OdooBench.restore()

    VISIBLE_ROWS = 4  # At least

    def __init__(self, target: dict, load: Callable, parent=None):
        """
        Args:
            target: Configuration of the connection to restore to
            load: Returns (backup directory, instances, backup history)
        """
        super().__init__("Start Restore", 'restore', parent)
        self._target = target
        self._load = load
        self._instances: List[dict] = []
        self._other_path: Optional[str] = None  # File chosen from outside the backup directory

        header = QHBoxLayout()
        header.addWidget(self._label("Choose a backup", 'heading'), 1)
        self.browse_btn = QPushButton("Browse...")
        self.browse_btn.setToolTip("Choose a file from another folder")
        icons.set_icon(self.browse_btn, 'folder')
        self.browse_btn.clicked.connect(self._browse)
        header.addWidget(self.browse_btn)
        refresh_btn = QPushButton("Refresh")
        icons.set_icon(refresh_btn, 'refresh')
        refresh_btn.clicked.connect(lambda: self.refresh())
        header.addWidget(refresh_btn)
        self.main_layout.insertLayout(0, header)

        self.table = BackupTable()
        self.table.setSelectionMode(BackupTable.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._show_plan)
        self.main_layout.insertWidget(1, self.table, 1)
        self.empty_label = self._label("", 'muted')
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.main_layout.insertWidget(2, self.empty_label, 1)

        self.type_combo = QComboBox()
        self.type_combo.addItems(['Full Restore', 'Database Only', 'Filestore Only'])
        self.type_combo.currentIndexChanged.connect(self._show_plan)
        self.neutralize_check = QCheckBox("Neutralize database after restore")
        self.neutralize_check.setToolTip("Turns off emails, scheduled actions and payments in the restored database")
        self.neutralize_check.setChecked(True)
        self.neutralize_check.toggled.connect(self._show_plan)
        self._add_options_row(self.type_combo, self.neutralize_check)

    # ==================== Choosing a backup ====================

    def refresh(self):
        """Reload the list, keeping the selection."""
        directory, self._instances, history = self._load()
        problem = f"No backups in {directory} yet.\nUse Browse to choose a file from another folder."
        try:
            files = [f for f in list_backups(directory, self._instances, history) if f.backup.contents != 'docker']
        except FileNotFoundError:
            files = []
        except OSError as e:
            files, problem = [], f"Cannot read {directory}: {e.strerror or e}"

        if self._other_path and all(f.backup.path != self._other_path for f in files):
            try:
                files.insert(0, describe_backup(self._other_path, self._instances, history))
            except OSError:
                self._other_path = None  # Gone

        self.table.show_files(files)
        self.table.setVisible(bool(files))
        self.table.setMinimumHeight(
            self.table.horizontalHeader().sizeHint().height() + 4
            + self.VISIBLE_ROWS * self.table.verticalHeader().defaultSectionSize()
        )
        self.empty_label.setText(problem)
        self.empty_label.setVisible(not files)
        self._show_plan()

    def select_file(self, path: str):
        """Choose a backup from any folder."""
        path = os.path.abspath(path)
        self._other_path = path  # Only used if it is not in the backup directory
        self.refresh()
        self.table.select({path})
        if self.selected() is None:
            QMessageBox.warning(self, "Error", f"File not found:\n{path}")
            return
        self.table.scrollToItem(self.table.item(self.table.currentRow(), 0))

    def selected(self) -> Optional[BackupFile]:
        """Get the chosen backup."""
        files = self.table.selected_files()
        return files[0] if files else None

    def _browse(self):
        """Choose a file from another folder."""
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Backup File", self._load()[0],
            "Backup Files (*.tar.gz *.tgz *.zip);;All Files (*)"
        )
        if path:
            self.select_file(path)

    # ==================== What will happen ====================

    def _get_options(self, f: BackupFile) -> dict:
        """Get the options for OdooBench.restore()."""
        restore_type, contents = self.type_combo.currentText(), f.backup.contents
        return {
            'neutralize': self.neutralize_check.isChecked(),
            # A full restore of a backup without files leaves the existing files alone
            'db_only': restore_type == 'Database Only' or (restore_type == 'Full Restore' and contents == 'database'),
            'filestore_only': restore_type == 'Filestore Only',
        }

    def _find_problem(self, f: BackupFile, options: dict) -> Optional[str]:
        """Get the reason why these options cannot work with a backup."""
        contents = f.backup.contents
        if options['filestore_only']:
            if contents == 'database':
                return "This backup has no files, only a database."
            if not self._target.get('filestore_path'):
                return "This connection has no filestore path. Edit the connection to add it."
        elif contents == 'docker':
            return "This is a Docker export, not a backup. Its database cannot be restored here."
        elif contents == 'filestore':
            return "This backup has no database. Choose Filestore Only to restore its files."
        return None

    def _show_plan(self, *_):
        """Describe what will be replaced."""
        f = self.selected()
        for widget in (self.source_label, self.options, self.plan_label, self.warning_label, self.start_btn):
            widget.setVisible(f is not None)
        if f is None:
            self.title_label.setText("Select a backup to see what restoring it replaces")
            self._fit_card()
            return

        options = self._get_options(f)
        backup = f.backup
        self.title_label.setText(f"{f.title}, {format_age(backup.created).lower()}  →  {database_text(self._target)}")
        sources = " or ".join(i['name'] for i in self._instances if i['id'] in f.instance_ids)
        facts = ["Unknown contents" if backup.contents is None else CONTENTS[backup.contents],
                 format_file_size(backup.size)]
        if sources:
            facts.append(f"made from {sources}")
        self.source_label.setText("  ·  ".join(facts))
        self.neutralize_check.setEnabled(not options['filestore_only'])

        problem = self._find_problem(f, options)
        self.plan_label.setText(problem or self._describe_plan(f, options))
        self.start_btn.setVisible(problem is None)
        is_live = problem is None and not options['filestore_only'] and not options['neutralize']
        self.warning_label.setText(LIVE_WARNING)
        self.warning_label.setVisible(is_live)
        self._fit_card()

    def _describe_plan(self, f: BackupFile, options: dict) -> str:
        """List what gets replaced and what stays."""
        target = self._target
        database = f"Database {database_text(target)}"
        files = f"Files of {target.get('db_name')} in {target.get('filestore_path')}"
        replaced, kept = [], []
        (kept if options['filestore_only'] else replaced).append(database)
        if target.get('filestore_path'):
            if options['db_only']:
                kept.append(files)
            else:
                replaced.append(files + ("  (if the backup has files)" if f.backup.contents is None else ""))
        return self._list_plan(("Will be permanently replaced:", replaced), ("Stays as it is:", kept))

    # ==================== Restoring ====================

    def _start(self):
        """Ask for the restore, unless the file is gone."""
        f = self.selected()
        if f is None or not os.path.exists(f.backup.path):
            QMessageBox.warning(self, "Error", "Please select a valid backup file")
            self.refresh()
            return
        self.start_requested.emit(f, self._get_options(f))

    def _on_running_changed(self, running: bool):
        super()._on_running_changed(running)
        self.table.setEnabled(not running)
        self.browse_btn.setEnabled(not running)
