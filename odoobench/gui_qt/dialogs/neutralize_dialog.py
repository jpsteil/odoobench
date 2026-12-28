"""Dialog that shows what neutralizing would change, before it is done."""

from typing import Callable, List, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout
)

from .. import icons
from ...core.neutralize_preview import Change
from ..widgets.background import run_in_background
from ..widgets.environment import database_text


class NeutralizeDialog(QDialog):
    """Lists everything that neutralizing changes. Accepted if the user wants to go ahead."""

    OPEN_LIMIT = 15  # Longer lists start closed

    def __init__(self, instance: dict, load: Callable[[], List[Change]], active_users: Optional[int], parent=None):
        """
        Args:
            instance: The connection
            load: Gets the changes, see get_neutralize_preview(). Used in the background.
            active_users: Users of the last 24 hours, None if that is not known
        """
        super().__init__(parent)
        self.setWindowTitle(f"Neutralize {instance['name']}")
        self.resize(820, 640)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.addWidget(self._label(f"Database {database_text(instance)}", 'heading'))
        self.summary_label = self._label("Reading what would change. Nothing is changed yet...")
        layout.addWidget(self.summary_label)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["What", "What happens to it"])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.tree, 1)

        self.nothing_label = self._label("", 'muted')
        self.nothing_label.hide()
        layout.addWidget(self.nothing_label)
        warning = "This cannot be undone. Restart Odoo afterwards if it is running."
        if active_users:
            users = "1 user was" if active_users == 1 else f"{active_users} users were"
            warning = f"{users} active here in the last 24 hours. {warning}"
        layout.addWidget(self._label(warning, 'warning'))

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.cancel_btn = QPushButton("Cancel")
        icons.set_icon(self.cancel_btn, 'close')
        self.cancel_btn.setDefault(True)
        self.cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_btn)
        self.neutralize_btn = QPushButton("Neutralize Now")
        self.neutralize_btn.setProperty('kind', 'danger')
        self.neutralize_btn.setAutoDefault(False)
        icons.set_icon(self.neutralize_btn, 'shield')
        self.neutralize_btn.setEnabled(False)  # Until the list is there
        self.neutralize_btn.clicked.connect(self.accept)
        buttons.addWidget(self.neutralize_btn)
        layout.addLayout(buttons)

        run_in_background(self, load, self._show_changes)

    @staticmethod
    def _label(text: str, kind: str = None) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        if kind:
            label.setProperty('kind', kind)
        return label

    def _show_changes(self, changes: Optional[List[Change]], error: str):
        if error:
            self.summary_label.setText(
                f"What would change could not be read, so neutralizing is not possible here:\n{error}"
            )
            return
        found = [change for change in changes if change.count]
        for change in found:
            group = QTreeWidgetItem([f"{change.title} ({change.count:,})", change.effect])
            font = group.font(0)
            font.setBold(True)
            group.setFont(0, font)
            self.tree.addTopLevelItem(group)  # First, because only items in a tree can use its full width
            for text in change.items:
                self._add_item(group, " ".join(text.split()))
            if change.count > len(change.items):
                self._add_item(group, f"and {change.count - len(change.items):,} more")
            group.setExpanded(change.count <= self.OPEN_LIMIT)

        nothing = [change.title.lower() for change in changes if not change.count]
        if nothing:
            self.nothing_label.setText(f"Nothing to change: {', '.join(nothing)}")
            self.nothing_label.show()
        if found:
            self.summary_label.setText("This is everything that neutralizing changes. Nothing is changed yet.")
            self.neutralize_btn.setEnabled(True)
        else:
            self.summary_label.setText("There is nothing left to neutralize.")

    def _add_item(self, group: QTreeWidgetItem, text: str):
        item = QTreeWidgetItem([text])
        item.setToolTip(0, text)
        group.addChild(item)
        item.setFirstColumnSpanned(True)
