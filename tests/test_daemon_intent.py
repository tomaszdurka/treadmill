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
    d = daemon_mod.Daemon()

    async def ensure():
        d.treadmill = fake
        return fake

    d._ensure_connected = ensure  # type: ignore[method-assign]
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
        assert reply["message"] == "stopped"
        await asyncio.gather(*ups)

    await run_daemon(fake, scenario)
    assert fake.commands == ["stop"]


@pytest.mark.asyncio
async def test_rapid_ups_collapse_to_one_write(fake):
    fake.state, fake.data = State.RUNNING, TreadmillData(speed=3.0)

    async def scenario(d):
        replies = await asyncio.gather(*(d.handle({"cmd": "up", "step": 0.5}) for _ in range(3)))
        assert [r["message"] for r in replies] == ["3.5 km/h", "4.0 km/h", "4.5 km/h"]

    await run_daemon(fake, scenario)
    assert fake.commands == ["speed 4.5"]


@pytest.mark.asyncio
async def test_start_then_speed_waits_for_countdown(fake):
    async def scenario(d):
        reply = await d.handle({"cmd": "start", "kmh": 2.0})
        assert reply["message"] == "running at 2.0 km/h"

    await run_daemon(fake, scenario)
    assert fake.commands == ["start", "speed 2.0"]


@pytest.mark.asyncio
async def test_up_on_stopped_belt_is_refused(fake):
    async def scenario(d):
        with pytest.raises(daemon_mod.DaemonError, match="idle"):
            await d.handle({"cmd": "up"})

    await run_daemon(fake, scenario)
    assert fake.commands == []


@pytest.mark.asyncio
async def test_start_then_immediate_stop_never_starts(fake):
    async def scenario(d):
        start = asyncio.ensure_future(d.handle({"cmd": "start", "kmh": 2.0}))
        await asyncio.sleep(0)  # let the request register its intent
        await d.handle({"cmd": "stop"})
        await start

    await run_daemon(fake, scenario)
    assert fake.commands == []
