# treadmill

Terminal control for Bluetooth treadmills that speak the standard
Fitness Machine Service (FTMS). Built with [Bleak](https://github.com/hbldh/bleak)
and tested against a YESOUL W2 Pro walking pad on macOS.

A small background daemon owns the Bluetooth link; the `treadmill`
command is a thin client that talks to it over a Unix socket. That keeps
hotkey presses fast (about 100 ms once connected) and lets rapid presses
merge instead of queueing.

## Install

```sh
uv tool install .           # copies the code; puts `treadmill` on your PATH
treadmill daemon install    # LaunchAgent: starts at login, connects on demand
treadmill raycast           # optional: write Raycast script commands for hotkeys
```

The install is independent of this checkout. To deploy a change, run
`uv tool install --reinstall .` and `treadmill daemon restart`.

## Usage

```sh
treadmill start 3.0            # start the belt (the machine counts down 3 s first)
treadmill speed 4.5            # set speed (the machine ramps on its own)
treadmill up                   # +0.5 km/h (or `treadmill up 1`)
treadmill down                 # -0.5 km/h
treadmill pause                # drop to 0.5 km/h, remembering the speed; again = resume
treadmill stop                 # stop the belt
treadmill status --watch       # live speed, distance, time
treadmill info                 # supported speed range
treadmill scan                 # list nearby treadmills
```

The daemon remembers the treadmill in `~/.config/treadmill/device.json`;
`treadmill forget` makes it scan again. It releases the Bluetooth link
after a minute without commands so phone apps can connect, and reconnects
on the next command (about 3 s).

### How commands combine

Belt commands return immediately (about 0.1 s) with the new target; the
daemon applies it in the background. It keeps one intention, "run at X"
or "be stopped", and a loop that drives the machine toward it. Each
command overwrites the intention, so pressing up three times quickly
sends one speed change, and up, up, up, stop sends exactly one STOP.
The speed is written 0.7 s after the last press, so a run of presses lands as one change; stop, pause and resume go out at once. Only a write already on the wire
cannot be cancelled.

`up` and `speed` start a stopped belt; `down` below the slowest speed
(or `speed 0`) stops it. When the Bluetooth link is idle, `up`/`down`
work from the last seen speed and the daemon reconnects behind the
scenes; the overlay then shows the target with an ellipsis until the
machine confirms it, and "✕ treadmill not found" if it cannot be reached.
The first command after the daemon starts connects before answering.

### Workouts

Segments are `DURATION@SPEED`; a bare number is minutes:

```sh
treadmill workout 5m@3 10m@5 5m@3
treadmill workout --file workouts/intervals.toml
```

The daemon runs the workout, so closing the terminal does not stop it.
The client follows progress; Ctrl-C there stops the belt, `--detach`
returns immediately. `treadmill stop` ends a workout at any time.

### Keyboard shortcuts (Raycast)

`treadmill raycast` writes Script Commands for faster, slower, start,
pause/resume, stop and status to `~/.config/treadmill/raycast`. In Raycast: Settings,
Extensions, +, Add Script Directory, pick that folder, then assign a
hotkey to each command.

Every command, from a hotkey, the terminal or an automation, makes the
daemon show the new target as a large overlay on screen for a second
(`treadmill daemon run --no-hud` turns it off; `treadmill hud TEXT`
tests it).

### Daemon

```sh
treadmill daemon status        # LaunchAgent state and whether it answers
treadmill daemon logs          # recent log lines (~/Library/Logs/treadmill/daemon.log)
treadmill daemon restart       # after a code change
treadmill daemon uninstall     # remove the LaunchAgent
treadmill daemon run           # run in the foreground instead
```

## Notes on the hardware

* The treadmill reports the *target* speed in its data stream, not the
  measured belt speed, so `status` jumps instantly after a speed change
  while the motor is still accelerating.
* Right after `start` the machine runs its own 3 second countdown during
  which it rejects speed commands, and for a few seconds after `stop` it
  rejects `start`. The daemon waits and retries through both windows.
* `pause` does not use the machine's own pause, which stops the belt and
  comes back only through the start countdown at the minimum speed. It
  just drops to the slowest speed so resuming is a single write. Any
  other speed command while paused simply sets that speed and forgets
  the pause.

## Development

The checkout runs separately from the installed tool. `TREADMILL_HOME`
gives it its own socket and device file so the two daemons do not clash:

```sh
export TREADMILL_HOME=.dev
uv run treadmill daemon run          # dev daemon in the foreground
uv run treadmill up                  # in another shell, same TREADMILL_HOME
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

Only one daemon can hold the Bluetooth link at a time; the installed one
releases it after a minute without commands.
