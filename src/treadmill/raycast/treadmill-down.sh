#!/bin/bash

# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Treadmill Slower
# @raycast.mode silent

# Optional parameters:
# @raycast.icon 🚶
# @raycast.packageName Treadmill
# @raycast.description Slow down by 0.5 km/h

export PATH="$HOME/.local/bin:$PATH"
exec treadmill down 0.5 --hud >/dev/null
