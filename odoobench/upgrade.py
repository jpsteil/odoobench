"""Upgrades the running copy of OdooBench and starts it again."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, List, Optional

from .launcher import get_command
from .version import NO_CACHE, get_source_directory, get_upgrade_command, is_newer_version, is_pipx

# Windows does not let a running program be replaced, so this runs after OdooBench has closed.
# It is passed to Python as text, because the files of OdooBench are replaced meanwhile.
WINDOWS_HELPER = """
import json, subprocess, sys
upgrade, start, command = json.loads(sys.argv[1])
print("Waiting for OdooBench to close...", flush=True)
sys.stdin.read()  # Ends when OdooBench does
print("Upgrading OdooBench. It starts again when this is done.", flush=True)
try:
    failed = subprocess.run(upgrade, stdin=subprocess.DEVNULL).returncode != 0
except OSError as e:
    print(e)
    failed = True
if failed:
    print("\\nThe upgrade failed. To try it yourself, run:\\n" + command)
    print("\\nPress Enter to start OdooBench again.", flush=True)
    try:
        with open("CONIN$") as console:
            console.readline()
    except OSError:
        pass
subprocess.Popen(start, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
"""

_helper = None  # Kept, because closing its input tells it that OdooBench has ended


def get_upgrade_arguments() -> Optional[List[str]]:
    """Get the command that upgrades the running copy as a list, or None if that is not possible here."""
    if get_source_directory():
        return None
    if is_pipx():
        # Programs started from a menu often do not have this folder in their path
        path = os.pathsep.join([os.environ.get("PATH", os.defpath), str(Path.home() / ".local" / "bin")])
        pipx = shutil.which("pipx", path=path)
        return [pipx, "upgrade", f"--pip-args={NO_CACHE}", "odoobench"] if pipx else None
    return [_get_python(), "-m", "pip", "install", "--upgrade", NO_CACHE, "odoobench"]


def _get_python(with_console: bool = True) -> str:
    """Get the Python of this copy. Windows has a second one that opens no console."""
    if sys.platform == "win32":
        python = Path(sys.executable).with_name("python.exe" if with_console else "pythonw.exe")
        if python.exists():
            return str(python)
    return sys.executable


def upgrade(latest: str, log: Callable[[str], None]):
    """Install the new version. Raises an exception if it is not installed afterwards.

    Args:
        latest: The version that should be installed
        log: Called with each line that the command prints
    """
    process = subprocess.Popen(
        get_upgrade_arguments(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace",
    )
    with process.stdout:
        for line in process.stdout:
            if line.strip():
                log(line.rstrip())
    if process.wait() != 0:
        raise RuntimeError(f"The upgrade command failed (exit code {process.returncode}).")

    # The command also succeeds if it finds nothing new
    installed = get_installed_version()
    if is_newer_version(latest, installed):
        raise RuntimeError(
            f"Version {latest} could not be installed yet. New versions can take a few minutes to become available."
        )


def get_installed_version() -> str:
    """Get the version that starts next. Also shows that the installed copy works."""
    result = subprocess.run(
        [sys.executable, "-c", "import odoobench.cli, odoobench.version as v; print(v.__version__)"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=60,
        cwd=sys.prefix,  # Python also looks for packages in the current directory
    )
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        raise RuntimeError(f"The installed version does not start: {lines[-1] if lines else 'no reason given'}")
    return result.stdout.strip().splitlines()[-1]


def get_start_arguments() -> List[str]:
    """Get the command that starts OdooBench again."""
    if sys.platform == "win32":
        return [_get_python(with_console=False), "-m", "odoobench.cli", "--gui"]
    return get_command() + ["--gui"]


def start_again():
    """Start OdooBench as a program of its own, which stays open when this one ends."""
    subprocess.Popen(
        get_start_arguments(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def upgrade_after_exit():
    """Start a program that upgrades OdooBench when it has closed, and then starts it again. For Windows."""
    global _helper
    _helper = subprocess.Popen(
        [_get_python(), "-c", WINDOWS_HELPER,
         json.dumps([get_upgrade_arguments(), get_start_arguments(), get_upgrade_command()])],
        stdin=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
    )
