"""Works out when each connection was last backed up.

Looks at the files in the backup directory, not only at the history, so backups
made by other tools or copied from another computer count too, and deleted ones
do not.
"""

import json
import os
import re
import tarfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .backup_restore import is_docker_export, list_backup_files

_AUTOMATIC_NAME = re.compile(r'backup_(.+)_(\d{8}_\d{6})(?:_docker)?\.(tar\.gz|tgz|zip)', re.IGNORECASE)
_TIMESTAMP_FORMAT = '%Y%m%d_%H%M%S'

# Contents by (path, size, modification time), because files rarely change
_metadata_cache: Dict[tuple, dict] = {}


@dataclass
class Backup:
    """A backup file."""
    path: str
    size: int
    created: datetime
    db_name: Optional[str]  # In upper case, None if unknown
    contents: Optional[str]  # 'full', 'database', 'filestore', 'docker', or None if unknown
    odoo_version: Optional[str] = None


@dataclass
class BackupFile:
    """A file in the backup directory, for showing to the user."""
    backup: Backup
    title: str  # Database name, or the file name if the user chose it
    database: Optional[str]
    instance_ids: List[int]  # Connections whose database it can come from


@dataclass
class BackupStatus:
    """The backups of one connection."""
    last: Optional[Backup] = None  # Newest one that is not known to be partial
    last_partial: Optional[Backup] = None  # Newest partial one, if newer than last
    failed: Optional[datetime] = None  # Newest failed attempt, if newer than both

    def is_old(self, days: int, now: datetime = None) -> bool:
        """Tell whether there is no complete backup from the last days."""
        return self.last is None or (now or datetime.now()) - self.last.created > timedelta(days=days)


@dataclass
class BackupOverview:
    """The backups of all connections."""
    by_instance: Dict[int, BackupStatus] = field(default_factory=dict)
    error: Optional[str] = None  # Why the backup directory could not be read


def get_backup_overview(instances: List[Dict[str, Any]], history: List[Dict[str, Any]],
                        directory: str) -> BackupOverview:
    """Find the last backups of connections.

    Args:
        instances: Connections with id, db_host, db_port and db_name
        history: Entries from OdooInstanceManager.get_backup_history()
        directory: Backup directory
    """
    overview = BackupOverview()
    try:
        files = list_backup_files(directory)
    except FileNotFoundError:
        files = []
    except OSError as e:
        overview.error = e.strerror or str(e)
        files = []

    databases = {instance['id']: _database(instance) for instance in instances}
    known_source = _get_known_sources(databases, history)

    paths = {os.path.abspath(f['path']): f for f in files if not f['is_docker_export']}
    for path in known_source:  # Backups may have been saved to other directories
        if path not in paths:
            try:
                stat = os.stat(path)
            except OSError:
                continue  # Deleted, or on a disk that is not connected
            paths[path] = {'size': stat.st_size, 'modified': datetime.fromtimestamp(stat.st_mtime)}
    backups = [_read_backup(path, f['size'], f['modified']) for path, f in paths.items()]

    for instance in instances:
        own = [b for b in backups if instance['id'] in _find_instances(b, databases, known_source)]
        status = overview.by_instance[instance['id']] = BackupStatus()
        own.sort(key=lambda backup: backup.created, reverse=True)
        status.last = next((b for b in own if b.contents in ('full', None)), None)
        if own and own[0] is not status.last:
            status.last_partial = own[0]

        failures = [
            _local_time(entry['completed_at']) for entry in history
            if entry['instance_id'] == instance['id'] and entry['operation_type'] == 'backup'
            and entry['status'] == 'failed' and entry['completed_at']
        ]
        if failures and (not own or max(failures) > own[0].created):
            status.failed = max(failures)
    return overview


def list_backups(directory: str, instances: List[Dict[str, Any]],
                 history: List[Dict[str, Any]]) -> List[BackupFile]:
    """Describe all files in the backup directory, newest first.

    Raises OSError if the directory cannot be read.
    """
    files = _describe_files(list_backup_files(directory), instances, history)
    files.sort(key=lambda f: f.backup.created, reverse=True)
    return files


def describe_backup(path: str, instances: List[Dict[str, Any]], history: List[Dict[str, Any]]) -> BackupFile:
    """Describe a file from any directory. Raises OSError if it cannot be read."""
    stat = os.stat(path)
    return _describe_files([{
        'path': path, 'size': stat.st_size, 'modified': datetime.fromtimestamp(stat.st_mtime),
        'is_docker_export': is_docker_export(path),
    }], instances, history)[0]


def _describe_files(files: List[dict], instances: List[Dict[str, Any]],
                    history: List[Dict[str, Any]]) -> List[BackupFile]:
    """Describe files as returned by list_backup_files()."""
    databases = {instance['id']: _database(instance) for instance in instances}
    known_source = _get_known_sources(databases, history)
    result = []
    for f in files:
        backup = _read_backup(os.path.abspath(f['path']), f['size'], f['modified'])
        if f['is_docker_export']:
            backup.contents = 'docker'
        name = os.path.basename(backup.path)
        instance_ids = _find_instances(backup, databases, known_source)
        # Connections know how the name is really written, file names are in upper case
        database = next(
            (i['db_name'] for i in instances if i['id'] in instance_ids and i.get('db_name')), backup.db_name
        )
        title = re.sub(r'\.(tar\.gz|tgz|zip)$', '', name, flags=re.IGNORECASE)
        if _AUTOMATIC_NAME.fullmatch(name) and database:
            title = database
        result.append(BackupFile(backup, title, database, instance_ids))
    return result


def format_age(moment: datetime, now: datetime = None) -> str:
    """Describe how long ago something happened, like "3 days ago"."""
    seconds = ((now or datetime.now()) - moment).total_seconds()
    if seconds < 60:
        return "Just now"
    for unit, length, limit in (
        ("minute", 60, 60), ("hour", 3600, 24), ("day", 86400, 60), ("month", 30.44 * 86400, 12),
    ):
        count = int(seconds // length)
        if count < limit:
            return f"{count} {unit}{'' if count == 1 else 's'} ago"
    years = max(1, int(seconds // (365.25 * 86400)))
    return f"{years} year{'' if years == 1 else 's'} ago"


def _database(instance: dict) -> tuple:
    """Identify the database of a connection."""
    return (
        (instance.get('db_host') or 'localhost').lower(),
        instance.get('db_port') or 5432,
        (instance.get('db_name') or '').upper(),
    )


def _get_known_sources(databases: Dict[int, tuple], history: List[Dict[str, Any]]) -> Dict[str, tuple]:
    """Get the database that files came from, by path, as far as the history tells.

    Entries for "Backup & Restore" do not say whether the connection was the source
    or the overwritten destination.
    """
    known_source = {}
    for entry in history:
        if entry['operation_type'] == 'backup' and entry['status'] == 'success' and entry['backup_file']:
            if entry['instance_id'] in databases:
                known_source.setdefault(os.path.abspath(entry['backup_file']), databases[entry['instance_id']])
    return known_source


def _find_instances(backup: Backup, databases: Dict[int, tuple], known_source: Dict[str, tuple]) -> List[int]:
    """Find the connections to the database that a backup came from."""
    if backup.path in known_source:
        source = known_source[backup.path]
    else:
        # Without history, a file only tells the database name, not the server
        sources = {database for database in databases.values() if database[2] == backup.db_name}
        if len(sources) != 1:
            return []
        source = sources.pop()
    return [instance_id for instance_id, database in databases.items() if database == source]


def _local_time(text: str) -> datetime:
    """Convert a time from SQLite, which stores UTC."""
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def _read_backup(path: str, size: int, modified: datetime) -> Backup:
    """Find out what a backup file contains and when it was made."""
    match = _AUTOMATIC_NAME.fullmatch(os.path.basename(path))
    metadata = _read_metadata(path, size, modified)

    # The modification time comes last, because copying a file can change it
    created = modified
    for timestamp in (metadata.get('timestamp'), match and match.group(2)):
        try:
            created = datetime.strptime(timestamp, _TIMESTAMP_FORMAT)
            break
        except (TypeError, ValueError):
            pass

    contents = None
    if 'has_database' in metadata and 'has_filestore' in metadata:
        if metadata['has_database'] and metadata['has_filestore']:
            contents = 'full'
        else:
            contents = 'database' if metadata['has_database'] else 'filestore'

    db_name = metadata.get('db_name') or (match and match.group(1))
    version = metadata.get('odoo_version')
    return Backup(
        path, size, created, str(db_name).upper() if db_name else None, contents,
        str(version) if version and version != 'unknown' else None,
    )


def _read_metadata(path: str, size: int, modified: datetime) -> dict:
    """Read the metadata at the start of a backup made by OdooBench.

    Other backups may have it after the database, where reading it would mean
    unpacking many gigabytes. Those return nothing.
    """
    key = (path, size, modified)
    if key not in _metadata_cache:
        metadata = {}
        if path.lower().endswith(('.tar.gz', '.tgz')):
            try:
                with tarfile.open(path, 'r:gz') as tar:
                    member = tar.next()
                    if member and member.name == 'metadata.json' and member.size < 100_000:
                        metadata = json.load(tar.extractfile(member))
            except (OSError, EOFError, tarfile.TarError, ValueError):
                pass  # Damaged, unreadable or not a backup
        _metadata_cache[key] = metadata if isinstance(metadata, dict) else {}
    return _metadata_cache[key]
