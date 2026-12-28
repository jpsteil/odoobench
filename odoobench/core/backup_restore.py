"""
Core Odoo Backup and Restore functionality
"""

import os
import re
import sys
import subprocess
import shlex
import shutil
import socket
import tarfile
import tempfile
import threading
import time
import json
import zipfile
import configparser
import uuid
from datetime import datetime
from pathlib import Path
import paramiko


class OperationCancelled(Exception):
    """Raised when the user cancels a running operation"""


class _CancellableFile:
    """File wrapper that runs a check on every read and write.

    Lets a cancel interrupt tarfile, zipfile and gzip partway through a large file.
    """

    def __init__(self, fileobj, check):
        self._fileobj = fileobj
        self._check = check

    def read(self, *args):
        self._check()
        return self._fileobj.read(*args)

    def write(self, data):
        self._check()
        return self._fileobj.write(data)

    def __getattr__(self, name):
        return getattr(self._fileobj, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self._fileobj.close()


def list_backup_files(directory):
    """List the backup archives in a directory as dicts, newest first.

    Raises OSError if the directory cannot be read.
    """
    files = []
    with os.scandir(directory) as entries:
        for entry in entries:
            if not entry.name.lower().endswith((".tar.gz", ".tgz", ".zip")):
                continue
            try:
                if not entry.is_file():
                    continue
                stat = entry.stat()
            except OSError:
                continue  # Deleted meanwhile
            files.append({
                "name": entry.name,
                "path": entry.path,
                "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime),
                # Docker exports are saved here too, but cannot be restored
                "is_docker_export": is_docker_export(entry.name),
            })
    files.sort(key=lambda f: f["modified"], reverse=True)
    return files


def is_docker_export(name):
    """Tell by its name whether a file is a Docker export"""
    return name.lower().endswith("_docker.tar.gz")


def format_file_size(size):
    """Format a file size for display"""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


class OdooBench:
    """Main class for Odoo backup and restore operations"""

    def __init__(self, progress_callback=None, log_callback=None, conn_manager=None):
        self.timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._temp_dir = None
        self.progress_callback = progress_callback
        self.log_callback = log_callback
        self.conn_manager = conn_manager
        self._cancel_event = threading.Event()
        # Turned off for steps that must not be interrupted, e.g. neutralize
        self._cancellable = True
        # Set once a restore starts replacing the target database
        self._database_replaced = False
        # Where to run PostgreSQL tools, by server, database host and tools
        self._tool_locations = {}

    def cancel(self):
        """Ask the running operation to stop. Safe to call from any thread."""
        self._cancel_event.set()

    def check_cancelled(self):
        """Raise OperationCancelled if a cancel was requested and is allowed now"""
        if self._cancellable and self._cancel_event.is_set():
            raise OperationCancelled("Cancelled")

    def open_cancellable(self, path, mode):
        """Open a binary file whose reads and writes stop when cancelled"""
        return _CancellableFile(open(path, mode), self.check_cancelled)

    def sftp_callback(self, transferred, total):
        """Pass to sftp.get/put so a transfer stops when cancelled"""
        self.check_cancelled()

    def _run_local(self, cmd, env):
        """Like subprocess.run with captured text output, but stops when cancelled"""
        self.check_cancelled()
        with subprocess.Popen(
            cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        ) as process:
            while True:
                try:
                    stdout, stderr = process.communicate(timeout=0.3)
                    return subprocess.CompletedProcess(cmd, process.returncode, stdout, stderr)
                except subprocess.TimeoutExpired:
                    try:
                        self.check_cancelled()
                    except OperationCancelled:
                        process.terminate()
                        raise

    @staticmethod
    def parse_odoo_conf(conf_path):
        """Parse odoo.conf file and extract connection settings"""
        with open(conf_path, encoding="utf-8") as f:
            return OdooBench.parse_odoo_conf_text(f.read(), os.path.expanduser("~"))

    @staticmethod
    def parse_odoo_conf_text(content, home):
        """Extract connection settings from the text of an odoo.conf file.

        home is the home directory on the computer the file is from. It is used for
        the default filestore path if data_dir is not set (default_filestore is then True).
        """
        # Raw, because passwords may contain %
        config = configparser.RawConfigParser()
        config.read_string(content)

        # Get the main options section
        if "options" not in config:
            raise ValueError("No 'options' section found in config file")

        def get(key, default=""):
            # Odoo writes False for options that are not set
            value = (config["options"].get(key) or "").strip()
            return default if value in ("", "False", "None") else value

        data_dir = get("data_dir")
        db_host = get("db_host", "localhost")
        return {
            "host": db_host,
            "port": int(get("db_port", "5432")),
            "database": get("db_name"),
            "username": get("db_user", "odoo"),
            "password": get("db_password"),
            "filestore_path": data_dir or os.path.join(home, ".local/share/Odoo"),
            "default_filestore": not data_dir,
            "log_path": get("logfile"),
            "is_local": db_host in ["localhost", "127.0.0.1"],
        }

    @property
    def temp_dir(self):
        """Directory for temporary files, created when it is first needed"""
        if self._temp_dir is None:
            self._temp_dir = tempfile.mkdtemp(prefix="odoo_backup_")
        return self._temp_dir

    def cleanup(self):
        """Delete temporary files, which can include a full database dump"""
        temp_dir = getattr(self, "_temp_dir", None)
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

    def __del__(self):
        self.cleanup()

    def log(self, message, level="info"):
        """Log message with callback support"""
        print(message)
        if self.log_callback:
            self.log_callback(message, level)

    def _log(self, message, level="info"):
        """Internal log method (alias for log)"""
        self.log(message, level)

    def update_progress(self, value, message=""):
        """Update progress with callback support"""
        if self.progress_callback:
            self.progress_callback(value, message)

    def run_command(self, command, shell=False, capture_output=True):
        """Execute shell command and return output"""
        try:
            result = subprocess.run(
                command,
                shell=shell,
                capture_output=capture_output,
                text=True,
                check=True,
            )
            return result.stdout
        except subprocess.CalledProcessError as e:
            self.log(f"Error executing command: {e}", "error")
            self.log(f"Error output: {e.stderr}", "error")
            raise

    def check_dependencies(self):
        """Check if required tools are installed"""
        dependencies = ["pg_dump", "pg_restore", "psql", "tar"]
        missing = []

        for dep in dependencies:
            if shutil.which(dep) is None:
                missing.append(dep)

        if missing:
            error_msg = f"Missing dependencies: {', '.join(missing)}\nPlease install PostgreSQL client tools and tar"
            self.log(error_msg, "error")
            raise Exception(error_msg)

    @staticmethod
    def _full_filestore_path(base_path, db_name):
        """Get the filestore directory of a database, on this computer or an SSH server.

        base_path may be Odoo's data_dir, its filestore directory, or already the full
        path. A restore deletes the result, so only an exact .../filestore/<db_name> is
        taken as the full path: /var/lib/odoo is not the filestore of a database "odoo".
        """
        if not base_path or not db_name:
            return base_path

        path = os.path.normpath(base_path)
        parent, last = os.path.split(path)
        if last == db_name and os.path.basename(parent) == "filestore":
            return path
        if last == "filestore":
            return os.path.join(path, db_name)
        return os.path.join(path, "filestore", db_name)

    def _query(self, config, sql):
        """Run a quick query on the server's postgres database and return its output"""
        status, output, error = self._run_psql(config, sql, database="postgres", connect_timeout=5)
        if status != 0:
            raise Exception(error)
        return output.strip()

    def list_databases(self, config):
        """List all databases on the PostgreSQL server."""
        output = self._query(
            config, "SELECT datname FROM pg_database WHERE datistemplate = false ORDER BY datname;"
        )
        return [db.strip() for db in output.split('\n') if db.strip()]

    def get_database_sizes(self, config):
        """List all databases on the server as (name, bytes or None if unknown)."""
        try:
            output = self._query(config, """
                SELECT datname, CASE WHEN has_database_privilege(datname, 'CONNECT')
                                     THEN pg_database_size(datname) END
                FROM pg_database WHERE datistemplate = false ORDER BY datname;
            """)
        except Exception as e:
            # The names alone need no permissions, and do not fail if a database is just being dropped
            self.log(f"Could not read the database sizes: {e}", "warning")
            return [(name, None) for name in self.list_databases(config)]
        sizes = []
        for line in output.split('\n'):
            name, _, size = line.rpartition('|')
            if name.strip():
                sizes.append((name.strip(), int(size) if size.strip().isdigit() else None))
        return sizes

    def get_pg_version(self, config):
        """Get PostgreSQL server version."""
        return self._query(config, "SELECT version();")

    def get_pg_settings(self, config):
        """Get important PostgreSQL settings."""
        output = self._query(config, """
            SELECT name, setting, unit FROM pg_settings
            WHERE name IN ('max_connections', 'shared_buffers', 'work_mem',
                           'maintenance_work_mem', 'effective_cache_size',
                           'checkpoint_completion_target', 'wal_buffers',
                           'default_statistics_target', 'random_page_cost',
                           'effective_io_concurrency', 'max_worker_processes',
                           'max_parallel_workers_per_gather', 'max_parallel_workers')
            ORDER BY name;
        """)
        settings = []
        for line in output.split('\n'):
            parts = [part.strip() for part in line.split('|')]
            if len(parts) >= 2:
                settings.append((parts[0], parts[1], parts[2] if len(parts) > 2 else ""))
        return settings

    def test_ssh_connection(self, ssh_conn):
        """Test an SSH login and return (success, message)"""
        target = f"{ssh_conn['username']}@{ssh_conn['host']}:{ssh_conn.get('port') or 22}"
        try:
            self._get_ssh_client(ssh_conn, timeout=10).close()
            return True, f"✓ SSH login successful: {target}"
        except Exception as e:
            return False, f"✗ SSH login failed: {target}: {e or type(e).__name__}"

    def test_connection(self, config):
        """Test SSH login, database connection and filestore path.

        With use_ssh, everything is tested from the SSH server, because that is
        where backups and restores run, unless it has no PostgreSQL tools. The SSH details come from
        config["ssh_connection"] (unsaved settings) or config["ssh_connection_id"].
        If a PostgreSQL SSH server is set, it is tested too, as database backups run there.
        """
        pg_success, pg_messages = self._test_pg_server(config)
        success, message = self._test_odoo_server(config)
        return pg_success and success, "\n".join([message] + pg_messages)

    def _test_pg_server(self, config):
        """Test the PostgreSQL SSH server, if set. Returns (success, messages)."""
        pg_ssh_conn = self._pg_ssh_connection(config)
        if not pg_ssh_conn:
            return True, []
        success, message = self.test_ssh_connection(pg_ssh_conn)
        messages = ["", "PostgreSQL server, used for database backups:", message]
        if not success:
            return False, messages
        where = "the PostgreSQL server"
        try:
            ssh = self._get_ssh_client(pg_ssh_conn, timeout=10)
            try:
                if not self._server_has_tools(config, ssh, "psql", server_db_host="localhost"):
                    where = "this computer, because the PostgreSQL server has no PostgreSQL tools"
                status, _, error = self._run_psql(
                    config, "SELECT version();", database="postgres", ssh=ssh,
                    connect_timeout=5, server_db_host="localhost",
                )
            finally:
                ssh.close()
        except Exception as e:
            status, error = 1, str(e)
        if status != 0:
            return False, messages + [f"✗ Database connection failed from {where}: {error}"]
        return True, messages + [f"✓ Database connection successful from {where}"]

    def _test_odoo_server(self, config):
        """Test SSH login, database and filestore as used by restores. Returns (success, message)."""
        messages = []
        ssh = None

        if config.get("use_ssh"):
            ssh_conn = config.get("ssh_connection") or self.conn_manager.get_ssh_connection(
                config["ssh_connection_id"]
            )
            if not ssh_conn:
                return False, "✗ SSH connection not found"
            success, message = self.test_ssh_connection(ssh_conn)
            messages.append(message)
            if not success:
                messages.append("Database and filestore were not tested, because they need SSH.")
                return False, "\n".join(messages)

        has_errors = False
        try:
            if config.get("use_ssh"):
                ssh = self._get_ssh_client(ssh_conn, timeout=10)

            # Test database connection
            where = " from the SSH server" if ssh else ""
            try:
                if ssh and not self._server_has_tools(config, ssh, "psql"):
                    where = " from this computer, because the SSH server has no PostgreSQL tools"
                status, _, error = self._run_psql(
                    config, "SELECT version();", database="postgres", ssh=ssh, connect_timeout=5
                )
                if status == 0:
                    messages.append(f"✓ Database connection successful{where}")
                else:
                    messages.append(f"✗ Database connection failed{where}: {error}")
                    has_errors = True
            except Exception as e:
                messages.append(f"✗ Database connection error{where}: {str(e)}")
                has_errors = True

            # Test filestore path if provided
            filestore_path = config.get("filestore_path")
            if filestore_path:
                db_name = config.get("db_name", "")
                if ssh:
                    full_path = self._full_filestore_path(filestore_path, db_name)

                    def is_dir(path):
                        return self._run_remote(ssh, f"test -d {shlex.quote(path)}")[0] == 0
                else:
                    full_path = self._full_filestore_path(filestore_path, db_name)
                    is_dir = os.path.isdir

                kind = "Remote" if ssh else "Local"
                if is_dir(full_path):
                    messages.append(f"✓ {kind} filestore path exists: {full_path}")
                elif is_dir(filestore_path):
                    messages.append(f"✓ {kind} filestore base path exists: {filestore_path}")
                    messages.append(f"⚠ No filestore for this database yet: {full_path}")
                else:
                    messages.append(f"⚠ {kind} filestore path not found: {full_path}")
        except Exception as e:
            messages.append(f"✗ Connection test error: {str(e)}")
            has_errors = True
        finally:
            if ssh:
                ssh.close()

        return not has_errors, "\n".join(messages)

    def _get_ssh_client(self, ssh_conn, timeout=None):
        """Create and configure SSH client"""
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        connect_kwargs = {
            "hostname": ssh_conn["host"],
            "port": ssh_conn.get("port", 22),
            "username": ssh_conn["username"],
        }

        if ssh_conn.get("key_path"):
            connect_kwargs["key_filename"] = ssh_conn["key_path"]
        elif ssh_conn.get("password"):
            connect_kwargs["password"] = ssh_conn["password"]
        if timeout:
            connect_kwargs.update(timeout=timeout, banner_timeout=timeout, auth_timeout=timeout)

        ssh.connect(**connect_kwargs)
        return ssh

    def _run_remote(self, ssh, command, error_prefix=None, stdin_data=None, cancellable=False):
        """Run a command over SSH and return (exit_status, stdout, stderr).

        If error_prefix is given, a non-zero exit status raises an exception.
        Use cancellable for long commands: they are killed on the server when cancelled.
        """
        if cancellable:
            exit_status, output, error = self._run_remote_cancellable(ssh, command)
        else:
            stdin, stdout, stderr = ssh.exec_command(command)
            if stdin_data is not None:
                stdin.write(stdin_data)
                stdin.flush()
            stdin.channel.shutdown_write()
            output = stdout.read().decode(errors="replace")
            error = stderr.read().decode(errors="replace").strip()
            exit_status = stdout.channel.recv_exit_status()
        if error_prefix and exit_status != 0:
            raise Exception(f"{error_prefix} (exit code {exit_status}): {error}")
        return exit_status, output, error

    def _run_remote_cancellable(self, ssh, command):
        """Run a command over SSH, killing it on the server if cancelled"""
        self.check_cancelled()
        channel = ssh.get_transport().open_session()
        try:
            # The shell prints its process id first, so that it can be killed.
            # Closing the channel would leave the command running.
            channel.exec_command(f"echo $$; {command}")
            channel.shutdown_write()
            output, error = b"", b""
            while True:
                finished = channel.exit_status_ready()
                while channel.recv_ready():
                    output += channel.recv(65536)
                while channel.recv_stderr_ready():
                    error += channel.recv_stderr(65536)
                if finished:
                    break
                try:
                    self.check_cancelled()
                except OperationCancelled:
                    self._kill_remote(ssh, channel, output)
                    raise
                time.sleep(0.1)

            # Collect anything that arrived after the exit status
            channel.settimeout(5)
            for receive, is_error in ((channel.recv, False), (channel.recv_stderr, True)):
                try:
                    while data := receive(65536):
                        if is_error:
                            error += data
                        else:
                            output += data
                except socket.timeout:
                    pass
            output = output.partition(b"\n")[2]
            return (
                channel.recv_exit_status(),
                output.decode(errors="replace"),
                error.decode(errors="replace").strip(),
            )
        finally:
            channel.close()

    def _kill_remote(self, ssh, channel, output):
        """Kill a command started by _run_remote_cancellable and wait for it to end"""
        pid = output.partition(b"\n")[0].decode(errors="replace").strip()
        if not pid.isdigit():
            return
        try:
            # sshd runs each command in its own process group
            self._run_remote(ssh, f"kill -TERM -- -{pid} || {{ pkill -TERM -P {pid}; kill -TERM {pid}; }}")
            deadline = time.monotonic() + 10
            while not channel.exit_status_ready() and time.monotonic() < deadline:
                time.sleep(0.1)
        except Exception as e:
            self.log(f"Warning: Could not stop the command on the server: {e}", "warning")

    def _server_has_tools(self, config, ssh, *tools, server_db_host=None):
        """Tell whether to run PostgreSQL tools on an SSH server.

        Returns True if the server has them. Returns False if not, but this computer
        can use its own to reach the same database server. Raises an exception if that
        is not certain: the same name can mean something else here, and a restore
        deletes the database it finds.

        Args:
            tools: Names or paths of the tools
            server_db_host: Database host as seen from the SSH server, if not db_host
        """
        db_host = config.get("db_host") or "localhost"
        server_db_host = server_db_host or db_host
        server_address = ssh.get_transport().getpeername()[0]
        key = (server_address, server_db_host, db_host, tools)
        if key in self._tool_locations:
            return self._tool_locations[key]

        check = "; ".join(
            f"command -v {shlex.quote(tool)} >/dev/null 2>&1 || echo {shlex.quote(tool)}" for tool in tools
        )
        status, output, error = self._run_remote(ssh, check)
        if status != 0:
            raise Exception(f"Could not check the server for {', '.join(tools)}: {error}")
        missing = output.split()
        if missing:
            names = " or ".join(os.path.basename(tool) for tool in missing)
            problem = self._find_address_problem(ssh, server_address, server_db_host, db_host)
            if problem:
                raise Exception(
                    f"The server has no {names}, and this computer cannot be used instead: {problem} "
                    f"Install the PostgreSQL client tools on the server (package postgresql-client)."
                )
            self.log(
                f"The server has no {names}. Using this computer's PostgreSQL tools, "
                f"connected directly to {db_host}."
            )
        self._tool_locations[key] = not missing
        return not missing

    def _find_address_problem(self, ssh, server_address, server_db_host, db_host):
        """Say why db_host here may not be the same as server_db_host on an SSH server, or return None"""
        def is_loopback(address):
            return address == "::1" or address.startswith("127.")

        try:
            here = {info[4][0] for info in socket.getaddrinfo(db_host, None)}
        except OSError as e:
            return f"it cannot find the database host {db_host} ({e.strerror or e})."
        if any(is_loopback(address) for address in here):
            return f"here, the database host {db_host} means this computer."

        _, output, _ = self._run_remote(ssh, f"getent ahosts {shlex.quote(server_db_host)}")
        there = {line.split()[0] for line in output.splitlines() if line.strip()}
        if any(is_loopback(address) for address in there):
            there.add(server_address)  # The database runs on the SSH server itself
        if not there:
            return f"the server did not say which address {server_db_host} has, so it could be another database."
        if not here & there:
            return (
                f"{db_host} is {', '.join(sorted(here))} here, but {', '.join(sorted(there))} "
                f"on the server, so it could be another database."
            )
        return None

    @staticmethod
    def _pg_shell_command(config, program, *args, db_host=None):
        """Build a shell command that runs a PostgreSQL tool with the connection's login"""
        command = shlex.join([
            program,
            "-h", db_host or config.get("db_host") or "localhost",
            "-p", str(config.get("db_port") or 5432),
            "-U", config.get("db_user") or "odoo",
            *args,
        ])
        if config.get("db_password"):
            command = f"PGPASSWORD={shlex.quote(config['db_password'])} {command}"
        return command

    def _run_psql(self, config, sql, database=None, single_transaction=False, ssh=None,
                  connect_timeout=None, server_db_host=None):
        """Run SQL from wherever the restore runs and return (exit_status, stdout, stderr).

        Remote restores run psql on the SSH server, so db_host must be resolved
        there too. If the server has no psql, it runs here, but only after checking
        that db_host is the same database server. server_db_host is the database host
        as seen from the SSH server, if not db_host.
        """
        ssh_conn = None
        if ssh is None and config.get("use_ssh") and config.get("ssh_connection_id"):
            ssh_conn = self.conn_manager.get_ssh_connection(config["ssh_connection_id"])
        client = ssh
        if ssh_conn:
            client = self._get_ssh_client(ssh_conn, timeout=10 if connect_timeout else None)
        try:
            return self._run_psql_with(
                client, config, sql, database, single_transaction, connect_timeout, server_db_host
            )
        finally:
            if ssh_conn:
                client.close()

    def _run_psql_with(self, ssh, config, sql, database, single_transaction, connect_timeout, server_db_host):
        """Run SQL for _run_psql, over SSH unless ssh is None"""
        on_server = ssh is not None and self._server_has_tools(
            config, ssh, "psql", server_db_host=server_db_host
        )
        db_host = config.get("db_host") or "localhost"
        cmd = [
            "psql",
            "-h", server_db_host or db_host if on_server else db_host,
            "-p", str(config.get("db_port") or 5432),
            "-U", config.get("db_user") or "odoo",
            "-d", database or config["db_name"],
            "-X", "-q", "-t", "-A",
            "-v", "ON_ERROR_STOP=1",
        ]
        if single_transaction:
            cmd.append("-1")
        if connect_timeout:
            cmd.append("-w")  # Fail rather than wait for a password prompt
        cmd += ["-f", "-"]
        password = config.get("db_password")

        if not on_server:
            env = os.environ.copy()
            if password:
                env["PGPASSWORD"] = password
            if connect_timeout:
                env["PGCONNECT_TIMEOUT"] = str(connect_timeout)
            result = subprocess.run(cmd, env=env, input=sql, capture_output=True, text=True)
            return result.returncode, result.stdout, result.stderr.strip()

        remote_cmd = shlex.join(cmd)
        if password:
            remote_cmd = f"PGPASSWORD={shlex.quote(password)} {remote_cmd}"
        if connect_timeout:
            remote_cmd = f"PGCONNECT_TIMEOUT={connect_timeout} {remote_cmd}"
        return self._run_remote(ssh, remote_cmd, stdin_data=sql)

    def _drop_database(self, config, ssh=None):
        """Drop the target database, disconnecting any active sessions"""
        db_name = config["db_name"]
        identifier = '"' + db_name.replace('"', '""') + '"'
        literal = "'" + db_name.replace("'", "''") + "'"

        self.log(f"Force dropping existing database: {db_name}...")
        # FORCE disconnects sessions as part of the drop, so clients that
        # reconnect immediately (e.g. monitoring addons) cannot block it
        status, _, error = self._run_psql(
            config, f"DROP DATABASE IF EXISTS {identifier} WITH (FORCE);",
            database="postgres", ssh=ssh,
        )
        if status != 0 and "syntax error" in error.lower():
            # PostgreSQL 12 and older do not support FORCE
            self.log("Server does not support DROP DATABASE ... FORCE, disconnecting sessions first")
            status, _, error = self._run_psql(
                config,
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                f"WHERE datname = {literal} AND pid <> pg_backend_pid();\n"
                f"DROP DATABASE IF EXISTS {identifier};",
                database="postgres", ssh=ssh,
            )
        if status != 0:
            raise Exception(f"Failed to drop database {db_name}: {error}")

    def check_remote_disk_space(self, ssh, path, estimated_size_mb):
        """Check if remote server has enough disk space for backup"""
        try:
            # Get available space in /tmp
            stdin, stdout, stderr = ssh.exec_command(
                "df -BM /tmp | tail -1 | awk '{print $4}'"
            )
            available_space = stdout.read().decode().strip()
            # Remove 'M' suffix and convert to integer
            available_mb = int(available_space.rstrip("M"))

            # Add 20% safety margin to estimated size
            required_mb = int(estimated_size_mb * 1.2)

            if available_mb < required_mb:
                return False, available_mb, required_mb
            return True, available_mb, required_mb
        except Exception as e:
            self.log(f"Warning: Could not check disk space: {e}", "warning")
            return True, 0, 0  # Proceed anyway if check fails

    def estimate_compressed_size(self, ssh, path, is_database=False):
        """Estimate compressed size of a directory or database"""
        try:
            if is_database:
                # For database, get the database size from PostgreSQL
                return 100  # Default estimate for database
            else:
                # Check if path is valid
                if not path:
                    self.log("Warning: Path is empty, using default estimate", "warning")
                    return 100
                # For filestore, get directory size
                _, output, _ = self._run_remote(ssh, f"du -sm '{path}' | cut -f1", cancellable=True)
                output = output.strip()
                if not output or not output.isdigit():
                    self.log(f"Warning: Could not get size for {path}, using default estimate", "warning")
                    return 100
                size_mb = int(output)
                # Estimate compression ratio (typically 30-50% for filestore)
                compressed_estimate = size_mb * 0.4
                return compressed_estimate
        except OperationCancelled:
            raise
        except Exception as e:
            self.log(f"Warning: Could not estimate size: {e}", "warning")
            return 100  # Default conservative estimate

    def backup_database(self, config):
        """Backup PostgreSQL database"""
        self.log(f"Backing up database: {config['db_name']}...")
        self.update_progress(20, "Backing up database...")

        # Run pg_dump on the PostgreSQL server or the Odoo server if there is SSH access
        pg_ssh_conn = self._pg_ssh_connection(config)
        if pg_ssh_conn or (config.get("use_ssh") and config.get("ssh_connection_id")):
            return self._backup_remote_database(config, pg_ssh_conn)
        else:
            return self._backup_local_database(config)

    def _pg_ssh_connection(self, config):
        """Get the SSH login for the PostgreSQL server, or None if it is not usable"""
        if not config.get("pg_ssh_host"):
            return None
        if not config.get("pg_ssh_username"):
            self.log("PG SSH Host is set but PG SSH Username is not, so it is not used", "warning")
            return None
        if not config.get("pg_ssh_password") and not config.get("pg_ssh_key_path"):
            self.log("PG SSH Host is set but has no password or key, so it is not used", "warning")
            return None
        return {
            "host": config["pg_ssh_host"],
            "port": config.get("pg_ssh_port") or 22,
            "username": config["pg_ssh_username"],
            "password": config.get("pg_ssh_password"),
            "key_path": config.get("pg_ssh_key_path"),
        }

    def _backup_local_database(self, config):
        """Backup database using local pg_dump"""
        dump_file = os.path.join(self.temp_dir, f"{config['db_name']}.sql")

        self.log(f"Running pg_dump for database: {config['db_name']}...")

        env = os.environ.copy()
        if config.get("db_password"):
            env["PGPASSWORD"] = config["db_password"]

        cmd = [
            "pg_dump",
            "-h",
            config["db_host"],
            "-p",
            str(config["db_port"]),
            "-U",
            config["db_user"],
            "-d",
            config["db_name"],
            "-f",
            dump_file,
            "--no-owner",
            "--no-acl",
        ]

        # Capture output
        result = self._run_local(cmd, env)
        if result.returncode != 0:
            error_msg = result.stderr.strip() if result.stderr else "Unknown error"
            self.log(f"pg_dump failed: {error_msg}", "error")
            raise Exception(f"pg_dump failed: {error_msg}")

        # Verify dump file was created and has content
        if not os.path.exists(dump_file):
            raise Exception(f"pg_dump did not create dump file: {dump_file}")

        dump_size = os.path.getsize(dump_file)
        if dump_size == 0:
            raise Exception(f"pg_dump created empty dump file - database may not exist or be empty")

        self.log(f"Database dump created: {dump_size / 1024 / 1024:.1f} MB")
        self.update_progress(40, "Database backup complete")
        return dump_file

    def _backup_remote_database(self, config, pg_ssh_conn=None):
        """Backup database by running pg_dump on the remote server via SSH

        This is much faster than running pg_dump locally against a remote database:
        - pg_dump runs locally on the server (fast localhost connection)
        - Output is compressed on the server (faster transfer)
        - Single compressed file transfer instead of streaming raw data

        If pg_ssh_conn is given, connects directly to the PostgreSQL server.
        Otherwise, connects to the Odoo server and runs pg_dump from there.
        If the server has no pg_dump, runs it here instead.
        """
        if pg_ssh_conn:
            ssh_conn = pg_ssh_conn
            # When on the PG server, connect to localhost
            dump_db_host = "localhost"
            self.log(f"Running pg_dump on PostgreSQL server ({pg_ssh_conn['host']})...")
        else:
            # Fall back to Odoo server SSH
            ssh_conn = self.conn_manager.get_ssh_connection(config["ssh_connection_id"])
            if not ssh_conn:
                self.log("Error: SSH connection not found, falling back to local pg_dump", "warning")
                return self._backup_local_database(config)
            dump_db_host = config.get("db_host") or "localhost"
            self.log(f"Running pg_dump on Odoo server (connecting to {dump_db_host})...")

        ssh = None
        remote_dump = None
        try:
            try:
                ssh = self._get_ssh_client(ssh_conn)
            except Exception as e:
                server = "PostgreSQL server" if pg_ssh_conn else "Odoo server"
                raise Exception(f"SSH login to the {server} ({ssh_conn['host']}) failed: {e}")

            # Remote temp file for the dump (compressed for faster transfer)
            remote_dump = f"/tmp/pgdump_{config['db_name']}_{self.timestamp}.sql.gz"
            local_dump_gz = os.path.join(self.temp_dir, f"{config['db_name']}.sql.gz")
            local_dump = os.path.join(self.temp_dir, f"{config['db_name']}.sql")

            # Build pg_dump command to run on the remote server with gzip compression
            db_name = config["db_name"]

            # Detect PostgreSQL server version and use matching pg_dump binary
            # (only needed when running from Odoo server with potential version mismatch)
            pg_dump_bin = "pg_dump"  # default
            if not pg_ssh_conn:
                # Running from Odoo server - may need versioned pg_dump
                _, version_output, _ = self._run_remote(ssh, self._pg_shell_command(
                    config, "psql", "-d", db_name, "-t", "-A", "-c", "SHOW server_version_num;"
                ))
                version_output = version_output.strip()
                if version_output and version_output.isdigit():
                    major_version = int(version_output) // 10000
                    versioned_bin = f"/usr/lib/postgresql/{major_version}/bin/pg_dump"
                    # Check if versioned binary exists
                    stdin, stdout, stderr = ssh.exec_command(f"test -x {versioned_bin} && echo yes")
                    if stdout.read().decode().strip() == "yes":
                        pg_dump_bin = versioned_bin
                        self.log(f"Using PostgreSQL {major_version} pg_dump: {pg_dump_bin}")

            # Run pg_dump with gzip compression
            # Use pipefail so we get pg_dump's exit status, not gzip's
            if not self._server_has_tools(config, ssh, pg_dump_bin, server_db_host=dump_db_host):
                ssh.close()
                ssh = remote_dump = None  # Nothing to clean up there
                return self._backup_local_database(config)

            pg_dump_cmd = self._pg_shell_command(
                config, pg_dump_bin, "-d", db_name, "--no-owner", "--no-acl", db_host=dump_db_host
            )
            pg_dump_cmd = f"set -o pipefail; {pg_dump_cmd} | gzip > {shlex.quote(remote_dump)}"

            self.log(f"Executing pg_dump (with compression)...")
            # Always check stderr for warnings/errors
            exit_status, _, error_msg = self._run_remote(
                ssh, f"bash -c {shlex.quote(pg_dump_cmd)}", cancellable=True
            )
            if error_msg:
                self.log(f"pg_dump stderr: {error_msg}", "warning")

            if exit_status != 0:
                self.log(f"Remote pg_dump failed with exit code {exit_status}", "error")
                raise Exception(f"Remote pg_dump failed: {error_msg or 'unknown error'}")

            self.log("pg_dump completed, downloading compressed dump file...")
            self.update_progress(30, "Downloading database dump...")

            # Download the compressed dump file via SFTP
            sftp = ssh.open_sftp()
            try:
                # Get file size for progress info
                stat = sftp.stat(remote_dump)
                file_size_mb = stat.st_size / (1024 * 1024)
                self.log(f"Compressed dump file size: {file_size_mb:.1f} MB")

                sftp.get(remote_dump, local_dump_gz, callback=self.sftp_callback)
                self.log("Download complete")
            finally:
                sftp.close()

            # Clean up remote temp file
            self.log("Cleaning up remote temporary file...")
            self._discard_remote(ssh, remote_dump)

            # Decompress locally
            self.log("Decompressing dump file...")
            import gzip
            with gzip.open(local_dump_gz, 'rb') as f_in:
                with self.open_cancellable(local_dump, 'wb') as f_out:
                    shutil.copyfileobj(f_in, f_out)

            # Remove compressed file
            os.remove(local_dump_gz)

            # Verify dump file was created and has content
            if not os.path.exists(local_dump):
                raise Exception(f"Dump file was not created: {local_dump}")

            dump_size = os.path.getsize(local_dump)
            if dump_size == 0:
                raise Exception(f"Dump file is empty - database may not exist or be empty")

            self.log(f"Database dump created: {dump_size / 1024 / 1024:.1f} MB")
            self.update_progress(40, "Database backup complete")
            return local_dump

        except Exception as e:
            if not isinstance(e, OperationCancelled):
                self.log(f"Error during remote database backup: {str(e)}", "error")
            self._discard_remote(ssh, remote_dump)
            raise

    def _discard_remote(self, ssh, *paths):
        """Delete remote temporary files, waiting until they are gone, and disconnect"""
        if not ssh:
            return
        try:
            files = [shlex.quote(path) for path in paths if path]
            if files:
                self._run_remote(ssh, f"rm -rf {' '.join(files)}")
        except Exception:
            pass  # Already disconnected, or the connection is what failed
        finally:
            ssh.close()

    def backup_filestore(self, config):
        """Backup Odoo filestore"""
        filestore_path = config.get("filestore_path")

        if not filestore_path:
            self.log("Warning: Filestore path not specified", "warning")
            return None

        # Check if we need to use SSH
        if config.get("use_ssh") and config.get("ssh_connection_id"):
            return self._backup_remote_filestore(config, filestore_path)
        else:
            return self._backup_local_filestore(config, filestore_path)

    def _backup_remote_filestore(self, config, filestore_path):
        """Backup remote filestore via SSH"""
        # Get SSH connection details
        ssh_conn = self.conn_manager.get_ssh_connection(config["ssh_connection_id"])
        if not ssh_conn:
            raise Exception("Filestore backup failed: SSH connection not found")

        # Build full filestore path with database name if needed
        db_name = config.get("db_name", "")
        full_filestore_path = self._full_filestore_path(filestore_path, db_name)
        self.log(f"Backing up remote filestore via SSH: {full_filestore_path}...")
        self.update_progress(50, "Backing up remote filestore...")

        try:
            ssh = self._get_ssh_client(ssh_conn)

            # Create remote tar archive
            archive_name = os.path.join(self.temp_dir, "filestore.tar.gz")
            remote_temp = f"/tmp/filestore_{self.timestamp}.tar.gz"

            # Check filestore path
            self.log("Checking remote filestore path...")
            stdin, stdout, stderr = ssh.exec_command(f"test -d '{full_filestore_path}'")
            if stdout.channel.recv_exit_status() != 0:
                ssh.close()
                raise Exception(
                    f"Filestore path does not exist on the server: {full_filestore_path}. "
                    f"Correct the path, or choose a database-only backup."
                )

            # Estimate and check disk space
            self.log("Estimating backup size...")
            estimated_size = self.estimate_compressed_size(
                ssh, full_filestore_path, is_database=False
            )

            has_space, available_mb, required_mb = self.check_remote_disk_space(
                ssh, "/tmp", estimated_size
            )

            if not has_space:
                error_msg = f"Insufficient disk space on remote server!\n"
                error_msg += f"Available: {available_mb}MB, Required: {required_mb}MB"
                self.log(error_msg, "error")
                ssh.close()
                raise Exception(error_msg)

            self.log(
                f"Disk space check passed (Available: {available_mb}MB, Required: {required_mb}MB)"
            )
            self.log("Creating remote archive...")

            try:
                exit_status, _, error_msg = self._run_remote(
                    ssh, f"cd '{full_filestore_path}' && tar -czf {remote_temp} .", cancellable=True
                )
            except OperationCancelled:
                self._discard_remote(ssh, remote_temp)
                raise

            if exit_status == 1:
                # tar exits 1 when files changed while being read, which is
                # normal on a live server. The archive is still usable.
                self.log(f"Warning during archive creation: {error_msg}", "warning")
            elif exit_status != 0:
                self._discard_remote(ssh, remote_temp)
                raise Exception(f"Error creating remote archive: {error_msg}")

            try:
                # Download the archive via SFTP
                self.log("Downloading filestore archive...")
                sftp = ssh.open_sftp()
                sftp.get(remote_temp, archive_name, callback=self.sftp_callback)
                sftp.close()

                self.log("Remote filestore backed up successfully")
                self.update_progress(70, "Filestore backup complete")
                return archive_name

            finally:
                # Always clean up remote temp file
                self.log("Cleaning up remote temporary files...")
                self._discard_remote(ssh, remote_temp)

        except Exception as e:
            # Fail the backup rather than report success without the filestore
            if not isinstance(e, OperationCancelled):
                self.log(f"Error backing up remote filestore: {str(e)}", "error")
            raise

    def _backup_local_filestore(self, config, filestore_path):
        """Backup local filestore"""
        # Build the complete filestore path with database name
        db_name = config.get("db_name", "")
        if db_name:
            full_filestore_path = self._full_filestore_path(filestore_path, db_name)
        else:
            full_filestore_path = filestore_path

        if not os.path.exists(full_filestore_path):
            self.log(
                f"Warning: Local filestore path does not exist: {full_filestore_path}",
                "warning",
            )
            return None

        self.log(f"Backing up local filestore: {full_filestore_path}...")
        self.update_progress(50, "Backing up filestore...")

        # Create tar archive of filestore
        archive_name = os.path.join(self.temp_dir, "filestore.tar.gz")
        with self.open_cancellable(archive_name, "wb") as f:
            with tarfile.open(fileobj=f, mode="w:gz") as tar:
                tar.add(full_filestore_path, arcname="filestore")

        self.log(f"Filestore backed up successfully")
        self.update_progress(70, "Filestore backup complete")
        return archive_name

    @staticmethod
    def backup_file_name(config, timestamp):
        """Get the file name for a backup: backup_name if set, else database and time"""
        name = (config.get("backup_name") or "").strip()
        if not name:
            return f"backup_{config['db_name'].upper()}_{timestamp}.tar.gz"
        if name in (".", "..") or os.path.basename(name) != name:
            raise ValueError(f"The backup file name cannot contain a folder: {name}")
        if not name.lower().endswith((".tar.gz", ".tgz")):
            name += ".tar.gz"
        return name

    def create_backup_archive(self, config, db_dump, filestore_archive):
        """Create combined backup archive"""
        backup_name = self.backup_file_name(config, self.timestamp)
        # Use temp_dir if backup_dir is None or not specified
        backup_dir = config.get("backup_dir") or self.temp_dir
        backup_path = os.path.join(backup_dir, backup_name)

        self.log(f"Creating backup archive: {backup_name}...")
        self.update_progress(80, "Creating archive...")

        # Validate that we have something to backup
        if not db_dump and not filestore_archive:
            raise Exception("No database dump or filestore to archive")

        # Validate db_dump file if provided
        if db_dump:
            if not os.path.exists(db_dump):
                raise Exception(f"Database dump file not found: {db_dump}")
            dump_size = os.path.getsize(db_dump)
            if dump_size == 0:
                raise Exception(f"Database dump file is empty: {db_dump}")
            self.log(f"Database dump size: {dump_size / 1024 / 1024:.1f} MB")

        # Create metadata file
        metadata = {
            "timestamp": self.timestamp,
            "db_name": config["db_name"],
            "odoo_version": config.get("odoo_version", "unknown"),
            "has_database": db_dump is not None,
            "has_filestore": filestore_archive is not None,
        }

        metadata_file = os.path.join(self.temp_dir, "metadata.json")
        with open(metadata_file, "w") as f:
            json.dump(metadata, f, indent=2)

        # Create combined archive. It gets its real name only when complete, so that a
        # partial file never looks usable or replaces an earlier backup of that name.
        partial_path = backup_path + ".part"
        try:
            with self.open_cancellable(partial_path, "wb") as f:
                with tarfile.open(fileobj=f, mode="w:gz") as tar:
                    tar.add(metadata_file, arcname="metadata.json")
                    if db_dump:
                        tar.add(db_dump, arcname="database.sql")
                        self.log("Added database.sql to archive")
                    if filestore_archive:
                        tar.add(filestore_archive, arcname="filestore.tar.gz")
                        self.log("Added filestore.tar.gz to archive")
            os.replace(partial_path, backup_path)
        except Exception:
            if os.path.exists(partial_path):
                os.remove(partial_path)
            raise

        # Verify archive was created and has content
        archive_size = os.path.getsize(backup_path)
        self.log(f"Archive size: {archive_size / 1024 / 1024:.1f} MB")

        # List archive contents for verification
        with tarfile.open(backup_path, "r:gz") as tar:
            contents = tar.getnames()
            self.log(f"Archive contents: {contents}")

        self.log(f"Backup complete: {backup_path}", "success")
        self.update_progress(90, "Backup archive created")
        return backup_path

    def extract_backup(self, backup_file):
        """Extract backup archive"""
        self.log(f"Extracting backup: {os.path.basename(backup_file)}...")
        self.update_progress(10, "Extracting backup...")

        extract_dir = os.path.join(self.temp_dir, "extract")
        os.makedirs(extract_dir, exist_ok=True)

        # Try to detect actual file type regardless of extension
        # First try as zip
        try:
            with self.open_cancellable(backup_file, "rb") as f, zipfile.ZipFile(f, "r") as zf:
                self.log("Detected ZIP format, extracting...")
                zf.extractall(extract_dir)
        except zipfile.BadZipFile:
            # Not a zip, try tar.gz
            try:
                with self.open_cancellable(backup_file, "rb") as f, tarfile.open(fileobj=f, mode="r:gz") as tar:
                    self.log("Detected TAR.GZ format, extracting...")
                    tar.extractall(extract_dir)
            except tarfile.ReadError:
                # Try regular tar
                try:
                    with self.open_cancellable(backup_file, "rb") as f, tarfile.open(fileobj=f, mode="r") as tar:
                        self.log("Detected TAR format, extracting...")
                        tar.extractall(extract_dir)
                except OperationCancelled:
                    raise
                except Exception:
                    raise Exception(
                        f"Unable to extract {backup_file}. File format not recognized."
                    )

        # Read metadata
        metadata_file = os.path.join(extract_dir, "metadata.json")
        if os.path.exists(metadata_file):
            with open(metadata_file, "r") as f:
                metadata = json.load(f)
        else:
            metadata = {}

        # Find files
        files = os.listdir(extract_dir)
        self.log(f"Extracted files: {files}")
        from_docker_export = metadata.get("type") == "docker_export" or "docker-compose.yml" in files
        db_dump = None
        filestore_archive = None

        for file in files:
            full_path = os.path.join(extract_dir, file)
            if from_docker_export and file.endswith((".sql", ".dump")):
                # Its neutralize.sql is not a database dump
                continue
            if file.endswith(".sql"):
                db_dump = full_path
                # Log file size to verify it's not empty
                file_size = os.path.getsize(full_path)
                self.log(f"Found SQL dump: {file} ({file_size / 1024 / 1024:.1f} MB)")
            elif file.endswith(".dump"):
                # PostgreSQL custom format - requires pg_restore
                db_dump = full_path
                file_size = os.path.getsize(full_path)
                self.log(f"Found custom format dump: {file} ({file_size / 1024 / 1024:.1f} MB)")
            elif "filestore" in file and file.endswith(".tar.gz"):
                filestore_archive = full_path
                file_size = os.path.getsize(full_path)
                self.log(f"Found filestore archive: {file} ({file_size / 1024 / 1024:.1f} MB)")

        if from_docker_export:
            metadata["type"] = "docker_export"
        elif not db_dump:
            self.log(f"Warning: No database dump found in backup. Files: {files}", "warning")

        self.update_progress(20, "Backup extracted")
        return db_dump, filestore_archive, metadata

    def restore_database(self, config, db_dump):
        """Restore PostgreSQL database"""
        self.log(f"Restoring database: {config['db_name']}...")
        self.update_progress(30, "Restoring database...")

        # Check if this is a remote connection - if so, run restore on the server
        if config.get("use_ssh") and config.get("ssh_connection_id"):
            return self._restore_remote_database(config, db_dump)
        else:
            return self._restore_local_database(config, db_dump)

    def _restore_local_database(self, config, db_dump):
        """Restore database using local psql or pg_restore"""
        try:
            # Validate dump file exists and has content
            if not os.path.exists(db_dump):
                raise Exception(f"Database dump file not found: {db_dump}")

            dump_size = os.path.getsize(db_dump)
            if dump_size == 0:
                raise Exception(f"Database dump file is empty: {db_dump}")

            self.log(f"Dump file: {db_dump} ({dump_size / 1024 / 1024:.1f} MB)")

            # Determine if this is SQL (plain) or custom format
            is_custom_format = db_dump.endswith('.dump')
            if not is_custom_format:
                # Check file header to detect format
                with open(db_dump, 'rb') as f:
                    header = f.read(5)
                    # Custom format starts with PGDMP
                    if header == b'PGDMP':
                        is_custom_format = True
                        self.log("Detected PostgreSQL custom dump format")

            env = os.environ.copy()
            if config.get("db_password"):
                env["PGPASSWORD"] = config["db_password"]

            if not is_custom_format:
                self._remove_unsupported_setting(config, db_dump)

            # Check if database exists
            check_cmd = [
                "psql",
                "-h",
                config["db_host"],
                "-p",
                str(config["db_port"]),
                "-U",
                config["db_user"],
                "-lqt",
            ]

            result = subprocess.run(check_cmd, env=env, capture_output=True, text=True)
            # Parse psql -lqt output more carefully - each line has: name | owner | encoding | ...
            # We need exact match on the database name (first column, stripped)
            db_exists = False
            for line in result.stdout.split('\n'):
                parts = line.split('|')
                if parts and parts[0].strip() == config["db_name"]:
                    db_exists = True
                    break

            # From here on the existing database is gone, even if this is cancelled
            self.check_cancelled()
            self._database_replaced = True
            if db_exists:
                self._drop_database(config)

            # Create database
            self.log(f"Creating database: {config['db_name']}...")
            create_cmd = [
                "createdb",
                "-h",
                config["db_host"],
                "-p",
                str(config["db_port"]),
                "-U",
                config["db_user"],
                config["db_name"],
            ]
            result = subprocess.run(create_cmd, env=env, capture_output=True, text=True)
            if result.returncode != 0:
                error_msg = result.stderr.strip() if result.stderr else "Unknown error"
                self.log(f"createdb stderr: {error_msg}", "error")
                raise subprocess.CalledProcessError(result.returncode, create_cmd, result.stdout, result.stderr)

            # Restore database - use pg_restore for custom format, psql for plain SQL
            self.update_progress(50, "Importing database data...")

            if is_custom_format:
                self.log("Using pg_restore for custom format dump...")
                restore_cmd = [
                    "pg_restore",
                    "-h",
                    config["db_host"],
                    "-p",
                    str(config["db_port"]),
                    "-U",
                    config["db_user"],
                    "-d",
                    config["db_name"],
                    "--no-owner",
                    "--no-acl",
                    "-v",  # Verbose to see progress
                    db_dump,
                ]
            else:
                self.log("Using psql for plain SQL dump...")
                restore_cmd = [
                    "psql",
                    "-h",
                    config["db_host"],
                    "-p",
                    str(config["db_port"]),
                    "-U",
                    config["db_user"],
                    "-d",
                    config["db_name"],
                    "-f",
                    db_dump,
                    "-v", "ON_ERROR_STOP=1",  # Stop on first error
                ]

            # Capture output
            result = self._run_local(restore_cmd, env)

            # Log any stderr output for debugging
            if result.stderr:
                # Filter out common noise
                stderr_lines = result.stderr.strip().split('\n')
                important_lines = [l for l in stderr_lines if l and not l.startswith('SET') and 'NOTICE:' not in l]
                if important_lines:
                    self.log(f"Restore output: {' | '.join(important_lines[:5])}", "info")

            if result.returncode != 0:
                error_msg = result.stderr.strip() if result.stderr else "Unknown error"
                self.log(f"Restore failed: {error_msg}", "error")
                raise subprocess.CalledProcessError(result.returncode, restore_cmd, result.stdout, result.stderr)

            # Verify restore worked by checking table count
            verify_cmd = [
                "psql",
                "-h",
                config["db_host"],
                "-p",
                str(config["db_port"]),
                "-U",
                config["db_user"],
                "-d",
                config["db_name"],
                "-t",
                "-c",
                "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public';"
            ]
            result = subprocess.run(verify_cmd, env=env, capture_output=True, text=True)
            if result.returncode == 0:
                table_count = result.stdout.strip()
                self.log(f"Database restored with {table_count} tables in public schema")
                if int(table_count) == 0:
                    self.log("WARNING: No tables found after restore - the dump file may be invalid", "warning")

            self.log(f"Database restored successfully")
            self.update_progress(70, "Database restore complete")
            return True

        except OperationCancelled:
            raise
        except Exception as e:
            self.log(f"Error restoring database: {str(e)}", "error")
            raise

    def _remove_unsupported_setting(self, config, db_dump):
        """Make a dump from pg_dump 17 or later usable on older servers.

        It starts with a setting they do not know, which would stop the import after
        the existing database is already gone.
        """
        setting = b"\nSET transaction_timeout = 0;\n"
        with open(db_dump, "r+b") as f:
            position = f.read(10_000).find(setting)
            if position < 0:
                return
            status, version, error = self._run_psql(
                dict(config, use_ssh=False), "SHOW server_version_num;", database="postgres"
            )
            if status != 0:
                raise Exception(f"Could not connect to the database server: {error}")
            if int(version) < 170000:
                f.seek(position)
                # Same length, because the rest of the file stays in place
                f.write(b"\n-- " + setting[4:])

    def _restore_remote_database(self, config, db_dump):
        """Restore database by running psql on the remote server via SSH

        This uploads the dump file and runs psql on the remote server,
        which is necessary when the database is only accessible from there.
        If the server has no psql, runs it here instead.
        """
        ssh_conn = self.conn_manager.get_ssh_connection(config["ssh_connection_id"])
        if not ssh_conn:
            self.log("Error: SSH connection not found, falling back to local restore", "warning")
            return self._restore_local_database(config, db_dump)

        self.log("Running database restore on remote server...")

        ssh = None
        remote_dump = remote_dump_gz = None
        try:
            ssh = self._get_ssh_client(ssh_conn)
            if not self._server_has_tools(config, ssh, "psql", "createdb"):
                ssh.close()
                ssh = None  # Nothing to clean up there
                return self._restore_local_database(config, db_dump)

            # Upload the dump file to the remote server (compressed for speed)
            remote_dump = f"/tmp/pgrestore_{config['db_name']}_{self.timestamp}.sql"
            remote_dump_gz = f"{remote_dump}.gz"
            local_dump_gz = f"{db_dump}.gz"

            # Compress the dump file locally for faster upload
            self.log("Compressing dump file for upload...")
            import gzip
            with self.open_cancellable(db_dump, 'rb') as f_in:
                with gzip.open(local_dump_gz, 'wb') as f_out:
                    shutil.copyfileobj(f_in, f_out)

            # Get file sizes for logging
            local_size_mb = os.path.getsize(local_dump_gz) / (1024 * 1024)
            self.log(f"Compressed dump file size: {local_size_mb:.1f} MB")

            # Upload via SFTP
            self.log("Uploading dump file to remote server...")
            self.update_progress(35, "Uploading database dump...")
            sftp = ssh.open_sftp()
            try:
                sftp.put(local_dump_gz, remote_dump_gz, callback=self.sftp_callback)
            finally:
                sftp.close()

            # Clean up local compressed file
            os.remove(local_dump_gz)

            # Decompress on remote server
            self.log("Decompressing dump file on remote server...")
            self._run_remote(
                ssh, f"gunzip -f {shlex.quote(remote_dump_gz)}", "Failed to decompress dump file", cancellable=True
            )

            db_name = config["db_name"]

            # Check if database exists
            self.log("Checking if database exists...")
            _, db_list, _ = self._run_remote(ssh, self._pg_shell_command(config, "psql", "-lqt"))

            db_exists = False
            for line in db_list.split('\n'):
                parts = line.split('|')
                if parts and parts[0].strip() == db_name:
                    db_exists = True
                    break

            # From here on the existing database is gone, even if this is cancelled
            self.check_cancelled()
            self._database_replaced = True
            if db_exists:
                self._drop_database(config, ssh=ssh)

            # Create database
            self.log(f"Creating database: {db_name}...")
            exit_status, _, error_msg = self._run_remote(
                ssh, self._pg_shell_command(config, "createdb", db_name)
            )
            if exit_status != 0:
                self.log(f"Remote createdb failed: {error_msg}", "error")
                raise Exception(f"Remote createdb failed: {error_msg}")

            # Restore database
            self.log("Restoring database from dump file...")
            self.update_progress(50, "Importing database data...")
            restore_cmd = self._pg_shell_command(
                config, "psql", "-d", db_name, "-f", remote_dump, "-q"
            )
            exit_status, _, error_msg = self._run_remote(ssh, restore_cmd, cancellable=True)

            # psql may return warnings but still succeed - only fail on actual errors
            if exit_status != 0:
                # Filter out common non-fatal warnings
                fatal_errors = [line for line in error_msg.split('\n')
                               if 'ERROR:' in line or 'FATAL:' in line]
                if fatal_errors:
                    self.log(f"Remote psql restore failed: {error_msg}", "error")
                    raise Exception(f"Remote psql restore failed: {error_msg}")
                else:
                    self.log(f"psql completed with warnings: {error_msg[:200]}...", "warning")

            # Clean up remote temp file
            self.log("Cleaning up remote temporary file...")
            self._discard_remote(ssh, remote_dump)

            self.log(f"Database restored successfully")
            self.update_progress(70, "Database restore complete")
            return True

        except Exception as e:
            if not isinstance(e, OperationCancelled):
                self.log(f"Error restoring remote database: {str(e)}", "error")
            self._discard_remote(ssh, remote_dump, remote_dump_gz)
            raise

    def restore_filestore(self, config, filestore_archive):
        """Restore Odoo filestore"""
        if not filestore_archive:
            self.log("No filestore to restore", "warning")
            return True

        filestore_path = config["filestore_path"]
        if not filestore_path:
            self.log("Warning: Filestore path not specified", "warning")
            return False
        if not config.get("db_name"):
            # The path would be the directory that holds the filestores of all databases
            raise Exception("The database name is needed to restore a filestore")

        # Check if we need to use SSH
        if config.get("use_ssh") and config.get("ssh_connection_id"):
            return self._restore_remote_filestore(config, filestore_path, filestore_archive)
        else:
            return self._restore_local_filestore(config, filestore_path, filestore_archive)
    
    def _restore_local_filestore(self, config, filestore_path, filestore_archive):
        """Restore filestore locally"""
        # Build full filestore path with database name using the normalize function
        db_name = config.get("db_name", "")
        if db_name:
            target_base_path = self._full_filestore_path(filestore_path, db_name)
        else:
            target_base_path = filestore_path

        self.log(f"Restoring filestore locally to: {target_base_path}...")
        self.update_progress(75, "Restoring filestore...")

        try:
            # Create parent directory if it doesn't exist
            os.makedirs(os.path.dirname(target_base_path), exist_ok=True)

            # Extract next to the target, not in /tmp: the filestore may not fit on
            # the system drive, and files can then be moved rather than copied
            with tempfile.TemporaryDirectory(
                prefix=".odoo_restore_", dir=os.path.dirname(target_base_path)
            ) as temp_dir:
                with self.open_cancellable(filestore_archive, "rb") as f, tarfile.open(fileobj=f, mode="r:gz") as tar:
                    # Extract to temp directory
                    tar.extractall(temp_dir)
                
                # Find the filestore before touching the existing one
                dirs = set()
                has_files = False
                for root, dir_names, file_names in os.walk(temp_dir):
                    has_files = has_files or bool(file_names)
                    for name in dir_names:
                        dirs.add(os.path.relpath(os.path.join(root, name), temp_dir))
                source = self._find_filestore_root(dirs, has_files)
                self.log(f"Found filestore in archive at: {source or '(top level)'}")

                # Last chance to cancel: replacing the filestore must not be interrupted
                self.check_cancelled()
                self._replace_local_filestore(
                    os.path.join(temp_dir, source) if source else temp_dir, target_base_path
                )

            self.log("Filestore restored successfully")
            self.update_progress(90, "Filestore restore complete")
            return True

        except OperationCancelled:
            raise
        except Exception as e:
            self.log(f"Error restoring filestore: {str(e)}", "error")
            raise

    @staticmethod
    def _find_filestore_root(dirs, has_files):
        """Find which directory of an extracted archive holds the filestore.

        Archives come in several layouts, where xx is a two-character hash
        directory: xx/, filestore/xx/, filestore/<db>/xx/ and <db>/xx/.

        Args:
            dirs: Relative paths of the directories in the archive
            has_files: Whether the archive contains any files

        Returns:
            Relative path of the filestore, "" for the top level
        """
        def children(path):
            return sorted(d for d in dirs if os.path.dirname(d) == path)

        def holds_hash_dirs(path):
            # Hash directories never have subdirectories. Checking that tells
            # them apart from a database that has a name like "ab".
            return any(
                re.fullmatch(r"[0-9a-f]{2}", os.path.basename(d)) and not children(d)
                for d in children(path)
            )

        for path in ["", "filestore"] + children("filestore") + children(""):
            if holds_hash_dirs(path):
                return path

        if has_files:
            raise Exception("Unable to determine filestore structure in archive")

        # An empty filestore is valid, e.g. when attachments are stored in the database
        return "filestore" if "filestore" in dirs else ""

    def _replace_local_filestore(self, source_path, target_path):
        """Replace target_path with the contents of source_path"""
        if os.path.exists(target_path):
            self.log(f"Removing existing filestore: {target_path}")
            shutil.rmtree(target_path, ignore_errors=True)

        os.makedirs(target_path, exist_ok=True)
        if os.listdir(target_path):
            raise Exception(f"Could not remove existing filestore: {target_path}")

        for item in os.listdir(source_path):
            shutil.move(os.path.join(source_path, item), os.path.join(target_path, item))

    def _restore_remote_filestore(self, config, filestore_path, filestore_archive):
        """Restore filestore to remote server via SSH"""
        ssh_conn_id = config.get("ssh_connection_id")
        if not ssh_conn_id:
            raise Exception("Filestore restore failed: SSH connection ID not provided")
        
        ssh_conn = self.conn_manager.get_ssh_connection(ssh_conn_id)
        if not ssh_conn:
            raise Exception(f"Filestore restore failed: SSH connection {ssh_conn_id} not found")

        self.log(f"Restoring filestore to remote server via SSH: {filestore_path}...")
        self.update_progress(75, "Restoring filestore via SSH...")

        try:
            # Get SSH client connection
            ssh = self._get_ssh_client(ssh_conn)
            
            # Build full filestore path with database name if needed
            db_name = config.get("db_name", "")
            remote_target = self._full_filestore_path(filestore_path, db_name)
            # SFTP and quoted shell paths do not expand ~
            if remote_target.startswith("~/"):
                _, home, _ = self._run_remote(ssh, "echo $HOME", "Failed to find remote home directory")
                remote_target = os.path.join(home.strip(), remote_target[2:])
            remote_target = remote_target.rstrip("/")
            remote_parent = os.path.dirname(remote_target)
            self.log(f"Remote target path: {remote_target}")

            # Work next to the target, not in /tmp: the filestore may not fit on
            # the system drive, and it can then be renamed into place. Never work
            # inside the target, because that is deleted before the move.
            remote_temp_dir = os.path.join(remote_parent, f".odoo_restore_{uuid.uuid4().hex[:8]}")
            remote_archive = os.path.join(remote_temp_dir, "filestore.tar.gz")
            q_temp = shlex.quote(remote_temp_dir)
            q_target = shlex.quote(remote_target)
            
            self._run_remote(
                ssh, f"mkdir -p {q_temp}",
                f"Cannot create a directory in {remote_parent}. Please ensure the SSH user has "
                f"write permissions there, or update the filestore path in the connection settings",
            )
            
            # Upload the filestore archive to remote server
            self.log(f"Uploading filestore archive to remote server...")
            sftp = ssh.open_sftp()
            try:
                sftp.put(filestore_archive, remote_archive, callback=self.sftp_callback)
                self.log("Archive uploaded successfully")
            finally:
                sftp.close()
            
            # Extract the archive on the remote server
            self.log("Extracting filestore archive on remote server...")
            self._run_remote(
                ssh, f"cd {q_temp} && tar -xzf filestore.tar.gz && rm -f filestore.tar.gz",
                "Failed to extract archive", cancellable=True,
            )
            
            # Find the filestore before touching the existing one
            _, listing, _ = self._run_remote(
                ssh, f"cd {q_temp} && find . -mindepth 1 -maxdepth 4 -type d",
                "Failed to list extracted archive",
            )
            dirs = {os.path.normpath(line) for line in listing.splitlines() if line}
            _, first_file, _ = self._run_remote(
                ssh, f"cd {q_temp} && find . -type f -print -quit",
                "Failed to list extracted archive",
            )
            source = self._find_filestore_root(dirs, bool(first_file.strip()))
            self.log(f"Found filestore in archive at: {source or '(top level)'}")
            remote_source = os.path.join(remote_temp_dir, source) if source else remote_temp_dir
            
            # Only now that extraction succeeded, replace the existing filestore.
            # Last chance to cancel: replacing it must not be interrupted.
            self.check_cancelled()
            self.log(f"Moving filestore to target location...")
            self.log(f"Source: {remote_source}")
            self.log(f"Target: {remote_target}")
            q_source = shlex.quote(remote_source)
            self._run_remote(ssh, f"rm -rf {q_target}")
            status, leftover, _ = self._run_remote(ssh, f"test -e {q_target} && ls -A {q_target}")
            if leftover.strip():
                raise Exception(f"Could not remove existing filestore: {remote_target}")
            if status == 0:
                # Emptied but not removable, e.g. the target is a mount point
                move_cmd = f"cp -a {q_source}/. {q_target}/"
            else:
                move_cmd = f"mv {q_source} {q_target}"
            self._run_remote(ssh, move_cmd, "Failed to move filestore into place")
            
            # Clean up remote temp directory
            self.log("Cleaning up remote temporary files...")
            cleanup_cmd = f"rm -rf {q_temp}"
            stdin, stdout, stderr = ssh.exec_command(cleanup_cmd)
            stdout.read()
            
            self.log("Remote filestore restored successfully")
            self.update_progress(90, "Remote filestore restore complete")
            return True

        except Exception as e:
            if not isinstance(e, OperationCancelled):
                self.log(f"Error restoring remote filestore: {str(e)}", "error")
            # Try to clean up on error
            try:
                if 'q_temp' in locals():
                    self._run_remote(ssh, f"rm -rf {q_temp}")
            except Exception:
                pass
            raise

    def backup(self, config):
        """Create a complete backup (database + filestore)"""
        try:
            self.log("=== Starting Odoo Backup ===", "info")
            self.update_progress(0, "Starting backup...")

            # Check dependencies
            self.check_dependencies()

            # Backup database
            db_dump = None
            # Skip database if filestore_only is True
            if not config.get("filestore_only", False):
                db_dump = self.backup_database(config)

            # Backup filestore
            filestore_archive = None
            # Handle both old and new config formats
            # Skip filestore if db_only is True or if backup_filestore is explicitly False
            should_backup_filestore = not config.get("db_only", False) and config.get("backup_filestore", True)
            if should_backup_filestore:
                filestore_archive = self.backup_filestore(config)

            # Create combined archive
            backup_path = self.create_backup_archive(config, db_dump, filestore_archive)

            self.update_progress(100, "Backup completed!")
            self.log(f"=== Backup Complete: {backup_path} ===", "success")
            return backup_path

        except OperationCancelled:
            self.log("Backup cancelled", "warning")
            self.update_progress(0, "Backup cancelled")
            raise OperationCancelled("Backup cancelled. No backup file was created.") from None

        except Exception as e:
            self.log(f"Backup failed: {str(e)}", "error")
            self.update_progress(0, "Backup failed")
            raise

    def neutralize_database(self, config):
        """Neutralize database for non-production use"""
        try:
            self.log("=== Neutralizing Database ===", "warning")
            self.update_progress(85, "Neutralizing database...")
            
            # Imported here because the docker package imports this module
            from ..docker.neutralize_sql import CANCEL_QUEUE_JOBS_SQL, REMOVE_API_KEYS_SQL

            # Build the neutralization SQL queries
            # Using DO blocks to handle tables that might not exist (from optional modules)
            neutralize_sql = """
            -- Do not wait forever for an Odoo that is using the database
            SET LOCAL lock_timeout = '30s';

            -- Disable all outgoing mail servers and clear credentials
            UPDATE ir_mail_server
            SET active = false,
                smtp_user = NULL,
                smtp_pass = NULL,
                smtp_host = 'disabled.example.com',
                smtp_port = 25;

            -- Disable the "Use Custom Email Servers" system parameter
            UPDATE ir_config_parameter
            SET value = 'False'
            WHERE key = 'mail.use_email_servers';

            INSERT INTO ir_config_parameter (key, value)
            SELECT 'mail.use_email_servers', 'False'
            WHERE NOT EXISTS (
                SELECT 1 FROM ir_config_parameter
                WHERE key = 'mail.use_email_servers'
            );

            -- Disable all scheduled actions (crons)
            UPDATE ir_cron SET active = false;
            
            -- Clear all email queues
            DELETE FROM mail_mail WHERE state IN ('outgoing', 'exception', 'cancel');
            
            -- Clear email from fetchmail servers if module is installed
            DO $$
            BEGIN
                IF EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'fetchmail_server') THEN
                    UPDATE fetchmail_server SET active = false WHERE active = true;
                    UPDATE fetchmail_server 
                    SET "user" = NULL, 
                        password = NULL,
                        server = 'disabled.example.com'
                    WHERE active = false;
                END IF;
            END $$;
            
            -- Disable all payment providers if module is installed
            -- (the table was called payment_acquirer before Odoo 16, and Odoo 20
            -- replaced its state with an is_live switch)
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT FROM information_schema.columns
                    WHERE table_name = 'payment_provider' AND column_name = 'state'
                ) THEN
                    UPDATE payment_provider SET state = 'disabled' WHERE state != 'disabled';
                END IF;
                IF EXISTS (
                    SELECT FROM information_schema.columns
                    WHERE table_name = 'payment_provider' AND column_name = 'is_live'
                ) THEN
                    UPDATE payment_provider SET is_live = false;
                END IF;
                IF EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'payment_acquirer') THEN
                    UPDATE payment_acquirer SET state = 'disabled' WHERE state != 'disabled';
                END IF;
            END $$;
            
            -- Disable shipping carriers that connect to an outside service (UPS, FedEx...),
            -- and switch them to their test environment in case one is enabled again
            DO $$
            BEGIN
                IF EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'delivery_carrier') THEN
                    UPDATE delivery_carrier SET prod_environment = false;
                    UPDATE delivery_carrier SET active = false
                    WHERE delivery_type NOT IN ('fixed', 'base_on_rule');
                END IF;
            END $$;

            -- Disable outgoing webhooks (Odoo 17 and later)
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT FROM information_schema.columns
                    WHERE table_name = 'ir_act_server' AND column_name = 'webhook_url'
                ) THEN
                    UPDATE ir_act_server SET webhook_url = 'neutralization - disable webhook'
                    WHERE state = 'webhook';
                END IF;
            END $$;

            -- Disable website robots.txt indexing if website module is installed
            DO $$
            BEGIN
                IF EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'website') THEN
                    UPDATE website SET robots_txt = E'User-agent: *\\nDisallow: /' 
                    WHERE robots_txt IS NULL OR robots_txt != E'User-agent: *\\nDisallow: /';
                END IF;
            END $$;
            
            -- Add warning message to company name
            UPDATE res_company 
            SET name = CONCAT('[TEST] ', name)
            WHERE name NOT LIKE '[TEST]%';
            
            -- Invalidate the Enterprise license code so a copy cannot use the
            -- production license, and clear the matching expiration details
            UPDATE ir_config_parameter
            SET value = CONCAT('NEUTRALIZED-', value)
            WHERE key = 'database.enterprise_code'
            AND value NOT LIKE 'NEUTRALIZED-%';

            DELETE FROM ir_config_parameter
            WHERE key IN ('database.expiration_date', 'database.expiration_reason');

            -- Log neutralization details
            INSERT INTO ir_logging (create_date, create_uid, name, type, dbname, level, message, path, line, func)
            VALUES (
                NOW(), 
                1, 
                'odoo.neutralization', 
                'server', 
                '""" + config["db_name"] + """', 
                'WARNING',
                'Database has been neutralized for testing purposes', 
                'odoo_backup_tool', 
                0, 
                'neutralize'
            );
            """
            
            # Execute in a single transaction, so a failure leaves nothing half done
            status, _, error = self._run_psql(
                config, neutralize_sql + CANCEL_QUEUE_JOBS_SQL + REMOVE_API_KEYS_SQL, single_transaction=True
            )
            if status != 0:
                raise Exception(f"Neutralization queries failed: {error}")

            # Verify that mail servers were actually disabled
            status, output, error = self._run_psql(
                config, "SELECT COUNT(*) FROM ir_mail_server WHERE active = true;"
            )
            if status != 0:
                raise Exception(f"Could not verify neutralization: {error}")
            if output.strip() != "0":
                raise Exception(f"{output.strip()} mail server(s) still active after neutralization")
            
            self.log("Database neutralization complete:", "success")
            self.log("  ✓ All outgoing mail servers disabled", "info")
            self.log("  ✓ All scheduled actions (crons) disabled", "info")
            self.log("  ✓ Payment providers disabled", "info")
            self.log("  ✓ Shipping carriers disabled", "info")
            self.log("  ✓ Outgoing webhooks disabled", "info")
            self.log("  ✓ API keys removed", "info")
            self.log("  ✓ Email queue cleared", "info")
            self.log("  ✓ Unfinished queue jobs cancelled", "info")
            self.log("  ✓ Website indexing disabled", "info")
            self.log("  ✓ Company names prefixed with [TEST]", "info")
            self.log("  ✓ Enterprise license neutralized", "info")
            
            self.update_progress(90, "Neutralization complete")
            return True
            
        except Exception as e:
            self.log(f"Error during neutralization: {str(e)}", "error")
            self.log("THE DATABASE IS NOT NEUTRALIZED - do not start Odoo on it", "error")
            return False

    def post_restore_cleanup(self, config):
        """Post-restore cleanup to ensure proper configuration.

        Runs where the restore ran: on the SSH server for remote connections.
        """
        ssh = None
        try:
            self.log("=== Post-Restore Cleanup ===", "info")
            self.update_progress(92, "Cleaning up configuration...")

            if config.get("use_ssh") and config.get("ssh_connection_id"):
                ssh_conn = self.conn_manager.get_ssh_connection(config["ssh_connection_id"])
                if not ssh_conn:
                    raise Exception("SSH connection not found")
                ssh = self._get_ssh_client(ssh_conn)

            success = True

            # MINIMAL SQL cleanup - only configuration fixes, no asset deletion.
            # Unfreeze base URL if frozen (common restore issue)
            status, _, error = self._run_psql(
                config, "DELETE FROM ir_config_parameter WHERE key = 'web.base.url.freeze';", ssh=ssh
            )
            if status == 0:
                self.log("  ✓ Base URL unfrozen", "info")
            else:
                self.log(f"Warning: Could not unfreeze the base URL: {error}", "warning")
                success = False

            # Clear the filestore asset cache if filestore path is provided
            if config.get("filestore_path"):
                try:
                    self._clear_asset_cache(config, ssh)
                    self.log("  ✓ Filestore asset cache cleared", "info")
                except Exception as e:
                    self.log(f"Warning: Could not clear asset cache: {e}", "warning")
                    success = False

            if success:
                self.log("Post-restore cleanup complete", "success")
            self.update_progress(95, "Cleanup complete")
            return success

        except Exception as e:
            self.log(f"Error during post-restore cleanup: {str(e)}", "error")
            # Don't fail the entire restore if cleanup fails
            self.log("Restore will continue despite cleanup error", "warning")
            return False
        finally:
            if ssh:
                ssh.close()

    def _clear_asset_cache(self, config, ssh=None):
        """Delete the .assets directory of the restored filestore, if there is one"""
        if ssh:
            path = self._full_filestore_path(config["filestore_path"], config["db_name"])
            quoted = shlex.quote(os.path.join(path, ".assets"))
            if path.startswith("~/"):
                quoted = '"$HOME"/' + shlex.quote(os.path.join(path[2:], ".assets"))
            self._run_remote(ssh, f"rm -rf {quoted}", "Failed to delete it")
        else:
            path = self._full_filestore_path(config["filestore_path"], config["db_name"])
            assets_path = os.path.join(path, ".assets")
            if os.path.exists(assets_path):
                shutil.rmtree(assets_path)

    def restore(self, config, backup_file):
        """Restore from a backup archive file"""
        self._cancellable = True
        self._database_replaced = False
        try:
            self.log("=== Starting Odoo Restore ===", "info")
            self.update_progress(0, "Starting restore...")

            # Check dependencies
            self.check_dependencies()

            # Extract backup
            db_dump, filestore_archive, metadata = self.extract_backup(backup_file)

            # Check what we should restore based on flags
            should_restore_db = not config.get("filestore_only", False)
            should_restore_filestore = not config.get("db_only", False)

            # Restore database if not filestore_only
            if should_restore_db:
                if metadata.get("type") == "docker_export":
                    raise Exception(
                        "This file is a Docker export, not a backup, so its database cannot be "
                        "restored here. Nothing was changed."
                    )
                if not db_dump:
                    raise Exception("No database dump found in backup file")
                self.check_cancelled()
                try:
                    self.restore_database(config, db_dump)
                except OperationCancelled:
                    if self._database_replaced:
                        self._remove_incomplete_database(config)
                    raise

            # Restore filestore if not db_only. Hold any failure until the end:
            # the database is already live, so it must still be neutralized.
            problems = []
            cancelled = False
            if should_restore_filestore and filestore_archive:
                try:
                    self.restore_filestore(config, filestore_archive)
                except OperationCancelled:
                    if not should_restore_db:
                        raise
                    cancelled = True
                except Exception as e:
                    problems.append(f"Filestore was not restored: {e}")

            # The remaining steps make the restored database safe to use, so they always finish
            self._cancellable = False

            # Neutralize database if requested (only if database was restored)
            if should_restore_db and config.get("neutralize", False):
                if not self.neutralize_database(config):
                    problems.append("Database was restored but NOT neutralized (see log)")

            # Clean up and regenerate assets for proper icon display (only if database was restored)
            if should_restore_db:
                self.post_restore_cleanup(config)

            if cancelled:
                message = "The database was restored, but the filestore was not (cancelled)"
                if problems:
                    raise Exception("; ".join([message] + problems))
                raise OperationCancelled(f"{message}. The existing filestore was not changed.")
            if problems:
                raise Exception("; ".join(problems))

            self.update_progress(100, "Restore completed!")
            self.log("=== Restore Complete ===", "success")
            return True

        except OperationCancelled as e:
            message = str(e)
            if message == "Cancelled":
                message = "Restore cancelled. Nothing was changed."
            self.log(message, "warning")
            self.update_progress(0, "Restore cancelled")
            raise OperationCancelled(message) from None

        except Exception as e:
            self.log(f"Restore failed: {str(e)}", "error")
            self.update_progress(0, "Restore failed")
            raise

    def _remove_incomplete_database(self, config):
        """Drop a database whose import was cancelled. Always raises.

        It is incomplete and not neutralized, so it must not be left behind.
        """
        self._cancellable = False
        db_name = config["db_name"]
        self.log(f"Import cancelled, removing the incomplete database: {db_name}", "warning")
        try:
            self._drop_database(config)
        except Exception as e:
            raise Exception(
                f"Restore cancelled, but the incomplete database {db_name} could not be removed. "
                f"It is NOT neutralized - do not start Odoo on it. {e}"
            )
        raise OperationCancelled(
            f"Restore cancelled during the import. The database {db_name} was incomplete, "
            f"so it was removed. The filestore was not changed."
        )

    def backup_and_restore(self, source_config, dest_config):
        """Perform backup from source and restore to destination in one operation"""
        backup_file = None
        try:
            self.log("=== Starting Backup and Restore Operation ===", "info")

            # Backup from source
            self.log("Phase 1: Backing up from source", "info")
            backup_file = self.backup(source_config)

            # Restore to destination
            self.log("Phase 2: Restoring to destination", "info")
            self.restore(dest_config, backup_file)

            self.log("=== Backup and Restore Complete ===", "success")
            return backup_file  # Return the backup file path for reference

        except Exception as e:
            if not isinstance(e, OperationCancelled):
                self.log(f"Backup and restore failed: {str(e)}", "error")
            if backup_file:
                self.log(f"Backup file preserved at: {backup_file}", "warning")
                self.log("You can manually restore from this backup file.", "info")
            raise
