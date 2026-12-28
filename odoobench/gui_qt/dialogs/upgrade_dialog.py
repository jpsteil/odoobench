"""Dialog that upgrades OdooBench."""

import sys
from typing import Callable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .. import icons
from ... import upgrade
from ...version import __version__, get_upgrade_command
from ..widgets.background import run_in_background
from ..widgets.progress_widget import ProgressWidget


class UpgradeDialog(QDialog):
    """Waits for running operations, then installs the new version.

    Accepted if OdooBench should close now. It must also be started again then,
    unless upgrades_after_exit is set.
    """

    def __init__(self, latest: str, get_running: Callable[[], str], parent=None):
        """
        Args:
            latest: Version to install
            get_running: Returns the name of an operation that is still running, or an empty text
        """
        super().__init__(parent)
        self._latest = latest
        self._get_running = get_running
        self._is_installing = False
        self.upgrades_after_exit = sys.platform == 'win32'
        self.setWindowTitle("Upgrade OdooBench")
        self.resize(640, 380)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self.title_label = QLabel(f"Upgrading from {__version__} to {latest}")
        self.title_label.setProperty('kind', 'heading')
        layout.addWidget(self.title_label)
        self.message_label = QLabel()
        self.message_label.setTextFormat(Qt.TextFormat.PlainText)
        self.message_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)
        self.progress = ProgressWidget(show_cancel=False)
        self.progress.progress_bar.setTextVisible(False)
        layout.addWidget(self.progress, 1)

        buttons = QHBoxLayout()
        self.copy_btn = QPushButton("Copy Command")
        icons.set_icon(self.copy_btn, 'copy')
        self.copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(get_upgrade_command()))
        self.copy_btn.hide()
        buttons.addWidget(self.copy_btn)
        buttons.addStretch()
        self.close_btn = QPushButton("Cancel")
        icons.set_icon(self.close_btn, 'close')
        self.close_btn.clicked.connect(self.reject)
        buttons.addWidget(self.close_btn)
        layout.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._start_if_idle)
        self._timer.start()
        self._start_if_idle()

    def reject(self):
        """Close, unless files are being replaced."""
        if not self._is_installing:
            self._timer.stop()
            super().reject()

    def _start_if_idle(self):
        running = self._get_running()
        if running:
            self.message_label.setText(f"{running} is still running. The upgrade starts when it is done.")
            return
        self._timer.stop()
        self._is_installing = True
        self.close_btn.setEnabled(False)
        if self.upgrades_after_exit:
            self.message_label.setText("OdooBench closes now, and starts again after the upgrade.")
            run_in_background(self, upgrade.upgrade_after_exit, self._on_finished)
            return
        self.message_label.setText("OdooBench starts again when this is done. Your open connections open again too.")
        self.progress.progress_bar.setRange(0, 0)  # Shows movement, because the end is not known
        run_in_background(self, lambda: upgrade.upgrade(self._latest, self.progress.add_log), self._on_finished)

    def _on_finished(self, _, error: str):
        self._is_installing = False
        if not error:
            self.accept()
            return
        self.progress.progress_bar.setRange(0, 100)
        self.title_label.setText("OdooBench was not upgraded")
        self.message_label.setText(
            f"{error}\n\nTo try it yourself, close OdooBench and run:\n{get_upgrade_command()}"
        )
        self.copy_btn.show()
        self.close_btn.setText("Close")
        self.close_btn.setEnabled(True)
