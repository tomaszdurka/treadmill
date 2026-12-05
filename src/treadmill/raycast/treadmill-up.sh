#!/bin/bash

# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Treadmill Faster
# @raycast.mode silent

# Optional parameters:
# @raycast.icon 🚶
# @raycast.packageName Treadmill
# @raycast.description Speed up by 0.5 km/h

export PATH="$HOME/.local/bin:$PATH"
exec treadmill up 0.5 --hud >/dev/null
