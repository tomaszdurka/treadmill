"""Command line interface."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import typer
from bleak.exc import BleakError
from rich.console import Console
from rich.live import Live
from rich.table import Table

from . import config, device
from . import workout as workouts
from .device import NotRunningError
from .ftms import FtmsError, TreadmillData

app = typer.Typer(
    help="Control a Bluetooth (FTMS) treadmill from the terminal.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)
console = Console()
err_console = Console(stderr=True)

DeviceOpt = Annotated[
    str | None,
    typer.Option(
        "--device",
        "-d",
        envvar="TREADMILL_DEVICE",
        help="Bluetooth address of the treadmill. Defaults to the last used device, then a scan.",
    ),
]


@app.callback()
def _main(
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Show Bluetooth debug output.")] = False,
) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("bleak").setLevel(logging.INFO if verbose else logging.WARNING)


def run(coro: Awaitable[None]) -> None:
    """Run an async command, translating failures into clean CLI errors."""
    try:
        asyncio.run(coro)  # type: ignore[arg-type]
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    except (FtmsError, NotRunningError, BleakError, TimeoutError, ValueError, OSError) as exc:
        err_console.print(f"[red]error:[/] {exc}")
        raise typer.Exit(1) from None


@asynccontextmanager
async def connected(address: str | None):
    """Resolve, connect to, and remember the treadmill.

    Holds a cross-process lock for the whole session so that commands
    fired in quick succession queue up instead of racing each other.
    """
    with config.exclusive(on_wait=lambda: console.print("[dim]Waiting for another treadmill command...[/]")):
        async with _connected(address) as treadmill:
            yield treadmill


@asynccontextmanager
async def _connected(address: str | None):
    saved = config.load_device()
    target_address = address or saved.address if (address or saved) else None
    if target_address:
        with console.status(f"Looking for {target_address}..."):
            ble_device = await device.find_by_address(target_address)
        if ble_device is None and address is None and saved is not None:
            console.print(f"[yellow]Saved treadmill {saved.name or saved.address} not found, scanning...[/]")
            with console.status("Scanning for a treadmill..."):
                ble_device = await device.find_first()
    else:
        with console.status("Scanning for a treadmill..."):
            ble_device = await device.find_first()
    if ble_device is None:
        raise BleakError("no treadmill found. Is it switched on? Try: treadmill scan")

    with console.status(f"Connecting to {ble_device.name or ble_device.address}..."):
        async with device.connect(ble_device) as treadmill:
            config.save_device(config.SavedDevice(ble_device.address, ble_device.name))
            yield treadmill


# -- commands ------------------------------------------------------------


@app.command()
def scan(
    timeout: Annotated[float, typer.Option("--timeout", "-t", help="Seconds to scan.")] = 10.0,
) -> None:
    """List nearby treadmills advertising the Fitness Machine Service."""

    async def _scan() -> None:
        with console.status("Scanning..."):
            found = await device.discover(timeout)
        if not found:
            console.print("No treadmills found. Make sure it is switched on and not connected to a phone.")
            return
        table = Table("Name", "Address", "RSSI")
        for d in found:
            table.add_row(d.name or "?", d.address, str(d.rssi))
        console.print(table)
        console.print("Use [bold]--device ADDRESS[/] once; it is remembered afterwards.")

    run(_scan())


@app.command()
def start(
    speed: Annotated[
        float | None, typer.Argument(help="Target speed in km/h. Default: the slowest supported speed.")
    ] = None,
    device_address: DeviceOpt = None,
) -> None:
    """Start the belt at SPEED. The machine counts down 3 seconds first."""

    async def _start() -> None:
        async with connected(device_address) as treadmill:
            rng = treadmill.speed_range
            target = speed if speed is not None else (rng.minimum if rng else 1.0)
            console.print(f"Starting {treadmill.name}")
            await treadmill.start()
            sent = await treadmill.set_speed(target)
            console.print(f"[green]Running at {sent:.1f} km/h.[/]")

    run(_start())


@app.command(name="speed")
def set_speed(
    speed: Annotated[float, typer.Argument(help="Target speed in km/h.")],
    device_address: DeviceOpt = None,
) -> None:
    """Set the belt speed."""

    async def _speed() -> None:
        async with connected(device_address) as treadmill:
            current = await treadmill.current_speed()
            sent = await treadmill.set_speed(speed)
            console.print(f"[green]{current:.1f} km/h → {sent:.1f} km/h[/]")

    run(_speed())


StepArg = Annotated[float, typer.Argument(min=0.05, help="Change in km/h.")]


async def _nudge(device_address: str | None, delta: float) -> None:
    async with connected(device_address) as treadmill:
        current = await treadmill.current_speed()
        sent = await treadmill.set_speed(current + delta)
        console.print(f"[green]{current:.1f} km/h → {sent:.1f} km/h[/]")


@app.command()
def up(step: StepArg = 0.5, device_address: DeviceOpt = None) -> None:
    """Speed up by STEP km/h (default 0.5)."""
    run(_nudge(device_address, step))


@app.command()
def down(step: StepArg = 0.5, device_address: DeviceOpt = None) -> None:
    """Slow down by STEP km/h (default 0.5)."""
    run(_nudge(device_address, -step))


@app.command()
def stop(device_address: DeviceOpt = None) -> None:
    """Stop the belt."""

    async def _stop() -> None:
        async with connected(device_address) as treadmill:
            if await treadmill.stop():
                console.print("[green]Stopped.[/]")
            else:
                console.print(f"The belt is already stopped ({treadmill.state.value}).")

    run(_stop())


def _status_table(data: TreadmillData | None, name: str, state: device.State) -> Table:
    table = Table(title=name, show_header=False)
    table.add_row("State", state.value)
    if data is None:
        table.add_row("waiting for data...")
        return table

    def fmt_time(seconds: int | None) -> str:
        if seconds is None:
            return "-"
        return f"{seconds // 60:d}:{seconds % 60:02d}"

    rows = [
        ("Speed", f"{data.speed:.1f} km/h" if data.speed is not None else "-"),
        ("Average speed", f"{data.average_speed:.1f} km/h" if data.average_speed is not None else "-"),
        ("Distance", f"{data.distance} m" if data.distance is not None else "-"),
        ("Elapsed", fmt_time(data.elapsed_time)),
        ("Energy", f"{data.energy_total} kcal" if data.energy_total is not None else "-"),
    ]
    if data.inclination is not None:
        rows.append(("Incline", f"{data.inclination:.1f} %"))
    if data.heart_rate is not None:
        rows.append(("Heart rate", f"{data.heart_rate} bpm"))
    for label, value in rows:
        table.add_row(label, value)
    return table


@app.command()
def status(
    device_address: DeviceOpt = None,
    watch: Annotated[bool, typer.Option("--watch", "-w", help="Keep updating until Ctrl-C.")] = False,
) -> None:
    """Show the current speed, distance and time."""

    async def _status() -> None:
        async with connected(device_address) as treadmill:
            data = treadmill.data or await treadmill.wait_for_data()
            if not watch:
                console.print(_status_table(data, treadmill.name, treadmill.state))
                return
            table = _status_table(data, treadmill.name, treadmill.state)
            with Live(table, console=console, refresh_per_second=4) as live:
                while True:
                    data = await treadmill.wait_for_data(timeout=1.0)
                    live.update(_status_table(data, treadmill.name, treadmill.state))

    run(_status())


@app.command()
def info(device_address: DeviceOpt = None) -> None:
    """Show what the connected treadmill supports."""

    async def _info() -> None:
        async with connected(device_address) as treadmill:
            rng = treadmill.speed_range
            table = Table(show_header=False)
            table.add_row("Name", treadmill.name)
            table.add_row("Address", treadmill.address)
            if rng:
                table.add_row("Speed range", f"{rng.minimum:.1f} - {rng.maximum:.1f} km/h")
                table.add_row("Speed step", f"{rng.increment:.2f} km/h")
            table.add_row("State", treadmill.state.value)
            console.print(table)

    run(_info())


@app.command()
def forget() -> None:
    """Forget the remembered treadmill so the next command scans again."""
    config.forget_device()
    console.print("Forgot saved treadmill.")


@app.command(name="workout")
def run_workout(
    segments: Annotated[
        list[str] | None,
        typer.Argument(help="Segments as DURATION@SPEED, e.g. 5m@3 10m@5 5m@3. Bare numbers are minutes."),
    ] = None,
    file: Annotated[
        Path | None, typer.Option("--file", "-f", exists=True, dir_okay=False, help="TOML workout file.")
    ] = None,
    device_address: DeviceOpt = None,
    keep_running: Annotated[
        bool, typer.Option("--keep-running", help="Leave the belt at the last speed instead of stopping.")
    ] = False,
) -> None:
    """Run a sequence of timed speed segments. Ctrl-C stops the belt."""
    if file is not None and segments:
        raise typer.BadParameter("give either segments or --file, not both")
    if file is None and not segments:
        raise typer.BadParameter("give at least one segment or --file")
    try:
        plan = workouts.load_file(file) if file else workouts.from_specs(segments or [])
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None

    async def _workout() -> None:
        async with connected(device_address) as treadmill:
            total = workouts.format_duration(plan.total_seconds)
            console.print(f"[bold]{plan.name}[/] - {len(plan.segments)} segments, {total} total")
            for seg in plan.segments:
                console.print(f"  {seg.describe()}")
            try:
                await treadmill.start()
                for index, seg in enumerate(plan.segments, start=1):
                    sent = await treadmill.set_speed(seg.speed)
                    label = f"Segment {index}/{len(plan.segments)}"
                    console.print(f"\n[bold]{label}[/]: {seg.describe()}  (belt {sent:.1f} km/h)")
                    await _countdown(treadmill, seg.seconds)
                if keep_running:
                    console.print("\n[green]Workout complete, belt still running.[/]")
                    return
                await treadmill.stop()
                console.print("\n[green]Workout complete.[/]")
            except (KeyboardInterrupt, asyncio.CancelledError):
                console.print("\n[yellow]Interrupted, stopping the belt.[/]")
                await treadmill.stop()
                raise

    run(_workout())


async def _countdown(treadmill: device.Treadmill, seconds: float) -> None:
    end = time.monotonic() + seconds
    with Live(console=console, refresh_per_second=2, transient=True) as live:
        while (left := end - time.monotonic()) > 0:
            data = treadmill.data
            speed = data.speed if data and data.speed is not None else 0.0
            live.update(f"  {int(left) // 60}:{int(left) % 60:02d} left   belt {speed:.1f} km/h")
            await asyncio.sleep(min(0.5, left))


def main() -> None:
    app()
