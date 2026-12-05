"""Command line interface: a thin client for the treadmill daemon."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.live import Live
from rich.table import Table

from . import client, config, device, launchd
from . import workout as workouts

app = typer.Typer(
    help="Control a Bluetooth (FTMS) treadmill from the terminal.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)
daemon_app = typer.Typer(
    help="Manage the background daemon that owns the Bluetooth link.", no_args_is_help=True
)
app.add_typer(daemon_app, name="daemon")
console = Console()
err_console = Console(stderr=True)

StepArg = Annotated[float, typer.Argument(min=0.05, help="Change in km/h.")]


@app.callback()
def _main(
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Show debug output.")] = False,
) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("bleak").setLevel(logging.INFO if verbose else logging.WARNING)


def ask(payload: dict[str, Any], timeout: float = 40.0) -> dict[str, Any]:
    """Send a request to the daemon, turning failures into clean CLI errors."""
    try:
        return client.request(payload, timeout)
    except client.DaemonNotRunning as exc:
        err_console.print(f"[red]error:[/] {exc}")
        raise typer.Exit(2) from None
    except client.RequestFailed as exc:
        err_console.print(f"[red]error:[/] {exc}")
        raise typer.Exit(1) from None


def say(reply: dict[str, Any]) -> None:
    console.print(f"[green]{reply['message']}[/]")


# -- belt commands ----------------------------------------------------------


@app.command()
def start(
    speed: Annotated[
        float | None, typer.Argument(help="Speed in km/h. Default: the slowest supported.")
    ] = None,
) -> None:
    """Start the belt at SPEED. The machine counts down 3 seconds first."""
    say(ask({"cmd": "start", "kmh": speed}))


@app.command(name="speed")
def set_speed(speed: Annotated[float, typer.Argument(help="Target speed in km/h.")]) -> None:
    """Set the belt speed."""
    say(ask({"cmd": "speed", "kmh": speed}))


@app.command()
def up(step: StepArg = 0.5) -> None:
    """Speed up by STEP km/h (default 0.5). Rapid presses are merged."""
    say(ask({"cmd": "up", "step": step}))


@app.command()
def down(step: StepArg = 0.5) -> None:
    """Slow down by STEP km/h (default 0.5). Rapid presses are merged."""
    say(ask({"cmd": "down", "step": step}))


@app.command()
def pause() -> None:
    """Drop to the slowest speed and remember the current one; run again (or `resume`) to go back."""
    say(ask({"cmd": "pause"}))


@app.command()
def resume() -> None:
    """Return to the speed from before `pause`."""
    say(ask({"cmd": "resume"}))


@app.command()
def stop() -> None:
    """Stop the belt (and any running workout)."""
    say(ask({"cmd": "stop"}))


def _fmt_time(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    return f"{seconds // 60:d}:{seconds % 60:02d}"


def _status_table(state: dict[str, Any]) -> Table:
    table = Table(title=state.get("device") or "treadmill", show_header=False)
    pending = state.get("pending")
    status = state["state"]
    if pending is not None:
        status += f" → {'stop' if pending == 'stop' else f'{pending:.1f} km/h'}"
    table.add_row("State", status)
    speed = state.get("speed")
    table.add_row("Speed", f"{speed:.1f} km/h" if speed is not None else "-")
    table.add_row("Distance", f"{state['distance']} m" if state.get("distance") is not None else "-")
    table.add_row("Elapsed", _fmt_time(state.get("elapsed")))
    table.add_row("Energy", f"{state['energy']} kcal" if state.get("energy") is not None else "-")
    if (paused := state.get("paused_from")) is not None:
        table.add_row("Paused", f"resume goes back to {paused:.1f} km/h")
    if wo := state.get("workout"):
        table.add_row(
            "Workout",
            f"{wo['name']}: segment {wo['segment']}/{wo['segments']} @ {wo['speed']:.1f} km/h, "
            f"{_fmt_time(wo['segment_remaining'])} left",
        )
    if state.get("last_error"):
        table.add_row("Last error", f"[red]{state['last_error']}[/]")
    return table


@app.command()
def status(
    watch: Annotated[bool, typer.Option("--watch", "-w", help="Keep updating until Ctrl-C.")] = False,
) -> None:
    """Show the current speed, distance and time."""
    state = ask({"cmd": "status"})["state"]
    if not watch:
        console.print(_status_table(state))
        return
    try:
        with Live(_status_table(state), console=console, refresh_per_second=2) as live:
            while True:
                time.sleep(1)
                live.update(_status_table(ask({"cmd": "status"})["state"]))
    except KeyboardInterrupt:
        pass


@app.command()
def info() -> None:
    """Show what the connected treadmill supports."""
    state = ask({"cmd": "status"})["state"]
    table = Table(show_header=False)
    table.add_row("Name", state.get("device") or "-")
    saved = config.load_device()
    table.add_row("Address", saved.address if saved else "-")
    if rng := state.get("speed_range"):
        table.add_row("Speed range", f"{rng[0]:.1f} - {rng[1]:.1f} km/h")
        table.add_row("Speed step", f"{rng[2]:.2f} km/h")
    table.add_row("State", state["state"])
    console.print(table)


@app.command()
def scan(
    timeout: Annotated[float, typer.Option("--timeout", "-t", help="Seconds to scan.")] = 10.0,
) -> None:
    """List nearby treadmills advertising the Fitness Machine Service."""
    with console.status("Scanning..."):
        found = asyncio.run(device.discover(timeout))
    if not found:
        console.print("No treadmills found. Make sure it is switched on and not connected to a phone.")
        return
    table = Table("Name", "Address", "RSSI")
    for d in found:
        table.add_row(d.name or "?", d.address, str(d.rssi))
    console.print(table)
    console.print("The daemon connects to the remembered treadmill, or the first one it finds.")


@app.command()
def forget() -> None:
    """Forget the remembered treadmill so the daemon scans again next time."""
    config.forget_device()
    console.print("Forgot saved treadmill. Restart the daemon to apply: treadmill daemon restart")


@app.command(name="workout")
def run_workout(
    segments: Annotated[
        list[str] | None,
        typer.Argument(help="Segments as DURATION@SPEED, e.g. 5m@3 10m@5 5m@3. Bare numbers are minutes."),
    ] = None,
    file: Annotated[
        Path | None, typer.Option("--file", "-f", exists=True, dir_okay=False, help="TOML workout file.")
    ] = None,
    keep_running: Annotated[
        bool, typer.Option("--keep-running", help="Leave the belt at the last speed instead of stopping.")
    ] = False,
    detach: Annotated[
        bool, typer.Option("--detach", help="Start the workout and return immediately.")
    ] = False,
) -> None:
    """Run a sequence of timed speed segments. The daemon runs it; Ctrl-C here stops the belt."""
    if file is not None and segments:
        raise typer.BadParameter("give either segments or --file, not both")
    if file is None and not segments:
        raise typer.BadParameter("give at least one segment or --file")
    try:
        plan = workouts.load_file(file) if file else workouts.from_specs(segments or [])
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None

    total = workouts.format_duration(plan.total_seconds)
    console.print(f"[bold]{plan.name}[/] - {len(plan.segments)} segments, {total} total")
    for seg in plan.segments:
        console.print(f"  {seg.describe()}")
    say(ask({"cmd": "workout", "workout": plan.to_dict(), "keep_running": keep_running}))
    if detach:
        return
    try:
        with Live(console=console, refresh_per_second=2, transient=True) as live:
            while True:
                state = ask({"cmd": "status"})["state"]
                wo = state.get("workout")
                if wo is None:
                    break
                speed = state.get("speed") or 0.0
                live.update(
                    f"  segment {wo['segment']}/{wo['segments']} @ {wo['speed']:.1f} km/h   "
                    f"{_fmt_time(wo['segment_remaining'])} left   belt {speed:.1f} km/h"
                )
                time.sleep(1)
        console.print(
            "[green]Workout complete.[/]"
            if not keep_running
            else "[green]Workout complete, belt still running.[/]"
        )
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted, stopping the belt.[/]")
        say(ask({"cmd": "stop"}))
        raise typer.Exit(130) from None


# -- daemon management -------------------------------------------------------


@daemon_app.command("run")
def daemon_run(
    device_address: Annotated[
        str | None,
        typer.Option(
            "--device",
            "-d",
            envvar="TREADMILL_DEVICE",
            help="Bluetooth address to use instead of the remembered one.",
        ),
    ] = None,
    idle_disconnect: Annotated[
        float,
        typer.Option(
            "--idle-disconnect", help="Seconds without commands before releasing the Bluetooth link."
        ),
    ] = 60.0,
    show_hud: Annotated[
        bool, typer.Option("--hud/--no-hud", help="Show a large on-screen overlay on every command.")
    ] = True,
) -> None:
    """Run the daemon in the foreground (launchd uses this)."""
    from . import daemon

    daemon.main(device_address, idle_disconnect, show_hud)


@daemon_app.command("install")
def daemon_install() -> None:
    """Install and start the daemon as a LaunchAgent that runs at login."""
    path = launchd.install()
    console.print(f"Installed {path}")
    for _ in range(20):
        if client.is_running():
            console.print("[green]Daemon is running.[/]")
            return
        time.sleep(0.5)
    err_console.print(f"[yellow]Daemon did not answer yet; check {launchd.LOG_FILE}[/]")


@daemon_app.command("uninstall")
def daemon_uninstall() -> None:
    """Stop the daemon and remove the LaunchAgent."""
    console.print("Removed." if launchd.uninstall() else "Nothing installed.")


@daemon_app.command("restart")
def daemon_restart() -> None:
    """Restart the daemon (after a code change)."""
    try:
        launchd.restart()
    except RuntimeError as exc:
        err_console.print(f"[red]error:[/] {exc}")
        raise typer.Exit(1) from None
    for _ in range(20):
        if client.is_running():
            console.print("[green]Daemon restarted.[/]")
            return
        time.sleep(0.5)
    err_console.print(f"[yellow]Daemon did not answer yet; check {launchd.LOG_FILE}[/]")


@daemon_app.command("status")
def daemon_status() -> None:
    """Show whether the LaunchAgent is installed and the daemon answering."""
    table = Table(show_header=False)
    for key, value in launchd.status().items():
        table.add_row(key, value)
    table.add_row("answering", "yes" if client.is_running() else "no")
    table.add_row("socket", str(config.SOCKET_PATH))
    console.print(table)


@daemon_app.command("logs")
def daemon_logs(lines: Annotated[int, typer.Option("--lines", "-n")] = 50) -> None:
    """Print the daemon's recent log lines."""
    try:
        content = launchd.LOG_FILE.read_text().splitlines()[-lines:]
    except FileNotFoundError:
        console.print(f"No log at {launchd.LOG_FILE}")
        return
    console.print("\n".join(content), highlight=False, markup=False)


@app.command(name="hud")
def hud_cmd(text: Annotated[list[str], typer.Argument(help="Text to show.")]) -> None:
    """Show TEXT in the large on-screen overlay (for testing the HUD)."""
    from . import hud

    hud.show(" ".join(text), seconds=2.0)


# -- raycast ---------------------------------------------------------------------


@app.command()
def raycast() -> None:
    """Write the Raycast Script Commands to the config dir and say how to add them."""
    import shutil
    from importlib import resources

    config.RAYCAST_DIR.mkdir(parents=True, exist_ok=True)
    source = resources.files("treadmill") / "raycast"
    names = []
    for entry in source.iterdir():
        if entry.name.endswith(".sh"):
            target = config.RAYCAST_DIR / entry.name
            with resources.as_file(entry) as path:
                shutil.copyfile(path, target)
            target.chmod(0o755)
            names.append(entry.name)
    console.print(f"Wrote {len(names)} script commands to [bold]{config.RAYCAST_DIR}[/]")
    console.print(
        "In Raycast: Settings → Extensions → + → Add Script Directory, pick that folder, "
        "then assign hotkeys to the Treadmill commands."
    )


def main() -> None:
    app()
