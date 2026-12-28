"""Reads how a server and its Odoo database are doing.

Everything here only reads: the shell script changes nothing, and the database
session is read-only with short time limits. Each part can fail by itself, for
example because of missing permissions, and then says why.
"""

import json
import re
import shlex
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from .backup_restore import OdooBench

LOG_HOURS = 24
_LOG_BYTES = 20_000_000  # How much of the end of a log is searched
_SCRIPT_SECONDS = 30


@dataclass
class Disk:
    """A disk of a server, with the reasons why it matters."""
    mount: str
    total: int
    free: int
    uses: List[str] = field(default_factory=list)  # 'system', 'files', 'log', 'temporary'


@dataclass
class ServerHealth:
    """The state of a computer."""
    uptime: Optional[int] = None  # Seconds
    load: Optional[float] = None  # Average of the last 5 minutes
    cpus: Optional[int] = None
    memory_total: Optional[int] = None  # Bytes
    memory_available: Optional[int] = None
    disks: List[Disk] = field(default_factory=list)
    odoo_uptime: Optional[int] = None  # Seconds, None if no process was found or it is not certain which
    odoo_processes: Optional[int] = None  # None if processes of other users are hidden
    error: Optional[str] = None


@dataclass
class LogError:
    """An error in the Odoo log."""
    age: int  # Seconds
    message: str
    cause: str = ""  # Last line of the traceback


@dataclass
class LogStatus:
    """The errors in the Odoo log."""
    count: int = 0
    latest: List[LogError] = field(default_factory=list)  # Newest first
    covered: Optional[int] = None  # Seconds that the searched part covers, if less than LOG_HOURS
    error: Optional[str] = None


@dataclass
class ServerStatus:
    """Everything that was read about a connection."""
    health: ServerHealth
    log: LogStatus
    database_server: Optional[ServerHealth] = None  # If PostgreSQL has its own SSH server
    # Results by name, see _build_queries. Missing ones could not be read.
    database: Dict[str, Any] = field(default_factory=dict)
    sections: List[str] = field(default_factory=list)  # What the database should have results for
    database_error: Optional[str] = None
    is_odoo: bool = True


def get_server_status(tool: OdooBench, config: Dict[str, Any], instance: Dict[str, Any]) -> ServerStatus:
    """Read the state of a connection.

    Args:
        tool: Runs the commands
        config: From get_backup_config()
        instance: The connection
    """
    is_local = instance.get('is_local') or (
        instance.get('host') in (None, '', 'localhost', '127.0.0.1') and not instance.get('ssh_username')
    )
    ssh = None
    error = None
    if config.get('use_ssh'):
        try:
            ssh = tool._get_ssh_client(tool.conn_manager.get_ssh_connection(instance['id']), timeout=10)
        except Exception as e:
            error = f"SSH login failed: {e or type(e).__name__}"
    elif not is_local:
        error = "This needs an SSH login. Add one to the connection."

    try:
        if error:
            status = ServerStatus(ServerHealth(error=error), LogStatus(error=error))
        else:
            status = _read_server(tool, ssh, instance)
        if config.get('use_ssh') and ssh is None:
            status.database_error = error
        else:
            _read_database(tool, config, ssh, status)
    finally:
        if ssh:
            ssh.close()

    pg_ssh = tool._pg_ssh_connection(config)
    if pg_ssh and pg_ssh['host'] != instance.get('host'):
        try:
            ssh = tool._get_ssh_client(pg_ssh, timeout=10)
            try:
                status.database_server = _read_server(tool, ssh, {}).health
            finally:
                ssh.close()
        except Exception as e:
            status.database_server = ServerHealth(error=f"SSH login failed: {e or type(e).__name__}")
    return status


# ==================== Server ====================

_SERVER_SCRIPT = r'''
LC_ALL=C; export LC_ALL
[ -r /proc/meminfo ] || { echo "unsupported"; exit 0; }
echo "now $(date -u +%s)"
echo "uptime $(cut -d' ' -f1 /proc/uptime)"
echo "load $(cat /proc/loadavg)"
echo "cpus $(getconf _NPROCESSORS_ONLN 2>/dev/null || grep -c ^processor /proc/cpuinfo)"
grep -E '^(MemTotal|MemAvailable):' /proc/meminfo | sed 's/^/memory /'
disk() {
    # A path that does not exist yet is on the disk of its nearest parent
    path=$2
    while [ -n "$path" ] && [ ! -e "$path" ]; do
        case $path in */*) path=${path%/*} ;; *) path= ;; esac
    done
    echo "disk $1 $(df -PB1 "${path:-/}" 2>/dev/null | tail -n 1)"
}
disk system /
disk temporary /tmp
[ -n "$FILES" ] && disk files "$FILES"
[ -n "$LOG" ] && disk log "$LOG"
# Some servers hide the processes of other users
[ -n "$(ps -p 1 -o args= 2>/dev/null)" ] && echo "processes visible"
ps -eo etimes=,args= 2>/dev/null | grep -i '[o]doo\|[o]penerp' | cut -c1-2000 | sed 's/^/process /'
'''

# Prints "count N", "first TIME" and "error TIME<tab>MESSAGE<tab>CAUSE" for the last errors.
# Odoo writes its log in UTC.
_LOG_SCRIPT = r'''
LC_ALL=C; export LC_ALL
[ -e "$LOG" ] || { echo "problem The log file was not found: $LOG"; exit 0; }
[ -f "$LOG" ] || { echo "problem The log path is not a file: $LOG"; exit 0; }
[ -r "$LOG" ] || { echo "problem This login may not read the log file: $LOG"; exit 0; }
SINCE=$(date -u -d "@$(($(date -u +%s) - HOURS * 3600))" '+%Y-%m-%d %H:%M:%S'); export SINCE
{
    # The log of yesterday, if it was moved away since
    [ -f "$LOG.1" ] && [ -r "$LOG.1" ] && [ -n "$(find "$LOG.1" -mmin -$((HOURS * 60)))" ] && tail -c "$BYTES" "$LOG.1"
    tail -c "$BYTES" "$LOG"
} | awk '
    function finish() {
        if (stamp != "") { count++; errors[count] = stamp "\t" substr(message, 1, 400) "\t" substr(cause, 1, 400) }
        stamp = ""
    }
    /^[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9],[0-9]+ [0-9]+ [A-Z]+ / {
        finish()
        if (first == "") first = substr($0, 1, 19)
        if (($4 == "ERROR" || $4 == "CRITICAL") && substr($0, 1, 19) >= ENVIRON["SINCE"] \
                && ($5 == ENVIRON["DATABASE"] || $5 == "?" || ENVIRON["DATABASE"] == "")) {
            stamp = substr($0, 1, 19)
            message = $0
            sub(/^[^ ]+ [^ ]+ [^ ]+ [^ ]+ [^ ]+ /, "", message)
            gsub(/\t/, " ", message)
            cause = ""
        }
        next
    }
    stamp != "" && /[^ \t\r]/ { cause = $0; gsub(/\t/, " ", cause) }
    END {
        finish()
        print "count " count + 0
        print "first " first
        for (i = count > 5 ? count - 4 : 1; i <= count; i++) print "error " errors[i]
    }
'
'''

_ODOO_PROGRAM = re.compile(r'(odoo|openerp)([-_.](bin|py|server))?:?', re.IGNORECASE)


def _read_server(tool: OdooBench, ssh, instance: Dict[str, Any]) -> ServerStatus:
    """Read the health of a computer and, if there is a log path, its log."""
    log_path = (instance.get('log_path') or '').strip()
    files = instance.get('filestore_path') or ''
    try:
        output = _run_script(tool, ssh, _SERVER_SCRIPT, FILES=files, LOG=log_path)
        health, now = _parse_health(output, instance)
    except Exception as e:
        health, now = ServerHealth(error=f"The server could not be checked: {e}"), None

    if not log_path:
        log = LogStatus(error="No log file is set in the connection.")
    elif now is None:
        log = LogStatus(error=health.error)
    else:
        try:
            log = _parse_log(_run_script(
                tool, ssh, _LOG_SCRIPT, LOG=log_path, DATABASE=instance.get('db_name') or '',
                HOURS=str(LOG_HOURS), BYTES=str(_LOG_BYTES),
            ), now)
        except Exception as e:
            log = LogStatus(error=f"The log could not be read: {e}")
    return ServerStatus(health, log)


def _run_script(tool: OdooBench, ssh, script: str, **variables) -> str:
    """Run a shell script on an SSH server, or on this computer without one."""
    script = "".join(f"{name}={shlex.quote(value)}; export {name}\n" for name, value in variables.items()) + script
    if ssh:
        status, output, error = tool._run_remote(ssh, f"timeout {_SCRIPT_SECONDS} sh", stdin_data=script)
    else:
        try:
            result = subprocess.run(
                ["sh"], input=script, capture_output=True, text=True, errors='replace', timeout=_SCRIPT_SECONDS
            )
        except FileNotFoundError:
            return "unsupported"
        except subprocess.TimeoutExpired:
            raise Exception("it took too long") from None
        status, output, error = result.returncode, result.stdout, result.stderr
    if status == 124:
        raise Exception("it took too long")
    if status != 0 and not output:
        raise Exception(error.strip() or f"exit code {status}")
    return output


def _parse_health(output: str, instance: Dict[str, Any]) -> tuple:
    """Read the output of _SERVER_SCRIPT. Returns the health and the time on the server."""
    health = ServerHealth()
    now = None
    processes = []
    visible = False
    for line in output.splitlines():
        name, _, value = line.partition(' ')
        parts = value.split()
        try:
            if name == 'unsupported':
                return ServerHealth(error="This can only be read from Linux servers."), None
            if name == 'now':
                now = int(value)
            elif name == 'uptime':
                health.uptime = int(float(value))
            elif name == 'load':
                health.load = float(parts[1])
            elif name == 'cpus':
                health.cpus = int(value)
            elif name == 'memory' and parts[0] == 'MemTotal:':
                health.memory_total = int(parts[1]) * 1024
            elif name == 'memory':
                health.memory_available = int(parts[1]) * 1024
            elif name == 'disk':
                # use, device, size, used, available, capacity, mount point
                use, _, size, _, free, _, mount = value.split(None, 6)
                disk = next((d for d in health.disks if d.mount == mount), None)
                if disk is None and int(size):
                    disk = Disk(mount, int(size), int(free))
                    health.disks.append(disk)
                if disk:
                    disk.uses.append(use)
            elif name == 'processes':
                visible = True
            elif name == 'process':
                processes.append((int(parts[0]), parts[1:]))
        except (ValueError, IndexError):
            continue  # Unusual output leaves that value unknown
    if now is None:
        raise Exception("the answer was not understood")
    if visible:
        own = _find_odoo(processes, instance)
        health.odoo_processes = len(own)
        starts = [seconds for seconds, is_certain in own if is_certain]
        health.odoo_uptime = max(starts) if starts else None
    return health, now


def _find_odoo(processes: List[tuple], instance: Dict[str, Any]) -> List[tuple]:
    """Find the processes of this Odoo as (age in seconds, whether it is certainly this one)."""
    odoo = []
    for seconds, arguments in processes:
        program = arguments[0].rsplit('/', 1)[-1] if arguments else ''
        if program.startswith('python'):
            # The script comes after the options of Python, or is the module after -m
            program = next((a.rsplit('/', 1)[-1] for a in arguments[1:] if not a.startswith('-')), '')
        if _ODOO_PROGRAM.fullmatch(program):
            odoo.append((seconds, arguments))

    # A server can run several, which are told apart by their configuration file
    configurations = {
        value for _, arguments in odoo
        for value in [_get_option(arguments, '-c', '--config')] if value
    }
    own = instance.get('odoo_conf_path')
    if own and own in configurations:
        return [(s, True) for s, a in odoo if _get_option(a, '-c', '--config') in (own, None)]
    return [(seconds, len(configurations) <= 1) for seconds, _ in odoo]


def _get_option(arguments: List[str], short: str, long: str) -> Optional[str]:
    """Get the value of a command line option."""
    for index, argument in enumerate(arguments):
        if argument in (short, long) and index + 1 < len(arguments):
            return arguments[index + 1]
        if argument.startswith(long + '='):
            return argument.partition('=')[2]
    return None


def _parse_log(output: str, now: int) -> LogStatus:
    """Read the output of _LOG_SCRIPT."""
    log = LogStatus()
    first = None
    for line in output.splitlines():
        name, _, value = line.partition(' ')
        if name == 'problem':
            return LogStatus(error=value)
        if name == 'count':
            log.count = int(value)
        elif name == 'first' and value:
            first = _seconds_since(value, now)
        elif name == 'error':
            stamp, message, cause = (value.split('\t') + ['', ''])[:3]
            log.latest.insert(0, LogError(max(0, _seconds_since(stamp, now)), message.strip(), cause.strip()))
    if first is None:
        return LogStatus(error="The log file has no lines in the format of Odoo.")
    if first < LOG_HOURS * 3600:
        log.covered = max(0, first)
    return log


def _seconds_since(stamp: str, now: int) -> int:
    """Get the age of a time in UTC."""
    moment = datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S')
    return int(now - (moment - datetime(1970, 1, 1)).total_seconds())


# ==================== Database ====================

# Tables that are looked at. Which ones exist depends on the version and the modules.
_TABLES = (
    'bus_presence', 'delivery_carrier', 'fetchmail_server', 'ir_act_server', 'ir_config_parameter', 'ir_cron',
    'ir_mail_server', 'ir_model_data', 'ir_module_module', 'mail_mail', 'mail_mail_res_partner_rel', 'mail_message',
    'mail_presence', 'payment_acquirer', 'payment_provider', 'qlf_scheduled_job', 'qlf_scheduled_job_log', 'queue_job',
    'res_device_log', 'res_partner', 'res_users', 'res_users_log',
)


def _read_database(tool: OdooBench, config: Dict[str, Any], ssh, status: ServerStatus):
    """Read the database into status."""
    try:
        columns = read_columns(tool, config, ssh)
        status.is_odoo = 'ir_module_module.state' in columns
        queries = _build_queries(columns)
        status.sections = list(queries)
        status.database, _ = run_queries(tool, config, ssh, queries)
    except Exception as e:
        status.database_error = str(e).strip() or type(e).__name__


@contextmanager
def database_ssh(tool: OdooBench, config: Dict[str, Any]):
    """Give the SSH connection for database queries, or None if there is none. Closes it afterwards."""
    ssh = None
    if config.get('use_ssh'):
        try:
            ssh = tool._get_ssh_client(
                tool.conn_manager.get_ssh_connection(config['ssh_connection_id']), timeout=10
            )
        except Exception as e:
            raise Exception(f"SSH login failed: {e or type(e).__name__}") from e
    try:
        yield ssh
    finally:
        if ssh:
            ssh.close()


def read_columns(tool: OdooBench, config: Dict[str, Any], ssh, tables: Iterable[str] = _TABLES) -> set:
    """Get the columns that these tables have, as table.column."""
    names = ", ".join(f"'{table}'" for table in tables)
    code, output, error = tool._run_psql(
        config,
        # Not information_schema, which hides tables that this login may not read
        "SELECT c.relname || '.' || a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = current_schema() "
        f"AND a.attnum > 0 AND NOT a.attisdropped AND c.relkind IN ('r', 'p', 'v', 'm') AND c.relname IN ({names});",
        ssh=ssh, connect_timeout=5,
    )
    if code != 0:
        raise Exception(error)
    return set(output.split())


def run_queries(tool: OdooBench, config: Dict[str, Any], ssh, queries: Dict[str, str]) -> tuple:
    """Run queries that return one row each. Returns the rows by name, and the error messages.

    A query that fails does not stop the others. Its row is missing.
    """
    script = (
        "\\set ON_ERROR_STOP off\n"
        "SET default_transaction_read_only = on;\n"
        "SET statement_timeout = '8s';\n"
        "SET lock_timeout = '2s';\n"
    )
    for name, query in queries.items():
        script += f"SELECT '{name}' || chr(9) || to_jsonb(result)::text FROM ({query}) AS result;\n"
    code, output, error = tool._run_psql(config, script, ssh=ssh, connect_timeout=5)
    if code != 0 and not output:
        raise Exception(error)
    rows = {}
    for line in output.split('\n'):  # Not splitlines(), because texts can contain unusual line ends
        name, tab, value = line.partition('\t')
        if tab:
            rows[name] = json.loads(value)
    return rows, error


STUCK_LIMIT = 200  # Rows of each kind


def get_stuck_work(tool: OdooBench, config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Get the emails and queue jobs that failed or are waiting, newest first.

    Each has kind ('email' or 'job'), state, age in seconds, title, target (recipients or
    channel), error and details.
    """
    with database_ssh(tool, config) as ssh:
        queries = _build_stuck_queries(read_columns(tool, config, ssh))
        rows, error = run_queries(tool, config, ssh, queries)
    if len(rows) < len(queries):
        raise Exception(error.strip() or "The database did not answer in time.")
    return sorted((item for row in rows.values() for item in row['items']), key=lambda item: item['age'] or 0)


def describe_email(columns: set) -> tuple:
    """Get SQL for the subject and the recipients of an email, and the join that they need."""
    recipients = "mail_mail.email_to" if 'mail_mail.email_to' in columns else "NULL"
    if {'mail_mail_res_partner_rel.mail_mail_id', 'mail_mail_res_partner_rel.res_partner_id',
            'res_partner.email'} <= columns:
        recipients = (
            f"concat_ws(', ', nullif({recipients}, ''), (SELECT string_agg(p.email, ', ') FROM res_partner p"
            " JOIN mail_mail_res_partner_rel r ON r.res_partner_id = p.id WHERE r.mail_mail_id = mail_mail.id))"
        )
    if {'mail_message.subject', 'mail_message.id', 'mail_mail.mail_message_id'} <= columns:
        return (
            "mail_message.subject", recipients,
            "LEFT JOIN mail_message ON mail_message.id = mail_mail.mail_message_id",
        )
    return "NULL", recipients, ""


def _build_stuck_queries(columns: set) -> Dict[str, str]:
    """Get the queries that list stuck work and work with these columns."""
    def optional(table, name, expression=None):
        return expression or f"{table}.{name}" if f"{table}.{name}" in columns else "NULL"

    def age(moment):
        return f"extract(epoch FROM (now() AT TIME ZONE 'UTC') - {moment})::bigint"

    queries = {}
    if 'mail_mail.state' in columns and 'mail_mail.create_date' in columns:
        subject, recipients, join = describe_email(columns)
        queries['emails'] = f"""
            SELECT coalesce(jsonb_agg(t), '[]') AS items FROM (
                SELECT 'email' AS kind, mail_mail.state, {age('mail_mail.create_date')} AS age, {subject} AS title,
                       left({recipients}, 500) AS target, left({optional('mail_mail', 'failure_reason')}, 4000) AS error,
                       NULL AS details
                FROM mail_mail {join} WHERE mail_mail.state IN ('exception', 'outgoing')
                ORDER BY mail_mail.create_date DESC NULLS LAST LIMIT {STUCK_LIMIT}
            ) t
        """
    if 'queue_job.state' in columns and 'queue_job.date_created' in columns:
        error = (
            f"concat_ws(': ', {optional('queue_job', 'exc_name')}, {optional('queue_job', 'exc_message')})"
        )
        queries['queue'] = f"""
            SELECT coalesce(jsonb_agg(t), '[]') AS items FROM (
                SELECT 'job' AS kind, state, {age('date_created')} AS age,
                       coalesce({optional('queue_job', 'name')}, {optional('queue_job', 'func_string')}) AS title,
                       {optional('queue_job', 'channel')} AS target, left({error}, 4000) AS error,
                       right({optional('queue_job', 'exc_info')}, 8000) AS details
                FROM queue_job WHERE state IN ('failed', 'pending', 'enqueued')
                ORDER BY state = 'failed' DESC, date_created DESC NULLS LAST LIMIT {STUCK_LIMIT}
            ) t
        """
    return queries


def _build_queries(columns: set) -> Dict[str, str]:
    """Get the queries that work with these columns. Each returns one row."""
    def has(*names):
        return all(name in columns for name in names)

    def seconds(moment):  # Odoo stores times in UTC, without a time zone
        return f"extract(epoch FROM (now() AT TIME ZONE 'UTC') - ({moment}))::bigint"

    def top(what, source, order):
        """Get the first rows as a list."""
        return f"(SELECT coalesce(jsonb_agg(t), '[]') FROM (SELECT {what} FROM {source} ORDER BY {order} LIMIT 5) t)"

    queries = {
        'size': """
            SELECT pg_database_size(current_database()) AS bytes
        """,
        'sessions': """
            SELECT count(*) AS open, count(*) FILTER (WHERE state = 'active' AND pid <> pg_backend_pid()) AS active,
                   current_setting('max_connections')::int AS allowed,
                   (SELECT count(*) FROM pg_stat_activity) AS on_server
            FROM pg_stat_activity WHERE datname = current_database()
        """,
        'tables': """
            SELECT jsonb_agg(t) AS largest FROM (
                SELECT c.relname AS name, pg_total_relation_size(c.oid) AS bytes
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind IN ('r', 'm') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                ORDER BY 2 DESC LIMIT 5
            ) t
        """,
    }
    if has('ir_module_module.state', 'ir_module_module.latest_version'):
        waiting = "ir_module_module WHERE state IN ('to install', 'to upgrade', 'to remove')"
        queries['modules'] = f"""
            SELECT (SELECT latest_version FROM ir_module_module WHERE name = 'base') AS version,
                   (SELECT count(*) FROM ir_module_module WHERE state = 'installed') AS installed,
                   (SELECT count(*) FROM {waiting}) AS waiting,
                   {top('name, state', waiting, 'name')} AS names
        """

    if has('ir_cron.active', 'ir_cron.nextcall', 'ir_cron.cron_name'):
        overdue = f"ir_cron WHERE active AND {seconds('nextcall')} > 3600"
        failing = "ir_cron WHERE active AND failure_count > 0" if has('ir_cron.failure_count') else "ir_cron WHERE false"
        failures = 'failure_count' if has('ir_cron.failure_count') else '0 AS failure_count'
        queries['jobs'] = f"""
            SELECT (SELECT count(*) FROM ir_cron WHERE active) AS active,
                   (SELECT count(*) FROM ir_cron WHERE NOT active) AS off,
                   (SELECT count(*) FROM {overdue}) AS overdue,
                   (SELECT count(*) FROM {failing}) AS failing,
                   {top(f"cron_name AS name, {seconds('nextcall')} AS late", overdue, 'nextcall')} AS overdue_names,
                   {top(f"cron_name AS name, {failures}", failing, '2 DESC')} AS failing_names,
                   (SELECT coalesce(jsonb_agg(cron_name ORDER BY cron_name), '[]')
                    FROM ir_cron WHERE NOT active) AS off_names
        """

    # Jobs of the module qlf_schedule. A scheduled action starts them as queue jobs.
    if has('qlf_scheduled_job.active', 'qlf_scheduled_job.next_run', 'qlf_scheduled_job.name'):
        overdue = f"qlf_scheduled_job WHERE active AND {seconds('next_run')} > 3600"
        failed = "(SELECT NULL AS name, NULL::bigint AS ago WHERE false) f"
        if has('qlf_scheduled_job_log.job_id', 'qlf_scheduled_job_log.run_date', 'qlf_scheduled_job_log.queue_job_id',
               'queue_job.state'):
            failed = f"""(
                SELECT j.name, {seconds('l.run_date')} AS ago FROM (
                    SELECT DISTINCT ON (job_id) job_id, run_date, queue_job_id FROM qlf_scheduled_job_log
                    WHERE {seconds('run_date')} < 2592000 ORDER BY job_id, run_date DESC
                ) l JOIN qlf_scheduled_job j ON j.id = l.job_id JOIN queue_job q ON q.id = l.queue_job_id
                WHERE j.active AND q.state = 'failed'
            ) f"""
        starter = "NULL::boolean"
        if has('ir_cron.active', 'ir_model_data.module', 'ir_model_data.res_id'):
            starter = (
                "(SELECT bool_or(active) FROM ir_cron WHERE id IN (SELECT res_id FROM ir_model_data"
                " WHERE module = 'qlf_schedule' AND name = 'ir_cron_evaluate_scheduled_jobs'))"
            )
        queries['qlf_jobs'] = f"""
            SELECT (SELECT count(*) FROM qlf_scheduled_job WHERE active) AS active,
                   (SELECT count(*) FROM qlf_scheduled_job WHERE active IS NOT TRUE) AS off,
                   {starter} AS are_started,
                   (SELECT count(*) FROM {overdue}) AS overdue,
                   (SELECT count(*) FROM {failed}) AS failed,
                   {top(f"name, {seconds('next_run')} AS late", overdue, 'next_run')} AS overdue_names,
                   {top('name, ago', failed, 'ago')} AS failed_names
        """

    if has('mail_mail.state', 'mail_mail.create_date'):
        planned = "AND scheduled_date IS NULL" if has('mail_mail.scheduled_date') else ""
        queries['emails'] = f"""
            SELECT count(*) FILTER (WHERE state = 'exception') AS failed,
                   count(*) FILTER (WHERE state = 'exception' AND {seconds('create_date')} < 604800) AS failed_lately,
                   count(*) FILTER (WHERE state = 'outgoing') AS waiting,
                   count(*) FILTER (WHERE state = 'outgoing' AND {seconds('create_date')} > 3600 {planned}) AS stuck
            FROM mail_mail WHERE state IN ('exception', 'outgoing')
        """

    if has('queue_job.state', 'queue_job.date_created'):
        queries['queue'] = f"""
            SELECT count(*) FILTER (WHERE state = 'failed') AS failed,
                   count(*) FILTER (WHERE state IN ('pending', 'enqueued')) AS waiting,
                   count(*) FILTER (WHERE state = 'started') AS running,
                   max({seconds('date_created')}) FILTER (WHERE state IN ('pending', 'enqueued')) AS oldest
            FROM queue_job WHERE state IN ('failed', 'pending', 'enqueued', 'started')
        """

    # The tables that show activity differ by version, and each one knows only a part
    activity = [
        f"SELECT {user} AS user_id FROM {table} WHERE {seconds(moment)} < 86400"
        for table, user, moment in (
            ('res_users_log', 'create_uid', 'create_date'), ('bus_presence', 'user_id', 'last_presence'),
            ('mail_presence', 'user_id', 'last_presence'), ('res_device_log', 'user_id', 'last_activity'),
        ) if has(f'{table}.{user}', f'{table}.{moment}')
    ]
    if activity and has('res_users.active', 'res_users.share'):
        queries['users'] = f"""
            SELECT (SELECT count(DISTINCT u.id) FROM ({' UNION ALL '.join(activity)}) a
                    JOIN res_users u ON u.id = a.user_id WHERE NOT u.share AND u.id > 1) AS lately,
                   (SELECT count(*) FROM res_users WHERE active AND NOT share AND id > 1) AS total
        """

    # What can reach the outside world, or change data by itself
    live = {}
    if has('ir_mail_server.active', 'ir_mail_server.smtp_host'):
        # Neutralized databases can have a server that leads nowhere
        live['mail_servers'] = (
            "ir_mail_server WHERE active AND coalesce(smtp_host, '') NOT IN ('', 'invalid', 'disabled.example.com')"
        )
    if has('ir_cron.active'):
        live['jobs'] = "ir_cron WHERE active"
        if has('ir_model_data.module', 'ir_model_data.res_id'):  # Odoo keeps its own cleanup job on
            live['jobs'] += (
                " AND id NOT IN (SELECT res_id FROM ir_model_data WHERE module = 'base'"
                " AND name = 'autovacuum_job' AND res_id IS NOT NULL)"
            )
    if has('fetchmail_server.active'):
        live['incoming'] = "fetchmail_server WHERE active"
    if has('payment_provider.state'):
        live['payments'] = "payment_provider WHERE state = 'enabled'"
    elif has('payment_provider.is_live', 'payment_provider.active'):
        live['payments'] = "payment_provider WHERE active AND is_live"
    elif has('payment_acquirer.state'):
        live['payments'] = "payment_acquirer WHERE state = 'enabled'"
    if has('delivery_carrier.active', 'delivery_carrier.prod_environment', 'delivery_carrier.delivery_type'):
        live['carriers'] = (
            "delivery_carrier WHERE active AND prod_environment AND delivery_type NOT IN ('fixed', 'base_on_rule')"
        )
    if has('ir_act_server.webhook_url', 'ir_act_server.state'):
        live['webhooks'] = "ir_act_server WHERE state = 'webhook' AND webhook_url ~* '^https?://'"
    if live:
        queries['live'] = "SELECT " + ", ".join(
            f"(SELECT count(*) FROM {source}) AS {name}" for name, source in live.items()
        )
    return queries
