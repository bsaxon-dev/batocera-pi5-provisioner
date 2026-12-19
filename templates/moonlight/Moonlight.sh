#!/bin/bash
# Moonlight stream to your PC (written by the Pi 5 provisioner).
# HOTKEY+START (or the host's quit shortcut) returns to EmulationStation.
# shellcheck source=/dev/null
. /etc/profile >/dev/null 2>&1
HOST=@@HOST@@
APP=@@APP@@
exec /usr/bin/moonlight-qt stream "$HOST" "$APP" \
    --resolution 1920x1080 --fps @@FPS@@ --bitrate @@BITRATE_KBPS@@ \
    --video-codec @@CODEC@@ --video-decoder @@DECODER@@ \
    --display-mode fullscreen --quit-after
