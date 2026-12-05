#!/bin/bash

# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Treadmill Start
# @raycast.mode silent

# Optional parameters:
# @raycast.icon 🚶
# @raycast.packageName Treadmill
# @raycast.description Start the belt at 2 km/h

export PATH="$HOME/.local/bin:$PATH"
exec treadmill start 2 --hud >/dev/null
