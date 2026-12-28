"""Small messages in the corner of the window that go away by themselves."""

import re
from typing import Callable, List, Optional

from PyQt6.QtCore import QEvent, QObject, Qt, QTimer
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMainWindow, QPushButton, QVBoxLayout

from .. import icons


class Toast(QFrame):
    """One message. It counts down only while the user can see it."""

    SECONDS = 8

    def __init__(self, parent, title: str, message: str, action_text: str, action: Optional[Callable],
                 action_icon: str, mark: tuple):
        super().__init__(parent)
        self.setObjectName("toast")
        self._time_left = self.SECONDS * 1000

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 10, 12)
        layout.setSpacing(4)

        header = QHBoxLayout()
        header.setSpacing(8)
        mark_label = QLabel()
        size = self.fontMetrics().height()
        mark_label.setPixmap(icons.icon(*mark).pixmap(size, size))
        header.addWidget(mark_label, alignment=Qt.AlignmentFlag.AlignTop)
        self.title_label = self._label(title)
        self.title_label.setProperty('kind', 'toast-title')
        header.addWidget(self.title_label, 1)
        close_btn = QPushButton()
        close_btn.setProperty('kind', 'flat')
        close_btn.setToolTip("Close")
        close_btn.setAccessibleName("Close")
        icons.set_icon(close_btn, 'close')
        close_btn.clicked.connect(self.dismiss)
        header.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)

        self.message_label = self._label(message)
        self.message_label.setProperty('kind', 'muted')
        layout.addWidget(self.message_label)

        if action:
            self.action_btn = QPushButton(action_text)
            icons.set_icon(self.action_btn, action_icon)
            self.action_btn.clicked.connect(self.dismiss)
            self.action_btn.clicked.connect(lambda: action())
            layout.addSpacing(4)
            layout.addWidget(self.action_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._count_down)
        self._timer.start()

    @staticmethod
    def _label(text: str) -> QLabel:
        # Lines can only break at spaces, which file names often do not have
        label = QLabel(re.sub(r'([_.\-/])', '\\1\u200b', text))
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    def _count_down(self):
        """Wait while the user works in another window or points at the message."""
        if self.window().isActiveWindow() and not self.underMouse():
            self._time_left -= self._timer.interval()
            if self._time_left <= 0:
                self.dismiss()

    def dismiss(self):
        """Remove the message."""
        self._timer.stop()
        self.hide()
        self.deleteLater()


class ToastStack(QObject):
    """Shows messages above each other in the lower right corner of a window."""

    MARGIN = 16
    MAXIMUM = 4

    def __init__(self, window: QMainWindow):
        super().__init__(window)
        self._window = window
        self.toasts: List[Toast] = []
        window.installEventFilter(self)

    def show(self, title: str, message: str, action_text: str = "", action: Callable = None,
             action_icon: str = 'archive', mark: tuple = ('check', 'success')):
        """Show a message, with a button if there is an action.

        mark is the name and color of the icon in front of the title.
        """
        toast = Toast(self._window, title, message, action_text, action, action_icon, mark)
        toast.installEventFilter(self)
        self.toasts.append(toast)
        while len(self.toasts) > self.MAXIMUM:
            self.toasts[0].dismiss()
        self._arrange()
        toast.show()
        self._arrange()  # The height is only right once the style is applied

    def eventFilter(self, watched, event) -> bool:
        if watched is self._window:
            if event.type() == QEvent.Type.Resize:
                self._arrange()
        elif event.type() == QEvent.Type.Hide and watched in self.toasts and watched.isHidden():
            self.toasts.remove(watched)
            self._arrange()
        return False

    def _arrange(self):
        """Put the newest message at the bottom."""
        bottom = self._window.height() - self._window.statusBar().height() - self.MARGIN
        for toast in reversed(self.toasts):
            width = min(24 * toast.fontMetrics().height(), self._window.width() - 2 * self.MARGIN)
            toast.setFixedWidth(width)
            height = toast.layout().totalHeightForWidth(width)
            toast.setGeometry(self._window.width() - width - self.MARGIN, bottom - height, width, height)
            toast.raise_()
            bottom -= height + 10
