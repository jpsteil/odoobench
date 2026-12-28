"""Tab that lists the files in the backup directory."""

import os
from typing import Callable, List, Optional

from PyQt6.QtCore import QPoint, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QMessageBox, QPushButton, QVBoxLayout, QWidget
)

from .. import icons, theme
from ...core.backup_restore import format_file_size
from ...core.backup_status import BackupFile, format_age, list_backups
from .backup_table import CONTENTS, BackupTable
from .environment import database_text


class BackupFilesTab(QWidget):
    """Lists all files in the backup directory, with details of the selected one."""

    files_changed = pyqtSignal()  # Files were deleted, or turned out to be gone
    restore_requested = pyqtSignal(str, int)  # path, connection id

    def __init__(self, load: Callable, parent=None):
        """
        Args:
            load: Returns (backup directory, instances, backup history)
        """
        super().__init__(parent)
        self._load = load
        self._files: List[BackupFile] = []
        self._instances: List[dict] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 10)
        layout.setSpacing(12)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(self._label("Backup Files", 'page-title'))
        self.summary_label = self._label("", 'muted')
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        titles.addWidget(self.summary_label)
        header.addLayout(titles, 1)
        self._add_button(header, "Open Folder", 'folder', self._open_folder)
        self._add_button(header, "Refresh", 'refresh', self.refresh)
        layout.addLayout(header)

        table = self.table = BackupTable(self._restore_button)
        table.itemSelectionChanged.connect(self._show_details)
        table.doubleClicked.connect(lambda _: self._open_selected())
        layout.addWidget(table, 1)

        layout.addWidget(self._create_details())

    @staticmethod
    def _label(text: str, kind: str = None) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        if kind:
            label.setProperty('kind', kind)
        return label

    @staticmethod
    def _add_button(layout, text: str, icon_name: str, action: Callable, kind: str = None) -> QPushButton:
        button = QPushButton(text)
        if kind:
            button.setProperty('kind', kind)
        icons.set_icon(button, icon_name)
        button.clicked.connect(lambda: action())
        layout.addWidget(button)
        return button

    def _create_details(self) -> QFrame:
        """Create the card about the selected files."""
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 14, 12)
        layout.setSpacing(8)

        self.details_title = self._label("", 'heading')
        self.details_title.setWordWrap(True)
        layout.addWidget(self.details_title)

        # Two columns of facts
        self.facts_widget = QWidget()
        self.facts_widget.setObjectName("page")
        grid = QGridLayout(self.facts_widget)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(4)
        self.facts = {}
        names = ("Database", "Made from", "Contents", "Odoo version", "Created", "Size", "File")
        for index, name in enumerate(names):
            row, column = divmod(index, 2)
            grid.addWidget(self._label(name, 'muted'), row, column * 2, Qt.AlignmentFlag.AlignTop)
            value = self.facts[name] = self._label("")
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            # The file name comes last and gets the whole row
            grid.addWidget(value, row, column * 2 + 1, 1, 3 if index == len(names) - 1 else 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        layout.addWidget(self.facts_widget)

        buttons = QHBoxLayout()
        self.open_btn = self._add_button(buttons, "Open", 'open', self._open_selected)
        buttons.addStretch()  # Kept apart, so Delete is not clicked by accident
        self.delete_btn = self._add_button(buttons, "Delete", 'delete', self._delete_selected, 'danger')
        layout.addLayout(buttons)
        return card

    def refresh(self):
        """Reload the list, keeping the selection."""
        directory, self._instances, history = self._load()
        problem = None
        try:
            self._files = list_backups(directory, self._instances, history)
        except FileNotFoundError:
            self._files, problem = [], "This folder does not exist yet. The first backup creates it."
        except OSError as e:
            self._files, problem = [], f"Cannot read this folder: {e.strerror or e}"

        count, total = len(self._files), sum(f.backup.size for f in self._files)
        self._directory = directory
        self.summary_label.setText(
            f"{directory}  ·  " + (problem or f"{count} file{'' if count == 1 else 's'}, {format_file_size(total)}")
        )

        self.table.show_files(self._files)
        self._show_details()

    @staticmethod
    def _date(backup) -> str:
        return f"{backup.created:%Y-%m-%d %H:%M}"

    def _restore_button(self, f: BackupFile) -> Optional[QWidget]:
        """Create the button at the end of a row. Docker exports cannot be restored."""
        if f.backup.contents == 'docker':
            return None
        path = f.backup.path
        holder = QWidget()
        holder.setObjectName("page")
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        button = self._add_button(layout, "Restore...", 'restore', lambda: self._choose_destination(path, button))
        button.setToolTip("Choose where to restore this backup. Nothing starts yet.")
        return holder

    def _choose_destination(self, path: str, button: QPushButton):
        """Ask which connection to restore a backup to."""
        menu = self._destination_menu(path)
        menu.exec(button.mapToGlobal(QPoint(0, button.height())))
        menu.deleteLater()

    def _destination_menu(self, path: str) -> QMenu:
        """Create the menu with the connections that allow restores."""
        self._instances = self._load()[1]
        menu = QMenu(self)
        menu.addAction("Restore to:").setEnabled(False)
        menu.addSeparator()
        order = list(theme.ENVIRONMENTS)
        allowed = sorted(
            (i for i in self._instances if i.get('allow_restore')),
            key=lambda i: (-order.index(theme.environment(i)), i['name'].lower()),
        )
        for instance in allowed:
            environment = theme.ENVIRONMENTS[theme.environment(instance)]
            name, database = (text.replace('&', '&&') for text in (instance['name'], database_text(instance)))
            action = menu.addAction(f"{name}  ({environment}, {database})")
            action.triggered.connect(
                lambda _, instance_id=instance['id']: self.restore_requested.emit(path, instance_id)
            )
        if not allowed:
            menu.addAction("No connection allows restores").setEnabled(False)
        return menu

    def _selected(self) -> List[BackupFile]:
        """Get the selected files."""
        return self.table.selected_files()

    def _show_details(self):
        """Describe the selected files below the list."""
        files = self._selected()
        self.facts_widget.setVisible(len(files) == 1)
        self.open_btn.setVisible(len(files) == 1)
        self.delete_btn.setVisible(bool(files))
        if not files:
            self.details_title.setText("Select a backup to see its details" if self._files else "No backups yet")
            return
        if len(files) > 1:
            total = format_file_size(sum(f.backup.size for f in files))
            self.details_title.setText(f"{len(files)} files selected, {total}")
            return

        f, backup = files[0], files[0].backup
        self.details_title.setText(f"{f.title}, {format_age(backup.created).lower()}")
        facts = {
            "Database": f.database,
            "Made from": self._connection_names(f.instance_ids),
            "Contents": CONTENTS[backup.contents],
            "Odoo version": backup.odoo_version,
            "Created": self._date(backup),
            "Size": format_file_size(backup.size),
            "File": os.path.basename(backup.path),
        }
        for name, text in facts.items():
            self.facts[name].setText(text or "Unknown")

    def _connection_names(self, instance_ids: List[int]) -> Optional[str]:
        """Get the connections that use the database of a backup."""
        return " or ".join(i['name'] for i in self._instances if i['id'] in instance_ids)

    def _open_folder(self):
        """Show the backup directory in the file manager."""
        if not os.path.isdir(self._directory):
            QMessageBox.warning(self, "Error", f"Folder not found:\n{self._directory}")
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(self._directory)):
            QMessageBox.warning(self, "Error", f"No application could open:\n{self._directory}")

    def _open_selected(self):
        """Open the selected file with the system's default application."""
        for f in self._selected():
            path = f.backup.path
            if not os.path.exists(path):
                QMessageBox.warning(self, "Error", f"File not found:\n{path}")
                self.files_changed.emit()
            elif not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
                QMessageBox.warning(self, "Error", f"No application could open:\n{path}")

    def _delete_selected(self):
        """Delete the selected files after asking."""
        paths = [f.backup.path for f in self._selected()]
        if not paths:
            return
        names = "\n".join(f"  • {os.path.basename(path)}" for path in paths[:15])
        if len(paths) > 15:
            names += f"\n  … and {len(paths) - 15} more"
        reply = QMessageBox.warning(
            self, "Confirm Delete",
            f"Permanently delete {len(paths)} file{'s' if len(paths) > 1 else ''}?\n\n{names}\n\n"
            "This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        errors = []
        for path in paths:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass  # Already gone
            except OSError as e:
                errors.append(f"{os.path.basename(path)}: {e.strerror}")
        self.files_changed.emit()
        if errors:
            QMessageBox.critical(self, "Delete Failed", "Could not delete:\n" + "\n".join(errors))
