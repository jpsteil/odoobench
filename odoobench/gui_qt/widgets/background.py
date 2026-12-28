"""Runs slow tasks without freezing the window."""

import threading
from typing import Any, Callable

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QWidget


class _Signals(QObject):
    """Brings the result of a task to the main thread."""
    finished = pyqtSignal(object, str)  # Result, error message


class _Receiver(QObject):
    """Receives the result. Goes away with its page, so a closed page gets nothing."""

    def __init__(self, page: QWidget, finish: Callable):
        super().__init__(page)
        self._finish = finish

    def receive(self, result, error: str):
        self.deleteLater()
        self._finish(result, error)


def run_in_background(page: QWidget, task: Callable[[], Any], finish: Callable[[Any, str], None]):
    """Run a task in a thread, then call finish(result, error message) in the main thread.

    Nothing is called if the page was closed meanwhile.
    """
    # Not owned by the page, because the thread still uses it after the page was closed
    signals = _Signals(page.window())
    receiver = _Receiver(page, finish)
    signals.finished.connect(receiver.receive)
    signals.finished.connect(signals.deleteLater)

    def work():
        result, error = None, ""
        try:
            result = task()
        except Exception as e:
            error = str(e) or type(e).__name__
        try:
            signals.finished.emit(result, error)
        except RuntimeError:
            pass  # The window was closed

    threading.Thread(target=work, daemon=True).start()
