#!/bin/bash

# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Treadmill Stop
# @raycast.mode silent

# Optional parameters:
# @raycast.icon 🚶
# @raycast.packageName Treadmill
# @raycast.description Stop the belt

export PATH="$HOME/.local/bin:$PATH"
exec treadmill stop --hud >/dev/null
