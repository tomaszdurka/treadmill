# treadmill

Terminal control for Bluetooth treadmills that speak the standard
Fitness Machine Service (FTMS). Built with [Bleak](https://github.com/hbldh/bleak)
and tested against a YESOUL W2 Pro walking pad.

## Install

```sh
uv sync
uv run treadmill --help
```

Or install the `treadmill` command into your PATH with `uv tool install .`.

## Usage

```sh
treadmill scan                 # find treadmills nearby
treadmill start 3.0            # start the belt at 3 km/h
treadmill speed 4.5            # change speed (the machine ramps on its own)
treadmill up                   # +0.5 km/h (or `treadmill up 1`)
treadmill down                 # -0.5 km/h
treadmill status --watch       # live speed, distance, time
treadmill stop                 # stop the belt
treadmill info                 # supported speed range
```

The first command scans for a treadmill and remembers it in
`~/.config/treadmill/device.json`, so later commands connect directly.
Pass `--device ADDRESS` (or set `TREADMILL_DEVICE`) to pick a specific one,
and `treadmill forget` to scan again next time.

### Workouts

Segments are `DURATION@SPEED`; a bare number is minutes:

```sh
treadmill workout 5m@3 10m@5 5m@3
```

Or describe them in a TOML file (see `workouts/`):

```sh
treadmill workout --file workouts/intervals.toml
```

The belt stops when the workout ends or when you press Ctrl-C.

### Keyboard shortcuts (Raycast)

`raycast/` holds Raycast Script Commands for faster, slower, start and
stop. In Raycast open Settings, Extensions, Script Commands, Add
Directories and pick the `raycast` folder, then assign a hotkey to each
command (for example ⌃⌥↑ and ⌃⌥↓). They call the `treadmill` command
installed with `uv tool install -e .`.

## Notes on the hardware

* The treadmill reports the *target* speed in its data stream, not the
  measured belt speed, so `status` jumps instantly after a speed change
  while the motor is still accelerating.
* Right after `start` the machine runs its own 3 second countdown during which it
  rejects speed commands, and for a few seconds after `stop` it rejects
  `start`. The CLI waits and retries through both windows.
* There is no pause command: the machine resumes at its minimum speed
  anyway, so stop and start again instead.

## Development

```sh
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
