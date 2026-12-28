"""Settings dialog for OdooBench."""

import os
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QGroupBox,
    QLineEdit, QPushButton, QSpinBox, QComboBox, QFileDialog,
    QCheckBox, QDialogButtonBox, QMessageBox
)

from .. import icons, theme
from ... import launcher


class SettingsDialog(QDialog):
    """Application settings dialog."""

    def __init__(self, parent=None, settings: dict = None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(500)
        self.setModal(True)
        self._settings = settings or {}
        self._setup_ui()
        self._load_settings()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(15)

        # Backup directory group
        backup_group = QGroupBox("Backup Directory")
        backup_layout = QHBoxLayout(backup_group)

        self.backup_dir_edit = QLineEdit()
        self.backup_dir_edit.setPlaceholderText("Select backup directory...")
        backup_layout.addWidget(self.backup_dir_edit)

        browse_btn = QPushButton("Browse...")
        icons.set_icon(browse_btn, 'folder')
        browse_btn.clicked.connect(self._browse_backup_dir)
        backup_layout.addWidget(browse_btn)

        layout.addWidget(backup_group)

        # Appearance group
        appearance_group = QGroupBox("Appearance")
        appearance_layout = QFormLayout(appearance_group)

        # Font size
        self.font_spin = QSpinBox()
        self.font_spin.setRange(8, 18)
        self.font_spin.setValue(10)
        appearance_layout.addRow("Font Size:", self.font_spin)

        # Theme
        self.theme_combo = QComboBox()
        for name, label in theme.THEMES.items():
            self.theme_combo.addItem(label, name)
        appearance_layout.addRow("Theme:", self.theme_combo)

        layout.addWidget(appearance_group)

        # Dashboard group
        dashboard_group = QGroupBox("Dashboard")
        dashboard_layout = QFormLayout(dashboard_group)

        self.warning_days_spin = QSpinBox()
        self.warning_days_spin.setRange(1, 365)
        self.warning_days_spin.setSuffix(" days")
        self.warning_days_spin.setToolTip("Development, Local and Staging connections are never highlighted")
        dashboard_layout.addRow("Highlight if last backup is older than:", self.warning_days_spin)

        layout.addWidget(dashboard_group)

        # Data management group
        data_group = QGroupBox("Data Management")
        data_layout = QHBoxLayout(data_group)

        export_btn = QPushButton("Export Connections...")
        icons.set_icon(export_btn, 'export')
        export_btn.clicked.connect(self._export_connections)
        data_layout.addWidget(export_btn)

        import_btn = QPushButton("Import Connections...")
        icons.set_icon(import_btn, 'backup')
        import_btn.clicked.connect(self._import_connections)
        data_layout.addWidget(import_btn)

        data_layout.addStretch()
        layout.addWidget(data_group)

        # Application group
        application_group = QGroupBox("Application")
        application_layout = QHBoxLayout(application_group)

        self.updates_check = QCheckBox("Check for new versions at startup")
        self.updates_check.setToolTip("Asks PyPI for the newest version number. Nothing about you is sent.")
        application_layout.addWidget(self.updates_check)
        application_layout.addStretch()

        launcher_btn = QPushButton("Create Launcher")
        launcher_btn.setToolTip(f"Adds OdooBench to the {launcher.MENU_NAME}")
        icons.set_icon(launcher_btn, 'open')
        launcher_btn.clicked.connect(self._create_launcher)
        application_layout.addWidget(launcher_btn)

        layout.addWidget(application_group)

        layout.addStretch()

        # Dialog buttons
        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        icons.set_dialog_icons(button_box)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    def _load_settings(self):
        """Load current settings into form."""
        self.backup_dir_edit.setText(
            self._settings.get('backup_directory', os.path.expanduser('~/Documents/OdooBackups'))
        )
        self.updates_check.setChecked(bool(self._settings.get('check_updates', True)))
        self.font_spin.setValue(int(self._settings.get('font_size', 10)))
        self.warning_days_spin.setValue(int(self._settings.get('backup_warning_days', 7)))
        self.theme_combo.setCurrentIndex(
            max(0, self.theme_combo.findData(self._settings.get('theme', 'system')))
        )

    def _browse_backup_dir(self):
        """Browse for backup directory."""
        current = self.backup_dir_edit.text() or os.path.expanduser('~')
        directory = QFileDialog.getExistingDirectory(
            self, "Select Backup Directory", current
        )
        if directory:
            self.backup_dir_edit.setText(directory)

    def _export_connections(self):
        """Export connections to file."""
        self.parent().export_connections()

    def _import_connections(self):
        """Import connections from file."""
        self.parent().import_connections()

    def _create_launcher(self):
        """Create a menu entry that starts this copy of the application."""
        try:
            path = launcher.create_launcher()
        except Exception as e:
            QMessageBox.warning(self, "Launcher Not Created", str(e))
            return
        QMessageBox.information(
            self, "Launcher Created", f"You can now start OdooBench from the {launcher.MENU_NAME}.\n\n{path}"
        )

    def get_settings(self) -> dict:
        """Get the current settings values."""
        return {
            'backup_directory': self.backup_dir_edit.text(),
            'font_size': self.font_spin.value(),
            'theme': self.theme_combo.currentData(),
            'backup_warning_days': self.warning_days_spin.value(),
            'check_updates': self.updates_check.isChecked(),
        }
