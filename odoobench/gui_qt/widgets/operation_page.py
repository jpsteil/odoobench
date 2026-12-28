"""What the Backup, Restore and Backup & Restore pages have in common."""

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .. import icons
from .progress_widget import ProgressWidget

LIVE_WARNING = "Neutralize is off. Emails, scheduled actions and payments will be live in the restored database."


class OperationPage(QWidget):
    """Page with a card that describes an operation before it starts.

    Subclasses add their options to options_layout and describe the operation with
    _show_plan(). The progress is shown once the operation has started.
    """

    def __init__(self, start_text: str, icon_name: str, parent=None):
        super().__init__(parent)
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(6, 10, 6, 6)
        self.main_layout.setSpacing(12)

        self.card = QFrame()
        self.card.setObjectName("card")
        layout = QVBoxLayout(self.card)
        layout.setContentsMargins(16, 12, 14, 14)
        layout.setSpacing(8)

        self.title_label = self._label("", 'heading')
        layout.addWidget(self.title_label)
        self.source_label = self._label("", 'muted')
        layout.addWidget(self.source_label)

        self.options = QWidget()
        self.options.setObjectName("page")
        self.options_layout = QVBoxLayout(self.options)
        self.options_layout.setContentsMargins(0, 4, 0, 4)
        self.options_layout.setSpacing(8)
        layout.addWidget(self.options)

        self.plan_label = self._label("")
        layout.addWidget(self.plan_label)
        self.warning_label = self._label("", 'warning-banner')
        layout.addWidget(self.warning_label)

        self.start_btn = QPushButton(start_text)
        self.start_btn.setProperty('kind', 'primary')
        icons.set_icon(self.start_btn, icon_name)
        self.start_btn.clicked.connect(self._start)
        layout.addWidget(self.start_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        self.main_layout.addWidget(self.card)

        # Shown once there is something to follow
        self.progress = ProgressWidget(show_cancel=True)
        self.progress.hide()
        self.progress.running_changed.connect(self._on_running_changed)
        self.main_layout.addWidget(self.progress)

    @staticmethod
    def _label(text: str, kind: str = None) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        if kind:
            label.setProperty('kind', kind)
        return label

    def _add_options_row(self, *widgets) -> QHBoxLayout:
        """Put options next to each other."""
        row = QHBoxLayout()
        row.setSpacing(16)
        for widget in widgets:
            row.addWidget(widget)
        row.addStretch()
        self.options_layout.addLayout(row)
        return row

    @staticmethod
    def _list_plan(*sections) -> str:
        """Write sections of (title, lines) as text, without the empty ones."""
        return "\n".join(
            "\n".join([title] + [f"  •  {line}" for line in lines]) for title, lines in sections if lines
        )

    def _show_plan(self, *_):
        """Describe what starting will do."""
        raise NotImplementedError

    def _start(self):
        """Check the input and ask for the start."""
        raise NotImplementedError

    def _fit_card(self):
        """Reserve the height for this width.

        Needed because scroll areas ignore that wrapped text gets taller when it is narrow.
        """
        layout = self.card.layout()
        for label in self.card.findChildren(QLabel):
            label.ensurePolished()
        layout.invalidate()
        margins = self.main_layout.contentsMargins()
        self.card.setMinimumHeight(layout.totalHeightForWidth(self.width() - margins.left() - margins.right()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_card()

    def _on_running_changed(self, running: bool):
        """Keep the shown plan in line with the operation that is running."""
        self.options.setEnabled(not running)
        if running:
            self.progress.show()
            QTimer.singleShot(0, self._scroll_to_progress)

    def _scroll_to_progress(self):
        area = self.parentWidget() and self.parentWidget().parentWidget()
        if isinstance(area, QScrollArea):
            area.ensureWidgetVisible(self.progress)
