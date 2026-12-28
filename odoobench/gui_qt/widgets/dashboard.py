"""Dashboard with a card for each connection."""

from datetime import datetime
from typing import Callable, List

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget
)

from .. import icons, theme
from ...core.backup_restore import format_file_size
from ...core.backup_status import BackupOverview, BackupStatus, format_age
from .environment import LockIcon, database_text

# Environments that hold data which cannot simply be copied from somewhere else
WARN_ENVIRONMENTS = ('production', 'other')

CONTENTS = {
    'full': "complete",
    'database': "database only",
    'filestore': "files only",
    None: "contents unknown",
}


def _label(text: str, kind: str = None) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    if kind:
        label.setProperty('kind', kind)
    return label


class ElidedLabel(QLabel):
    """A label that ends with "…" where the text does not fit."""

    def __init__(self, text: str = "", kind: str = None):
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setMinimumWidth(40)
        if kind:
            self.setProperty('kind', kind)

    def paintEvent(self, event):
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        self.setToolTip(self.text() if text != self.text() else "")
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.rect(), int(self.alignment()), text)


class ConnectionCard(QFrame):
    """Shows one connection and its last backup."""

    open_requested = pyqtSignal(int, str)  # connection id, page to show

    def __init__(self, instance: dict, status: BackupStatus, running: List[str],
                 readable: bool, warning_days: int, parent=None):
        super().__init__(parent)
        self.instance = instance
        environment = theme.environment(instance)
        self.needs_backup = (
            readable and environment in WARN_ENVIRONMENTS and status.is_old(warning_days)
        )
        self.setObjectName("card")
        self.setProperty('env', environment)
        self.setProperty('attention', 'true' if self.needs_backup else 'false')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 14, 12)
        layout.setSpacing(4)

        header = QHBoxLayout()
        header.addWidget(ElidedLabel(instance['name'], 'heading'), 1)
        pill = _label(theme.ENVIRONMENTS[environment].upper())
        pill.setObjectName("envPill")
        pill.setProperty('env', environment)
        header.addWidget(pill)
        layout.addLayout(header)

        layout.addWidget(ElidedLabel(database_text(instance), 'muted'))
        layout.addSpacing(10)

        layout.addWidget(_label("Last backup", 'caption'))
        for text, kind in self._describe(status, running, readable):
            line = _label(text, kind)
            line.setWordWrap(True)
            layout.addWidget(line)
        layout.addStretch()
        layout.addSpacing(10)

        buttons = QHBoxLayout()
        backup_btn = self._button(
            "Backup", "Backup", "Open the Backup page of this connection", 'accent' if self.needs_backup else None
        )
        buttons.addWidget(backup_btn)
        if instance.get('allow_restore'):
            buttons.addWidget(self._button("Restore", "Restore", "Open the Restore page of this connection"))
        else:
            buttons.addSpacing(6)
            buttons.addWidget(LockIcon())
            buttons.addWidget(_label("Restore off", 'muted'))
        buttons.addStretch()
        buttons.addWidget(self._button("Open", "", "Open this connection"))
        layout.addLayout(buttons)

    def needed_width(self) -> int:
        """Get the width at which nothing is cut off."""
        for widget in self.findChildren(QWidget):
            widget.ensurePolished()
        self.layout().invalidate()
        return self.layout().minimumSize().width()

    def fit_height(self, width: int):
        """Reserve the height for this width.

        Needed because scroll areas ignore that wrapped text gets taller when it is narrow.
        """
        self.setMinimumHeight(self.layout().totalHeightForWidth(width))

    def _button(self, text: str, page: str, tooltip: str, kind: str = None) -> QPushButton:
        button = QPushButton(text)
        button.setProperty('kind', kind)
        icons.set_icon(button, text.lower())
        button.setToolTip(tooltip)
        button.clicked.connect(lambda: self.open_requested.emit(self.instance['id'], page))
        return button

    def _describe(self, status: BackupStatus, running: List[str], readable: bool) -> list:
        """Get the lines about the last backup as (text, kind)."""
        backup = status.last or status.last_partial
        lines = []
        if backup:
            lines.append((format_age(backup.created), 'warning-heading' if self.needs_backup else 'heading'))
            year = "" if backup.created.year == datetime.now().year else f" {backup.created.year}"
            details = (
                f"{backup.created:%b} {backup.created.day}{year}, {backup.created:%H:%M}"
                f"  ·  {format_file_size(backup.size)}"
            )
            details += f"  ·  {CONTENTS[backup.contents]}"
            lines.append((details, 'muted'))
        elif readable:
            lines.append(("None found", 'warning-heading' if self.needs_backup else 'heading'))
        else:
            lines.append(("Unknown", 'heading'))

        if status.last and status.last_partial:
            partial = status.last_partial
            lines.append((f"Newer, but {CONTENTS[partial.contents]}: {format_age(partial.created).lower()}", 'muted'))
        if status.failed:
            lines.append((f"Backup failed {format_age(status.failed).lower()}", 'error'))
        for label in running:
            lines.append((f"{label} is running...", 'running'))
        return lines


class Dashboard(QWidget):
    """Overview of all connections, those that need a backup first."""

    open_requested = pyqtSignal(int, str)  # connection id, page to show
    new_connection_requested = pyqtSignal()

    CARD_WIDTH = 19  # In times of the text height

    def __init__(self, load: Callable, parent=None):
        """
        Args:
            load: Returns (instances, BackupOverview, running operations by
                connection id, days after which a backup is old)
        """
        super().__init__(parent)
        self._load = load
        self.cards: List[ConnectionCard] = []
        self._columns = 0
        self._shown = None  # What the cards were made from

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 6, 6)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 10, 0)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(_label("Dashboard", 'page-title'))
        self.summary_label = ElidedLabel("", 'muted')
        titles.addWidget(self.summary_label)
        header.addLayout(titles, 1)
        for text, icon_name, action in (
            ("Refresh", 'refresh', self.refresh), ("New Connection", 'add', self.new_connection_requested.emit),
        ):
            button = QPushButton(text)
            icons.set_icon(button, icon_name)
            button.clicked.connect(lambda _, action=action: action())
            header.addWidget(button)
        layout.addLayout(header)

        self.empty_label = _label("No connections yet.\nCreate one to get started.", 'muted')
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_label, 1)

        page = QWidget()
        page.setObjectName("page")
        self.grid = QGridLayout(page)
        self.grid.setContentsMargins(0, 0, 10, 10)
        self.grid.setSpacing(14)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setWidget(page)
        layout.addWidget(self.scroll_area, 1)

        # Several changes in a row lead to one refresh
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self.refresh)
        # Keeps "5 minutes ago" correct
        self._clock = QTimer(self)
        self._clock.setInterval(60_000)
        self._clock.timeout.connect(self.refresh)

    def schedule_refresh(self):
        """Refresh soon. While hidden, nothing is needed, because showing refreshes."""
        if self.isVisible():
            self._refresh_timer.start(0)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self._clock.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._clock.stop()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def refresh(self):
        """Show the current state of all connections."""
        instances, overview, running, warning_days = self._load()

        # Keep the cards if they would look the same, to not disturb scrolling and clicking
        shown = [self.fontMetrics().height(), warning_days, overview.error]
        for instance in instances:
            status = overview.by_instance[instance['id']]
            moments = [b.created for b in (status.last, status.last_partial) if b] + [status.failed]
            shown.append((
                instance, status, list(running.get(instance['id'], [])), status.is_old(warning_days),
                [format_age(moment) for moment in moments if moment],
            ))
        if shown == self._shown:
            return
        self._shown = shown
        scroll_position = self.scroll_area.verticalScrollBar().value()

        for card in self.cards:
            self.grid.removeWidget(card)
            card.hide()
            card.deleteLater()  # Not now, because its button may have caused this

        self.cards = [
            ConnectionCard(
                instance, overview.by_instance[instance['id']], running.get(instance['id'], []),
                not overview.error, warning_days,
            )
            for instance in instances
        ]
        order = list(theme.ENVIRONMENTS)
        self.cards.sort(key=lambda card: (
            not card.needs_backup, order.index(card.property('env')), card.instance['name'].lower()
        ))
        for card in self.cards:
            card.open_requested.connect(self.open_requested)

        self.summary_label.setText(self._summary(overview, warning_days))
        self.empty_label.setVisible(not self.cards)
        self.scroll_area.setVisible(bool(self.cards))
        self._columns = 0
        self._arrange()
        self.scroll_area.verticalScrollBar().setValue(scroll_position)

    def _summary(self, overview: BackupOverview, warning_days: int) -> str:
        count = len(self.cards)
        text = f"{count} connection{'' if count == 1 else 's'}"
        if overview.error:
            return f"{text}  ·  Cannot read the backup directory: {overview.error}"
        needed = sum(card.needs_backup for card in self.cards)
        if needed:
            days = "day" if warning_days == 1 else f"{warning_days} days"
            text += f"  ·  {needed} without a complete backup from the last {days}"
        return text

    def _arrange(self):
        """Put the cards in as many columns as fit."""
        if not self.cards:
            return
        spacing = self.grid.spacing()
        card_width = max([self.CARD_WIDTH * self.fontMetrics().height()] + [card.needed_width() for card in self.cards])
        margins = self.layout().contentsMargins()
        available = (
            self.width() - margins.left() - margins.right() - self.grid.contentsMargins().right()
            - self.scroll_area.verticalScrollBar().sizeHint().width()
        )
        columns = max(1, (available + spacing) // (card_width + spacing))
        if columns != self._columns:
            self._set_columns(columns)
        width = (available - spacing * (columns - 1)) // columns
        for card in self.cards:
            card.fit_height(width)
        self.grid.invalidate()
        self.scroll_area.widget().setMinimumHeight(self.grid.minimumSize().height())

    def _set_columns(self, columns: int):
        for column in range(self.grid.columnCount()):
            self.grid.setColumnStretch(column, 0)
        for row in range(self.grid.rowCount()):
            self.grid.setRowStretch(row, 0)
        for index, card in enumerate(self.cards):
            self.grid.addWidget(card, index // columns, index % columns)
            card.show()  # Layouts give hidden widgets no space
        for column in range(columns):
            self.grid.setColumnStretch(column, 1)
        self.grid.setRowStretch((len(self.cards) + columns - 1) // columns, 1)
        self._columns = columns
