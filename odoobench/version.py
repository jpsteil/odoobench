"""Version checking for OdooBench."""

import json
import sys
import threading
import urllib.request
from pathlib import Path

__version__ = "0.5.1"

PYPI_URL = "https://pypi.org/pypi/odoobench/json"


def get_pypi_version():
    """Fetch the latest version from PyPI. Returns None if that fails."""
    try:
        with urllib.request.urlopen(PYPI_URL, timeout=5) as response:
            return json.loads(response.read().decode())["info"]["version"]
    except Exception:
        return None


def parse_version(version_str):
    """Parse version string into tuple for comparison."""
    try:
        parts = version_str.split(".")
        return tuple(int(p) for p in parts)
    except (ValueError, AttributeError):
        return (0, 0, 0)


def is_newer_version(pypi_version, installed_version):
    """Check if PyPI version is newer than installed version."""
    return parse_version(pypi_version) > parse_version(installed_version)


def check_for_updates(callback):
    """Check for updates in a background thread.

    Args:
        callback: Function to call in that thread with (has_update, latest_version).
            The version is None if PyPI could not be reached.
    """
    def do_check():
        latest = get_pypi_version()
        callback(bool(latest) and is_newer_version(latest, __version__), latest)

    threading.Thread(target=do_check, daemon=True).start()


# pip keeps the list of versions for a while, so it would not find a version that has just been released
NO_CACHE = "--no-cache-dir"


def get_source_directory():
    """Get the folder that contains the package, or None if it was installed with pip or pipx."""
    parent = Path(__file__).resolve().parent.parent
    return None if parent.name in ("site-packages", "dist-packages") else parent


def is_pipx():
    """Tell whether the running copy was installed with pipx."""
    return "pipx" in Path(sys.prefix).parts


def get_upgrade_command():
    """Get the text of the command that upgrades the running copy, or None if it runs from a source folder."""
    if get_source_directory():
        return None
    if is_pipx():
        return f"pipx upgrade --pip-args={NO_CACHE} odoobench"
    python = f'"{sys.executable}"' if " " in sys.executable else sys.executable
    return f"{python} -m pip install --upgrade {NO_CACHE} odoobench"
