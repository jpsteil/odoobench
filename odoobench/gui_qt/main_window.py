"""Main window for OdooBench Qt GUI."""

import os
import queue
import shutil
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Dict, Any, List

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QTreeWidget,
    QTreeWidgetItem, QTabWidget, QTabBar, QFrame, QLabel, QPushButton, QStatusBar, QMenu,
    QMessageBox, QFileDialog, QApplication, QLineEdit, QComboBox, QCheckBox, QTextEdit,
    QGroupBox, QHeaderView, QTableWidget, QTableWidgetItem, QAbstractItemView,
    QScrollArea
)
from PyQt6.QtCore import Qt, QSettings, QTimer, pyqtSignal, QObject
from PyQt6.QtGui import QAction, QCloseEvent, QIcon, QKeySequence

from ..db.odoo_connection_manager import OdooInstanceManager, get_backup_config, get_database_source, is_same_database
from ..core.executor import create_executor
from ..core.server_status import get_server_status, get_stuck_work
from ..core.trends import get_trend
from ..launcher import RESOURCES
from ..core.backup_restore import OdooBench, OperationCancelled
from ..core.backup_status import BackupStatus, format_age, get_backup_overview
from .. import upgrade, version
from ..version import __version__

from . import icons, theme
from .widgets.background import run_in_background
from .widgets.backup_files import BackupFilesTab
from .widgets.backup_page import BackupPage
from .widgets.backup_restore_page import BackupRestorePage
from .widgets.dashboard import Dashboard
from .widgets.database_page import DatabasePage
from .widgets.docker_export_page import DockerExportPage
from .widgets.environment import (
    ConnectionDelegate, ConnectionTabBar, EnvironmentBanner, database_text
)
from .widgets.log_viewer import LogViewer
from .widgets.overview_page import TEST_ENVIRONMENTS, OverviewPage, list_live
from .widgets.page_tabs import PageTabs
from .widgets.progress_widget import ProgressWidget
from .widgets.restore_page import RestorePage
from .widgets.toast import ToastStack
from .dialogs.connection_dialog import ConnectionDialog
from .dialogs.settings_dialog import SettingsDialog
from .dialogs.about_dialog import AboutDialog
from .dialogs.stuck_work_dialog import StuckWorkDialog
from .dialogs.sync_dialog import SyncDialog
from .dialogs.upgrade_dialog import UpgradeDialog


class WorkerSignals(QObject):
    """Signals for background worker threads."""
    finished = pyqtSignal(str, str)  # status, message


class MainWindow(QMainWindow):
    """Main application window with connection tree and tabbed interface."""

    update_checked = pyqtSignal(bool, str, bool)  # Has update, newest version or "", asked by the user

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"OdooBench v{__version__}")
        self.setMinimumSize(1000, 700)

        # Initialize managers
        self.instance_manager = OdooInstanceManager()

        # Track open connections: {instance_id: {'executor': ..., 'tab': ..., 'feature_tabs': ...}}
        self.open_connections: Dict[int, Dict[str, Any]] = {}

        # Names of the operations that are running: {instance_id: [label, ...]}
        self.running_operations: Dict[int, List[str]] = {}
        self.toasts = ToastStack(self)
        self.update_checked.connect(self._on_update_checked)

        # Settings
        self.settings = QSettings('OdooBench', 'OdooBench')
        self._load_settings()

        # Build UI
        self._setup_menu()
        self._setup_central_widget()
        self._setup_statusbar()

        self._apply_theme()

        # Restore window state
        self._restore_state()

        # Load connections
        self._refresh_connection_tree()
        self.conn_tree.setFocus()

        # Restore open connections
        QTimer.singleShot(200, self._restore_open_connections)

    def _load_settings(self):
        """Load application settings."""
        # Older versions only had a dark mode switch, which left everything to the desktop when off
        self.theme = self.settings.value('theme')
        if self.theme not in theme.THEMES:
            self.theme = 'dark' if self.settings.value('dark_mode', False, type=bool) else 'system'
        self.backup_warning_days = self.settings.value('backup_warning_days', 7, type=int)
        self.check_updates = self.settings.value('check_updates', True, type=bool)
        self.collapsed_groups = set(self.settings.value('collapsedGroups', []) or [])
        self.font_size = self.settings.value('font_size', 10, type=int)
        self.backup_directory = self.settings.value(
            'backup_directory',
            os.path.expanduser('~/Documents/OdooBackups')
        )

    def _save_settings(self):
        """Save application settings."""
        self.settings.setValue('theme', self.theme)
        self.settings.setValue('font_size', self.font_size)
        self.settings.setValue('backup_directory', self.backup_directory)
        self.settings.setValue('backup_warning_days', self.backup_warning_days)
        self.settings.setValue('check_updates', self.check_updates)

    # =========================================================================
    # Menu Setup
    # =========================================================================

    def _setup_menu(self):
        """Setup the menu bar."""
        menubar = self.menuBar()

        # File menu
        file_menu = menubar.addMenu("&File")

        new_conn_action = QAction("&New Connection...", self)
        new_conn_action.setIcon(icons.icon('add'))
        new_conn_action.setShortcut(QKeySequence("Ctrl+N"))
        new_conn_action.triggered.connect(self._new_connection)
        file_menu.addAction(new_conn_action)

        file_menu.addSeparator()

        export_action = QAction("&Export Connections...", self)
        export_action.setIcon(icons.icon('export'))
        export_action.triggered.connect(self.export_connections)
        file_menu.addAction(export_action)

        import_action = QAction("&Import Connections...", self)
        import_action.setIcon(icons.icon('backup'))
        import_action.triggered.connect(self.import_connections)
        file_menu.addAction(import_action)

        file_menu.addSeparator()

        settings_action = QAction("&Settings...", self)
        settings_action.setIcon(icons.icon('settings'))
        settings_action.setShortcut(QKeySequence("Ctrl+,"))
        settings_action.triggered.connect(self._show_settings)
        file_menu.addAction(settings_action)

        file_menu.addSeparator()

        exit_action = QAction("E&xit", self)
        exit_action.setIcon(icons.icon('exit'))
        exit_action.setShortcut(QKeySequence("Ctrl+Q"))
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

        # Tools menu
        tools_menu = menubar.addMenu("&Tools")

        sync_action = QAction("&Order Sync...", self)
        sync_action.setIcon(icons.icon('sync'))
        sync_action.setShortcut(QKeySequence("Ctrl+Shift+S"))
        sync_action.triggered.connect(self._show_sync_dialog)
        tools_menu.addAction(sync_action)

        # Help menu
        help_menu = menubar.addMenu("&Help")

        self.update_action = QAction("Check for &Updates", self)
        self.update_action.setIcon(icons.icon('refresh'))
        self.update_action.triggered.connect(lambda: self.check_for_updates(asked=True))
        help_menu.addAction(self.update_action)

        about_action = QAction("&About", self)
        about_action.setIcon(icons.icon('info'))
        about_action.triggered.connect(self._show_about)
        help_menu.addAction(about_action)

    def _setup_statusbar(self):
        """Setup the status bar."""
        self.statusbar = QStatusBar()
        self.setStatusBar(self.statusbar)
        self.statusbar.showMessage("Ready")

    # =========================================================================
    # Central Widget Setup
    # =========================================================================

    def _setup_central_widget(self):
        """Setup the main central widget with splitter."""
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        layout = QHBoxLayout(central_widget)
        layout.setContentsMargins(0, 0, 0, 0)

        # Splitter for left pane and main content
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(self.splitter)

        # Left pane - Connection tree
        self._setup_left_pane()

        # Right pane - Tab widget
        self._setup_right_pane()

        # Set splitter sizes
        self.splitter.setSizes([280, 820])
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setCollapsible(1, False)

    def _setup_left_pane(self):
        """Setup the left pane with connection tree."""
        left_frame = QFrame()
        left_frame.setObjectName("sidebar")
        left_layout = QVBoxLayout(left_frame)
        left_layout.setContentsMargins(0, 10, 0, 6)
        left_layout.setSpacing(8)

        # Header
        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(12, 0, 10, 0)
        header_label = QLabel("Connections")
        header_label.setProperty('kind', 'heading')
        header_layout.addWidget(header_label)
        header_layout.addStretch()

        add_btn = QPushButton()
        add_btn.setFixedWidth(32)
        add_btn.setProperty('kind', 'icon')
        icons.set_icon(add_btn, 'add')
        add_btn.setAccessibleName("New Connection")
        add_btn.setToolTip("New Connection (Ctrl+N)")
        add_btn.clicked.connect(self._new_connection)
        header_layout.addWidget(add_btn)

        left_layout.addLayout(header_layout)

        # Search box
        search_layout = QHBoxLayout()
        search_layout.setContentsMargins(10, 0, 10, 0)
        self.conn_search = QLineEdit()
        self.conn_search.setPlaceholderText("Search connections...")
        self.conn_search.setClearButtonEnabled(True)
        self.conn_search.textChanged.connect(lambda _: self._filter_connection_tree())
        search_layout.addWidget(self.conn_search)
        left_layout.addLayout(search_layout)

        self.conn_no_match_label = QLabel("No connections match")
        self.conn_no_match_label.setProperty('kind', 'muted')
        self.conn_no_match_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.conn_no_match_label.hide()
        left_layout.addWidget(self.conn_no_match_label)

        # Connection tree
        self.conn_tree = QTreeWidget()
        self.conn_tree.setHeaderHidden(True)
        self.conn_tree.setRootIsDecorated(False)
        self.conn_tree.setIndentation(0)
        self.conn_tree.setMouseTracking(True)
        self.conn_tree.setExpandsOnDoubleClick(False)  # A single click already does
        self.conn_tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.conn_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.conn_tree.setItemDelegate(ConnectionDelegate(self.conn_tree))
        self.conn_tree.itemClicked.connect(self._on_connection_click)
        self.conn_tree.itemCollapsed.connect(lambda item: self._remember_group(item, True))
        self.conn_tree.itemExpanded.connect(lambda item: self._remember_group(item, False))
        self.conn_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.conn_tree.customContextMenuRequested.connect(self._show_connection_context_menu)
        self.conn_tree.itemDoubleClicked.connect(self._on_connection_double_click)
        left_layout.addWidget(self.conn_tree)

        self.splitter.addWidget(left_frame)

    def _setup_right_pane(self):
        """Setup the right pane with tab widget."""
        self.tab_widget = QTabWidget()
        self.tab_widget.setTabBar(ConnectionTabBar())
        self.tab_widget.setTabsClosable(True)
        self.tab_widget.tabCloseRequested.connect(self._on_tab_close)
        self.tab_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tab_widget.customContextMenuRequested.connect(self._show_tab_context_menu)

        # Fixed tabs, which cannot be closed
        self._create_dashboard_tab()
        self._create_backup_files_tab()
        self.fixed_tab_count = self.tab_widget.count()
        for index in range(self.fixed_tab_count):
            for side in (QTabBar.ButtonPosition.LeftSide, QTabBar.ButtonPosition.RightSide):
                self.tab_widget.tabBar().setTabButton(index, side, None)
        self.tab_widget.currentChanged.connect(self._on_tab_changed)

        self.splitter.addWidget(self.tab_widget)

    # =========================================================================
    # Dashboard Tab
    # =========================================================================

    def _create_dashboard_tab(self):
        """Create the tab with a card for each connection."""
        self.dashboard = Dashboard(self._load_dashboard)
        self.dashboard.open_requested.connect(self._open_from_dashboard)
        self.dashboard.new_connection_requested.connect(self._new_connection)
        self.tab_widget.addTab(self.dashboard, icons.icon('dashboard'), "Dashboard")

    def _load_dashboard(self) -> tuple:
        """Get what the dashboard shows."""
        instances = self.instance_manager.list_instances()
        overview = get_backup_overview(
            instances, self.instance_manager.get_backup_history(), self.backup_directory
        )
        return instances, overview, self.running_operations, self.backup_warning_days

    def _open_from_dashboard(self, instance_id: int, page: str):
        """Open a connection, and one of its pages if given."""
        self._connect_instance({'id': instance_id})
        if page and instance_id in self.open_connections:
            self.open_connections[instance_id]['tab'].show_page(page)

    # =========================================================================
    # Backup Files Tab
    # =========================================================================

    def _create_backup_files_tab(self):
        """Create the tab that lists all files in the backup directory."""
        self.backup_files_tab = BackupFilesTab(self._load_backup_files)
        self.backup_files_tab.files_changed.connect(self._refresh_backup_lists)
        self.backup_files_tab.restore_requested.connect(self._restore_from_files)
        self.tab_widget.addTab(self.backup_files_tab, icons.icon('archive'), "Backup Files")
        self.backup_files_tab.refresh()

    def _load_backup_files(self) -> tuple:
        """Get what the Backup Files tab shows."""
        return (
            self.backup_directory, self.instance_manager.list_instances(),
            self.instance_manager.get_backup_history(),
        )

    def _restore_from_files(self, path: str, instance_id: int):
        """Open the Restore page of a connection with a backup filled in. Starts nothing."""
        self._connect_instance({'id': instance_id})
        if instance_id not in self.open_connections:
            return
        tab = self.open_connections[instance_id]['tab']
        # An open tab keeps the settings it was opened with, including which database it replaces
        if tab.instance != self.instance_manager.get_instance(instance_id):
            QMessageBox.information(
                self, "Restore",
                "This connection was changed after its tab was opened. Close its tab and try again.",
            )
            return
        tab.select_restore_file(path)
        tab.show_page("Restore")

    def _notify(self, title: str, message: str, show_files: bool):
        """Show a message that goes away by itself, for good news that needs no answer."""
        if show_files:
            self.toasts.show(
                title, message, "Show Backup Files",
                lambda: self.tab_widget.setCurrentWidget(self.backup_files_tab),
            )
        else:
            self.toasts.show(title, message)
        QApplication.alert(self)  # Marks the window in the taskbar if another one is in use

    def _on_tab_changed(self, index):
        """Show the current files when switching to the Backup Files tab."""
        if self.tab_widget.widget(index) is self.backup_files_tab:
            self.backup_files_tab.refresh()

    def _refresh_backup_lists(self):
        """Reload everything that shows backup files."""
        self.backup_files_tab.refresh()
        self.dashboard.schedule_refresh()
        for conn_info in self.open_connections.values():
            conn_info['tab'].refresh_restore_list()
            conn_info['tab'].refresh_pages()

    # =========================================================================
    # Connection Tree
    # =========================================================================

    def _refresh_connection_tree(self):
        """Refresh the connection tree."""
        selected = self._selected_instance_id()
        scroll_position = self.conn_tree.verticalScrollBar().value()
        self.conn_tree.clear()

        groups = self.instance_manager.list_instances_by_group()

        for group_name, instances in sorted(groups.items()):
            group_item = QTreeWidgetItem([group_name])
            group_item.setData(0, Qt.ItemDataRole.UserRole, {'type': 'group', 'name': group_name})
            self.conn_tree.addTopLevelItem(group_item)

            for instance in instances:
                instance_item = QTreeWidgetItem([instance['name']])
                instance_item.setData(0, Qt.ItemDataRole.UserRole, {
                    'type': 'instance',
                    'instance': instance,
                    'is_open': instance['id'] in self.open_connections,
                })
                instance_item.setToolTip(0, self._connection_tooltip(instance))
                group_item.addChild(instance_item)
                if instance['id'] == selected:
                    self.conn_tree.setCurrentItem(instance_item)

        self.dashboard.schedule_refresh()
        for conn_info in self.open_connections.values():
            conn_info['tab'].refresh_pages()
        self._filter_connection_tree()
        self.conn_tree.verticalScrollBar().setValue(scroll_position)

    def _selected_instance_id(self) -> Optional[int]:
        """Get the id of the connection selected in the tree, if any."""
        item = self.conn_tree.currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else {}
        return data['instance']['id'] if data.get('type') == 'instance' else None

    @staticmethod
    def _connection_tooltip(instance) -> str:
        """Describe a connection for its tooltip."""
        server = "This computer" if instance['is_local'] else instance.get('host') or "None"
        return (
            f"{instance['name']} ({theme.ENVIRONMENTS[theme.environment(instance)]})\n"
            f"Database: {database_text(instance)}\n"
            f"Server: {server}\n"
            f"Restore: {'allowed' if instance['allow_restore'] else 'off'}\n\n"
            "Double-click to open"
        )

    def _filter_connection_tree(self):
        """Show the connections that match the search box, and expand their groups."""
        words = self.conn_search.text().lower().split()
        found = False
        for row in range(self.conn_tree.topLevelItemCount()):
            group_item = self.conn_tree.topLevelItem(row)
            group_name = group_item.data(0, Qt.ItemDataRole.UserRole)['name']
            group_visible = False
            for child in range(group_item.childCount()):
                item = group_item.child(child)
                instance = item.data(0, Qt.ItemDataRole.UserRole)['instance']
                text = ' '.join((
                    group_name, instance['name'], database_text(instance), instance.get('host') or ''
                )).lower()
                visible = all(word in text for word in words)
                item.setHidden(not visible)
                group_visible = group_visible or visible
            group_item.setHidden(not group_visible)
            group_item.setExpanded(bool(words) or group_name not in self.collapsed_groups)
            found = found or group_visible
        self.conn_no_match_label.setVisible(bool(words) and not found)

    def _on_connection_click(self, item, column):
        """Open or close a group when it is clicked."""
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data.get('type') != 'group' or self.conn_search.text().strip():
            return
        item.setExpanded(not item.isExpanded())

    def _remember_group(self, item, collapsed: bool):
        """Remember which groups are closed, except while searching opens them all."""
        if self.conn_search.text().strip():
            return
        name = item.data(0, Qt.ItemDataRole.UserRole)['name']
        if collapsed:
            self.collapsed_groups.add(name)
        else:
            self.collapsed_groups.discard(name)

    def _show_connection_context_menu(self, pos):
        """Show context menu for connection tree."""
        item = self.conn_tree.itemAt(pos)
        if not item:
            return

        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data.get('type') != 'instance':
            return

        menu = QMenu(self)

        connect_action = menu.addAction(icons.icon('open'), "Connect")
        connect_action.triggered.connect(lambda: self._connect_instance(data['instance']))

        edit_action = menu.addAction(icons.icon('edit'), "Edit...")
        edit_action.triggered.connect(lambda: self._edit_instance(data['instance']))

        menu.addSeparator()

        delete_action = menu.addAction(icons.icon('delete'), "Delete")
        delete_action.triggered.connect(lambda: self._delete_instance(data['instance']))

        menu.exec(self.conn_tree.mapToGlobal(pos))

    def _on_connection_double_click(self, item, column):
        """Handle double-click on connection."""
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data.get('type') == 'instance':
            self._connect_instance(data['instance'])

    # =========================================================================
    # Tab Management
    # =========================================================================

    def _show_tab_context_menu(self, pos):
        """Show context menu for tabs."""
        tab_bar = self.tab_widget.tabBar()
        tab_index = tab_bar.tabAt(pos)
        if tab_index < self.fixed_tab_count:  # Skip clicks outside tabs and fixed tabs
            return

        menu = QMenu(self)

        close_action = menu.addAction(icons.icon('close'), "Close Tab")
        close_action.triggered.connect(lambda: self._close_tab(tab_index))

        close_others_action = menu.addAction(icons.icon('close'), "Close Other Tabs")
        close_others_action.triggered.connect(lambda: self._close_other_tabs(tab_index))

        close_all_action = menu.addAction(icons.icon('close'), "Close All Tabs")
        close_all_action.triggered.connect(self._close_all_tabs)

        menu.exec(tab_bar.mapToGlobal(pos))

    def _on_tab_close(self, index):
        """Handle tab close request."""
        if index < self.fixed_tab_count:
            return
        self._close_tab(index)

    def _close_tab(self, index):
        """Close a specific tab."""
        widget = self.tab_widget.widget(index)

        # Find which connection this tab belongs to
        for instance_id, conn_info in list(self.open_connections.items()):
            if conn_info.get('tab') == widget:
                widget.stop_follow()
                del self.open_connections[instance_id]
                break

        self.tab_widget.removeTab(index)
        self._refresh_connection_tree()

    def _close_other_tabs(self, keep_index):
        """Close all tabs except the specified one."""
        # Close from end to start to maintain indices
        for i in range(self.tab_widget.count() - 1, self.fixed_tab_count - 1, -1):
            if i != keep_index:
                self._close_tab(i)

    def _close_all_tabs(self):
        """Close all connection tabs."""
        for i in range(self.tab_widget.count() - 1, self.fixed_tab_count - 1, -1):
            self._close_tab(i)

    # =========================================================================
    # Connection Management
    # =========================================================================

    def _new_connection(self):
        """Show dialog to create new connection."""
        dialog = ConnectionDialog(self, self.instance_manager)
        if dialog.exec() and dialog.result:
            self._refresh_connection_tree()

    def _edit_instance(self, instance):
        """Edit an existing connection."""
        # Fetch full instance data (list_instances only returns summary)
        full_instance = self.instance_manager.get_instance(instance['id'])
        if not full_instance:
            QMessageBox.warning(self, "Error", "Connection not found")
            return
        dialog = ConnectionDialog(self, self.instance_manager, full_instance)
        if dialog.exec() and dialog.result:
            self._refresh_connection_tree()

    def _delete_instance(self, instance):
        """Delete a connection."""
        reply = QMessageBox.question(
            self, "Confirm Delete",
            f"Are you sure you want to delete '{instance['name']}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            # Close tab if open
            if instance['id'] in self.open_connections:
                conn_info = self.open_connections[instance['id']]
                index = self.tab_widget.indexOf(conn_info['tab'])
                if index >= 0:
                    self._close_tab(index)

            self.instance_manager.delete_instance(instance['id'])
            self._refresh_connection_tree()

    def _connect_instance(self, instance):
        """Open a connection tab for an instance."""
        instance_id = instance['id']

        # Already open?
        if instance_id in self.open_connections:
            # Switch to existing tab
            tab = self.open_connections[instance_id]['tab']
            self.tab_widget.setCurrentWidget(tab)
            return

        # Fetch full instance data (list_instances_by_group only returns summary)
        full_instance = self.instance_manager.get_instance(instance_id)
        if not full_instance:
            QMessageBox.warning(self, "Error", "Connection not found")
            return

        # Create executor
        exec_config = self.instance_manager.get_executor_config(instance_id)
        try:
            executor = create_executor(exec_config)
        except Exception as e:
            QMessageBox.critical(self, "Connection Error", f"Failed to connect:\n{e}")
            return

        # Create connection tab
        tab = self._create_connection_tab(full_instance, executor)

        # Store connection info
        self.open_connections[instance_id] = {
            'instance': full_instance,
            'executor': executor,
            'tab': tab,
        }

        # Add and switch to tab
        index = self.tab_widget.addTab(tab, full_instance['name'])
        self.tab_widget.tabBar().setTabData(index, theme.environment(full_instance))
        self.tab_widget.setCurrentWidget(tab)

        # Refresh tree to show connected status
        self._refresh_connection_tree()

    def _create_connection_tab(self, instance, executor) -> QWidget:
        """Create the tabbed interface for a connection."""
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.addWidget(EnvironmentBanner(instance))

        # Feature tabs
        feature_tabs = PageTabs()
        layout.addWidget(feature_tabs)

        instance_id = instance['id']

        # Overview tab
        overview_tab = self._create_overview_tab(instance)
        feature_tabs.add_page(overview_tab, icons.icon('server'), "Overview")

        # Logs tab
        logs_tab, container.stop_follow, show_errors = self._create_logs_tab(instance, executor)
        feature_tabs.add_page(logs_tab, icons.icon('logs'), "Logs")

        # Database tab
        db_tab = self._create_database_tab(instance)
        feature_tabs.add_page(db_tab, icons.icon('database'), "Database")

        # Backup tab
        backup_tab = self._create_backup_tab(instance)
        feature_tabs.add_page(self._scrollable(backup_tab), icons.icon('backup'), "Backup")

        # Restore tab (if allowed)
        container.refresh_restore_list = lambda: None
        container.select_restore_file = lambda path: None
        container.instance = instance
        if instance.get('allow_restore'):
            restore_tab = self._create_restore_tab(instance)
            container.refresh_restore_list = restore_tab.refresh
            container.select_restore_file = restore_tab.select_file
            feature_tabs.add_page(self._scrollable(restore_tab), icons.icon('restore'), "Restore")

        # Backup & Restore tab
        br_tab = self._create_backup_restore_tab(instance)
        feature_tabs.add_page(self._scrollable(br_tab), icons.icon('sync'), "Backup && Restore")

        # History tab
        history_tab, container.refresh_history = self._create_history_tab(instance)
        feature_tabs.add_page(history_tab, icons.icon('history'), "History")

        # Docker Export tab
        docker_tab = self._create_docker_export_tab(instance)
        feature_tabs.add_page(self._scrollable(docker_tab), icons.icon('docker'), "Docker Export")

        def refresh_pages():
            for page in (overview_tab, backup_tab, br_tab, docker_tab):
                page.refresh()

        container.refresh_pages = refresh_pages

        def show_page(name):
            for index in range(feature_tabs.count()):
                if feature_tabs.tabText(index) == name:
                    feature_tabs.setCurrentIndex(index)

        container.show_page = show_page

        def open_from_overview(name):
            show_page(name)
            if name == 'Logs':
                show_errors()

        overview_tab.open_requested.connect(open_from_overview)
        container.overview = overview_tab

        return container

    @staticmethod
    def _scrollable(page) -> QScrollArea:
        """Let a page scroll when the window is too short to show all of it."""
        page.setObjectName("page")
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(page)
        return area

    # =========================================================================
    # Overview Tab
    # =========================================================================

    def _create_overview_tab(self, instance) -> OverviewPage:
        """Create the tab that shows how the server and Odoo are doing."""
        def read_status():
            bench = OdooBench(conn_manager=self.instance_manager)
            try:
                return get_server_status(bench, get_backup_config(instance), instance)
            finally:
                bench.cleanup()

        def load_backups():
            overview = get_backup_overview(
                self.instance_manager.list_instances(), self.instance_manager.get_backup_history(),
                self.backup_directory,
            )
            try:
                free = shutil.disk_usage(self.backup_directory).free
            except OSError:
                free = None  # The directory is created by the first backup
            return (
                overview.by_instance.get(instance['id'], BackupStatus()), not overview.error,
                self.backup_warning_days, free,
            )

        page = OverviewPage(
            instance, read_status, load_backups, lambda status: self._record_readings(instance, status)
        )
        page.neutralize_requested.connect(lambda database: self._neutralize(instance, database))
        page.stuck_requested.connect(lambda: self._show_stuck_work(instance))
        return page

    def _show_stuck_work(self, instance):
        """List the emails and queue jobs that failed or are waiting."""
        def load():
            bench = OdooBench(conn_manager=self.instance_manager)
            try:
                return get_stuck_work(bench, get_backup_config(instance))
            finally:
                bench.cleanup()

        StuckWorkDialog(instance['name'], load, self).show()

    def _find_neutralize_problem(self, instance) -> str:
        """Get the reason why the database of a connection must not be neutralized, or an empty text.

        instance is the connection as it was opened. It could have been edited since.
        """
        manager = self.instance_manager
        current = manager.get_instance(instance['id'])
        if not current or not is_same_database(current, instance):
            return "This connection was changed. Close its tab and open it again first."
        if theme.environment(current) not in TEST_ENVIRONMENTS:
            return "This connection is not marked as a test copy, so its database is not changed."
        if not current.get('allow_restore'):
            return "This connection does not allow restores, so its database is not changed."
        for listed in manager.list_instances():
            other = manager.get_instance(listed['id'])
            if other and is_same_database(other, current):
                if theme.environment(other) == 'production':
                    return f"{other['name']} is a production connection and uses the same database."
                if self.running_operations.get(other['id']):
                    return f"{self.running_operations[other['id']][0]} is still running for {other['name']}."
        return ""

    def _neutralize(self, instance, database):
        """Neutralize the database of a test connection, after asking.

        database is what the overview read from it.
        """
        problem = self._find_neutralize_problem(instance)
        if problem:
            QMessageBox.warning(self, "Cannot Neutralize", problem)
            return

        users = database.get('users')
        lines = [
            f"Connection: {instance['name']}", f"Database: {database_text(instance)}",
            *([f"Users active in the last 24 hours: {users['lately']}"] if users else []),
            "", "Will be switched off:",
            *(f"  • {text}" for text, _ in list_live(database['live'])),
            "", "This also:",
            "  • deletes emails that are waiting or failed",
            *(["  • cancels queue jobs that have not finished"] if database.get('queue') else []),
            "  • removes API keys and saved passwords for outside services",
            "  • adds [TEST] to the company names",
            "  • makes the Enterprise license code invalid",
            "", "It cannot be undone. Odoo should be restarted afterwards.", "", "Do you want to continue?",
        ]
        reply = QMessageBox.warning(
            self, "Confirm Neutralize", "\n".join(lines),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        # The dialog can stay open for long
        problem = self._find_neutralize_problem(instance)
        if problem:
            QMessageBox.warning(self, "Cannot Neutralize", problem)
            return

        label = "Neutralize"
        instance_id = instance['id']
        self.running_operations.setdefault(instance_id, []).append(label)

        def update_page(is_running):
            if instance_id in self.open_connections:
                self.open_connections[instance_id]['tab'].overview.set_neutralizing(is_running)
            self.dashboard.schedule_refresh()

        def work():
            """Neutralize and return the error message, if any."""
            log_lines, errors = [], []

            def log(message, level="info"):
                log_lines.append(str(message))
                if level == "error":
                    errors.append(str(message))

            bench = OdooBench(conn_manager=self.instance_manager, log_callback=log)
            try:
                is_done = bench.neutralize_database(get_backup_config(instance))
            except Exception as e:
                is_done = False
                log(f"Error: {e}", "error")
            finally:
                bench.cleanup()
            self.instance_manager.save_operation_log(
                instance_id, 'neutralize', 'success' if is_done else 'failed', '\n'.join(log_lines)
            )
            return "" if is_done else '\n'.join(errors) or "Unknown error"

        def finish(failure, error):
            self.running_operations[instance_id].remove(label)
            update_page(False)
            if instance_id in self.open_connections:
                self.open_connections[instance_id]['tab'].refresh_history()
            if failure or error:
                QMessageBox.critical(self, f"{label} Failed", failure or error)
            else:
                self._notify(
                    f"{label} Complete", f"{instance['name']} is neutralized. Restart its Odoo if it is running.",
                    show_files=False,
                )

        update_page(True)
        # Belongs to the window, because closing the tab does not stop it
        run_in_background(self, work, finish)

    def _record_readings(self, instance, status) -> list:
        """Save the sizes of today and return the trends as (name, Trend)."""
        today = date.today()
        sizes = []  # Name, source, used, total
        if 'size' in status.database:
            sizes.append(("Database", get_database_source(instance), status.database['size']['bytes'], None))
        for health, host, name in (
            (status.health, '' if instance.get('is_local') else instance.get('host'), "Disk"),
            (status.database_server, instance.get('pg_ssh_host'), "Database server disk"),
        ):
            for disk in health.disks if health else []:
                if 'system' in disk.uses or 'files' in disk.uses:
                    source = f"disk {(host or '').strip().lower()}:{disk.mount}"
                    # Counting reserved space as used, because Odoo cannot use it
                    sizes.append((f"{name} {disk.mount}", source, disk.total - disk.free, disk.total))

        trends = []
        for name, source, used, total in sizes:
            self.instance_manager.save_reading(source, today, used, total)
            trends.append((name, get_trend(self.instance_manager.get_readings(source, today - timedelta(days=90)))))
        return trends

    # =========================================================================
    # Logs Tab
    # =========================================================================

    def _create_logs_tab(self, instance, executor) -> tuple:
        """Create the logs tab. Returns the tab, a function that stops following and one that shows the errors."""
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # Toolbar
        toolbar = QHBoxLayout()

        toolbar.addWidget(QLabel("Log Path:"))
        log_path_edit = QLineEdit()
        log_path_edit.setText(instance.get('log_path') or '')
        toolbar.addWidget(log_path_edit)

        toolbar.addWidget(QLabel("Lines:"))
        lines_combo = QComboBox()
        lines_combo.addItems(['100', '500', '1000', '5000', 'All'])
        lines_combo.setCurrentIndex(0)
        toolbar.addWidget(lines_combo)

        load_btn = QPushButton("Load")
        icons.set_icon(load_btn, 'backup')
        toolbar.addWidget(load_btn)

        follow_check = QCheckBox("Follow")
        toolbar.addWidget(follow_check)

        toolbar.addStretch()
        layout.addLayout(toolbar)

        # Log viewer
        log_viewer = LogViewer()
        layout.addWidget(log_viewer)

        # Connect load button
        def load_logs():
            path = log_path_edit.text()
            lines = lines_combo.currentText()
            limit = None if lines == 'All' else int(lines)

            try:
                if instance.get('is_local'):
                    # Local file
                    with open(path, 'r') as f:
                        all_lines = f.readlines()
                        if limit:
                            all_lines = all_lines[-limit:]
                        log_viewer.set_lines([l.rstrip() for l in all_lines])
                else:
                    # Remote via SSH
                    cmd = f"tail -n {limit or 10000} '{path}'"
                    stdout, stderr, code = executor.run_command(cmd)
                    if code != 0:
                        raise Exception(stderr or f"Command failed with code {code}")
                    log_viewer.set_lines(stdout.split('\n'))

                self.statusbar.showMessage(f"Loaded {log_viewer._all_lines.__len__()} lines")

            except Exception as e:
                QMessageBox.warning(self, "Error", f"Failed to load logs: {e}")

        load_btn.clicked.connect(load_logs)

        # Follow. A background thread queues lines and the timer displays them.
        lines_queue = queue.SimpleQueue()
        follow_timer = QTimer(tab)
        follow_timer.setInterval(200)

        def show_new_lines():
            new_lines = []
            ended = False
            while not lines_queue.empty():
                line = lines_queue.get()
                if line is None:
                    ended = True
                else:
                    new_lines.append(line)
            if new_lines:
                log_viewer.append_lines(new_lines)
            if ended:
                follow_check.setChecked(False)
                self.statusbar.showMessage("Stopped following the log")

        def toggle_follow(enabled):
            nonlocal lines_queue
            if enabled and not log_path_edit.text().strip():
                QMessageBox.warning(self, "Error", "Please enter a log path first")
                follow_check.setChecked(False)
                return

            if enabled:
                log_viewer.set_lines([])
                # A new queue, so that a previous follow cannot add to this one
                lines_queue = new_queue = queue.SimpleQueue()
                lines = lines_combo.currentText()
                try:
                    executor.tail_file_follow(
                        log_path_edit.text().strip(),
                        new_queue.put,
                        lines=10000 if lines == 'All' else int(lines),
                        on_end=lambda: new_queue.put(None),
                    )
                except Exception as e:
                    QMessageBox.warning(self, "Error", f"Failed to follow log: {e}")
                    follow_check.setChecked(False)
                    return
                follow_timer.start()
                self.statusbar.showMessage("Following the log")
            else:
                follow_timer.stop()
                executor.stop_tail()
                self.statusbar.showMessage("Stopped following the log")

            for widget in (load_btn, log_path_edit, lines_combo):
                widget.setEnabled(not enabled)

        follow_timer.timeout.connect(show_new_lines)
        follow_check.toggled.connect(toggle_follow)

        def show_errors():
            if not follow_check.isChecked():
                lines_combo.setCurrentText('5000')
                log_viewer.level_combo.setCurrentText('ERROR')
                load_logs()

        return tab, lambda: follow_check.setChecked(False), show_errors

    # =========================================================================
    # Database Tab
    # =========================================================================

    def _create_database_tab(self, instance) -> DatabasePage:
        """Create the database tab."""
        def run_tool(task):
            bench = OdooBench(conn_manager=self.instance_manager)
            try:
                return task(bench, get_backup_config(instance))
            finally:
                bench.cleanup()

        def load_instances():
            manager = self.instance_manager
            return [manager.get_instance(i['id']) for i in manager.list_instances()]

        return DatabasePage(instance, run_tool, load_instances)

    # =========================================================================
    # Backup Tab
    # =========================================================================

    def _create_backup_tab(self, instance) -> BackupPage:
        """Create the backup tab."""
        source = get_backup_config(instance)

        def load_status():
            overview = self._load_dashboard()[1]
            return None if overview.error else overview.by_instance.get(instance['id'])

        page = BackupPage(source, self.backup_directory, load_status)

        def start_backup(options):
            config = {**source, **options}
            self._run_operation(
                'backup', "Backup", [instance['id']], page.progress, page.start_btn,
                lambda **callbacks: OdooBench(conn_manager=self.instance_manager, **callbacks),
                lambda bench: bench.backup(config),
                lambda path: f"{instance['name']} was saved to:\n{path}",
            )

        page.start_requested.connect(start_backup)
        page.refresh()
        return page

    def _run_operation(self, operation_type, label, instance_ids, progress, start_btn,
                       create_tool, run, describe, backup_file=None):
        """Run a long operation in the background, then record and show the result.

        Args:
            operation_type: Type to record in the history
            label: Name to show to the user, e.g. "Backup"
            instance_ids: Connections whose history should list the operation
            progress: ProgressWidget to update
            start_btn: Button to disable while running
            create_tool: Called with progress_callback and log_callback. Returns an
                object with cancel() and cleanup() methods.
            run: Called with that object in the background. Returns the path of the
                file it created, if any.
            describe: Called with that path. Returns the success message.
            backup_file: File to record in the history if run returns none
        """
        log_lines = []

        def log(message, level="info"):
            log_lines.append(str(message))
            progress.add_log(str(message), level)

        try:
            tool = create_tool(progress_callback=progress.set_progress, log_callback=log)
        except Exception as e:
            QMessageBox.critical(self, f"{label} Failed", str(e))
            return

        start_btn.setEnabled(False)
        for instance_id in instance_ids:
            self.running_operations.setdefault(instance_id, []).append(label)
        progress.start()
        progress.cancelled.connect(tool.cancel)
        signals = WorkerSignals(self)

        def work():
            started = time.monotonic()
            path = None
            try:
                path = run(tool)
                status, message = 'success', describe(path)
                log(message, "success")
            except OperationCancelled as e:
                status, message = 'cancelled', str(e)
                log(message, "warning")
            except Exception as e:
                status, message = 'failed', str(e) or type(e).__name__
                log(f"Error: {message}", "error")
            finally:
                tool.cleanup()

            minutes, seconds = divmod(int(time.monotonic() - started), 60)
            log(f"Total time: {minutes}m {seconds}s")

            for instance_id in instance_ids:
                try:
                    self.instance_manager.save_operation_log(
                        instance_id, operation_type, status, '\n'.join(log_lines), path or backup_file
                    )
                except Exception as e:
                    log(f"Could not save to history: {e}", "warning")

            # Widgets and dialogs may only be used on the main thread
            signals.finished.emit(status, message)

        def finish(status, message):
            progress.cancelled.disconnect()
            start_btn.setEnabled(True)
            signals.deleteLater()
            for instance_id in instance_ids:
                self.running_operations[instance_id].remove(label)
                if instance_id in self.open_connections:
                    self.open_connections[instance_id]['tab'].refresh_history()
            self._refresh_backup_lists()

            if status == 'success':
                progress.set_progress(100)
                progress.finish(f"{label} complete")
                self._notify(f"{label} Complete", message, show_files=operation_type != 'restore')
            elif status == 'cancelled':
                progress.finish(f"{label} cancelled")
                QMessageBox.warning(self, f"{label} Cancelled", message)
            else:
                progress.finish(f"{label} failed")
                QMessageBox.critical(self, f"{label} Failed", message)

        signals.finished.connect(finish)
        threading.Thread(target=work, daemon=True).start()

    # =========================================================================
    # Restore Tab
    # =========================================================================

    def _create_restore_tab(self, instance) -> RestorePage:
        """Create the restore tab."""
        target = get_backup_config(instance)
        page = RestorePage(target, self._load_backup_files)

        def start_restore(f, options):
            config = {**target, **options}
            backup_file = f.backup.path
            source = f"Backup: {f.title}, {format_age(f.backup.created).lower()}\nFile: {os.path.basename(backup_file)}"
            if not self._confirm_overwrite(instance, source, config):
                return

            def run(bench):
                bench.restore(config, backup_file)

            self._run_operation(
                'restore', "Restore", [instance['id']], page.progress, page.start_btn,
                lambda **callbacks: OdooBench(conn_manager=self.instance_manager, **callbacks),
                run,
                lambda _: f"The backup was restored to {instance['name']}.",
                backup_file=backup_file,
            )

        page.start_requested.connect(start_restore)
        page.refresh()
        return page

    def _confirm_overwrite(self, dest, source_text, dest_config) -> bool:
        """Ask before a restore overwrites the destination. Defaults to No."""
        lines = [
            source_text,
            f"Destination: {dest['name']}",
            "",
            "This will PERMANENTLY DELETE and replace:",
        ]
        if not dest_config['filestore_only']:
            lines.append(f"  • Database: {dest_config['db_name']} @ {dest_config['db_host']}")
        if not dest_config['db_only'] and dest_config['filestore_path']:
            lines.append(f"  • Filestore of {dest_config['db_name']} in {dest_config['filestore_path']}")
        if not dest_config['filestore_only']:
            lines.append("")
            if dest_config['neutralize']:
                lines.append("The restored database will be neutralized.")
            else:
                lines.append(
                    "WARNING: Neutralize is OFF. Emails, scheduled actions and "
                    "payments will be live in the restored database."
                )
        lines += ["", "Do you want to continue?"]

        reply = QMessageBox.warning(
            self, "Confirm Restore", "\n".join(lines),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    # =========================================================================
    # Backup & Restore Tab
    # =========================================================================

    def _create_backup_restore_tab(self, instance) -> BackupRestorePage:
        """Create the backup & restore tab."""
        def load():
            manager = self.instance_manager
            allowed = [i['id'] for i in manager.list_instances() if i.get('allow_restore')]
            return self.backup_directory, [manager.get_instance(instance_id) for instance_id in allowed]

        page = BackupRestorePage(instance, load)

        def start_backup_restore(dest_id, options):
            dest = self.instance_manager.get_instance(dest_id)
            source_config = {**get_backup_config(instance), **options, 'backup_dir': self.backup_directory}
            dest_config = {**get_backup_config(dest), **options}

            source = f"Source: {instance['name']} ({instance.get('db_name')} @ {instance.get('db_host')})"
            if not self._confirm_overwrite(dest, source, dest_config):
                return

            # The destination was overwritten, so its history should show this too
            self._run_operation(
                'backup_restore', "Backup & Restore", [instance['id'], dest['id']], page.progress, page.start_btn,
                lambda **callbacks: OdooBench(conn_manager=self.instance_manager, **callbacks),
                lambda bench: bench.backup_and_restore(source_config, dest_config),
                lambda path: f"{instance['name']} was restored to {dest['name']}.\n\nBackup saved to:\n{path}",
            )

        page.start_requested.connect(start_backup_restore)
        page.refresh()
        return page

    # =========================================================================
    # History Tab
    # =========================================================================

    def _create_history_tab(self, instance) -> tuple:
        """Create the history tab. Returns the tab and a function that reloads it."""
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # Header
        header = QHBoxLayout()
        history_label = QLabel("Operation History")
        history_label.setProperty('kind', 'heading')
        header.addWidget(history_label)
        header.addStretch()
        refresh_btn = QPushButton("Refresh")
        icons.set_icon(refresh_btn, 'refresh')
        header.addWidget(refresh_btn)
        layout.addLayout(header)

        # Operations table
        ops_table = QTableWidget()
        ops_table.setColumnCount(4)
        ops_table.setHorizontalHeaderLabels(['Date', 'Operation', 'Status', 'Backup File'])
        ops_table.horizontalHeader().setStretchLastSection(True)
        for column in range(3):
            ops_table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        theme.style_table(ops_table)
        ops_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        ops_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(ops_table)

        # Log detail
        log_group = QGroupBox("Operation Log")
        log_layout = QVBoxLayout(log_group)
        log_text = QTextEdit()
        log_text.setReadOnly(True)
        log_text.setProperty('kind', 'log')
        log_layout.addWidget(log_text)
        layout.addWidget(log_group)

        # Store logs data
        logs_data = {}

        def refresh_history():
            ops_table.setRowCount(0)
            logs_data.clear()

            logs = self.instance_manager.get_operation_logs(instance_id=instance['id'], limit=50)
            ops_table.setRowCount(len(logs))

            for row, log in enumerate(logs):
                logs_data[row] = log

                completed = log.get('completed_at', '')
                if completed:
                    try:
                        # SQLite stores UTC
                        dt = datetime.fromisoformat(completed).replace(tzinfo=timezone.utc)
                        date_str = dt.astimezone().strftime('%Y-%m-%d %H:%M:%S')
                    except ValueError:
                        date_str = completed
                else:
                    date_str = 'Unknown'

                ops_table.setItem(row, 0, QTableWidgetItem(date_str))
                ops_table.setItem(row, 1, QTableWidgetItem(log.get('operation_type', '').replace('_', ' ').title()))

                status = log.get('status', '')
                status_item = QTableWidgetItem('✓ ' + status.title() if status == 'success' else '✗ ' + status.title())
                ops_table.setItem(row, 2, status_item)

                backup_file = log.get('backup_file', '')
                if backup_file:
                    backup_file = os.path.basename(backup_file)
                ops_table.setItem(row, 3, QTableWidgetItem(backup_file))

        def on_select(selected, deselected):
            indexes = ops_table.selectionModel().selectedRows()
            if indexes:
                row = indexes[0].row()
                log = logs_data.get(row)
                if log:
                    log_text.setPlainText(log.get('log_text') or 'No log content available')

        refresh_btn.clicked.connect(refresh_history)
        ops_table.selectionModel().selectionChanged.connect(on_select)

        # Initial load
        refresh_history()

        return tab, refresh_history

    # =========================================================================
    # Docker Export Tab
    # =========================================================================

    def _create_docker_export_tab(self, instance) -> DockerExportPage:
        """Create the Docker Export tab."""
        page = DockerExportPage(instance, self.instance_manager, lambda: self.backup_directory)

        def start_export(profile):
            source_config = {
                **get_backup_config(instance),
                'is_local': instance.get('is_local', False),
                'host': instance.get('host'),
                'ssh_port': instance.get('ssh_port', 22),
                'ssh_username': instance.get('ssh_username'),
                'ssh_password': instance.get('ssh_password'),
                'ssh_key_path': instance.get('ssh_key_path'),
            }

            def create_exporter(**callbacks):
                from ..docker.exporter import DockerExporter
                return DockerExporter(conn_manager=self.instance_manager, **callbacks)

            self._run_operation(
                'docker_export', "Docker Export", [instance['id']], page.progress, page.start_btn,
                create_exporter,
                lambda exporter: exporter.export(source_config, profile),
                lambda path: f"{instance['name']} was exported to:\n{path}",
            )

        page.start_requested.connect(start_export)
        page.refresh()
        return page

    # =========================================================================
    # Settings & Theme
    # =========================================================================

    def _show_settings(self):
        """Show settings dialog."""
        settings = {
            'backup_directory': self.backup_directory,
            'font_size': self.font_size,
            'theme': self.theme,
            'backup_warning_days': self.backup_warning_days,
            'check_updates': self.check_updates,
        }
        dialog = SettingsDialog(self, settings)
        if dialog.exec():
            new_settings = dialog.get_settings()
            self.backup_directory = new_settings['backup_directory']
            self.font_size = new_settings['font_size']
            self.theme = new_settings['theme']
            self.backup_warning_days = new_settings['backup_warning_days']
            self.check_updates = new_settings['check_updates']
            self._save_settings()
            self._apply_theme()
            self._refresh_backup_lists()

    def _apply_theme(self):
        """Apply the theme and font size."""
        theme.apply(self.theme, self.font_size)
        for viewer in self.findChildren(LogViewer):
            viewer.refresh_colors()
        self.conn_tree.doItemsLayout()

    def _show_about(self):
        """Show about dialog."""
        dialog = AboutDialog(self)
        dialog.exec()

    def check_for_updates(self, asked: bool = False):
        """Look for a new version in the background. If the user did not ask, only a new version is shown."""
        self.update_action.setEnabled(False)

        def report(has_update, latest):
            try:
                self.update_checked.emit(has_update, latest or "", asked)
            except RuntimeError:
                pass  # The window was closed

        version.check_for_updates(report)

    def _upgrade(self, latest: str):
        """Install a new version and start OdooBench again."""
        def get_running():
            return next((labels[0] for labels in self.running_operations.values() if labels), "")

        dialog = UpgradeDialog(latest, get_running, self)
        if not dialog.exec():
            return
        # The new window reads these when it starts, which can be before this one is closed
        self._save_state()
        self._save_settings()
        self.settings.sync()
        if not dialog.upgrades_after_exit:
            try:
                upgrade.start_again()
            except OSError as e:
                QMessageBox.warning(
                    self, "Upgrade Complete",
                    f"Version {latest} is installed, but OdooBench could not start again: {e}\n\n"
                    "Close OdooBench and start it yourself.",
                )
                return
        self.close()
        QApplication.quit()

    def _on_update_checked(self, has_update: bool, latest: str, asked: bool):
        """Show the result of the check for a new version."""
        self.update_action.setEnabled(True)
        if has_update:
            message = f"You have version {__version__}."
            command = version.get_upgrade_command()
            mark = ('backup', 'accent_text')
            if upgrade.get_upgrade_arguments():
                self.toasts.show(
                    f"OdooBench {latest} is available", f"{message} OdooBench starts again after the upgrade.",
                    "Upgrade Now", lambda: self._upgrade(latest), 'backup', mark,
                )
            elif command:
                self.toasts.show(
                    f"OdooBench {latest} is available", f"{message} To upgrade, close OdooBench and run:\n{command}",
                    "Copy Command", lambda: QApplication.clipboard().setText(command), 'copy', mark,
                )
            else:
                message += f" This copy runs from {version.get_source_directory()}, so pip cannot upgrade it."
                self.toasts.show(f"OdooBench {latest} is available", message, mark=mark)
        elif asked and latest:
            self.toasts.show("OdooBench is up to date", f"You have version {__version__}.")
        elif asked:
            QMessageBox.warning(
                self, "Check for Updates",
                "The newest version could not be read from pypi.org. Check your internet connection and try again.",
            )

    def _show_sync_dialog(self):
        """Show the order sync dialog."""
        dialog = SyncDialog(self, self.instance_manager)
        dialog.exec()

    # =========================================================================
    # Import/Export
    # =========================================================================

    def export_connections(self):
        """Export connections to JSON file."""
        filepath, _ = QFileDialog.getSaveFileName(
            self, "Export Connections",
            os.path.expanduser("~/odoobench_connections.json"),
            "JSON Files (*.json)"
        )
        if filepath:
            try:
                data = self.instance_manager.export_instances()
                with open(filepath, 'w', encoding='utf-8') as f:
                    f.write(data)
                QMessageBox.information(
                    self, "Export Complete",
                    f"Connections exported to:\n{filepath}\n\nPasswords are not included."
                )
            except Exception as e:
                QMessageBox.critical(self, "Export Failed", str(e))

    def import_connections(self):
        """Import connections from JSON file."""
        filepath, _ = QFileDialog.getOpenFileName(
            self, "Import Connections",
            os.path.expanduser("~"),
            "JSON Files (*.json)"
        )
        if filepath:
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    data = f.read()
                success, errors, messages = self.instance_manager.import_instances(data)
                self._refresh_connection_tree()
                text = f"Imported: {success}\nNot imported: {errors}\n\n" + '\n'.join(messages[:10])
                if len(messages) > 10:
                    text += f"\n... and {len(messages) - 10} more"
                if success:
                    text += "\n\nPasswords are not included in exports. Edit each connection to add them."
                    QMessageBox.information(self, "Import Complete", text)
                else:
                    QMessageBox.warning(self, "Nothing Imported", text)
            except Exception as e:
                QMessageBox.critical(self, "Import Failed", str(e))

    # =========================================================================
    # State Persistence
    # =========================================================================

    def _restore_state(self):
        """Restore window state from settings."""
        geometry = self.settings.value('geometry')
        if geometry:
            self.restoreGeometry(geometry)

        state = self.settings.value('windowState')
        if state:
            self.restoreState(state)

        splitter_state = self.settings.value('splitterState')
        if splitter_state:
            self.splitter.restoreState(splitter_state)

    def _save_state(self):
        """Save window state to settings."""
        self.settings.setValue('geometry', self.saveGeometry())
        self.settings.setValue('windowState', self.saveState())
        self.settings.setValue('splitterState', self.splitter.saveState())
        self.settings.setValue('collapsedGroups', sorted(self.collapsed_groups))

        # Save open connections
        open_ids = list(self.open_connections.keys())
        self.settings.setValue('openConnections', open_ids)

    def _restore_open_connections(self):
        """Restore previously open connections."""
        open_ids = self.settings.value('openConnections', [])
        if not open_ids:
            return

        for instance_id in open_ids:
            try:
                instance = self.instance_manager.get_instance(instance_id)
                if instance:
                    self._connect_instance(instance)
            except Exception as e:
                print(f"Failed to restore connection {instance_id}: {e}")
        self.tab_widget.setCurrentWidget(self.dashboard)

    def closeEvent(self, event: QCloseEvent):
        """Handle window close."""
        self._save_state()
        self._save_settings()
        for conn_info in self.open_connections.values():
            conn_info['tab'].stop_follow()
        event.accept()


def _prepare_windows():
    """Make Windows show the application's own icon, and no console windows for the tools it runs."""
    import ctypes
    import subprocess

    # Otherwise the taskbar shows the icon of Python
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OdooBench.OdooBench")

    popen_init = subprocess.Popen.__init__

    def init_without_window(self, *args, **kwargs):
        kwargs['creationflags'] = kwargs.get('creationflags', 0) | subprocess.CREATE_NO_WINDOW
        popen_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = init_without_window


def launch():
    """Launch the Qt GUI."""
    import sys
    app = QApplication(sys.argv)
    app.setApplicationName("OdooBench")
    app.setOrganizationName("OdooBench")
    app.setDesktopFileName("odoobench")  # The launcher, where Linux desktops look up the icon
    app.setWindowIcon(QIcon(str(RESOURCES / "app-icon.png")))
    if sys.platform == 'win32':
        _prepare_windows()

    window = MainWindow()
    window.show()
    if window.check_updates:
        QTimer.singleShot(1500, window.check_for_updates)

    sys.exit(app.exec())
