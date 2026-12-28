"""Widgets that show which environment a connection belongs to."""

from PyQt6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QStyle, QStyledItemDelegate, QTabBar, QWidget
)

from .. import theme


def database_text(instance: dict) -> str:
    """Describe the database that a connection reads and that a restore overwrites."""
    return f"{instance.get('db_name') or 'no database'} @ {instance.get('db_host') or 'localhost'}"


class LockIcon(QWidget):
    """A padlock in the muted text color."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(16, 16)

    def paintEvent(self, event):
        theme.paint_lock(QPainter(self), QRectF(self.rect()), QColor(theme.color('muted')))


class EnvironmentBanner(QFrame):
    """Slim bar at the top of a connection, in the color of its environment."""

    def __init__(self, instance: dict, parent=None):
        super().__init__(parent)
        environment = theme.environment(instance)
        self.setObjectName("envBanner")
        self.setProperty('env', environment)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 7, 12, 7)
        layout.setSpacing(12)

        name = QLabel(instance['name'])
        name.setProperty('kind', 'heading')
        layout.addWidget(name)

        pill = QLabel(theme.ENVIRONMENTS[environment].upper())
        pill.setObjectName("envPill")
        pill.setProperty('env', environment)
        layout.addWidget(pill)

        details = QLabel(database_text(instance))
        details.setProperty('kind', 'muted')
        layout.addWidget(details)
        layout.addStretch()

        if not instance.get('allow_restore'):
            layout.addWidget(LockIcon())
        restore = QLabel("Restore allowed" if instance.get('allow_restore') else "Restore off")
        restore.setProperty('kind', 'muted')
        restore.setToolTip("Change this with Allow Restore Operations when editing the connection")
        layout.addWidget(restore)


class ConnectionTabBar(QTabBar):
    """Tab bar that marks each connection with the color of its environment, and the active tab with a dot.

    The environment is stored as tab data. Tabs without it get no stripe.
    """

    DOT_CENTER = 13  # From the left of the tab, in the space that the style sheet keeps free
    DOT_RADIUS = 4.5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("connectionTabs")
        self.setDrawBase(False)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for index in range(self.count()):
            environment = self.tabData(index)
            if environment:
                rect = self.tabRect(index)
                painter.setBrush(QColor(theme.color(environment)))
                painter.drawRoundedRect(QRectF(rect.left() + 6, rect.top(), rect.width() - 14, 3), 1.5, 1.5)
            if index == self.currentIndex():
                rect = self.tabRect(index)
                painter.setBrush(QColor(theme.color(environment or 'accent_text')))
                painter.drawEllipse(
                    QPointF(rect.left() + self.DOT_CENTER, rect.center().y() + 1.5), self.DOT_RADIUS, self.DOT_RADIUS
                )


class ConnectionDelegate(QStyledItemDelegate):
    """Draws the groups and connections in the sidebar.

    Items hold a dictionary as user data: {'type': 'group', 'name'} or
    {'type': 'instance', 'instance', 'is_open'}.
    """

    PADDING = 6

    def _fonts(self, option):
        name_font = QFont(option.font)
        small_font = QFont(option.font)
        small_font.setPointSize(max(7, option.font.pointSize() - 2))
        return name_font, small_font

    def sizeHint(self, option, index):
        name_font, small_font = self._fonts(option)
        small_height = QFontMetrics(small_font).height()
        if (index.data(Qt.ItemDataRole.UserRole) or {}).get('type') == 'group':
            return QSize(100, small_height + 16)
        return QSize(100, QFontMetrics(name_font).height() + small_height + 2 * self.PADDING + 2)

    def paint(self, painter, option, index):
        data = index.data(Qt.ItemDataRole.UserRole) or {}
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if data.get('type') == 'group':
            self._paint_group(painter, option, index, data)
        else:
            self._paint_connection(painter, option, data['instance'], data['is_open'])
        painter.restore()

    def _paint_group(self, painter, option, index, data):
        font = self._fonts(option)[1]
        font.setBold(True)
        painter.setFont(font)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        painter.setPen(QPen(QColor(theme.color('text' if selected else 'muted')), 1.6))

        # Arrow, which points down when the group is open
        x, y = option.rect.left() + 12, option.rect.center().y() + 1
        if option.state & QStyle.StateFlag.State_Open:
            points = [QPointF(x - 4, y - 2), QPointF(x, y + 2), QPointF(x + 4, y - 2)]
        else:
            points = [QPointF(x - 2, y - 4), QPointF(x + 2, y), QPointF(x - 2, y + 4)]
        painter.drawPolyline(points)

        rect = option.rect.adjusted(24, 0, -12, 0)
        painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, data['name'].upper())
        painter.drawText(
            rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
            str(index.model().rowCount(index)),
        )

    def _paint_connection(self, painter, option, instance, is_open):
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.color('accent' if selected else 'hover')))
            painter.drawRoundedRect(QRectF(option.rect).adjusted(6, 1, -6, -1), 6, 6)

        name_font, small_font = self._fonts(option)
        name_font.setBold(is_open)
        name_metrics, small_metrics = QFontMetrics(name_font), QFontMetrics(small_font)
        top = option.rect.top() + self.PADDING

        # Dot, which is filled when the connection is open
        environment_color = QColor(theme.color(theme.environment(instance)))
        painter.setPen(QPen(QColor('white') if selected else environment_color, 1.6))
        painter.setBrush(environment_color if is_open or selected else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(option.rect.left() + 21, top + name_metrics.height() / 2), 4.5, 4.5)

        left, right = option.rect.left() + 36, option.rect.right() - 14
        if not instance.get('allow_restore'):
            right -= 16
            theme.paint_lock(
                painter, QRectF(right + 3, option.rect.center().y() - 6, 13, 13),
                QColor('white' if selected else theme.color('muted')),
            )

        width = max(0, right - left - 4)
        elide = Qt.TextElideMode.ElideRight
        painter.setFont(name_font)
        painter.setPen(QColor('white' if selected else theme.color('text')))
        painter.drawText(
            QRect(left, top, width, name_metrics.height()), Qt.AlignmentFlag.AlignVCenter,
            name_metrics.elidedText(instance['name'], elide, width),
        )
        painter.setFont(small_font)
        painter.setPen(QColor('white' if selected else theme.color('muted')))
        painter.drawText(
            QRect(left, top + name_metrics.height() + 2, width, small_metrics.height()),
            Qt.AlignmentFlag.AlignVCenter,
            small_metrics.elidedText(database_text(instance), elide, width),
        )
