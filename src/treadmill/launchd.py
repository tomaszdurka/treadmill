"""Run the daemon as a macOS LaunchAgent (per user session, starts at login).

A LaunchAgent rather than a LaunchDaemon because Bluetooth permission on
macOS is granted per user session.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

LABEL = "pl.durka.treadmill"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG_DIR = Path.home() / "Library" / "Logs" / "treadmill"
LOG_FILE = LOG_DIR / "daemon.log"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, check=check)


def executable() -> str:
    """The `treadmill` command the agent should run, preferring the PATH install."""
    found = shutil.which("treadmill")
    if found:
        return found
    return str(Path(sys.argv[0]).resolve())


def install() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": LABEL,
        "ProgramArguments": [executable(), "daemon", "run"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Interactive",
        "StandardOutPath": str(LOG_FILE),
        "StandardErrorPath": str(LOG_FILE),
        "EnvironmentVariables": {"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
    }
    if PLIST_PATH.exists():
        _launchctl("bootout", f"{_domain()}/{LABEL}", check=False)
    PLIST_PATH.write_bytes(plistlib.dumps(plist))
    _launchctl("bootstrap", _domain(), str(PLIST_PATH))
    return PLIST_PATH


def uninstall() -> bool:
    existed = PLIST_PATH.exists()
    _launchctl("bootout", f"{_domain()}/{LABEL}", check=False)
    PLIST_PATH.unlink(missing_ok=True)
    return existed


def restart() -> None:
    result = _launchctl("kickstart", "-k", f"{_domain()}/{LABEL}", check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "launchctl kickstart failed; is the agent installed?")


def status() -> dict[str, str]:
    result = _launchctl("print", f"{_domain()}/{LABEL}", check=False)
    if result.returncode != 0:
        return {"installed": "no"}
    info = {"installed": "yes", "plist": str(PLIST_PATH), "log": str(LOG_FILE)}
    for line in result.stdout.splitlines():
        line = line.strip()
        for key in ("state", "pid", "last exit code"):
            if line.startswith(f"{key} ="):
                info[key] = line.split("=", 1)[1].strip()
    return info
