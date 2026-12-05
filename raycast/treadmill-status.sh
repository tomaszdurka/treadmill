#!/bin/bash

# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Treadmill Status
# @raycast.mode compact

# Optional parameters:
# @raycast.icon 🚶
# @raycast.packageName Treadmill
# @raycast.description Show the current speed, distance and time

export PATH="$HOME/.local/bin:$PATH"
treadmill status | sed 's/[│┌┐└┘─┬┴┼]//g' | awk 'NF {printf "%s  ", $0}'; echo
