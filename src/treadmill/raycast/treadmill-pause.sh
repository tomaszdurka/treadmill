#!/bin/bash

# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Treadmill Pause / Resume
# @raycast.mode silent

# Optional parameters:
# @raycast.icon 🚶
# @raycast.packageName Treadmill
# @raycast.description Drop to the slowest speed, or go back to the previous speed

export PATH="$HOME/.local/bin:$PATH"
exec treadmill pause >/dev/null
