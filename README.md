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
uv tool install -e .        # puts `treadmill` on your PATH (editable: runs this checkout)
treadmill daemon install    # LaunchAgent: starts at login, connects on demand
```

`uv tool install .` without `-e` gives a copied install that does not
depend on the checkout. After code changes run `treadmill daemon restart`.

## Usage

```sh
treadmill start 3.0            # start the belt (the machine counts down 3 s first)
treadmill speed 4.5            # set speed (the machine ramps on its own)
treadmill up                   # +0.5 km/h (or `treadmill up 1`)
treadmill down                 # -0.5 km/h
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
A 200 ms debounce lets presses merge. Only a write already on the wire
cannot be cancelled.

When the Bluetooth link is idle, `up`/`down` work from the last seen
speed and the daemon reconnects behind the scenes. If the belt turns out
to have been stopped meanwhile, the change is dropped rather than
starting the belt; `treadmill status` shows this under "Last error".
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

`raycast/` holds Raycast Script Commands for faster, slower, start, stop
and status. In Raycast: Settings, Extensions, +, Add Script Directory,
pick the `raycast` folder, then assign a hotkey to each command. The
result shows as a toast, for example "4.0 km/h".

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
* There is no pause command: the machine resumes at its minimum speed
  anyway, so stop and start again instead.
* `up` and `down` refuse to start a stopped belt; starting is always an
  explicit `start`.

## Development

```sh
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
