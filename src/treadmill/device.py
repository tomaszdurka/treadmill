"""Connection and control of an FTMS treadmill over Bluetooth LE."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from enum import Enum

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from . import ftms
from .ftms import (
    FtmsError,
    OpCode,
    ResultCode,
    SpeedRange,
    StopParam,
    TrainingStatus,
    TreadmillData,
)

log = logging.getLogger(__name__)

CONTROL_TIMEOUT = 5.0
START_TIMEOUT = 20.0
BUSY_RETRIES = 8
BUSY_RETRY_DELAY = 1.0


@dataclass(frozen=True)
class DiscoveredTreadmill:
    address: str
    name: str | None
    rssi: int


def _is_treadmill(device: BLEDevice, adv: AdvertisementData) -> bool:
    return ftms.SERVICE_UUID in (u.lower() for u in adv.service_uuids)


async def discover(timeout: float = 10.0) -> list[DiscoveredTreadmill]:
    """Scan for devices advertising the Fitness Machine Service."""
    found: dict[str, DiscoveredTreadmill] = {}

    def on_adv(device: BLEDevice, adv: AdvertisementData) -> None:
        if _is_treadmill(device, adv):
            found[device.address] = DiscoveredTreadmill(
                device.address, device.name or adv.local_name, adv.rssi
            )

    async with BleakScanner(on_adv):
        await asyncio.sleep(timeout)
    return sorted(found.values(), key=lambda d: -d.rssi)


async def find_first(timeout: float = 15.0) -> BLEDevice | None:
    return await BleakScanner.find_device_by_filter(_is_treadmill, timeout=timeout)


async def find_by_address(address: str, timeout: float = 15.0) -> BLEDevice | None:
    return await BleakScanner.find_device_by_address(address, timeout=timeout)


_NOT_RUNNING = frozenset({TrainingStatus.IDLE, TrainingStatus.PRE_WORKOUT, TrainingStatus.POST_WORKOUT})


class NotRunningError(Exception):
    """The belt is stopped or paused, so the requested operation makes no sense."""


class State(Enum):
    IDLE = "idle"
    STARTING = "starting"  # the machine's own countdown before the belt moves
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"
    UNKNOWN = "unknown"


class Treadmill:
    """A connected FTMS treadmill.

    Keeps the latest Treadmill Data notification in ``self.data`` and
    exposes control point operations as awaitable methods that resolve
    once the machine acknowledges them.
    """

    def __init__(self, client: BleakClient, name: str | None = None):
        self._client = client
        self._name = name
        self._responses: asyncio.Queue[tuple[OpCode, ResultCode]] = asyncio.Queue()
        self._data_event = asyncio.Event()
        self._status_listeners: list[Callable[[str], None]] = []
        self._data_listeners: list[Callable[[TreadmillData], None]] = []
        self.data: TreadmillData | None = None
        self.speed_range: SpeedRange | None = None
        self.training_status: TrainingStatus | None = None
        self._has_control = False

    @property
    def name(self) -> str:
        return self._name or self._client.address

    @property
    def address(self) -> str:
        return self._client.address

    @property
    def state(self) -> State:
        """Derived from Training Status plus the reported speed.

        The machine keeps reporting MANUAL_MODE while paused (and during the
        countdown after a resume), so speed 0 in that mode means paused.
        """
        status, data = self.training_status, self.data
        moving = bool(data and data.speed)
        if status is None:
            return State.RUNNING if moving else State.UNKNOWN
        if status is TrainingStatus.PRE_WORKOUT:
            return State.STARTING
        if status is TrainingStatus.POST_WORKOUT:
            return State.STOPPING
        if status is TrainingStatus.IDLE:
            return State.IDLE
        if data is None:
            return State.UNKNOWN
        return State.RUNNING if moving else State.PAUSED

    @property
    def is_running(self) -> bool:
        """True once the belt is moving and accepts speed changes."""
        return self.state is State.RUNNING

    @property
    def is_starting(self) -> bool:
        """True during the start-up countdown, when speed commands are refused."""
        return self.state is State.STARTING

    @property
    def is_connected(self) -> bool:
        return self._client.is_connected

    async def _setup(self) -> None:
        self.speed_range = SpeedRange.parse(
            await self._client.read_gatt_char(ftms.CHAR_SUPPORTED_SPEED_RANGE)
        )
        await self._client.start_notify(ftms.CHAR_CONTROL_POINT, self._on_control_response)
        await self._client.start_notify(ftms.CHAR_TREADMILL_DATA, self._on_data)
        await self._client.start_notify(ftms.CHAR_MACHINE_STATUS, self._on_status)
        try:
            self._on_training_status(None, await self._client.read_gatt_char(ftms.CHAR_TRAINING_STATUS))
            await self._client.start_notify(ftms.CHAR_TRAINING_STATUS, self._on_training_status)
        except Exception:
            log.debug("training status not available", exc_info=True)
        # The state needs one data sample; the machine sends them about once a second.
        await self.wait_for_data(timeout=3.0)

    def _on_training_status(self, _sender, payload: bytearray) -> None:
        status = ftms.parse_training_status(bytes(payload))
        if status is not None:
            self.training_status = status
            log.debug("training status: %s", status.name)

    def _on_control_response(self, _sender, payload: bytearray) -> None:
        if len(payload) < 3 or payload[0] != OpCode.RESPONSE:
            log.debug("ignoring control point payload %s", payload.hex())
            return
        try:
            opcode, result = OpCode(payload[1]), ResultCode(payload[2])
        except ValueError:
            log.debug("unknown control point response %s", payload.hex())
            return
        self._responses.put_nowait((opcode, result))

    def _on_data(self, _sender, payload: bytearray) -> None:
        try:
            self.data = TreadmillData.parse(bytes(payload))
        except Exception:
            log.debug("could not parse treadmill data %s", payload.hex(), exc_info=True)
            return
        self._data_event.set()
        for listener in self._data_listeners:
            listener(self.data)

    def _on_status(self, _sender, payload: bytearray) -> None:
        if payload and payload[0] == ftms.MachineStatusCode.CONTROL_PERMISSION_LOST:
            self._has_control = False
        message = ftms.describe_machine_status(bytes(payload))
        log.debug("machine status: %s", message)
        for listener in self._status_listeners:
            listener(message)

    def on_status(self, listener: Callable[[str], None]) -> None:
        self._status_listeners.append(listener)

    def on_data(self, listener: Callable[[TreadmillData], None]) -> None:
        self._data_listeners.append(listener)

    async def wait_for_data(self, timeout: float = 3.0) -> TreadmillData | None:
        """Return the next Treadmill Data sample, or the last one on timeout."""
        self._data_event.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._data_event.wait(), timeout)
        return self.data

    async def current_speed(self) -> float:
        data = self.data or await self.wait_for_data()
        return data.speed if data and data.speed is not None else 0.0

    # -- control point -------------------------------------------------

    async def _command(self, opcode: OpCode, params: bytes = b"") -> None:
        while not self._responses.empty():
            self._responses.get_nowait()
        log.info("write %s %s", opcode.name, params.hex() or "-")
        await self._client.write_gatt_char(ftms.CHAR_CONTROL_POINT, bytes([opcode]) + params, response=True)
        try:
            while True:
                got_opcode, result = await asyncio.wait_for(self._responses.get(), CONTROL_TIMEOUT)
                if got_opcode == opcode:
                    break
                log.debug("stale response for %s", got_opcode.name)
        except TimeoutError as exc:
            raise TimeoutError(f"no response to {opcode.name}") from exc
        if result != ResultCode.SUCCESS:
            raise FtmsError(opcode, result)

    async def _command_retrying_busy(self, opcode: OpCode, params: bytes = b"") -> None:
        """Like ``_command`` but retries OPERATION_FAILED for a few seconds.

        The machine answers that way while it is still starting up or
        winding down from a previous session.
        """
        for attempt in range(1, BUSY_RETRIES + 1):
            try:
                await self._command(opcode, params)
                return
            except FtmsError as exc:
                if exc.result != ResultCode.OPERATION_FAILED or attempt == BUSY_RETRIES:
                    raise
                log.info("%s rejected as busy, retrying (%d)", opcode.name, attempt)
                await asyncio.sleep(BUSY_RETRY_DELAY)

    async def request_control(self) -> None:
        if not self._has_control:
            await self._command(OpCode.REQUEST_CONTROL)
            self._has_control = True

    async def wait_until_running(self, timeout: float = START_TIMEOUT) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not self.is_running:
            if loop.time() > deadline:
                raise TimeoutError("treadmill did not start moving")
            await self.wait_for_data(timeout=1.0)

    async def start(self) -> None:
        """Start the belt and wait until the machine accepts speed changes.

        After START the machine runs a short countdown (PRE_WORKOUT) during
        which it refuses speed commands, so this blocks until it reports
        running. Starting an already running belt is a no-op.
        """
        if self.is_running:
            return
        if not self.is_starting:
            await self.request_control()
            await self._command_retrying_busy(OpCode.START_OR_RESUME)
        await self.wait_until_running()

    async def stop(self) -> bool:
        """Stop the belt. Returns False if it was already stopped.

        When the state is unknown the command is sent anyway: a redundant
        STOP is harmless, a missed one is not.
        """
        if self.state in (State.IDLE, State.STOPPING):
            return False
        await self.request_control()
        await self._command(OpCode.STOP_OR_PAUSE, bytes([StopParam.STOP]))
        return True

    def clamp_speed(self, kmh: float) -> float:
        """Snap a speed onto the machine's supported grid."""
        rng = self.speed_range
        if rng is None:
            return round(kmh, 2)
        kmh = min(max(kmh, rng.minimum), rng.maximum)
        steps = round((kmh - rng.minimum) / rng.increment)
        return round(rng.minimum + steps * rng.increment, 2)

    async def set_speed(self, kmh: float) -> float:
        """Set the target speed; the machine accelerates or brakes on its own.

        Returns the speed actually sent after snapping to the supported grid.
        Waits out the start-up countdown if one is in progress and refuses
        to send anything while the belt is stopped.
        """
        if self.is_starting:
            await self.wait_until_running()
        if self.state is State.PAUSED:
            raise NotRunningError("the belt is paused on the machine, start it again")
        if not self.is_running:
            raise NotRunningError("the belt is not running, start it first")
        await self.request_control()
        target = self.clamp_speed(kmh)
        await self._command_retrying_busy(OpCode.SET_TARGET_SPEED, ftms.encode_speed(target))
        return target


@contextlib.asynccontextmanager
async def connect(
    device: BLEDevice | str,
    timeout: float = 20.0,
    on_disconnect: Callable[[], None] | None = None,
) -> AsyncIterator[Treadmill]:
    def _disconnected(_client: BleakClient) -> None:
        if on_disconnect:
            on_disconnect()

    async with BleakClient(device, timeout=timeout, disconnected_callback=_disconnected) as client:
        treadmill = Treadmill(client, getattr(device, "name", None))
        await treadmill._setup()
        yield treadmill
