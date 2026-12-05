"""Intent handling against a fake treadmill: rapid commands collapse."""

from __future__ import annotations

import asyncio

import pytest

from treadmill import daemon as daemon_mod
from treadmill.device import State
from treadmill.ftms import SpeedRange, TreadmillData


class FakeTreadmill:
    """Acts like the YESOUL: START has a countdown, speed is echoed on the next sample."""

    def __init__(self):
        self.state = State.IDLE
        self.data = TreadmillData(speed=0.0)
        self.speed_range = SpeedRange(0.5, 6.1, 0.1)
        self.is_connected = True
        self.name = "fake"
        self.commands: list[str] = []

    def clamp_speed(self, kmh):
        return round(min(max(kmh, 0.5), 6.1), 1)

    async def wait_for_data(self, timeout=1.0):
        await asyncio.sleep(0.01)
        return self.data

    async def start(self):
        self.commands.append("start")
        self.state = State.STARTING
        await asyncio.sleep(0.05)  # countdown
        self.state = State.RUNNING
        self.data = TreadmillData(speed=0.5)

    async def stop(self):
        self.commands.append("stop")
        self.state = State.STOPPING
        self.data = TreadmillData(speed=0.0)

    async def set_speed(self, kmh):
        self.commands.append(f"speed {kmh:.1f}")
        self.data = TreadmillData(speed=kmh)
        return kmh


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(daemon_mod, "DEBOUNCE", 0.05)
    return FakeTreadmill()


async def run_daemon(fake, scenario):
    d = daemon_mod.Daemon(show_hud=False)

    async def ensure():
        d.treadmill = fake
        return fake

    d._ensure_connected = ensure  # type: ignore[method-assign]
    await ensure()
    d._snapshot()  # like the daemon's warm-up connect: the cache knows the machine
    loop_task = asyncio.create_task(d._reconcile_loop())
    try:
        await scenario(d)
    finally:
        loop_task.cancel()
    return d


@pytest.mark.asyncio
async def test_rapid_ups_then_stop_sends_single_stop(fake):
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=3.0)

    async def scenario(d):
        ups = []
        for _ in range(3):
            ups.append(asyncio.ensure_future(d.handle({"cmd": "up", "step": 0.5})))
            await asyncio.sleep(0.005)
        reply = await d.handle({"cmd": "stop"})
        assert reply["message"] == "stopping"
        await asyncio.gather(*ups)
        await asyncio.sleep(0.2)  # let the loop act

    await run_daemon(fake, scenario)
    assert fake.commands == ["stop"]


@pytest.mark.asyncio
async def test_rapid_ups_collapse_to_one_write(fake):
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=3.0)

    async def scenario(d):
        replies = await asyncio.gather(*(d.handle({"cmd": "up", "step": 0.5}) for _ in range(3)))
        assert [r["message"] for r in replies] == ["3.5 km/h", "4.0 km/h", "4.5 km/h"]
        await asyncio.sleep(0.3)

    await run_daemon(fake, scenario)
    assert fake.commands == ["speed 4.5"]


@pytest.mark.asyncio
async def test_start_then_speed_waits_for_countdown(fake):
    async def scenario(d):
        reply = await d.handle({"cmd": "start", "kmh": 2.0})
        assert reply["message"] == "starting at 2.0 km/h"
        await asyncio.sleep(0.5)

    await run_daemon(fake, scenario)
    assert fake.commands == ["start", "speed 2.0"]


@pytest.mark.asyncio
async def test_up_on_stopped_belt_starts_it(fake):
    async def scenario(d):
        reply = await d.handle({"cmd": "up"})
        assert reply["message"] == "0.5 km/h"
        await asyncio.sleep(0.5)

    await run_daemon(fake, scenario)
    assert fake.commands == ["start"]  # the machine starts at 0.5 by itself; nothing more to send


@pytest.mark.asyncio
async def test_down_below_minimum_stops(fake):
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=0.7)

    async def scenario(d):
        reply = await d.handle({"cmd": "down", "step": 0.5})
        assert reply["message"] == "stopping"
        await asyncio.sleep(0.2)

    await run_daemon(fake, scenario)
    assert fake.commands == ["stop"]


@pytest.mark.asyncio
async def test_speed_zero_stops(fake):
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=3.0)

    async def scenario(d):
        assert (await d.handle({"cmd": "speed", "kmh": 0}))["message"] == "stopping"
        await asyncio.sleep(0.2)

    await run_daemon(fake, scenario)
    assert fake.commands == ["stop"]


@pytest.mark.asyncio
async def test_start_then_immediate_stop_never_starts(fake):
    async def scenario(d):
        await d.handle({"cmd": "start", "kmh": 2.0})
        await d.handle({"cmd": "stop"})
        await asyncio.sleep(0.2)

    await run_daemon(fake, scenario)
    assert fake.commands == []


@pytest.mark.asyncio
async def test_up_while_disconnected_uses_last_seen_speed(fake):
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=3.0)

    async def scenario(d):
        await d.handle({"cmd": "status"})  # cache: running at 3.0
        await d._disconnect()
        reply = await d.handle({"cmd": "up", "step": 0.5})
        assert reply["message"] == "3.5 km/h"  # instant, based on the last seen speed
        await asyncio.sleep(0.3)

    await run_daemon(fake, scenario)
    assert fake.commands == ["speed 3.5"]


@pytest.mark.asyncio
async def test_press_during_a_write_is_debounced_not_written_immediately(fake, monkeypatch):
    """Presses arriving while the loop is busy applying the previous one must still wait."""
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=3.0)
    monkeypatch.setattr(daemon_mod, "DEBOUNCE", 0.1)

    async def slow_wait(timeout=1.0):
        await asyncio.sleep(0.2)  # the machine takes a while to echo the new speed
        return fake.data

    fake.wait_for_data = slow_wait

    async def scenario(d):
        await d.handle({"cmd": "up", "step": 0.5})  # 3.5
        await asyncio.sleep(0.15)  # debounce passed, write done, loop now inside wait_for_data
        await d.handle({"cmd": "up", "step": 0.5})  # 4.0
        await asyncio.sleep(0.05)
        await d.handle({"cmd": "up", "step": 0.5})  # 4.5
        await asyncio.sleep(0.6)

    await run_daemon(fake, scenario)
    assert fake.commands == ["speed 3.5", "speed 4.5"]


@pytest.mark.asyncio
async def test_pause_drops_to_minimum_and_resume_restores(fake):
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=3.5)

    async def scenario(d):
        assert (await d.handle({"cmd": "pause"}))["message"] == "paused at 0.5 km/h (was 3.5)"
        await asyncio.sleep(0.3)
        assert (await d.handle({"cmd": "pause"}))["message"] == "resumed at 3.5 km/h"  # toggles
        await asyncio.sleep(0.3)
        with pytest.raises(daemon_mod.DaemonError, match="not paused"):
            await d.handle({"cmd": "resume"})

    await run_daemon(fake, scenario)
    assert fake.commands == ["speed 0.5", "speed 3.5"]


@pytest.mark.asyncio
async def test_speed_change_while_paused_forgets_the_pause(fake):
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=3.5)

    async def scenario(d):
        await d.handle({"cmd": "pause"})
        await asyncio.sleep(0.3)
        await d.handle({"cmd": "up", "step": 0.5})
        await asyncio.sleep(0.3)
        with pytest.raises(daemon_mod.DaemonError, match="not paused"):
            await d.handle({"cmd": "resume"})

    await run_daemon(fake, scenario)
    assert fake.commands == ["speed 0.5", "speed 1.0"]


@pytest.mark.asyncio
async def test_pause_and_resume_skip_the_debounce(fake, monkeypatch):
    monkeypatch.setattr(daemon_mod, "DEBOUNCE", 5.0)  # would dwarf the test if applied
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=3.5)

    async def scenario(d):
        await d.handle({"cmd": "pause"})
        await asyncio.sleep(0.1)
        assert fake.commands == ["speed 0.5"]
        await d.handle({"cmd": "pause"})
        await asyncio.sleep(0.1)
        assert fake.commands == ["speed 0.5", "speed 3.5"]

    await run_daemon(fake, scenario)


@pytest.mark.asyncio
async def test_pause_at_minimum_still_pauses_without_error(fake):
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=0.5)

    async def scenario(d):
        assert (await d.handle({"cmd": "pause"}))["message"] == "paused at 0.5 km/h (was 0.5)"
        await asyncio.sleep(0.1)
        assert (await d.handle({"cmd": "pause"}))["message"] == "resumed at 0.5 km/h"

    await run_daemon(fake, scenario)
    assert fake.commands == []  # nothing to write, the belt is already at 0.5


@pytest.mark.asyncio
async def test_pause_on_stopped_belt_is_not_an_error(fake):
    async def scenario(d):
        assert (await d.handle({"cmd": "pause"}))["message"] == "the belt is stopped"

    await run_daemon(fake, scenario)
    assert fake.commands == []


@pytest.mark.asyncio
async def test_unreachable_treadmill_fails_the_intent_and_records_the_error(fake):
    from bleak.exc import BleakError

    d = daemon_mod.Daemon(show_hud=False)
    d._cache = {"state": "running", "speed": 3.0, "speed_range": [0.5, 6.1, 0.1]}

    async def unreachable():
        raise BleakError("treadmill not found")

    d._ensure_connected = unreachable  # type: ignore[method-assign]
    loop_task = asyncio.create_task(d._reconcile_loop())
    try:
        reply = await d.handle({"cmd": "up", "step": 0.5})
        assert reply["message"] == "3.5 km/h"  # still instant
        await asyncio.sleep(0.1)
        assert d.intent is None
        assert "not found" in d.last_error
    finally:
        loop_task.cancel()


@pytest.mark.asyncio
async def test_fresh_daemon_answers_from_the_saved_device_without_connecting(monkeypatch):
    from treadmill import config

    monkeypatch.setattr(
        config, "load_device", lambda: config.SavedDevice("addr", "YS", speed_range=[0.5, 6.1, 0.1])
    )
    d = daemon_mod.Daemon(show_hud=False)

    async def must_not_connect():
        raise AssertionError("connected before answering")

    d._ensure_connected = must_not_connect  # type: ignore[method-assign]
    reply = await d.handle({"cmd": "up", "step": 0.5})
    assert reply["message"] == "0.5 km/h"  # state unknown, so counts up from a stopped belt
    assert d.intent is not None


@pytest.mark.asyncio
async def test_daemon_that_knows_nothing_still_answers_instantly(monkeypatch):
    from treadmill import config

    monkeypatch.setattr(config, "load_device", lambda: None)
    d = daemon_mod.Daemon(show_hud=False)

    async def must_not_connect():
        raise AssertionError("connected before answering")

    d._ensure_connected = must_not_connect  # type: ignore[method-assign]
    assert (await d.handle({"cmd": "up", "step": 0.5}))["message"] == "0.5 km/h"
    assert (await d.handle({"cmd": "speed", "kmh": 3.0}))["message"] == "3.0 km/h"
    assert (await d.handle({"cmd": "start", "kmh": None}))["message"] == "starting at 0.5 km/h"
