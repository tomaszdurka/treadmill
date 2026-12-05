"""Bluetooth Fitness Machine Service (FTMS) constants and parsers.

Spec: Bluetooth SIG "Fitness Machine Service 1.0".
Speeds on the wire are uint16 in units of 0.01 km/h.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum


def _uuid16(short: int) -> str:
    return f"0000{short:04x}-0000-1000-8000-00805f9b34fb"


SERVICE_UUID = _uuid16(0x1826)
CHAR_FEATURE = _uuid16(0x2ACC)
CHAR_TREADMILL_DATA = _uuid16(0x2ACD)
CHAR_TRAINING_STATUS = _uuid16(0x2AD3)
CHAR_SUPPORTED_SPEED_RANGE = _uuid16(0x2AD4)
CHAR_CONTROL_POINT = _uuid16(0x2AD9)
CHAR_MACHINE_STATUS = _uuid16(0x2ADA)


class OpCode(IntEnum):
    REQUEST_CONTROL = 0x00
    RESET = 0x01
    SET_TARGET_SPEED = 0x02
    SET_TARGET_INCLINATION = 0x03
    START_OR_RESUME = 0x07
    STOP_OR_PAUSE = 0x08
    RESPONSE = 0x80


class StopParam(IntEnum):
    STOP = 0x01
    PAUSE = 0x02


class ResultCode(IntEnum):
    SUCCESS = 0x01
    NOT_SUPPORTED = 0x02
    INVALID_PARAMETER = 0x03
    OPERATION_FAILED = 0x04
    CONTROL_NOT_PERMITTED = 0x05

    def describe(self) -> str:
        return self.name.replace("_", " ").lower()


class MachineStatusCode(IntEnum):
    RESET = 0x02
    STOPPED_OR_PAUSED_BY_USER = 0x03
    STOPPED_BY_SAFETY_KEY = 0x04
    STARTED_OR_RESUMED_BY_USER = 0x05
    TARGET_SPEED_CHANGED = 0x06
    TARGET_INCLINE_CHANGED = 0x07
    CONTROL_PERMISSION_LOST = 0xFF


class TrainingStatus(IntEnum):
    OTHER = 0x00
    IDLE = 0x01
    WARMING_UP = 0x02
    LOW_INTENSITY_INTERVAL = 0x03
    HIGH_INTENSITY_INTERVAL = 0x04
    RECOVERY_INTERVAL = 0x05
    ISOMETRIC = 0x06
    HEART_RATE_CONTROL = 0x07
    FITNESS_TEST = 0x08
    SPEED_OUTSIDE_CONTROL_REGION_LOW = 0x09
    SPEED_OUTSIDE_CONTROL_REGION_HIGH = 0x0A
    COOL_DOWN = 0x0B
    WATT_CONTROL = 0x0C
    MANUAL_MODE = 0x0D
    PRE_WORKOUT = 0x0E
    POST_WORKOUT = 0x0F


def parse_training_status(data: bytes) -> TrainingStatus | None:
    """Training Status is [flags, status, optional string]."""
    if len(data) < 2:
        return None
    try:
        return TrainingStatus(data[1])
    except ValueError:
        return TrainingStatus.OTHER


class FtmsError(Exception):
    """A control point request was rejected by the machine."""

    def __init__(self, opcode: OpCode, result: ResultCode):
        self.opcode = opcode
        self.result = result
        super().__init__(f"{opcode.name} failed: {result.describe()}")


@dataclass(frozen=True)
class SpeedRange:
    minimum: float  # km/h
    maximum: float  # km/h
    increment: float  # km/h

    @classmethod
    def parse(cls, data: bytes) -> SpeedRange:
        lo, hi, inc = struct.unpack_from("<HHH", data)
        return cls(lo / 100, hi / 100, inc / 100)


@dataclass(frozen=True)
class TreadmillData:
    """A decoded Treadmill Data notification. Absent fields are None."""

    speed: float | None = None  # km/h, instantaneous
    average_speed: float | None = None  # km/h
    distance: int | None = None  # metres
    inclination: float | None = None  # percent
    ramp_angle: float | None = None  # degrees
    elevation_gain_positive: float | None = None  # metres
    elevation_gain_negative: float | None = None  # metres
    pace: float | None = None  # min/km, instantaneous
    average_pace: float | None = None  # min/km
    energy_total: int | None = None  # kcal
    energy_per_hour: int | None = None  # kcal/h
    energy_per_minute: int | None = None  # kcal/min
    heart_rate: int | None = None  # bpm
    metabolic_equivalent: float | None = None
    elapsed_time: int | None = None  # seconds
    remaining_time: int | None = None  # seconds
    force_on_belt: int | None = None  # newtons
    power_output: int | None = None  # watts

    @classmethod
    def parse(cls, data: bytes) -> TreadmillData:
        flags = struct.unpack_from("<H", data)[0]
        pos = 2
        fields: dict[str, object] = {}

        def take(fmt: str) -> tuple:
            nonlocal pos
            values = struct.unpack_from(fmt, data, pos)
            pos += struct.calcsize(fmt)
            return values

        def take_uint24() -> int:
            nonlocal pos
            value = int.from_bytes(data[pos : pos + 3], "little")
            pos += 3
            return value

        if not flags & (1 << 0):
            fields["speed"] = take("<H")[0] / 100
        if flags & (1 << 1):
            fields["average_speed"] = take("<H")[0] / 100
        if flags & (1 << 2):
            fields["distance"] = take_uint24()
        if flags & (1 << 3):
            incl, angle = take("<hh")
            fields["inclination"] = incl / 10
            fields["ramp_angle"] = angle / 10
        if flags & (1 << 4):
            pos_gain, neg_gain = take("<HH")
            fields["elevation_gain_positive"] = pos_gain / 10
            fields["elevation_gain_negative"] = neg_gain / 10
        if flags & (1 << 5):
            fields["pace"] = take("<B")[0] / 10
        if flags & (1 << 6):
            fields["average_pace"] = take("<B")[0] / 10
        if flags & (1 << 7):
            total, per_hour, per_minute = take("<HHB")
            fields["energy_total"] = total
            fields["energy_per_hour"] = per_hour
            fields["energy_per_minute"] = per_minute
        if flags & (1 << 8):
            fields["heart_rate"] = take("<B")[0]
        if flags & (1 << 9):
            fields["metabolic_equivalent"] = take("<B")[0] / 10
        if flags & (1 << 10):
            fields["elapsed_time"] = take("<H")[0]
        if flags & (1 << 11):
            fields["remaining_time"] = take("<H")[0]
        if flags & (1 << 12):
            force, power = take("<hh")
            fields["force_on_belt"] = force
            fields["power_output"] = power

        return cls(**fields)  # type: ignore[arg-type]


def encode_speed(kmh: float) -> bytes:
    return struct.pack("<H", round(kmh * 100))


def describe_machine_status(data: bytes) -> str:
    if not data:
        return "empty status"
    code = data[0]
    try:
        name = MachineStatusCode(code).name.replace("_", " ").lower()
    except ValueError:
        return f"status 0x{code:02x} {data[1:].hex()}"
    if code == MachineStatusCode.TARGET_SPEED_CHANGED and len(data) >= 3:
        return f"target speed changed to {struct.unpack_from('<H', data, 1)[0] / 100:.1f} km/h"
    if code == MachineStatusCode.STOPPED_OR_PAUSED_BY_USER and len(data) >= 2:
        return "paused by user" if data[1] == StopParam.PAUSE else "stopped by user"
    return name
