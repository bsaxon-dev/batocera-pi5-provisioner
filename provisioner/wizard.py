"""Guided console wizard. Every question has a default; Enter accepts it."""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from . import ui
from .model import (CORE_SYSTEMS, HIDEABLE_SYSTEMS, HOST_RE, HOSTNAME_RE, MANDATORY_SYSTEMS,
                    MOONLIGHT_BITRATE_PRESETS, OPTIONAL_SYSTEMS, SYNCTHING_ID_RE, Mount, Profile, Secrets)


def _v_host(v: str) -> Optional[str]:
    return None if HOST_RE.match(v) else "Enter an IP address or hostname."


def _v_hostname(v: str) -> Optional[str]:
    return None if HOSTNAME_RE.match(v) else "Use letters, digits and hyphens only (max 63)."


def find_pubkey(explicit: str = "") -> tuple[str, str]:
    """Return (path, key text) of the user's SSH public key, or ('', '')."""
    candidates = [Path(explicit).expanduser()] if explicit else [
        Path.home() / ".ssh" / n for n in ("id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub")]
    for c in candidates:
        if c.is_file():
            text = c.read_text(encoding="utf-8").strip()
            if text.startswith(("ssh-", "ecdsa-")):
                return str(c), text
    return "", ""


def run(p: Profile, audio_lister: Optional[Callable[[], list[str]]] = None) -> Profile:
    """Walk the user through every section, starting from profile p's values."""
    # 1 ------------------------------------------------------------------
    ui.header("1/8  Name")
    p.hostname = ui.ask("Hostname for the Pi", p.hostname, _v_hostname)

    # 2 ------------------------------------------------------------------
    ui.header("2/8  Display, boot and hardware")
    d = p.display
    d.lock_1080p60 = ui.ask_bool("Lock HDMI output to 1080p at 60 Hz", d.lock_1080p60)
    if d.lock_1080p60:
        d.force_hdmi = ui.ask_bool("Force HDMI on at boot even if the TV is off (video= in cmdline.txt)",
                                   d.force_hdmi)
    d.disable_splash = ui.ask_bool("Disable the boot splash video (faster cold boot)", d.disable_splash)
    d.fan_curve = ui.ask_choice("Active Cooler fan curve", [
        ("stock", "Stock (Raspberry Pi defaults)"),
        ("quiet", "Quieter: starts at 60 C, runs warmer"),
        ("cool", "Cooler: starts at 45 C, louder")], d.fan_curve)
    d.cec_standby = ui.ask_bool("Put the TV in standby over HDMI-CEC when the Pi shuts down", d.cec_standby)
    sinks = audio_lister() if audio_lister else []
    if sinks:
        options = [("auto", "Auto-detect (HDMI)")] + [(s.split()[0], s) for s in sinks]
        d.audio_device = ui.ask_choice("Audio output", options, d.audio_device if d.audio_device else "auto")
    else:
        ui.dim("  Audio: auto-detect (HDMI). Explicit outputs can be picked when running over SSH.")
        d.audio_device = d.audio_device or "auto"

    # 3 ------------------------------------------------------------------
    ui.header("3/8  Moonlight game streaming")
    m = p.moonlight
    m.enabled = ui.ask_bool("Set up Moonlight streaming from a PC (Sunshine/Apollo)", m.enabled)
    if m.enabled:
        m.host = ui.ask("Host PC IP or hostname", m.host, _v_host)
        m.mode = ui.ask_choice("How should Moonlight appear", [
            ("native", "Batocera's Moonlight system (recommended)"),
            ("ports", "A Moonlight.sh entry under Ports"),
            ("both", "Both")], m.mode)
        m.codec = ui.ask_choice("Codec (Pi 5 decodes HEVC in hardware, H.264 on the CPU)", [
            ("hevc", "HEVC (recommended)"), ("h264", "H.264")], m.codec)
        if m.mode in ("native", "both"):
            m.bitrate_mbps = int(ui.ask_choice("Bitrate (presets offered by Batocera)", [
                (str(k), f"{k} Mbps" + ("  (wired Gigabit)" if k == 20 else "")) for k in MOONLIGHT_BITRATE_PRESETS],
                str(m.bitrate_mbps if m.bitrate_mbps in MOONLIGHT_BITRATE_PRESETS else 20)))
        else:
            m.bitrate_mbps = int(ui.ask("Bitrate in Mbps", str(m.bitrate_mbps),
                                        lambda v: None if v.isdigit() and 1 <= int(v) <= 150 else "1 to 150"))
        m.fps = int(ui.ask_choice("Frame rate", [("60", "60 fps"), ("30", "30 fps"), ("120", "120 fps")], str(m.fps)))
        m.autostart = ui.ask_bool("Auto-launch Moonlight at boot (instead of showing it in the carousel)",
                                  m.autostart)
        if m.mode in ("ports", "both") or m.autostart:
            m.app = ui.ask("Host app to stream", m.app or "Desktop")
        m.pair_during_ssh = ui.ask_bool("Pair with the host during the SSH step (needs the Sunshine web page)",
                                        m.pair_during_ssh)

    # 4 ------------------------------------------------------------------
    ui.header("4/8  Systems and cores")
    for sid, label, emu, core in MANDATORY_SYSTEMS:
        ui.ok(f"{label}: {emu}/{core}  (required, always on)")
    s = p.systems
    core_opts = [(k, f"{label}  ->  " + ", ".join(f"{e}/{c}" for _, e, c in entries[:1]))
                 for k, label, entries in CORE_SYSTEMS]
    s.core = ui.ask_multi("Core set (on by default)", core_opts, s.core)
    ui.info("  Optional systems:")
    chosen = []
    for k, label, entries, _default in OPTIONAL_SYSTEMS:
        if ui.ask_bool(f"Enable {label}", k in s.optional):
            chosen.append(k)
    s.optional = chosen
    s.hidden = ui.ask_multi("Hide these heavy systems from the carousel",
                            [(h, h) for h in HIDEABLE_SYSTEMS], s.hidden)

    # 5 ------------------------------------------------------------------
    ui.header("5/8  Syncthing (save sync)")
    st = p.syncthing
    st.enabled = ui.ask_bool("Enable Syncthing to sync /userdata/saves", st.enabled)
    if st.enabled:
        ui.dim("  Config lives in /userdata/system/configs/syncthing. Save states (*.state, *.auto) are excluded;")
        ui.dim("  battery saves (.srm, .sav) and memory cards sync. Web UI: http://<pi>:8384")
        ui.dim("  (with 'Enforce Security' on, use: ssh -L 8384:127.0.0.1:8384 root@<pi>).")
        st.host_device_id = ui.ask("Your PC's Syncthing device ID (Enter to skip)", st.host_device_id,
                                   lambda v: None if SYNCTHING_ID_RE.match(v.strip().upper()) else
                                   "Looks wrong: 8 groups of 7 characters separated by '-'", allow_empty=True)
        if st.host_device_id:
            st.host_device_name = ui.ask("Name for that PC", st.host_device_name)

    # 6 ------------------------------------------------------------------
    ui.header("6/8  Network, Tailscale and NAS mounts")
    n = p.network
    ui.dim("  Wired Gigabit Ethernet is recommended for streaming.")
    n.wifi = ui.ask_bool("Set up Wi-Fi", n.wifi)
    if n.wifi:
        n.wifi_ssid = ui.ask("Wi-Fi network name (SSID)", n.wifi_ssid)
    n.tailscale = ui.ask_bool("Install Tailscale for remote access", n.tailscale)
    keep = n.mounts if n.mounts and ui.ask_bool(f"Keep the {len(n.mounts)} saved network mount(s)", True) else []
    n.mounts = keep
    while ui.ask_bool("Add a network mount (SMB or NFS)", False):
        kind = ui.ask_choice("Type", [("smb", "SMB / Windows share"), ("nfs", "NFS")], "smb")
        remote = ui.ask("Remote (//server/share)" if kind == "smb" else "Remote (server:/export/path)")
        mp = ui.ask("Mount on the Pi at", "/userdata/roms",
                    lambda v: None if v.startswith("/userdata/") and " " not in v else "Must be under /userdata/")
        user = ui.ask("SMB user name", "guest") if kind == "smb" else ""
        opts = ui.ask("Extra mount options (Enter for none)", "", allow_empty=True)
        n.mounts.append(Mount(kind=kind, remote=remote, mountpoint=mp, username=user, options=opts))

    # 7 ------------------------------------------------------------------
    ui.header("7/8  Controllers and quality of life")
    ui.dim("  Hotkeys stay on Batocera's defaults (HOTKEY+START exits a game or stream).")
    ui.dim("  Nothing is written; the README shows how to check the others on your pad.")
    q = p.qol
    q.bluetooth = ui.ask_bool("Keep Bluetooth on (say no if you only use 2.4 GHz USB dongles)", q.bluetooth)
    q.retroachievements = ui.ask_bool("Sign in to RetroAchievements", q.retroachievements)
    if q.retroachievements:
        q.retroachievements_user = ui.ask("RetroAchievements user name", q.retroachievements_user)
    q.shaderset = ui.ask("Default shader set (none, or a set name Batocera lists)", q.shaderset)

    # 8 ------------------------------------------------------------------
    ui.header("8/8  SSH access after setup")
    a = p.access
    path, _key = find_pubkey(a.ssh_pubkey_path)
    if path:
        a.install_ssh_key = ui.ask_bool(f"Install your SSH key ({path}) for password-free login", a.install_ssh_key)
        a.ssh_pubkey_path = path if a.install_ssh_key else ""
    else:
        a.install_ssh_key = False
        ui.dim("  No SSH public key found in ~/.ssh; skipping key install.")
    ui.info("  Default Batocera login:  user root   password linux")
    a.final_ssh = ui.ask_choice("When setup finishes", [
        ("keep", "Leave SSH on with the default password"),
        ("password", "Change the root password (also turns on 'Enforce Security': SMB share and "
                     "Syncthing UI then need the password / an SSH tunnel)"),
        ("disable", "Turn SSH off (you will need a keyboard on the Pi to turn it back on)")], a.final_ssh)
    if a.final_ssh != "keep":
        a.final_ssh_on_first_boot = ui.ask_bool(
            "Apply this on first boot? Say no if you will run the SSH step afterwards (it applies it at the end)",
            a.final_ssh_on_first_boot)
    else:
        a.final_ssh_on_first_boot = False
    return p


def collect_secrets(p: Profile) -> Secrets:
    """Ask for every secret the profile needs. Nothing here is ever saved."""
    s = Secrets()
    if not any([p.network.wifi, p.qol.retroachievements, p.network.tailscale, p.access.final_ssh == "password",
                any(mt.kind == "smb" for mt in p.network.mounts)]):
        return s
    ui.header("Secrets (asked every run, never saved)")
    if p.network.wifi:
        s.wifi_psk = ui.ask_secret(f"Wi-Fi passphrase for '{p.network.wifi_ssid}'")
    if p.qol.retroachievements:
        s.retroachievements_password = ui.ask_secret(f"RetroAchievements password for {p.qol.retroachievements_user}")
    if p.network.tailscale:
        s.tailscale_authkey = ui.ask_secret(
            "Tailscale auth key (tskey-auth-..., Enter to log in by URL later)", required=False)
    for i, mt in enumerate(p.network.mounts, 1):
        if mt.kind == "smb":
            s.smb_passwords[i] = ui.ask_secret(f"Password for {mt.username} on {mt.remote}", required=False)
    if p.access.final_ssh == "password":
        s.root_password = ui.ask_secret("New root password", confirm=True)
    return s
