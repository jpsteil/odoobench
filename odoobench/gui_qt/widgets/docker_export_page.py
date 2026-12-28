"""Page that exports a connection as a Docker package."""

import json
from typing import Callable, List, Optional

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QComboBox, QMessageBox, QPushButton

from .. import icons
from ..dialogs.docker_export_dialog import DockerExportProfileDialog
from .environment import database_text
from .operation_page import OperationPage


def _parse_list(text) -> List[str]:
    """Read a list that is stored as JSON."""
    try:
        items = json.loads(text or '[]')
    except ValueError:
        return []
    return [str(item) for item in items] if isinstance(items, list) else []


class DockerExportPage(OperationPage):
    """Lets the user choose an export profile and shows what the package will contain."""

    start_requested = pyqtSignal(dict)  # Profile, with the output directory filled in

    def __init__(self, instance: dict, instance_manager, get_directory: Callable, parent=None):
        """
        Args:
            instance: The connection
            instance_manager: Stores the profiles
            get_directory: Returns the folder for profiles without one
        """
        super().__init__("Start Docker Export", 'docker', parent)
        self._instance = instance
        self._manager = instance_manager
        self._get_directory = get_directory

        self.profile_combo = QComboBox()
        self.profile_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.profile_combo.setMinimumWidth(220)
        self.profile_combo.currentIndexChanged.connect(self._show_plan)
        self.profile_label = self._label("Profile", 'muted')
        self.new_btn = QPushButton("New")
        icons.set_icon(self.new_btn, 'add')
        self.new_btn.clicked.connect(lambda: self._edit(None))
        self.edit_btn = QPushButton("Edit")
        icons.set_icon(self.edit_btn, 'edit')
        self.edit_btn.clicked.connect(lambda: self._edit(self._profile()))
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setProperty('kind', 'danger')
        icons.set_icon(self.delete_btn, 'delete')
        self.delete_btn.clicked.connect(self._delete)
        row = self._add_options_row(self.profile_label, self.profile_combo, self.new_btn, self.edit_btn)
        row.addWidget(self.delete_btn)  # Behind the empty space, so it is not clicked by accident
        self.main_layout.addStretch()

    def refresh(self, select_name: Optional[str] = None):
        """Reload the profiles, keeping the chosen one unless another name is given."""
        chosen = self.profile_combo.currentData()
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for profile in self._manager.list_docker_export_profiles(odoo_instance_id=self._instance['id']):
            self.profile_combo.addItem(profile['name'], profile['id'])
        index = self.profile_combo.findText(select_name) if select_name else self.profile_combo.findData(chosen)
        if self.profile_combo.count():
            self.profile_combo.setCurrentIndex(max(0, index))
        self.profile_combo.blockSignals(False)
        self._show_plan()

    def _profile(self) -> Optional[dict]:
        """Get the chosen profile, with the folder where the package is saved."""
        if self.profile_combo.currentIndex() < 0:
            return None
        return self._manager.get_docker_export_profile(self.profile_combo.currentData())

    def _show_plan(self, *_):
        """Describe the package."""
        profile = self._profile()
        for widget in (self.profile_label, self.profile_combo, self.edit_btn, self.delete_btn, self.start_btn):
            widget.setVisible(profile is not None)
        self.warning_label.hide()
        if profile is None:
            self.title_label.setText("Create your first export profile")
            self.source_label.setText(
                f"A Docker export packs {self._instance['name']} with its Odoo code, so it can run on another computer."
            )
            self.plan_label.setText(
                "A profile remembers where the Odoo code is and which versions to use. "
                "You only need to fill it in once."
            )
        else:
            self.title_label.setText(f"{database_text(self._instance)}  →  Docker package")
            self.source_label.setText("Runs Odoo on another computer, with a copy of the data. The copy is neutralized.")
            if not profile.get('include_db', 1):
                self.source_label.setText("Runs Odoo on another computer.")
            self.plan_label.setText(self._describe_plan(profile))
        self._fit_card()

    def _describe_plan(self, profile: dict) -> str:
        """List what the package contains, how it runs and where it is saved."""
        path = self._instance.get('filestore_path')
        included, left_out = [], []
        (included if profile.get('include_db', 1) else left_out).append(f"Database {database_text(self._instance)}")
        if not path:
            left_out.append("Files, because the connection has no filestore path")
        else:
            (included if profile.get('include_filestore', 1) else left_out).append(
                f"Files of {self._instance.get('db_name')} in {path}"
            )
        folders = _parse_list(profile.get('source_subdirs'))
        shown = ", ".join(folders[:6]) + (f" and {len(folders) - 6} more" if len(folders) > 6 else "")
        included.append(f"Odoo code from {profile.get('source_base_dir')}: {shown or 'no folders chosen'}")
        extra = len(_parse_list(profile.get('extra_files')))
        if extra:
            included.append(f"{extra} extra file{'' if extra == 1 else 's'}")
        return self._list_plan(
            ("Will be packed:", included),
            ("Not included:", left_out),
            ("Runs with:", [
                f"Python {profile.get('python_version') or '3.12'} and PostgreSQL {profile.get('postgres_version') or '16'}",
                f"Odoo on port {profile.get('odoo_port') or 8069}, "
                f"test mailbox on port {profile.get('mailpit_http_port') or 8025}",
            ]),
            ("Saved on this computer:", [f"In {profile.get('output_dir') or self._get_directory()}"]),
        )

    def _edit(self, profile: Optional[dict]):
        """Create or change a profile."""
        dialog = DockerExportProfileDialog(self.window(), self._manager, self._instance, profile)
        if dialog.exec() and dialog.result:
            self.refresh(dialog.result)

    def _delete(self):
        """Delete the chosen profile after asking."""
        reply = QMessageBox.question(
            self, "Confirm Delete",
            f"Are you sure you want to delete profile '{self.profile_combo.currentText()}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._manager.delete_docker_export_profile(self.profile_combo.currentData())
            self.refresh()

    def _start(self):
        """Ask for the export."""
        profile = self._profile()
        if profile is None:
            self.refresh()
            return
        self.start_requested.emit({**profile, 'output_dir': profile.get('output_dir') or self._get_directory()})
