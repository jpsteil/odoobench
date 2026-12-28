"""Page that shows how a server and its Odoo are doing."""

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .. import icons, theme
from ...core.backup_restore import format_file_size
from ...core.backup_status import BackupStatus, format_age
from ...core.server_status import LOG_HOURS, LogStatus, ServerHealth, ServerStatus
from ...core.trends import MINIMUM_DAYS, Trend
from .background import run_in_background
from .dashboard import CONTENTS, WARN_ENVIRONMENTS, ElidedLabel

TEST_ENVIRONMENTS = ('staging', 'development', 'local')
SOON_FULL_DAYS = 60

# Actions of buttons that do not open a page
NEUTRALIZE = 'neutralize'
LIST_STUCK = 'list_stuck'

DISK_USES = {'system': "system", 'files': "Odoo files", 'log': "log", 'temporary': "temporary files"}


@dataclass
class Card:
    """What a card shows."""
    title: str
    headline: str
    lines: List[Tuple[str, str]] = field(default_factory=list)  # Text and kind: 'muted', 'warning' or 'error'
    problem: str = ""  # Short text for the top of the page, if something needs attention
    unknown: bool = False  # Could not be read
    action: Optional[Tuple[str, str, str]] = None  # Text and icon of the button, and its page or action
    tooltip: str = ""
    trends: List[Tuple[str, Trend]] = field(default_factory=list)


def _set_problems(card: Card, problems: List[str]):
    """Let the headline name the problems, with what it said before below it."""
    if problems:
        if card.headline and card.headline != problems[0]:
            card.lines.insert(0, (card.headline, 'muted'))
        card.headline = problems[0] + (f", and {len(problems) - 1} more" if len(problems) > 1 else "")
        card.problem = "; ".join(problems)


def plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def format_duration(seconds: float) -> str:
    """Describe a period, like "3 days"."""
    text = format_age(datetime.now() - timedelta(seconds=max(0, seconds)))
    return "less than a minute" if text == "Just now" else text[:-len(" ago")]


# ==================== Contents of the cards ====================

def _unknown(title: str, reason: str, **details) -> Card:
    return Card(title, "Unknown", [(reason, 'muted')], unknown=True, **details)


def describe_health(title: str, health: ServerHealth, is_odoo_server: bool, needed_space: int = 0) -> Card:
    """Describe a computer.

    needed_space is the size of the last backup, which has to fit on the temporary disk.
    """
    if health.error:
        return _unknown(title, health.error)
    card = Card(title, "")
    problems = []

    if is_odoo_server:
        if health.odoo_processes is None:
            card.headline = "Server is up"
            card.lines.append(("Cannot tell if Odoo is running, because this login may not see it", 'muted'))
        elif not health.odoo_processes:
            card.headline = "Server is up"
            card.lines.append(("Odoo may run on another computer or under another name", 'muted'))
            problems.append("No Odoo process found")
        elif health.odoo_uptime is not None:
            card.headline = f"Odoo up for {format_duration(health.odoo_uptime)}"
        else:
            card.headline = "Odoo is running"
            card.lines.append(("Several Odoo servers run here, and it is not certain which one this is", 'muted'))
    else:
        card.headline = f"Up for {format_duration(health.uptime)}" if health.uptime is not None else "Server is up"

    parts = []
    if health.load is not None and health.cpus:
        load = health.load / health.cpus
        parts.append((f"CPU load {load:.0%} of {plural(health.cpus, 'core')}", load > 1.5))
        if load > 1.5:
            problems.append("The CPU is overloaded")
    if health.memory_total and health.memory_available is not None:
        used = 1 - health.memory_available / health.memory_total
        parts.append((f"Memory {used:.0%} of {format_file_size(health.memory_total)} used", used > 0.9))
        if used > 0.9:
            problems.append("Memory is almost full")
    for disk in health.disks:
        uses = ", ".join(DISK_USES[use] for use in dict.fromkeys(disk.uses))
        # A tenth of a very large disk is still plenty, and small disks are never very free
        low = (
            disk.free < disk.total * 0.1 and disk.free < 50 * 1024 ** 3
            or disk.free < disk.total * 0.25 and disk.free < 5 * 1024 ** 3
        )
        parts.append((
            f"Disk {disk.mount}: {format_file_size(disk.free)} free of {format_file_size(disk.total)} ({uses})", low
        ))
        if low:
            problems.append(f"Disk {disk.mount} is almost full")
        elif 'temporary' in disk.uses and needed_space > disk.free:
            card.lines.append(("The last backup would not fit on the disk for temporary files", 'warning'))
            problems.append("Not enough space for the next backup")
    card.lines += [(text, 'warning' if is_low else 'muted') for text, is_low in parts]
    _set_problems(card, problems)
    return card


def describe_backups(status: BackupStatus, readable: bool, needs_backup: bool, free: Optional[int]) -> Card:
    """Describe the last backup. free is the space in the backup directory."""
    card = Card("Backups", "None found", action=("Backup", 'backup', 'Backup'))
    backup = status.last or status.last_partial
    if not readable:
        card.headline = "Unknown"
        card.lines.append(("The backup directory cannot be read", 'muted'))
        card.unknown = True
    elif backup:
        card.headline = format_age(backup.created)
        card.lines.append((
            f"{backup.created:%b} {backup.created.day}, {backup.created:%H:%M}  ·  {format_file_size(backup.size)}"
            f"  ·  {CONTENTS[backup.contents]}", 'muted'
        ))
    if needs_backup:
        card.problem = "No recent complete backup"
    if status.failed:
        card.lines.append((f"Backup failed {format_age(status.failed).lower()}", 'error'))
        card.problem = card.problem or "The last backup failed"
    if free is not None:
        text = f"{format_file_size(free)} free for backups on this computer"
        # The next one is probably a little larger
        if backup and free < backup.size * 1.2:
            card.lines.append((text + ", which may be too little for the next one", 'warning'))
            card.problem = card.problem or "Not enough space for the next backup"
        else:
            card.lines.append((text, 'muted'))
    return card


def describe_log(log: LogStatus) -> Card:
    """Describe the errors in the Odoo log."""
    title = "Recent errors"
    if log.error:
        return _unknown(title, log.error)
    period = f"the last {LOG_HOURS} hours"
    if log.covered is not None:
        period = f"the last {format_duration(log.covered)}, which is all the log covers"
    card = Card(title, plural(log.count, "error") if log.count else "No errors", [(f"In {period}", 'muted')])
    if log.count:
        card.action = ("Open Logs", 'logs', 'Logs')
        card.problem = f"{plural(log.count, 'error')} in the log"
        for error in log.latest[:3]:
            text = error.cause or error.message
            card.lines.append((f"{format_duration(error.age)} ago: {text}", 'error'))
        card.tooltip = "\n\n".join(
            f"{format_duration(e.age)} ago\n{e.message}" + (f"\n{e.cause}" if e.cause else "") for e in log.latest
        )
    return card


def describe_database(data: Dict[str, Any]) -> Optional[Card]:
    """Describe the size and use of the database."""
    if 'size' not in data:
        return None
    card = Card("Database", format_file_size(data['size']['bytes']), action=("Details", 'database', 'Database'))
    sessions = data.get('sessions')
    if sessions:
        card.lines.append((
            f"{plural(sessions['open'], 'connection')} open, {sessions['active']} working. "
            f"The server allows {sessions['allowed']}.", 'muted'
        ))
        if sessions['on_server'] > sessions['allowed'] * 0.9:
            card.lines.append((f"{sessions['on_server']} of them are in use", 'warning'))
            card.problem = "Almost no database connections left"
    largest = (data.get('tables') or {}).get('largest') or []
    if largest:
        card.lines.append(("Biggest tables:", 'muted'))
        card.lines += [(f"{table['name']}  ·  {format_file_size(table['bytes'])}", 'muted') for table in largest[:3]]
        card.tooltip = "\n".join(f"{table['name']}: {format_file_size(table['bytes'])}" for table in largest)
    return card


def describe_jobs(data: Dict[str, Any], environment: str) -> Optional[Card]:
    """Describe the scheduled actions of Odoo."""
    jobs = data.get('jobs')
    if not jobs:
        return None
    card = Card("Scheduled actions", f"{jobs['active']} switched on" if jobs['active'] else "All switched off")
    problems = []
    if not jobs['active'] and environment == 'production':
        problems.append("All scheduled actions are switched off")
        card.lines.append(("A production system normally needs them", 'warning'))
    if jobs['overdue']:
        problems.append(f"{plural(jobs['overdue'], 'scheduled action')} overdue")
        card.lines.append((f"{jobs['overdue']} overdue:", 'warning'))
        card.lines += [
            (f"{job['name']}  ·  {format_duration(job['late'])}", 'muted') for job in jobs['overdue_names'][:3]
        ]
    if jobs['failing']:
        problems.append(f"{plural(jobs['failing'], 'scheduled action')} failing")
        card.lines.append((f"{jobs['failing']} failing:", 'error'))
        card.lines += [
            (f"{job['name']}  ·  {plural(job['failure_count'], 'time')} in a row", 'muted')
            for job in jobs['failing_names'][:3]
        ]
    if jobs['active'] and not problems:
        card.lines.append(("None overdue", 'muted'))
    if jobs['off']:
        card.lines.append((f"{jobs['off']} switched off", 'muted'))
        names = jobs['off_names']
        card.tooltip = "Switched off:\n" + "\n".join(str(name) for name in names[:25])
        if len(names) > 25:
            card.tooltip += f"\nand {len(names) - 25} more"
    if problems == ["All scheduled actions are switched off"]:
        card.headline = ""
    _set_problems(card, problems)
    return card


def describe_qlf_jobs(data: Dict[str, Any], environment: str) -> Optional[Card]:
    """Describe the scheduled jobs of QLF, which exist besides the scheduled actions of Odoo."""
    jobs = data.get('qlf_jobs')
    if not jobs:
        return None
    card = Card("QLF scheduled jobs", f"{jobs['active']} switched on" if jobs['active'] else "All switched off")
    problems = []
    if jobs['active'] and jobs['are_started'] is False:
        text = 'The scheduled action that starts them, "QLF - Schedule Evaluator", is off'
        if environment == 'production':
            problems.append("QLF scheduled jobs are not being started")
            card.lines.append((text, 'warning'))
        else:
            card.headline = f"None will start ({jobs['active']} switched on)"
            card.lines.append((text, 'muted'))
    elif jobs['overdue']:
        problems.append(f"{plural(jobs['overdue'], 'QLF scheduled job')} overdue")
        card.lines.append((f"{jobs['overdue']} overdue:", 'warning'))
        card.lines += [
            (f"{job['name']}  ·  {format_duration(job['late'])}", 'muted') for job in jobs['overdue_names'][:3]
        ]
    elif jobs['active']:
        card.lines.append(("None overdue", 'muted'))
    if jobs['failed']:
        problems.append(f"{plural(jobs['failed'], 'QLF scheduled job')} failed")
        card.lines.append((f"{jobs['failed']} failed the last time:", 'error'))
        card.lines += [
            (f"{job['name']}  ·  {format_duration(job['ago'])} ago", 'muted') for job in jobs['failed_names'][:3]
        ]
    if jobs['off']:
        card.lines.append((f"{jobs['off']} switched off", 'muted'))
    _set_problems(card, problems)
    return card


def describe_queues(data: Dict[str, Any], environment: str, sections: Iterable[str] = ()) -> Optional[Card]:
    """Describe emails and queue jobs that did not get through.

    sections tells which of them the database has, even if they could not be read.
    """
    emails, queue = data.get('emails'), data.get('queue')
    if not emails and not queue:
        return None
    unreadable = [
        name for section, name in (('emails', "Emails"), ('queue', "Queue jobs"))
        if section in sections and not data.get(section)
    ]
    card = Card("Stuck work", "Partly unknown" if unreadable else "Nothing stuck")
    card.lines += [(f"{name} could not be read", 'warning') for name in unreadable]
    problems = []
    # A test system should not send, so emails that wait there are fine
    is_test = environment in TEST_ENVIRONMENTS
    if emails:
        if emails['failed']:
            text = f"{plural(emails['failed'], 'email')} failed, {emails['failed_lately']:,} in the last 7 days"
            card.lines.append((text, 'error' if emails['failed_lately'] else 'muted'))
            if emails['failed_lately']:
                problems.append(f"{plural(emails['failed_lately'], 'email')} failed")
        else:
            card.lines.append(("No failed emails", 'muted'))
        if emails['stuck'] and not is_test:
            card.lines.append((f"{plural(emails['stuck'], 'email')} waiting for over an hour", 'warning'))
            problems.append(f"{plural(emails['stuck'], 'email')} waiting")
        elif emails['waiting']:
            card.lines.append((f"{plural(emails['waiting'], 'email')} waiting to be sent", 'muted'))
    if queue:
        if queue['failed']:
            card.lines.append((f"{plural(queue['failed'], 'queue job')} failed", 'error'))
            problems.append(f"{plural(queue['failed'], 'queue job')} failed")
        else:
            card.lines.append(("No failed queue jobs", 'muted'))
        if queue['waiting']:
            text = f"{plural(queue['waiting'], 'queue job')} waiting, the oldest for {format_duration(queue['oldest'])}"
            is_late = queue['oldest'] > 3600 and not is_test
            card.lines.append((text, 'warning' if is_late else 'muted'))
            if is_late:
                problems.append("Queue jobs are waiting")
        if queue['running']:
            card.lines.append((f"{plural(queue['running'], 'queue job')} running", 'muted'))
    if problems:
        card.headline = ""
    _set_problems(card, problems)
    if emails and (emails['failed'] or emails['waiting']) or queue and (queue['failed'] or queue['waiting']):
        card.action = ("Show List", 'list', LIST_STUCK)
    return card


def describe_odoo(data: Dict[str, Any]) -> Optional[Card]:
    """Describe the version, modules and users."""
    modules, users = data.get('modules'), data.get('users')
    if not modules and not users:
        return None
    card = Card("Odoo", "Odoo")
    if modules:
        card.headline = f"Version {modules['version'] or 'unknown'}"
        card.lines.append((f"{plural(modules['installed'], 'module')} installed", 'muted'))
        if modules['waiting']:
            card.lines.append((f"{plural(modules['waiting'], 'module')} waiting to be changed:", 'warning'))
            card.lines += [(f"{module['name']}  ·  {module['state']}", 'muted') for module in modules['names'][:3]]
            card.problem = f"{plural(modules['waiting'], 'module')} waiting to be changed"
            card.tooltip = "Odoo changes these when it is next started with an update"
    if users:
        card.lines.append((f"{users['lately']} of {plural(users['total'], 'user')} active in the last 24 hours", 'muted'))
    return card


LIVE = (  # What it is called when it is on, and when it is off
    ('mail_servers', "Outgoing mail server", "Outgoing mail"),
    ('incoming', "Incoming mail server", "Incoming mail"),
    ('jobs', "Scheduled action", "Scheduled actions"),
    ('payments', "Payment provider", "Payments"),
    ('carriers', "Shipping carrier", "Shipping"),
    ('webhooks', "Webhook", "Webhooks"),
)


def list_live(live: Dict[str, int]) -> List[Tuple[str, str]]:
    """Get what is switched on, as (text with the number, name)."""
    return [(plural(live[key], name.lower()), key) for key, name, _ in LIVE if live.get(key)]


def describe_safety(data: Dict[str, Any], environment: str, can_change: bool = False) -> Optional[Card]:
    """Tell whether a copy can reach real customers and services.

    can_change tells whether the connection allows to replace the database, so also to neutralize it.
    """
    live = data.get('live')
    if not live:
        return None
    on = list_live(live)
    off = [name for key, _, name in LIVE if live.get(key) == 0]
    card = Card("Safety", "")
    if environment in TEST_ENVIRONMENTS:
        card.headline = "Not neutralized" if on else "Safe for testing"
        if on:
            card.lines.append(("This copy can act like the live system. Still on:", 'warning'))
            reaching = [text for text, key in on if key != 'jobs']
            card.problem = "This copy is not neutralized"
            if live.get('mail_servers'):
                card.problem = "This copy can send real emails"
            elif not reaching:
                card.problem = "Scheduled actions are on in this copy"
    else:
        card.headline = "Live system" if on else "Everything is switched off"
        if environment == 'production':
            card.lines.append(("Marked as production, so this is expected:" if on else "Like in a test copy", 'muted'))
        else:
            card.lines.append(("No environment is set, so this is not judged:", 'muted'))
    card.lines += [(f"{text} on", 'warning' if card.problem else 'muted') for text, _ in on]
    if off:
        card.lines.append((f"Off: {', '.join([off[0]] + [name.lower() for name in off[1:]])}", 'muted'))
    if card.problem and can_change:
        card.action = ("Review and Neutralize...", 'shield', NEUTRALIZE)
    elif card.problem:
        card.lines.append(("To neutralize it here, allow restores in the connection", 'muted'))
    return card


def describe_trends(trends: List[Tuple[str, Trend]]) -> Card:
    """Describe how fast the database and disks grow."""
    card = Card("Trends", "", trends=[(name, trend) for name, trend in trends if trend.readings])
    if not card.trends:
        return _unknown("Trends", "Nothing was read yet. Each visit to this page saves one reading per day.")
    ready = [(name, trend) for name, trend in card.trends if trend.per_day is not None]
    if not ready:
        days = max(trend.days for _, trend in card.trends)
        card.headline = "Collecting readings"
        card.lines.append((
            f"{plural(days, 'day')} covered so far, and {MINIMUM_DAYS} are needed. "
            "Each visit to this page saves one reading per day.", 'muted'
        ))
        return card

    full = sorted((trend.days_until_full, name) for name, trend in ready if trend.days_until_full is not None)
    if full:
        days, name = full[0]
        when = f"about {plural(round(days / 7), 'week')}" if days >= 14 else plural(days, 'day')
        when = f"about {plural(round(days / 30.44), 'month')}" if days >= 90 else when
        when = f"about {plural(round(days / 365.25), 'year')}" if days >= 730 else when
        card.headline = f"{name} full in {when}"
        if days < SOON_FULL_DAYS:
            card.problem = card.headline
    else:
        card.headline = "No disk is filling up"
    card.lines.append((f"Based on the last {plural(max(t.days for _, t in ready), 'day')}", 'muted'))
    return card


def format_change(trend: Trend) -> str:
    """Describe how fast something grows."""
    if trend.per_day is None:
        return ""
    per_month = trend.per_day * 30.44
    if abs(per_month) < 1024 ** 2:
        return "stable"
    return f"{'+' if per_month > 0 else '−'}{format_file_size(abs(per_month))} per month"


# ==================== Widgets ====================

class TrendChart(QWidget):
    """A line through the readings."""

    def __init__(self, trend: Trend, parent=None):
        super().__init__(parent)
        self._readings = trend.readings
        self.setMinimumWidth(80)
        self.setFixedHeight(round(self.fontMetrics().height() * 2.4))
        first, last = trend.readings[0], trend.readings[-1]
        self.setToolTip(
            f"{first.day:%b} {first.day.day}, {first.day.year}: {format_file_size(first.used)}\n"
            f"{last.day:%b} {last.day.day}, {last.day.year}: {format_file_size(last.used)}"
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(4, 5, -4, -5)
        values = [reading.used for reading in self._readings]
        low, high = min(values), max(values)
        # Without this, tiny changes would look like large ones
        padding = max(0, high * 0.02 - (high - low)) / 2
        low, high = low - padding, high + padding
        days = max(1, (self._readings[-1].day - self._readings[0].day).days)
        points = [
            QPointF(
                area.left() + area.width() * (reading.day - self._readings[0].day).days / days,
                area.bottom() - area.height() * ((reading.used - low) / (high - low) if high > low else 0.5),
            )
            for reading in self._readings
        ]
        color = QColor(theme.color('accent_text'))
        if len(points) > 1:
            fill = QColor(color)
            fill.setAlpha(36)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawPolygon(QPolygonF(
                points + [QPointF(points[-1].x(), area.bottom() + 3), QPointF(points[0].x(), area.bottom() + 3)]
            ))
            painter.setPen(QPen(color, 2))
            painter.drawPolyline(QPolygonF(points))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(points[-1], 3.5, 3.5)


class CardWidget(QFrame):
    """Shows a card."""

    action_requested = pyqtSignal(str)

    def __init__(self, card: Card, parent=None):
        super().__init__(parent)
        self.card = card
        self.setObjectName("card")
        self.setProperty('warn', 'true' if card.problem else 'false')
        self.setToolTip(card.tooltip)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 14, 12)
        layout.setSpacing(4)
        layout.addWidget(self._label(card.title, 'caption'))
        layout.addWidget(self._label(card.headline, 'warning-heading' if card.problem else 'heading'))
        for text, kind in card.lines:
            if kind == 'error':  # Messages from a log can be very long
                line = ElidedLabel(text, kind)
            else:
                line = self._label(text, kind)
            layout.addWidget(line)
        for name, trend in card.trends:
            layout.addSpacing(6)
            row = QHBoxLayout()
            row.setSpacing(16)
            texts = QVBoxLayout()
            texts.setSpacing(0)
            texts.addWidget(self._label(name))
            size = format_file_size(trend.readings[-1].used)
            texts.addWidget(self._label("  ·  ".join(filter(None, (size, format_change(trend)))), 'muted'))
            row.addLayout(texts, 1)
            if len(trend.readings) > 1:
                row.addWidget(TrendChart(trend), 1)
            layout.addLayout(row)
        layout.addStretch()
        if card.action:
            text, icon_name, action = card.action
            button = QPushButton(text)
            icons.set_icon(button, icon_name)
            button.clicked.connect(lambda: self.action_requested.emit(action))
            layout.addSpacing(6)
            layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
        # The whole card works like its button, unless that changes something
        self._is_clickable = bool(card.action) and card.action[2] != NEUTRALIZE
        if self._is_clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event):
        event.accept()  # Otherwise the release is not sent here

    def mouseReleaseEvent(self, event):
        if (self._is_clickable and event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.action_requested.emit(self.card.action[2])

    @staticmethod
    def _label(text: str, kind: str = None) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        if kind:
            label.setProperty('kind', kind)
        return label


class OverviewPage(QWidget):
    """Cards about the server, database and Odoo of a connection.

    Reads them when the page is shown, but not again within a minute.
    """

    open_requested = pyqtSignal(str)  # Page to show
    neutralize_requested = pyqtSignal(dict)  # What was read from the database
    stuck_requested = pyqtSignal()

    CARD_WIDTH = 20  # In times of the text height
    FRESH_SECONDS = 60

    def __init__(self, instance: dict, read_status: Callable, load_backups: Callable, record: Callable, parent=None):
        """
        Args:
            instance: The connection
            read_status: Returns a ServerStatus. Used in the background.
            load_backups: Returns (BackupStatus, whether the directory is readable, days
                after which a backup is old, free space in the directory or None)
            record: Saves readings from a ServerStatus and returns the trends as (name, Trend)
        """
        super().__init__(parent)
        self._instance = instance
        self._environment = theme.environment(instance)
        self._read_status = read_status
        self._load_backups = load_backups
        self._record = record
        self._status: Optional[ServerStatus] = None
        self._trends: List[Tuple[str, Trend]] = []
        self._error = ""
        self._is_loading = False
        self._must_reload = False  # Something changed while it was loading
        self._is_neutralizing = False
        self._read_at: Optional[float] = None
        self._shown = None
        self._columns = 0
        self.cards: List[CardWidget] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 10, 0, 0)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 6, 0)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.summary_label = ElidedLabel("Overview", 'heading')
        titles.addWidget(self.summary_label)
        self.status_label = ElidedLabel("", 'muted')
        titles.addWidget(self.status_label)
        header.addLayout(titles, 1)
        self.refresh_btn = QPushButton("Refresh Overview")
        icons.set_icon(self.refresh_btn, 'refresh')
        self.refresh_btn.clicked.connect(self.load)
        header.addWidget(self.refresh_btn)
        layout.addLayout(header)

        page = QWidget()
        page.setObjectName("page")
        self.grid = QGridLayout(page)
        self.grid.setContentsMargins(0, 0, 8, 10)
        self.grid.setSpacing(12)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setWidget(page)
        layout.addWidget(self.scroll_area, 1)

        # Not at once, because restoring the open connections shows each of them for a moment
        self._show_timer = QTimer(self)
        self._show_timer.setSingleShot(True)
        self._show_timer.setInterval(250)
        self._show_timer.timeout.connect(self._load_if_old)

    def showEvent(self, event):
        super().showEvent(event)
        self._show_timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def refresh(self):
        """Show the current backups. The server is not read again."""
        if self.isVisible():
            self._update()

    def _load_if_old(self):
        if not self.isVisible():
            return
        self._update()
        if self._read_at is None or time.monotonic() - self._read_at > self.FRESH_SECONDS:
            self.load()

    def load(self):
        """Read the server in the background."""
        if self._is_loading:
            return
        self._must_reload = False
        self._is_loading = True
        self.refresh_btn.setEnabled(False)
        self.status_label.setText("Checking the server...")
        run_in_background(self, self._read_status, self._on_loaded)

    def _on_loaded(self, status: Optional[ServerStatus], error: str):
        self._is_loading = False
        if self._must_reload:
            self.load()
            return
        self._read_at = time.monotonic()
        self.refresh_btn.setEnabled(True)
        self._error = error
        self._status = status
        if status:
            self._trends = self._record(status)
        self.status_label.setText(f"Checked at {datetime.now():%H:%M}. Checking changes nothing on the server.")
        self._update()

    def set_neutralizing(self, is_running: bool):
        """Show that the database is being neutralized, or read the result."""
        was_loading = self._is_loading
        self._is_neutralizing = is_running
        self._update()
        if not is_running:
            self.load()
            self._must_reload = was_loading  # What it was reading is out of date

    def _on_action(self, action: str):
        if action == NEUTRALIZE:
            self.neutralize_requested.emit(self._status.database)
        elif action == LIST_STUCK:
            self.stuck_requested.emit()
        else:
            self.open_requested.emit(action)

    # ==================== Cards ====================

    def _describe(self) -> List[Card]:
        """Get the cards, in the order of the page."""
        backups, readable, warning_days, free = self._load_backups()
        needs_backup = (
            readable and self._environment in WARN_ENVIRONMENTS and backups.is_old(warning_days)
        )
        backup_card = describe_backups(backups, readable, needs_backup, free)
        status = self._status
        if self._error:
            return [_unknown("Server", self._error), backup_card]
        if not status:
            return [backup_card]

        last = backups.last or backups.last_partial
        cards = [
            describe_health("Server", status.health, True, last.size if last else 0),
            backup_card,
            describe_log(status.log),
        ]
        if status.database_server:
            cards.insert(1, describe_health("Database server", status.database_server, False))
        if status.database_error:
            cards.append(_unknown("Database", status.database_error))
        else:
            cards.append(describe_database(status.database) or _unknown("Database", "It did not answer in time."))
            if status.is_odoo:
                safety = describe_safety(
                    status.database, self._environment, bool(self._instance.get('allow_restore'))
                )
                if safety and self._is_neutralizing:
                    safety.action = None
                    safety.lines.append(("Neutralizing...", 'muted'))
                for title, card in (
                    ("Safety", safety),
                    ("Scheduled actions", describe_jobs(status.database, self._environment)),
                    ("QLF scheduled jobs", describe_qlf_jobs(status.database, self._environment)),
                    ("Stuck work", describe_queues(status.database, self._environment, status.sections)),
                    ("Odoo", describe_odoo(status.database)),
                ):
                    if card or title != "QLF scheduled jobs" or 'qlf_jobs' in status.sections:
                        cards.append(card or _unknown(title, "This could not be read from the database."))
            else:
                cards.append(Card("Odoo", "Not an Odoo database", [("It has no table of Odoo modules", 'muted')]))
        cards.append(describe_trends(self._trends))
        return cards

    def _update(self):
        """Show the current state."""
        cards = self._describe()
        problems = [card.problem for card in cards if card.problem]
        if self._status or self._error:
            unknown = sum(card.unknown and card.title != "Trends" for card in cards)
            if problems:
                count = len(problems)
                text = f"{plural(count, 'thing')} need{'s' if count == 1 else ''} attention"
            elif self._error:
                text = "The server could not be checked"
            else:
                text = "Nothing needs attention"
            if unknown and not self._error:
                text += f", {unknown} could not be checked"
            self.summary_label.setText(text)

        shown = (cards, self.fontMetrics().height())
        if shown == self._shown:
            return
        self._shown = shown
        scroll_position = self.scroll_area.verticalScrollBar().value()
        for widget in self.cards:
            self.grid.removeWidget(widget)
            widget.hide()
            widget.deleteLater()  # Not now, because its button may have caused this
        self.cards = [CardWidget(card) for card in cards]
        for widget in self.cards:
            widget.action_requested.connect(self._on_action)
        self._columns = 0
        self._arrange()
        self.scroll_area.verticalScrollBar().setValue(scroll_position)

    def _arrange(self):
        """Put the cards in as many columns as fit."""
        if not self.cards:
            return
        spacing = self.grid.spacing()
        available = (
            self.width() - self.layout().contentsMargins().left() - self.grid.contentsMargins().right()
            - self.scroll_area.verticalScrollBar().sizeHint().width()
        )
        card_width = self.CARD_WIDTH * self.fontMetrics().height()
        columns = max(1, min(4, (available + spacing) // (card_width + spacing)))
        if columns != self._columns:
            for column in range(self.grid.columnCount()):
                self.grid.setColumnStretch(column, 0)
            for row in range(self.grid.rowCount()):
                self.grid.setRowStretch(row, 0)
            for index, widget in enumerate(self.cards):
                self.grid.addWidget(widget, index // columns, index % columns)
                widget.show()  # Layouts give hidden widgets no space
            for column in range(columns):
                self.grid.setColumnStretch(column, 1)
            self.grid.setRowStretch((len(self.cards) + columns - 1) // columns, 1)
            self._columns = columns
        width = (available - spacing * (columns - 1)) // columns
        for widget in self.cards:
            for child in widget.findChildren(QWidget):
                child.ensurePolished()
            widget.layout().invalidate()
            # Scroll areas ignore that wrapped text gets taller when it is narrow
            widget.setMinimumHeight(widget.layout().totalHeightForWidth(width))
        self.grid.invalidate()
        self.scroll_area.widget().setMinimumHeight(self.grid.minimumSize().height())
