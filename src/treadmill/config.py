"""Remembers the last used treadmill so later commands connect without scanning."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path


def _config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "treadmill"


DEVICE_FILE = _config_dir() / "device.json"
LOCK_FILE = _config_dir() / "lock"


@dataclass
class SavedDevice:
    address: str
    name: str | None = None


def load_device() -> SavedDevice | None:
    try:
        raw = json.loads(DEVICE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or "address" not in raw:
        return None
    return SavedDevice(address=raw["address"], name=raw.get("name"))


def save_device(device: SavedDevice) -> None:
    DEVICE_FILE.parent.mkdir(parents=True, exist_ok=True)
    DEVICE_FILE.write_text(json.dumps(asdict(device), indent=2) + "\n")


def forget_device() -> None:
    DEVICE_FILE.unlink(missing_ok=True)


@contextlib.contextmanager
def exclusive(on_wait: Callable[[], None] | None = None) -> Iterator[None]:
    """Serialize treadmill commands across processes.

    Hotkeys pressed in quick succession start several processes; without
    this they all read the same starting speed and send the same target.
    Calls ``on_wait`` once if another command currently holds the lock.
    """
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if on_wait:
                on_wait()
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
