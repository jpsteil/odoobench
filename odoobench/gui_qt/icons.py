"""Line icons that follow the theme.

They are drawn from the paths below in the current theme's colors, so they need no
files and change with the theme.
"""

from PyQt6.QtCore import QByteArray, QPoint, QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QIcon, QIconEngine, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QDialogButtonBox

from . import theme

# SVG paths on a 24 x 24 grid
_PATHS = {
    'add': 'M12 5v14M5 12h14',
    'archive': 'M3 5h18v4H3zM5 9v10h14V9M10 13h4',
    'backup': 'M12 4v11M7 10l5 5 5-5M4 16v4h16v-4',
    'check': 'M5 12.5l4.5 4.5L19 7.5',
    'close': 'M6 6l12 12M18 6L6 18',
    'copy': 'M9 9h11v11H9zM15 9V4H4v11h5',
    'dashboard': 'M4 4h7v7H4zM14 4h6v7h-6zM4 14h7v6H4zM14 14h6v6h-6z',
    'database': 'M5 6a7 3 0 1 0 14 0a7 3 0 1 0-14 0M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6'
                'M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3',
    'delete': 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5',
    'docker': 'M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9',
    'down': 'M12 5v14M6 13l6 6 6-6',
    'edit': 'M4 20h4L19 9l-4-4L4 16zM13 7l4 4',
    'exit': 'M10 4H5v16h5M15 8l4 4-4 4M19 12H10',
    'export': 'M12 15V4M7 9l5-5 5 5M4 16v4h16v-4',
    'folder': 'M3 6h6l2 2.5h10V19H3z',
    'history': 'M4 12a8 8 0 1 0 16 0a8 8 0 1 0-16 0M12 7.5V12l3 2',
    'info': 'M4 12a8 8 0 1 0 16 0a8 8 0 1 0-16 0M12 11.5V16M12 8v.01',
    'list': 'M9 6h11M9 12h11M9 18h11M4.5 6v.01M4.5 12v.01M4.5 18v.01',
    'logs': 'M5 6h14M5 10h14M5 14h9M5 18h11',
    'open': 'M13 5h6v6M19 5l-8 8M17 14v5H5V7h5',
    'refresh': 'M20 11a8 8 0 0 0-14.5-3.5L4 9.5M4 4.5v5h5M4 13a8 8 0 0 0 14.5 3.5l1.5-2M20 19.5v-5h-5',
    'restore': 'M4 12a8 8 0 1 0 2.5-5.8L4 8.5M4 3.5v5h5M12 8v4.5l3 1.5',
    'server': 'M4 4h16v6H4zM4 14h16v6H4zM8 7v.01M8 17v.01',
    'settings': 'M4 7h9M17 7h3M13 7a2 2 0 1 0 4 0a2 2 0 1 0-4 0M4 17h3M11 17h9M7 17a2 2 0 1 0 4 0a2 2 0 1 0-4 0',
    'shield': 'M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z',
    'stop': 'M6 6h12v12H6z',
    'sync': 'M4 8h15M15 4l4 4-4 4M20 16H5M9 12l-4 4 4 4',
    'test': 'M3 12h4l3-7 4 14 3-7h4',
    'up': 'M12 19V5M6 11l6-6 6 6',
}

# Icons for buttons that do not have the normal text color
_KIND_COLORS = {'primary': 'white', 'accent': 'white', 'danger': 'danger_text'}


class _IconEngine(QIconEngine):
    """Draws an icon in a color of the theme that is active at that moment."""

    def __init__(self, name: str, color: str, has_text: bool):
        super().__init__()
        self._name = name
        self._color = color
        self._has_text = has_text

    def clone(self) -> QIconEngine:
        return _IconEngine(self._name, self._color, self._has_text)

    def paint(self, painter: QPainter, rect: QRect, mode, state):
        color = 'disabled' if mode == QIcon.Mode.Disabled else self._color
        color = color if color == 'white' else theme.color(color)
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
            f'stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
            f'<path d="{_PATHS[self._name]}"/></svg>'
        )
        area = QRectF(rect)
        if self._has_text:
            # Buttons put their text right behind the icon, so leave some space there
            size = area.width() * 0.8
            area = QRectF(area.left(), area.center().y() - size / 2, size, size)
        QSvgRenderer(QByteArray(svg.encode())).render(painter, area)

    def pixmap(self, size: QSize, mode, state) -> QPixmap:
        pixmap = QPixmap(size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        self.paint(painter, QRect(QPoint(0, 0), size), mode, state)
        painter.end()
        return pixmap


def icon(name: str, color: str = 'text', has_text: bool = False) -> QIcon:
    """Get an icon in a color of the theme, or in 'white'.

    has_text is for buttons with text next to the icon.
    """
    if name not in _PATHS:
        raise KeyError(name)
    return QIcon(_IconEngine(name, color, has_text))


def set_icon(button, name: str):
    """Put an icon on a button, in the color of its text. Set the button's kind first."""
    button.setIcon(icon(name, _KIND_COLORS.get(button.property('kind'), 'text'), bool(button.text())))


def set_dialog_icons(button_box: QDialogButtonBox):
    """Put icons on the standard buttons of a dialog. The first one is the main button."""
    buttons = QDialogButtonBox.StandardButton
    for standard_button, name, color in (
        (buttons.Ok, 'check', 'white'), (buttons.Save, 'check', 'white'), (buttons.Cancel, 'close', 'text'),
    ):
        button = button_box.button(standard_button)
        if button:
            button.setIcon(icon(name, color, has_text=True))
