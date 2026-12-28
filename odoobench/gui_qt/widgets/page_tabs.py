"""Tabs for the pages of a connection."""

from PyQt6.QtCore import QEvent
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QTabWidget


class PageTabs(QTabWidget):
    """Tab widget that leaves out the icons if the tabs do not fit otherwise."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._icons = []

    def add_page(self, page, icon: QIcon, title: str):
        """Add a page at the end."""
        self._icons.append(icon)
        self.addTab(page, icon, title)
        self._fit()

    def _fit(self):
        bar = self.tabBar()
        for index, icon in enumerate(self._icons):
            self.setTabIcon(index, icon)
        if sum(bar.tabRect(index).width() for index in range(bar.count())) > self.width():
            for index in range(len(self._icons)):
                self.setTabIcon(index, QIcon())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._fit()
