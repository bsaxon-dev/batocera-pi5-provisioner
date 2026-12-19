"""Pure text transforms for the FAT32 BATOCERA partition.

Each function takes the current file text and returns the new text. Running a
function twice gives the same result as running it once (idempotent). The same
logic exists in shell in templates/pi/lib.sh for the SSH path.
"""
from __future__ import annotations

import re

from ..model import FAN_CURVES, HDMI_CONNECTOR, Profile

BLOCK_START = "# >>> provisioner (managed block, do not edit by hand)"
BLOCK_END = "# <<< provisioner"
BOOTCONF_COPY_MARKER = "### Below are copied values"


def set_key(text: str, key: str, value: str, marker: str = BOOTCONF_COPY_MARKER) -> str:
    """Set key=value in a Batocera-style key=value file.

    Order of preference: replace an active `key=` line; else activate the first
    commented `#key=` line; else insert above `marker` (if present) or append.
    """
    lines = text.splitlines()
    line = f"{key}={value}"
    active = re.compile(rf"^\s*{re.escape(key)}\s*=")
    commented = re.compile(rf"^\s*#\s*{re.escape(key)}\s*=")
    hits = [i for i, l in enumerate(lines) if active.match(l)]
    if hits:
        lines[hits[0]] = line
        for i in reversed(hits[1:]):   # drop duplicates
            del lines[i]
    else:
        hit = next((i for i, l in enumerate(lines) if commented.match(l)), None)
        if hit is not None:
            lines[hit] = line
        else:
            pos = next((i for i, l in enumerate(lines) if l.startswith(marker)), None)
            if pos is None:
                lines.append(line)
            else:
                lines.insert(pos, line)
    return "\n".join(lines) + "\n"


def replace_block(text: str, body: list[str] | None) -> str:
    """Replace (or remove, if body is None) the managed block in config.txt."""
    lines = text.splitlines()
    out: list[str] = []
    inside = False
    for l in lines:
        if l.strip() == BLOCK_START:
            inside = True
            continue
        if inside and l.strip() == BLOCK_END:
            inside = False
            continue
        if not inside:
            out.append(l)
    while out and not out[-1].strip():
        out.pop()
    if body:
        out += ["", BLOCK_START, *body, BLOCK_END]
    return "\n".join(out) + "\n"


def fan_block(curve: str) -> list[str] | None:
    points = FAN_CURVES[curve]
    if not points:
        return None
    body = ["[all]", f"# Active Cooler curve: {curve}"]
    for i, (temp, hyst, speed) in enumerate(points):
        body += [f"dtparam=fan_temp{i}={temp}", f"dtparam=fan_temp{i}_hyst={hyst}",
                 f"dtparam=fan_temp{i}_speed={speed}"]
    return body


def set_cmdline_video(text: str, arg: str | None) -> str:
    """cmdline.txt is one line. Remove any video=<connector>: arg, then add ours."""
    first = text.splitlines()[0] if text.strip() else ""
    tokens = [t for t in first.split() if not t.startswith(f"video={HDMI_CONNECTOR}:")]
    if arg:
        tokens.append(arg)
    return " ".join(tokens) + "\n"


def cmdline_video_arg(profile: Profile) -> str | None:
    d = profile.display
    if not (d.force_hdmi and d.lock_1080p60):
        return None
    return f"video={HDMI_CONNECTOR}:1920x1080@60D"


def bootconf_keys(profile: Profile) -> dict[str, str]:
    keys: dict[str, str] = {}
    if profile.display.disable_splash:
        keys["splash.screen.enabled"] = "0"
    if profile.display.lock_1080p60:
        # Exact 1920x1080.60000 cannot be checked before the Pi is running, so
        # the card starts on the safe fallback; provision.sh upgrades it once
        # `batocera-resolution listModes` confirms the TV offers 1080p60.
        from ..model import VIDEO_MODE_FALLBACK
        keys["es.resolution"] = VIDEO_MODE_FALLBACK
    return keys


def render_config_txt(current: str, profile: Profile) -> str:
    return replace_block(current, fan_block(profile.display.fan_curve))


def render_cmdline(current: str, profile: Profile) -> str:
    return set_cmdline_video(current, cmdline_video_arg(profile))


def render_bootconf(current: str, profile: Profile) -> str:
    text = current if current.endswith("\n") or not current else current + "\n"
    for k, v in bootconf_keys(profile).items():
        text = set_key(text, k, v)
    return text


def connman_wifi(ssid: str, psk: str) -> str:
    """/boot/network-connman.config: Wi-Fi before batocera.conf is read."""
    return (
        "# Written by the Pi 5 provisioner; removed after first boot (holds the Wi-Fi passphrase)\n"
        "[service_provisioner_wifi]\n"
        "Type = wifi\n"
        f"Name = {ssid}\n"
        f"Passphrase = {psk}\n"
        "IPv4 = dhcp\n"
    )
