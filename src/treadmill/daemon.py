"""Background process that owns the Bluetooth link and drives the treadmill.

Clients send one JSON request per connection over a Unix socket. The daemon
keeps a single *intent* (run at a speed, or be stopped) and a reconcile loop
that nudges the machine toward it. Rapid commands overwrite the intent, so
three quick ``up`` presses followed by ``stop`` result in exactly one STOP.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import signal
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from bleak.exc import BleakError

from . import config, device, hud
from .device import State, Treadmill
from .workout import Workout

log = logging.getLogger(__name__)

IDLE_DISCONNECT = 60.0  # seconds without commands before the BLE link is released
DEBOUNCE = 0.7  # seconds after the last speed press before writing; each press restarts the wait
START_WAIT = 20.0
SPEED_WAIT = 4.0


class Action(Enum):
    DONE = "done"
    WAIT = "wait"
    START = "start"
    STOP = "stop"
    SET_SPEED = "set_speed"


def plan(target_speed: float | None, state: State, reported_speed: float | None) -> Action:
    """Pure decision: what single step moves the machine toward the intent?

    ``target_speed`` None means "be stopped".
    """
    if target_speed is None:
        if state in (State.RUNNING, State.PAUSED, State.STARTING):
            return Action.STOP
        if state is State.UNKNOWN:
            return Action.WAIT
        return Action.DONE
    if state in (State.IDLE, State.STOPPING, State.PAUSED):
        return Action.START
    if state in (State.STARTING, State.UNKNOWN):
        return Action.WAIT
    if reported_speed is None or abs(reported_speed - target_speed) > 0.01:
        return Action.SET_SPEED
    return Action.DONE


@dataclass
class Intent:
    speed: float | None  # None = stopped
    version: int
    immediate: bool = False  # skip the debounce (stop, pause, resume)
    confirm_text: str | None = None  # overlay text to show again once applied (was shown as pending)


@dataclass
class WorkoutRun:
    plan: Workout
    keep_running: bool
    index: int = 0
    segment_started: float = field(default_factory=time.monotonic)
    task: asyncio.Task | None = None

    def snapshot(self) -> dict[str, Any]:
        seg = self.plan.segments[self.index]
        left = max(0.0, seg.seconds - (time.monotonic() - self.segment_started))
        return {
            "name": self.plan.name,
            "segment": self.index + 1,
            "segments": len(self.plan.segments),
            "speed": seg.speed,
            "segment_remaining": round(left),
        }


class DaemonError(Exception):
    """A request that cannot be honoured; the message goes back to the client."""


class Daemon:
    def __init__(
        self, address: str | None = None, idle_disconnect: float = IDLE_DISCONNECT, show_hud: bool = True
    ):
        self.address = address
        self.idle_disconnect = idle_disconnect
        self.show_hud = show_hud
        self.treadmill: Treadmill | None = None
        self._stack: contextlib.AsyncExitStack | None = None
        self._connect_lock = asyncio.Lock()
        self.intent: Intent | None = None
        self._version = 0
        self._waiters: dict[int, asyncio.Future[str | None]] = {}
        self._wake = asyncio.Event()
        self.last_error: str | None = None
        self.last_activity = time.monotonic()
        self.workout: WorkoutRun | None = None
        self._cache: dict[str, Any] = {}  # last snapshot of the machine, kept across disconnects
        if (saved := config.load_device()) and saved.speed_range:
            # Enough to answer commands before the first connection of this run.
            self._cache = {"device": saved.name, "state": "unknown", "speed_range": saved.speed_range}
        self.paused_from: float | None = None  # speed to go back to after `pause`

    # -- connection ------------------------------------------------------

    async def _ensure_connected(self) -> Treadmill:
        self.last_activity = time.monotonic()
        async with self._connect_lock:
            if self.treadmill is not None and self.treadmill.is_connected:
                return self.treadmill
            await self._disconnect()
            ble_device = await self._resolve_device()
            stack = contextlib.AsyncExitStack()
            log.info("connecting to %s", ble_device.name or ble_device.address)
            treadmill = await stack.enter_async_context(
                device.connect(ble_device, on_disconnect=self._on_disconnected)
            )
            rng = treadmill.speed_range
            config.save_device(
                config.SavedDevice(
                    ble_device.address,
                    ble_device.name,
                    [rng.minimum, rng.maximum, rng.increment] if rng else None,
                )
            )
            self._stack, self.treadmill = stack, treadmill
            self._snapshot()  # refresh the cache from the live machine
            log.info("connected, state %s", treadmill.state.value)
            return treadmill

    async def _resolve_device(self):
        saved = config.load_device()
        address = self.address or (saved.address if saved else None)
        if address:
            found = await device.find_by_address(address, timeout=8.0)
        else:
            log.info("scanning for a treadmill")
            found = await device.find_first(timeout=10.0)
        if found is None:
            raise BleakError("treadmill not found; is it switched on and in range?")
        return found

    def _on_disconnected(self) -> None:
        log.info("treadmill disconnected")
        self._snapshot()
        self.treadmill = None
        if self.intent is not None:
            self._wake.set()  # reconnect and finish the job

    async def _disconnect(self) -> None:
        self._snapshot()
        stack, self._stack, self.treadmill = self._stack, None, None
        if stack is not None:
            with contextlib.suppress(Exception):
                await stack.aclose()

    async def _warm_up(self) -> None:
        """Connect once at startup so the first command does not have to wait."""
        try:
            await self._ensure_connected()
        except Exception as exc:
            log.info("warm-up connect failed: %s", exc)

    async def _idle_loop(self) -> None:
        while True:
            await asyncio.sleep(5)
            idle = time.monotonic() - self.last_activity
            if (
                self.treadmill is not None
                and self.intent is None
                and self.workout is None
                and idle > self.idle_disconnect
            ):
                log.info("idle for %.0fs, releasing the Bluetooth link", idle)
                async with self._connect_lock:
                    await self._disconnect()

    # -- intent ------------------------------------------------------------

    def _set_intent(self, speed: float | None, hud_text: str | None = None, immediate: bool = False) -> int:
        self._version += 1
        intent = Intent(speed, self._version, immediate or speed is None)
        self.intent = intent
        self.last_activity = time.monotonic()
        self._wake.set()
        if self.show_hud:
            if hud_text is None:
                if speed is None:
                    hud_text = "■ STOP"
                elif self._cache.get("state") == "running":
                    hud_text = f"{speed:.1f} km/h"
                else:
                    hud_text = f"▶ {speed:.1f} km/h"
            connected = self.treadmill is not None and self.treadmill.is_connected
            if connected:
                hud.notify(hud_text)
            else:
                # Not confirmed yet: the machine may be off or out of range.
                hud.notify(f"{hud_text} …")
                intent.confirm_text = hud_text
        return self._version

    async def _wait_settled(self, version: int, timeout: float) -> str | None:
        """Wait until the intent at ``version`` (or a newer one) is settled.

        Returns None on success, an error message on failure, and the
        string ``"pending"`` when the timeout runs out first.
        """
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str | None] = loop.create_future()
        self._waiters[version] = future
        try:
            return await asyncio.wait_for(asyncio.shield(future), timeout)
        except TimeoutError:
            return "pending"
        finally:
            self._waiters.pop(version, None)

    def _resolve_waiters(self, up_to_version: int, result: str | None) -> None:
        for version, future in list(self._waiters.items()):
            if version <= up_to_version and not future.done():
                future.set_result(result)

    async def _reconcile_loop(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            if self.intent is not None and not self.intent.immediate:
                await asyncio.sleep(DEBOUNCE)
                if self._wake.is_set():
                    continue  # a newer command arrived; debounce again
            try:
                await self._reconcile()
            except Exception as exc:
                log.warning("could not apply intent: %s", exc)
                self.last_error = str(exc)
                intent, self.intent = self.intent, None
                if intent is not None:
                    self._resolve_waiters(intent.version, str(exc))
                if self.show_hud:
                    hud.notify(
                        "✕ treadmill not found" if isinstance(exc, BleakError) else "✕ treadmill error"
                    )
                await self._disconnect()

    async def _reconcile(self) -> None:
        while (intent := self.intent) is not None:
            treadmill = await self._ensure_connected()
            speed = treadmill.data.speed if treadmill.data else None
            action = plan(intent.speed, treadmill.state, speed)
            log.debug(
                "intent %s, state %s @ %s -> %s", intent.speed, treadmill.state.value, speed, action.value
            )
            match action:
                case Action.DONE:
                    if self.intent is intent:
                        self.intent = None
                    self._resolve_waiters(intent.version, None)
                    if intent.confirm_text and self.show_hud:
                        hud.notify(intent.confirm_text)
                case Action.WAIT:
                    await treadmill.wait_for_data(timeout=1.0)
                case Action.START:
                    log.info("starting the belt")
                    await treadmill.start()
                case Action.STOP:
                    log.info("stopping the belt")
                    await treadmill.stop()
                    await treadmill.wait_for_data(timeout=1.0)
                case Action.SET_SPEED:
                    assert intent.speed is not None
                    log.info("speed -> %.1f km/h", intent.speed)
                    await treadmill.set_speed(intent.speed)
                    await treadmill.wait_for_data(timeout=1.5)
            if self.intent is not intent:
                # A newer command arrived while we were busy; let the outer
                # loop debounce it instead of writing it straight away.
                return

    # -- requests -----------------------------------------------------------

    def _snapshot(self) -> dict[str, Any]:
        t = self.treadmill
        if t is not None and t.is_connected:
            data = t.data
            self._cache = {
                "device": t.name,
                "state": t.state.value,
                "speed": data.speed if data else None,
                "distance": data.distance if data else None,
                "elapsed": data.elapsed_time if data else None,
                "energy": data.energy_total if data else None,
                "speed_range": [t.speed_range.minimum, t.speed_range.maximum, t.speed_range.increment]
                if t.speed_range
                else None,
                "seen": time.time(),
            }
        pending = self.intent
        return {
            "connected": t is not None and t.is_connected,
            "device": None,
            "state": "unknown",
            "speed": None,
            "distance": None,
            "elapsed": None,
            "energy": None,
            "speed_range": None,
            "seen": None,
            **self._cache,
            "pending": None if pending is None else ("stop" if pending.speed is None else pending.speed),
            "workout": self.workout.snapshot() if self.workout else None,
            "paused_from": self.paused_from,
            "last_error": self.last_error,
        }

    def _assumed_speed(self) -> float:
        """Speed to build a relative change on: pending intent, else last seen speed, else 0."""
        pending = self._pending_speed()
        if pending is not None:
            return pending
        if self.intent is not None and self.intent.speed is None:
            return 0.0  # stopping
        snap = self._snapshot()
        if snap["state"] == "running" and snap["speed"]:
            return float(snap["speed"])
        return 0.0

    def _minimum_speed(self) -> float:
        rng = self._cache.get("speed_range")
        return float(rng[0]) if rng else 0.5

    def _clamp(self, kmh: float) -> float:
        if self.treadmill is not None:
            return self.treadmill.clamp_speed(kmh)
        rng = self._cache.get("speed_range")
        if rng:
            lo, hi, step = rng
            kmh = min(max(kmh, lo), hi)
            return round(lo + round((kmh - lo) / step) * step, 2)
        return round(kmh, 1)

    def _pending_speed(self) -> float | None:
        """Speed the daemon is currently driving toward, if any."""
        return self.intent.speed if self.intent and self.intent.speed is not None else None

    async def _change_speed(self, kmh: float) -> dict[str, Any]:
        """Record a new speed intent and return at once; the loop applies it.

        A stopped belt is started. Anything below the slowest supported
        speed means "stop". Only when the machine has never been seen does
        this connect first, to learn its speed range.
        """
        if not self._cache:
            await self._ensure_connected()
        self.last_error = None
        self.paused_from = None
        if kmh < self._minimum_speed() - 1e-6:
            self._cancel_workout()
            self._set_intent(None)
            return self._reply("stopping")
        target = self._clamp(kmh)
        self._set_intent(target)
        return self._reply(f"{target:.1f} km/h")

    def _resume(self) -> dict[str, Any]:
        speed, self.paused_from = self.paused_from, None
        assert speed is not None
        self.last_error = None
        self._set_intent(speed, immediate=True)
        return self._reply(f"resumed at {speed:.1f} km/h")

    def _reply(self, message: str) -> dict[str, Any]:
        return {"ok": True, "message": message, "state": self._snapshot()}

    async def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        cmd = request.get("cmd")
        match cmd:
            case "ping":
                return self._reply("pong")
            case "status":
                await self._ensure_connected()
                return self._reply("ok")
            case "start":
                if not self._cache:
                    await self._ensure_connected()
                kmh = request.get("kmh")
                if kmh is None:
                    assumed = self._assumed_speed()
                    if assumed:
                        return self._reply(f"already running at {assumed:.1f} km/h")
                    kmh = self._minimum_speed()
                target = self._clamp(float(kmh))
                self.last_error = None
                self.paused_from = None
                self._set_intent(target)
                return self._reply(f"starting at {target:.1f} km/h")
            case "stop":
                self._cancel_workout()
                self.last_error = None
                self.paused_from = None
                self._set_intent(None)
                return self._reply("stopping")
            case "pause":
                if self.paused_from is not None:
                    return self._resume()
                if not self._cache:
                    await self._ensure_connected()
                current = self._assumed_speed()
                if not current:
                    if self.show_hud:
                        hud.notify("■ STOPPED")
                    return self._reply("the belt is stopped")
                minimum = self._minimum_speed()
                self.paused_from = current  # at the minimum already this is a no-op write, still "paused"
                self.last_error = None
                self._set_intent(minimum, hud_text="PAUSED", immediate=True)
                return self._reply(f"paused at {minimum:.1f} km/h (was {current:.1f})")
            case "resume":
                if self.paused_from is None:
                    raise DaemonError("not paused")
                return self._resume()
            case "speed":
                return await self._change_speed(float(request["kmh"]))
            case "up" | "down":
                if not self._cache:
                    await self._ensure_connected()
                step = float(request.get("step", 0.5))
                return await self._change_speed(self._assumed_speed() + (step if cmd == "up" else -step))
            case "workout":
                plan_ = Workout.from_dict(request["workout"])
                self._start_workout(plan_, bool(request.get("keep_running", False)))
                return self._reply(f"workout '{plan_.name}' started")
            case _:
                raise DaemonError(f"unknown command {cmd!r}")

    # -- workouts ------------------------------------------------------------

    def _start_workout(self, plan_: Workout, keep_running: bool) -> None:
        self._cancel_workout()
        run = WorkoutRun(plan_, keep_running)
        run.task = asyncio.create_task(self._run_workout(run))
        self.workout = run

    def _cancel_workout(self) -> None:
        run, self.workout = self.workout, None
        if run is not None and run.task is not None:
            run.task.cancel()

    async def _run_workout(self, run: WorkoutRun) -> None:
        try:
            for index, segment in enumerate(run.plan.segments):
                run.index = index
                version = self._set_intent(segment.speed)
                outcome = await self._wait_settled(version, START_WAIT + SPEED_WAIT)
                if outcome not in (None, "pending"):
                    log.warning("workout aborted: %s", outcome)
                    return
                run.segment_started = time.monotonic()
                log.info("workout segment %d/%d: %s", index + 1, len(run.plan.segments), segment.describe())
                await asyncio.sleep(segment.seconds)
            if not run.keep_running:
                self._set_intent(None)
            log.info("workout '%s' complete", run.plan.name)
        except asyncio.CancelledError:
            log.info("workout '%s' cancelled", run.plan.name)
            raise
        finally:
            if self.workout is run:
                self.workout = None

    # -- server ----------------------------------------------------------------

    async def _serve_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            request = json.loads(line or b"{}")
            try:
                response = await self.handle(request)
            except DaemonError as exc:
                response = {"ok": False, "error": str(exc), "state": self._snapshot()}
            except Exception as exc:
                log.exception("request failed: %s", request)
                self.last_error = str(exc)
                response = {"ok": False, "error": str(exc), "state": self._snapshot()}
            writer.write(json.dumps(response).encode() + b"\n")
            await writer.drain()
        except (TimeoutError, json.JSONDecodeError, ConnectionError) as exc:
            log.debug("bad client: %s", exc)
        finally:
            writer.close()

    async def run(self) -> None:
        socket_path = config.SOCKET_PATH
        socket_path.parent.mkdir(parents=True, exist_ok=True)
        if socket_path.exists():
            if await _probe(socket_path):
                raise RuntimeError(f"another daemon is already listening on {socket_path}")
            socket_path.unlink()
        server = await asyncio.start_unix_server(self._serve_client, path=str(socket_path))
        socket_path.chmod(0o600)
        tasks = [
            asyncio.create_task(self._reconcile_loop()),
            asyncio.create_task(self._idle_loop()),
            asyncio.create_task(self._warm_up()),
        ]
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, server.close)
        log.info("listening on %s", socket_path)
        try:
            async with server:
                with contextlib.suppress(asyncio.CancelledError):
                    await server.serve_forever()
        finally:
            for task in tasks:
                task.cancel()
            self._cancel_workout()
            await self._disconnect()
            with contextlib.suppress(FileNotFoundError):
                socket_path.unlink()
            log.info("daemon stopped")


async def _probe(socket_path) -> bool:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(socket_path)), 2)
    except (OSError, TimeoutError):
        return False
    writer.write(b'{"cmd": "ping"}\n')
    await writer.drain()
    alive = bool(await asyncio.wait_for(reader.readline(), 2))
    writer.close()
    return alive


def main(address: str | None = None, idle_disconnect: float = IDLE_DISCONNECT, show_hud: bool = True) -> None:
    daemon = Daemon(address, idle_disconnect, show_hud)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(daemon.run())
