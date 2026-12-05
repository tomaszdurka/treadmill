"""Workout definitions: a sequence of speed segments."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

_SEGMENT_RE = re.compile(r"^(?P<duration>\d+(?:\.\d+)?)(?P<unit>s|m|h)?@(?P<speed>\d+(?:\.\d+)?)$")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, None: 60}


@dataclass(frozen=True)
class Segment:
    speed: float  # km/h
    seconds: float

    def describe(self) -> str:
        return f"{format_duration(self.seconds)} @ {self.speed:.1f} km/h"


@dataclass(frozen=True)
class Workout:
    name: str
    segments: tuple[Segment, ...]

    @property
    def total_seconds(self) -> float:
        return sum(s.seconds for s in self.segments)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "segments": [{"speed": s.speed, "seconds": s.seconds} for s in self.segments],
        }

    @classmethod
    def from_dict(cls, raw: dict) -> Workout:
        segments = tuple(Segment(float(s["speed"]), float(s["seconds"])) for s in raw["segments"])
        if not segments:
            raise ValueError("workout has no segments")
        return cls(name=str(raw.get("name", "workout")), segments=segments)


def format_duration(seconds: float) -> str:
    """``90`` -> ``1m30s``, ``45`` -> ``45s``, ``3600`` -> ``1h00m``."""
    total = round(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{secs:02d}s" if secs else f"{minutes}m"
    return f"{secs}s"


def parse_segment(spec: str) -> Segment:
    """Parse ``DURATION@SPEED``, e.g. ``5m@4``, ``90s@5.5``, ``1h@3``.

    A bare number for the duration means minutes.
    """
    match = _SEGMENT_RE.match(spec.strip())
    if not match:
        raise ValueError(f"invalid segment {spec!r}, expected DURATION@SPEED like 5m@4.0")
    seconds = float(match["duration"]) * _UNIT_SECONDS[match["unit"]]
    if seconds <= 0:
        raise ValueError(f"segment {spec!r} has no duration")
    return Segment(speed=float(match["speed"]), seconds=seconds)


def from_specs(specs: list[str], name: str = "workout") -> Workout:
    return Workout(name=name, segments=tuple(parse_segment(s) for s in specs))


def load_file(path: Path) -> Workout:
    """Load a TOML workout file.

    ```toml
    name = "Easy walk"

    [[segments]]
    speed = 3.0
    minutes = 5

    [[segments]]
    speed = 5.0
    seconds = 90
    ```
    """
    raw = tomllib.loads(path.read_text())
    segments = []
    for index, entry in enumerate(raw.get("segments", []), start=1):
        if "speed" not in entry:
            raise ValueError(f"segment {index} in {path} has no speed")
        seconds = float(entry.get("seconds", 0)) + float(entry.get("minutes", 0)) * 60
        if seconds <= 0:
            raise ValueError(f"segment {index} in {path} needs minutes or seconds")
        segments.append(Segment(speed=float(entry["speed"]), seconds=seconds))
    if not segments:
        raise ValueError(f"{path} defines no segments")
    return Workout(name=str(raw.get("name", path.stem)), segments=tuple(segments))
