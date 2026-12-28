"""Colors and styling shared by the whole GUI.

Colors are looked up when painting, so a theme change shows up immediately.
"""

import re
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen
from PyQt6.QtWidgets import QAbstractItemView, QApplication

THEMES = {
    'system': "Match system",
    'light': "Light",
    'dark': "Dark",
    'slate': "Slate",
    'lagoon': "Lagoon",
    'forest': "Forest",
    'plum': "Plum",
    'mocha': "Mocha",
    'graphite': "Graphite",
}

DARK = {
    'window': '#1b1d23',
    'sidebar': '#16181d',
    'surface': '#23262e',
    'raised': '#2e323c',
    'hover': '#393e4a',
    'input': '#1a1c22',
    'border': '#353a45',
    'text': '#e4e7ec',
    'muted': '#98a1b0',
    'disabled': '#646c7a',
    'accent': '#6d5be6',
    'accent_hover': '#7e6df0',
    'accent_text': '#a99df8',
    'progress': '#6d5be6',
    'danger': '#c93a49',
    'danger_text': '#ff7b86',
    'error': '#ff7b86',
    'warning': '#f5b14c',
    'success': '#5bd69a',
    'debug': '#6bc5d2',
    'production': '#f2596a',
    'staging': '#f5a83a',
    'development': '#3ecf8e',
    'local': '#4aa3ff',
    'other': '#98a1b0',
}

LIGHT = {
    'window': '#f5f6f9',
    'sidebar': '#eceef3',
    'surface': '#ffffff',
    'raised': '#ffffff',
    'hover': '#e6e9f0',
    'input': '#ffffff',
    'border': '#d3d8e1',
    'text': '#1f2430',
    'muted': '#5b6575',
    'disabled': '#9aa3b0',
    'accent': '#5b48d9',
    'accent_hover': '#4c3ac4',
    'accent_text': '#5140c8',
    'progress': '#b8aef7',
    'danger': '#c02f3e',
    'danger_text': '#b32636',
    'error': '#b32636',
    'warning': '#8a5200',
    'success': '#0f6f3e',
    'debug': '#0b6472',
    'production': '#c62f3e',
    'staging': '#b96a00',
    'development': '#14804a',
    'local': '#1e6fd0',
    'other': '#5f6b7a',
}

# Dark themes that are not nearly black, the same ones as in Mailbench.
# The other colors are mixed from these, see _tinted_colors().
_MAIN_COLORS = ('window', 'sidebar', 'border', 'accent', 'accent_text', 'text', 'muted')
_TINTED = {
    'slate': ('#2b3444', '#364154', '#566479', '#2f72d6', '#a3c5fb', '#e8edf5', '#b3bfd0'),
    'lagoon': ('#1f3a40', '#29484f', '#47696f', '#14808a', '#7fd6de', '#e4f1f2', '#a9c4c8'),
    'forest': ('#26382f', '#31463b', '#506a5b', '#2d8255', '#8fdcb0', '#e8f0ea', '#b0c4b7'),
    'plum': ('#352c42', '#423753', '#62547a', '#8259c9', '#cdb4fa', '#eee9f5', '#c0b4d0'),
    'mocha': ('#3a322c', '#483e37', '#6a5d53', '#ab6028', '#f2bd8f', '#f3ece5', '#c9bbae'),
    'graphite': ('#3a3d42', '#474b51', '#666b73', '#2f72d6', '#adcbfa', '#f0f1f3', '#c1c5cb'),
}

ENVIRONMENTS = {
    'production': "Production",
    'staging': "Staging",
    'development': "Development",
    'local': "Local",
    'other': "Other",
}

# Checked in this order, so "pre-production" counts as staging
_ENVIRONMENT_WORDS = (
    ('staging', r'pre-?prod(uction)?|stag(e|ing)|uat|qa|test(ing)?|playground|sandbox|demo|training'),
    ('production', r'prod(uction)?|live'),
    ('development', r'dev(el|elop|elopment)?'),
    ('local', r'local(host)?'),
)

_ICONS = (Path(__file__).parent.parent / 'resources').as_posix()

_colors = DARK
_system_is_dark = None


def color(name: str) -> str:
    """Get a color of the current theme."""
    return _colors[name]


def environment(instance: dict) -> str:
    """Work out which environment a connection belongs to.

    The group decides. The name is only used if the group says nothing.
    """
    if instance.get('is_production'):
        return 'production'
    for text in (instance.get('group_name'), instance.get('name')):
        for name, words in _ENVIRONMENT_WORDS:
            if re.search(rf'(?<![a-z])({words})(?![a-z])', (text or '').lower()):
                return name
    return 'local' if instance.get('is_local') else 'other'


def is_dark(theme: str) -> bool:
    """Tell whether a theme setting means dark, on this desktop."""
    global _system_is_dark
    if _system_is_dark is None:
        # Must be read before apply() replaces the palette
        window = QApplication.palette().color(QPalette.ColorRole.Window)
        _system_is_dark = window.lightness() < 128
    return _system_is_dark if theme == 'system' else theme != 'light'


def _mix(first: str, second: str, share: float) -> str:
    """Get a color between two others, with this share of the second one."""
    pairs = zip(QColor(first).getRgb()[:3], QColor(second).getRgb()[:3])
    return QColor(*(round(a + (b - a) * share) for a, b in pairs)).name()


def _tinted_colors(theme: str) -> dict:
    """Get all colors of a tinted theme."""
    c = dict(zip(_MAIN_COLORS, _TINTED[theme]))
    # These backgrounds are lighter than in the dark theme, so the signal colors must be too
    signals = (
        'danger', 'danger_text', 'error', 'warning', 'success', 'debug',
        'production', 'staging', 'development', 'local', 'other',
    )
    return {
        **c,
        **{name: _mix(DARK[name], '#ffffff', 0.35) for name in signals},
        'surface': _mix(c['window'], c['sidebar'], 0.7),
        'raised': _mix(c['sidebar'], c['border'], 0.35),
        'hover': _mix(c['sidebar'], c['border'], 0.7),
        'input': _mix(c['window'], '#000000', 0.12),
        'disabled': _mix(c['window'], c['muted'], 0.6),
        'accent_hover': _mix(c['accent'], '#ffffff', 0.12),
        'progress': c['accent'],
    }


def apply(theme: str, font_size: int):
    """Style the whole application."""
    global _colors
    if theme in _TINTED:
        _colors = _tinted_colors(theme)
    else:
        _colors = DARK if is_dark(theme) else LIGHT
    app = QApplication.instance()
    if app.style().name().lower() != 'fusion':
        app.setStyle('Fusion')
    app.setPalette(_palette())
    font = app.font()
    font.setPointSize(font_size)
    app.setFont(font)
    app.setStyleSheet(_stylesheet(font_size))


def style_table(table):
    """Give a table the look shared by all tables."""
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(table.fontMetrics().height() + 16)
    table.horizontalHeader().setHighlightSections(False)
    table.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )


def paint_lock(painter: QPainter, rect: QRectF, lock_color: QColor):
    """Draw a small closed padlock that fills rect."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    width, height = rect.width(), rect.height()
    body = QRectF(rect.left() + width * 0.12, rect.top() + height * 0.45, width * 0.76, height * 0.52)
    shackle = QPainterPath(QPointF(rect.left() + width * 0.28, body.top()))
    shackle.lineTo(rect.left() + width * 0.28, rect.top() + height * 0.30)
    shackle.arcTo(
        QRectF(rect.left() + width * 0.28, rect.top() + height * 0.08, width * 0.44, height * 0.44), 180, -180
    )
    shackle.lineTo(rect.left() + width * 0.72, body.top())
    painter.setPen(QPen(lock_color, max(1.3, width * 0.12)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(shackle)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(lock_color)
    painter.drawRoundedRect(body, width * 0.12, width * 0.12)
    painter.restore()


def _palette() -> QPalette:
    """Build the palette for the parts of widgets that the stylesheet leaves alone."""
    role = QPalette.ColorRole
    palette = QPalette()
    for item, name in (
        (role.Window, 'window'), (role.WindowText, 'text'), (role.Base, 'input'),
        (role.AlternateBase, 'surface'), (role.Text, 'text'), (role.Button, 'raised'),
        (role.ButtonText, 'text'), (role.ToolTipBase, 'raised'), (role.ToolTipText, 'text'),
        (role.PlaceholderText, 'muted'), (role.Highlight, 'accent'), (role.Link, 'accent_text'),
    ):
        palette.setColor(item, QColor(color(name)))
    palette.setColor(role.HighlightedText, QColor('#ffffff'))
    for item in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, item, QColor(color('disabled')))
    return palette


def _tint(name: str, alpha: float) -> str:
    c = QColor(color(name))
    return f'rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})'


def _stylesheet(font_size: int) -> str:
    sheet = _STYLESHEET
    for name in ENVIRONMENTS:
        sheet += f"""
            QFrame#envBanner[env="{name}"] {{
                background-color: {_tint(name, 0.14)};
                border-left: 4px solid {color(name)};
            }}
            QFrame#card[env="{name}"] {{ border-left: 4px solid {color(name)}; }}
            QLabel#envPill[env="{name}"] {{
                color: {color(name)};
                border: 1px solid {color(name)};
            }}
        """
    values = {
        **_colors,
        'icons': _ICONS,
        'size': f'{font_size}pt',
        'danger_tint': _tint('danger', 0.16),
        'icon_size': f'{round(font_size * 1.6)}px',
        'icon_size_button': f'{round(font_size * 2)}px',
        'size_small': f'{max(7, font_size - 2)}pt',
        'size_large': f'{font_size + 2}pt',
        'size_page': f'{font_size + 6}pt',
        'size_title': f'{font_size + 14}pt',
    }
    return re.sub(r'@(\w+)', lambda match: values[match.group(1)], sheet)


_STYLESHEET = """
QWidget { font-size: @size; }
QToolTip {
    background-color: @raised; color: @text; border: 1px solid @border; padding: 4px;
}

QMenuBar { background-color: @sidebar; padding: 2px 6px; }
QMenuBar::item { padding: 5px 10px; border-radius: 4px; background: transparent; }
QMenuBar::item:selected { background-color: @hover; }
QMenu { background-color: @raised; border: 1px solid @border; padding: 5px; }
QMenu::item { padding: 6px 26px 6px 14px; border-radius: 4px; }
QMenu::item:selected { background-color: @accent; color: white; }
QMenu::item:disabled { color: @muted; background: transparent; }
QMenu::separator { height: 1px; background: @border; margin: 5px 8px; }
QStatusBar { background-color: @sidebar; color: @muted; }
QStatusBar::item { border: none; }
QSplitter::handle { background-color: transparent; }

QFrame#sidebar { background-color: @sidebar; border-right: 1px solid @border; }
QFrame#sidebar QTreeWidget { background-color: transparent; border: none; outline: none; }

QLabel[kind="title"] { font-size: @size_title; font-weight: bold; }
QLabel[kind="heading"] { font-size: @size_large; font-weight: bold; }
QLabel[kind="page-title"] { font-size: @size_page; font-weight: bold; }
QLabel[kind="caption"] { color: @muted; font-size: @size_small; font-weight: bold; }
QLabel[kind="muted"] { color: @muted; }
QLabel[kind="running"] { color: @accent_text; font-weight: bold; }
QLabel[kind="warning-heading"] { color: @warning; font-size: @size_large; font-weight: bold; }
QLabel[kind="error"] { color: @error; }
QLabel[kind="warning"] { color: @warning; }
QLabel[kind="warning-banner"] {
    background-color: @danger_tint; color: @danger_text; border-left: 4px solid @danger;
    border-radius: 6px; padding: 10px; font-weight: bold;
}

QFrame#envBanner { border-radius: 6px; }
QFrame#card { background-color: @surface; border: 1px solid @border; border-radius: 8px; }
QFrame#card[attention="true"] {
    border-top-color: @warning; border-right-color: @warning; border-bottom-color: @warning;
}
QFrame#card[warn="true"] { border-color: @warning; }
QFrame#toast {
    background-color: @raised; border: 1px solid @border; border-left: 4px solid @success; border-radius: 8px;
}
QLabel[kind="toast-title"] { font-weight: bold; }
QLabel#envPill {
    border-radius: 4px; padding: 2px 8px; font-size: @size_small; font-weight: bold;
}

QGroupBox {
    background-color: @surface; border: 1px solid @border; border-radius: 8px;
    margin-top: 1.6em; padding: 4px;
}
QGroupBox::title {
    subcontrol-origin: margin; subcontrol-position: top left; left: 2px; padding: 0 2px 4px 2px;
    color: @muted; font-weight: bold;
}

QPushButton {
    background-color: @raised; color: @text; border: 1px solid @border; border-radius: 6px;
    padding: 6px 14px;
}
QTabBar { icon-size: @icon_size; }
QPushButton { icon-size: @icon_size_button; }
QPushButton:hover { background-color: @hover; }
QPushButton:pressed { background-color: @border; }
QPushButton:focus { border-color: @accent_text; }
QPushButton:disabled { color: @disabled; background-color: transparent; }
QPushButton[kind="primary"], QDialogButtonBox QPushButton:default {
    background-color: @accent; border-color: @accent; color: white; font-weight: bold;
}
QPushButton[kind="primary"] { padding: 9px 26px; }
QPushButton[kind="accent"] { background-color: @accent; border-color: @accent; color: white; }
QPushButton[kind="accent"]:hover { background-color: @accent_hover; border-color: @accent_hover; }
QPushButton[kind="primary"]:hover, QDialogButtonBox QPushButton:default:hover {
    background-color: @accent_hover; border-color: @accent_hover;
}
QPushButton[kind="primary"]:focus, QDialogButtonBox QPushButton:default:focus { border-color: @text; }
QPushButton[kind="primary"]:disabled {
    background-color: @raised; border-color: @border; color: @disabled;
}
QPushButton[kind="danger"] { color: @danger_text; border-color: @danger; background-color: transparent; }
QPushButton[kind="danger"]:hover { background-color: @danger_tint; }
QPushButton[kind="icon"] { padding: 4px 0; icon-size: @icon_size; }
QPushButton[kind="flat"] { padding: 3px; icon-size: @icon_size; border: none; background-color: transparent; }
QPushButton[kind="flat"]:hover { background-color: @border; }

QLineEdit, QTextEdit, QListWidget, QTableWidget, QComboBox, QSpinBox {
    background-color: @input; color: @text; border: 1px solid @border; border-radius: 6px;
    selection-background-color: @accent; selection-color: white;
}
QLineEdit, QSpinBox { padding: 6px 8px; }
QComboBox { padding: 6px 30px 6px 10px; }
QLineEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: @accent_text; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled { color: @disabled; background-color: transparent; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow { image: url("@icons/chevron-down.png"); width: 14px; height: 14px; }
QComboBox QAbstractItemView {
    background-color: @raised; color: @text; border: 1px solid @border;
    selection-background-color: @accent; selection-color: white;
}
QSpinBox::up-button, QSpinBox::down-button { border: none; width: 24px; background: transparent; }
QSpinBox::up-button:hover, QSpinBox::down-button:hover { background-color: @hover; }
QSpinBox::up-arrow { image: url("@icons/chevron-up.png"); width: 11px; height: 11px; }
QSpinBox::down-arrow { image: url("@icons/chevron-down.png"); width: 11px; height: 11px; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator {
    width: 16px; height: 16px; border: 1px solid @muted; border-radius: 4px; background-color: @input;
}
QCheckBox::indicator:hover, QCheckBox:focus::indicator { border-color: @accent_text; }
QCheckBox::indicator:checked {
    background-color: @accent; border-color: @accent; image: url("@icons/check.png");
}
QCheckBox::indicator:disabled { border-color: @disabled; }
QTextEdit[kind="log"] { font-family: monospace; font-size: @size_small; padding: 4px; }
QListWidget::item { padding: 6px; border-radius: 4px; }
QListWidget::item:hover { background-color: @hover; }
QListWidget::item:selected { background-color: @accent; color: white; }

QTableWidget { alternate-background-color: @surface; outline: none; }
QTableWidget::item { padding: 4px 10px; border: none; }
QTableWidget::item:selected { background-color: @accent; color: white; }
QHeaderView { background-color: transparent; }
QHeaderView::section {
    background-color: @surface; color: @muted; border: none; border-bottom: 1px solid @border;
    padding: 7px 10px; font-weight: bold;
}

QTabWidget::pane { border: none; border-top: 1px solid @border; }
QTabBar { background: transparent; }
QTabBar::tab {
    background: transparent; color: @muted; padding: 9px 8px; border: none;
    border-bottom: 2px solid transparent;
}
QTabBar::tab:hover { color: @text; background-color: @hover; }
QTabBar::tab:selected { color: @text; border-bottom: 2px solid @accent_text; }
QTabBar#connectionTabs::tab {
    background-color: transparent; border-top-left-radius: 6px; border-top-right-radius: 6px;
    margin-right: 2px; padding: 10px 14px 8px 24px; border-bottom: none;
}
QTabBar#connectionTabs::tab:hover { background-color: @hover; }
QTabBar#connectionTabs::tab:selected { background-color: @surface; }

QTabBar::close-button { image: url("@icons/close.png"); border-radius: 4px; margin: 2px; }
QTabBar::close-button:hover { background-color: @border; }
QScrollArea, QWidget#page { background: transparent; border: none; }

QProgressBar {
    background-color: @hover; border: none; border-radius: 5px; text-align: center;
    min-height: 20px; color: @text;
}
QProgressBar::chunk { background-color: @progress; border-radius: 5px; }

QScrollBar:vertical { background: transparent; width: 12px; margin: 0; }
QScrollBar:horizontal { background: transparent; height: 12px; margin: 0; }
QScrollBar::handle { background-color: @hover; border-radius: 4px; margin: 2px; }
QScrollBar::handle:vertical { min-height: 30px; }
QScrollBar::handle:horizontal { min-width: 30px; }
QScrollBar::handle:hover { background-color: @disabled; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
"""
