"""Page that backs up one connection."""

import os
from typing import Callable

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QComboBox, QFileDialog, QGridLayout, QLineEdit, QMessageBox, QPushButton

from .. import icons
from ...core.backup_restore import OdooBench, format_file_size
from ...core.backup_status import format_age
from .backup_table import CONTENTS
from .environment import database_text
from .operation_page import OperationPage


class BackupPage(OperationPage):
    """Lets the user choose what to back up, and to which file."""

    start_requested = pyqtSignal(dict)  # Options for OdooBench.backup()

    def __init__(self, source: dict, directory: str, load_status: Callable, parent=None):
        """
        Args:
            source: Configuration of the connection to back up
            directory: Folder to suggest
            load_status: Returns the BackupStatus of the connection, or None if the
                backup directory cannot be read
        """
        super().__init__("Start Backup", 'backup', parent)
        self._source = source
        self._load_status = load_status

        self.type_combo = QComboBox()
        self.type_combo.addItems(['Full Backup', 'Database Only', 'Filestore Only'])
        self.type_combo.currentIndexChanged.connect(self._show_plan)
        self._add_options_row(self.type_combo)

        fields = QGridLayout()
        fields.setHorizontalSpacing(10)
        fields.addWidget(self._label("Save to folder on this computer", 'muted'), 0, 0, 1, 2)
        self.folder_edit = QLineEdit(directory)
        fields.addWidget(self.folder_edit, 1, 0)
        browse_btn = QPushButton("Browse...")
        icons.set_icon(browse_btn, 'folder')
        browse_btn.clicked.connect(self._browse)
        fields.addWidget(browse_btn, 1, 1)
        fields.addWidget(self._label("File name (optional)", 'muted'), 2, 0, 1, 2)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(f"Automatic: {OdooBench.backup_file_name(source, '<date>_<time>')}")
        fields.addWidget(self.name_edit, 3, 0)
        self.options_layout.addLayout(fields)

        self.title_label.setText(f"{database_text(source)}  →  this computer")
        self.warning_label.hide()
        self.main_layout.addStretch()

    def refresh(self):
        """Show the last backup and the plan."""
        status = self._load_status()
        if status is None:
            text = "Last backup: unknown"
        elif status.last or status.last_partial:
            backup = max(filter(None, (status.last, status.last_partial)), key=lambda b: b.created)
            contents = "contents unknown" if backup.contents is None else CONTENTS[backup.contents].lower()
            text = (
                f"Last backup: {format_age(backup.created).lower()}  ·  {format_file_size(backup.size)}  ·  {contents}"
            )
        else:
            text = "Last backup: none found"
        self.source_label.setText(text)
        self._show_plan()

    def showEvent(self, event):
        """Keep "5 minutes ago" correct."""
        super().showEvent(event)
        self.refresh()

    def _browse(self):
        """Choose the folder."""
        directory = QFileDialog.getExistingDirectory(
            self, "Select Directory", self.folder_edit.text() or os.path.expanduser("~")
        )
        if directory:
            self.folder_edit.setText(directory)

    def _get_options(self) -> dict:
        """Get the options for OdooBench.backup()."""
        backup_type = self.type_combo.currentText()
        return {
            'backup_dir': self.folder_edit.text().strip(),
            'db_only': backup_type == 'Database Only',
            'filestore_only': backup_type == 'Filestore Only',
            'backup_name': self.name_edit.text().strip(),
        }

    def _show_plan(self, *_):
        """Describe what will be saved."""
        options, path = self._get_options(), self._source.get('filestore_path')
        if options['filestore_only'] and not path:
            self.plan_label.setText("This connection has no filestore path. Edit the connection to add it.")
            self.start_btn.hide()
        else:
            database = f"Database {database_text(self._source)}"
            files = "Files, because the connection has no filestore path"
            if path:
                files = f"Files of {self._source.get('db_name')} in {path}"
            saves_files = bool(path) and not options['db_only']
            self.plan_label.setText(self._list_plan(
                ("Will be saved:",
                 ([] if options['filestore_only'] else [database]) + ([files] if saves_files else [])),
                ("Not included:",
                 ([database] if options['filestore_only'] else []) + ([] if saves_files else [files])),
            ))
            self.start_btn.show()
        self._fit_card()

    def _start(self):
        """Check the folder and the name, then ask for the backup."""
        options = self._get_options()
        if not options['backup_dir']:
            QMessageBox.warning(self, "Error", "Please select a destination directory")
            return
        if options['backup_name']:
            try:
                file_name = OdooBench.backup_file_name(options, None)
            except ValueError as e:
                QMessageBox.warning(self, "Error", str(e))
                return
            if os.path.exists(os.path.join(options['backup_dir'], file_name)):
                reply = QMessageBox.warning(
                    self, "File Exists",
                    f"{file_name} already exists. Replace it?\n\n"
                    "The existing backup is kept if this one fails.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
        self.start_requested.emit(options)
