"""Desktop launcher creation for OdooBench."""

import os
import platform
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .version import get_source_directory

RESOURCES = Path(__file__).parent / "resources"
MENU_NAME = {"Windows": "Start Menu", "Darwin": "Applications folder"}.get(platform.system(), "applications menu")


def get_command():
    """Get the command that starts the running copy of OdooBench, as a list."""
    script = Path(sys.executable).parent / "odoobench"
    if get_source_directory():
        script = None
    elif not script.exists():
        script = shutil.which("odoobench")
    return [str(script)] if script else [sys.executable, "-m", "odoobench.cli"]


def _quote_desktop(argument):
    """Quote an argument for the Exec line of a .desktop file."""
    for character in '\\"`$':
        argument = argument.replace(character, "\\" + character)
    # Backslashes are read twice: as part of the text, and as part of the argument
    return '"' + argument.replace("\\", "\\\\").replace("%", "%%") + '"'


def install_icon_linux():
    """Copy the icon to the user's icon folder. Returns the name for the .desktop file."""
    icons = Path.home() / ".local" / "share" / "icons" / "hicolor"
    icon_dir = icons / "256x256" / "apps"
    icon_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(RESOURCES / "app-icon.png", icon_dir / "odoobench.png")

    # Desktops that keep a list of icons must reload it. Others do not have this tool.
    try:
        subprocess.run(["gtk-update-icon-cache", "-f", "-t", str(icons)], capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "odoobench"


def create_linux_launcher():
    """Create a menu entry on Linux. Returns its path."""
    desktop_dir = Path.home() / ".local" / "share" / "applications"
    desktop_dir.mkdir(parents=True, exist_ok=True)
    desktop_file = desktop_dir / "odoobench.desktop"

    source_directory = get_source_directory()
    lines = [
        "[Desktop Entry]",
        "Name=OdooBench",
        "Comment=Odoo Backup and Restore Utility",
        f"Exec={' '.join(_quote_desktop(part) for part in get_command() + ['--gui'])}",
        f"Icon={install_icon_linux()}",
        "Type=Application",
        "Categories=Development;Database;",
        "Terminal=false",
        "StartupWMClass=OdooBench",
    ]
    if source_directory:
        path = str(source_directory).replace("\\", "\\\\")
        lines.append(f"Path={path}")  # Python finds the package there
    desktop_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    desktop_file.chmod(0o755)
    return desktop_file


def create_macos_launcher():
    """Create an application on macOS. Returns its path."""
    app_base = os.path.expanduser("~/Applications/OdooBench.app/Contents")
    app_dir = os.path.join(app_base, "MacOS")
    resources_dir = os.path.join(app_base, "Resources")
    os.makedirs(app_dir, exist_ok=True)
    os.makedirs(resources_dir, exist_ok=True)

    # Create the launcher script
    launcher_script = os.path.join(app_dir, "OdooBench")
    content = f"""#!/bin/bash
cd {shlex.quote(str(get_source_directory() or Path.home()))}
exec {shlex.join(get_command() + ["--gui"])}
"""

    with open(launcher_script, "w") as f:
        f.write(content)
    os.chmod(launcher_script, 0o755)

    # Copy icon to Resources
    icon_source = RESOURCES / "app-icon.png"
    icon_dest = os.path.join(resources_dir, "odoobench.png")
    if icon_source.exists():
        shutil.copy2(icon_source, icon_dest)

    # Create Info.plist
    plist_file = os.path.join(app_base, "Info.plist")
    plist_content = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>OdooBench</string>
    <key>CFBundleIdentifier</key>
    <string>com.odoobench.app</string>
    <key>CFBundleName</key>
    <string>OdooBench</string>
    <key>CFBundleVersion</key>
    <string>1.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleIconFile</key>
    <string>odoobench.png</string>
</dict>
</plist>
"""

    with open(plist_file, "w") as f:
        f.write(plist_content)

    return Path(app_base).parent


def create_windows_launcher():
    """Create a Start Menu shortcut on Windows. Returns its path."""
    app_data = os.environ.get("APPDATA")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not app_data or not local_app_data:
        raise RuntimeError("Windows did not say where the Start Menu is (APPDATA is not set)")

    # Not used from the package, because that folder can move when Python is upgraded
    icon = Path(local_app_data) / "OdooBench" / "odoobench.ico"
    icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(RESOURCES / "app-icon.ico", icon)

    start_menu = Path(app_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    start_menu.mkdir(parents=True, exist_ok=True)
    shortcut = start_menu / "OdooBench.lnk"

    # pythonw is Python without a console window
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    powershell = shutil.which("powershell") or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", """
            $ErrorActionPreference = 'Stop'
            $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($env:ODOOBENCH_SHORTCUT)
            $shortcut.TargetPath = $env:ODOOBENCH_TARGET
            $shortcut.Arguments = '-m odoobench.cli --gui'
            $shortcut.WorkingDirectory = $env:ODOOBENCH_DIRECTORY
            $shortcut.IconLocation = $env:ODOOBENCH_ICON + ',0'
            $shortcut.Description = 'Odoo Backup and Restore Utility'
            $shortcut.Save()
        """],
        env={
            **os.environ,  # The values are passed this way so that no character in them needs quoting
            "ODOOBENCH_SHORTCUT": str(shortcut),
            "ODOOBENCH_TARGET": str(pythonw if pythonw.exists() else sys.executable),
            "ODOOBENCH_DIRECTORY": str(get_source_directory() or Path.home()),
            "ODOOBENCH_ICON": str(icon),
        },
        capture_output=True, text=True, timeout=60,
    )
    if result.returncode != 0 or not shortcut.exists():
        raise RuntimeError(f"Windows could not create the shortcut: {result.stderr.strip() or 'no reason given'}")
    return shortcut


def create_launcher():
    """Create a launcher for the current user that starts the running copy of OdooBench.

    Returns the path of the launcher. Raises an exception if it could not be created.
    """
    system = platform.system()
    if system == "Linux":
        return create_linux_launcher()
    if system == "Darwin":
        return create_macos_launcher()
    if system == "Windows":
        return create_windows_launcher()
    raise RuntimeError(f"Launchers are not supported on {system or 'this system'}")


def remove_launcher():
    """Remove the desktop launcher for the current OS."""
    system = platform.system().lower()

    if system == "linux":
        removed = False
        desktop_file = os.path.expanduser("~/.local/share/applications/odoobench.desktop")
        if os.path.exists(desktop_file):
            os.remove(desktop_file)
            print(f"Removed: {desktop_file}")
            removed = True

        # Also remove the icon
        icon_file = os.path.expanduser("~/.local/share/icons/hicolor/256x256/apps/odoobench.png")
        if os.path.exists(icon_file):
            os.remove(icon_file)
            print(f"Removed: {icon_file}")
            removed = True

        if not removed:
            print("No Linux launcher found.")
            return False
        return True

    elif system == "darwin":
        app_dir = os.path.expanduser("~/Applications/OdooBench.app")
        if os.path.exists(app_dir):
            shutil.rmtree(app_dir)
            print(f"Removed: {app_dir}")
            return True
        else:
            print("No macOS launcher found.")
            return False

    elif system == "windows":
        start_menu = os.path.join(
            os.environ.get("APPDATA", ""),
            "Microsoft", "Windows", "Start Menu", "Programs", "OdooBench.lnk"
        )

        removed = False
        if os.path.exists(start_menu):
            os.remove(start_menu)
            print(f"Removed: {start_menu}")
            removed = True

        if not removed:
            print("No Windows launcher found.")
        return removed

    else:
        print(f"Unsupported operating system: {system}")
        return False
