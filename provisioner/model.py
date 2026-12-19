"""Profile model, constants and validation.

Everything the wizard asks ends up in a Profile (saved to profile.yaml) or in
Secrets (never saved). Renderers only read these two objects.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Optional

TOOL_VERSION = "1.0.0"
MIN_BATOCERA_VERSION = 44

# ---------------------------------------------------------------------------
# Systems. (system id, label, emulator, core)
# Ids and emulator/core names were checked against the batocera.linux v44 tree.
# ---------------------------------------------------------------------------

# Sega Genesis / Mega Drive (and Mega CD) are mandatory: always written,
# never offered as a toggle, re-added by validate() if a profile drops them.
MANDATORY_SYSTEMS: list[tuple[str, str, str, str]] = [
    ("megadrive", "Sega Genesis / Mega Drive", "libretro", "genesisplusgx"),
    ("megacd", "Sega CD / Mega CD", "libretro", "genesisplusgx"),
]

# Core set: default on, user may switch any of them off.
CORE_SYSTEMS: list[tuple[str, str, list[tuple[str, str, str]]]] = [
    ("nes", "NES", [("nes", "libretro", "mesen")]),
    ("snes", "SNES", [("snes", "libretro", "snes9x")]),
    ("gb", "Game Boy / Game Boy Color", [("gb", "libretro", "gambatte"), ("gbc", "libretro", "gambatte")]),
    ("gba", "Game Boy Advance", [("gba", "libretro", "mgba")]),
    ("psx", "PlayStation", [("psx", "duckstation", "duckstation")]),
    ("n64", "Nintendo 64", [("n64", "mupen64plus", "gliden64")]),
    ("dreamcast", "Dreamcast", [("dreamcast", "flycast", "flycast")]),
    ("psp", "PSP", [("psp", "ppsspp", "ppsspp")]),
    ("fbneo", "Arcade / Neo Geo (FinalBurn Neo)", [("fbneo", "libretro", "fbneo"), ("neogeo", "libretro", "fbneo")]),
]

# Optional set: asked one by one. `default` = pre-ticked in the wizard.
# GameCube / Wii is never on by default (too heavy for the Pi 5 GPU).
OPTIONAL_SYSTEMS: list[tuple[str, str, list[tuple[str, str, str]], bool]] = [
    ("sega32x", "Sega 32X (PicoDrive)", [("sega32x", "libretro", "picodrive")], True),
    ("pcengine", "TurboGrafx-16 / PC Engine", [("pcengine", "libretro", "pce_fast"), ("pcenginecd", "libretro", "pce_fast")], True),
    ("nds", "Nintendo DS (melonDS)", [("nds", "melonds", "melonds")], False),
    ("saturn", "Sega Saturn (Yaba Sanshiro)", [("saturn", "libretro", "yabasanshiro")], False),
    ("mame", "MAME (standalone)", [("mame", "mame", "mame")], False),
    ("scummvm", "ScummVM", [("scummvm", "scummvm", "scummvm")], False),
    ("atari", "Atari 2600 / 7800 / Lynx", [("atari2600", "libretro", "stella"), ("atari7800", "libretro", "prosystem"), ("lynx", "libretro", "handy")], False),
    ("gamecube", "GameCube / Wii (Dolphin, heavy on Pi 5)", [("gamecube", "dolphin", "dolphin"), ("wii", "dolphin", "dolphin")], False),
]

HIDEABLE_SYSTEMS = ["ps2", "ps3", "xbox", "xbox360", "wiiu", "switch"]

# Pi 5 Active Cooler curves: (temp millidegC, hysteresis, pwm 0-255) x4
FAN_CURVES: dict[str, Optional[list[tuple[int, int, int]]]] = {
    "stock": None,
    "quiet": [(60000, 5000, 75), (67500, 5000, 125), (75000, 5000, 175), (80000, 5000, 250)],
    "cool": [(45000, 5000, 75), (55000, 5000, 125), (62500, 5000, 175), (70000, 5000, 250)],
}

# Batocera's native Moonlight system only offers these presets.
MOONLIGHT_BITRATE_PRESETS = {5: "0", 10: "1", 20: "2", 50: "3"}
MOONLIGHT_FPS = {30: "0", 60: "1", 120: "2"}
MOONLIGHT_RES = {"720": "0", "1080": "1", "4k": "2"}

VIDEO_MODE_EXACT = "1920x1080.60000"
VIDEO_MODE_FALLBACK = "max-1920x1080"
HDMI_CONNECTOR = "HDMI-A-1"

HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
SYNCTHING_ID_RE = re.compile(r"^[A-Z2-7]{7}(-[A-Z2-7]{7}){7}$")
HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]+$")


@dataclass
class Display:
    lock_1080p60: bool = True
    force_hdmi: bool = True
    disable_splash: bool = True
    fan_curve: str = "stock"
    audio_device: str = "auto"
    cec_standby: bool = True


@dataclass
class Moonlight:
    enabled: bool = False
    host: str = ""
    mode: str = "native"          # native | ports | both
    codec: str = "hevc"           # hevc | h264
    bitrate_mbps: int = 20        # native: preset; ports: exact
    fps: int = 60
    app: str = "Desktop"
    autostart: bool = False
    pair_during_ssh: bool = True


@dataclass
class Systems:
    core: list[str] = field(default_factory=lambda: [s[0] for s in CORE_SYSTEMS])
    optional: list[str] = field(default_factory=lambda: [s[0] for s in OPTIONAL_SYSTEMS if s[3]])
    hidden: list[str] = field(default_factory=lambda: ["ps2"])


@dataclass
class Syncthing:
    enabled: bool = False
    host_device_id: str = ""
    host_device_name: str = "host-pc"


@dataclass
class Mount:
    kind: str = "smb"             # smb | nfs
    remote: str = ""              # //nas/share  or  nas:/export/path
    mountpoint: str = ""          # absolute path under /userdata
    username: str = ""            # smb only; password is a secret
    options: str = ""


@dataclass
class Network:
    wifi: bool = False
    wifi_ssid: str = ""
    tailscale: bool = False
    mounts: list[Mount] = field(default_factory=list)


@dataclass
class Qol:
    bluetooth: bool = True
    retroachievements: bool = False
    retroachievements_user: str = ""
    shaderset: str = "none"


@dataclass
class Access:
    ssh_host: str = ""                 # empty => <hostname>.local
    install_ssh_key: bool = True
    ssh_pubkey_path: str = ""          # empty => auto-detect ~/.ssh/id_ed25519.pub etc.
    final_ssh: str = "keep"            # keep | password | disable
    final_ssh_on_first_boot: bool = False   # card-only setups: apply final_ssh at first boot


@dataclass
class Profile:
    hostname: str = "pi5-arcade"
    display: Display = field(default_factory=Display)
    moonlight: Moonlight = field(default_factory=Moonlight)
    systems: Systems = field(default_factory=Systems)
    syncthing: Syncthing = field(default_factory=Syncthing)
    network: Network = field(default_factory=Network)
    qol: Qol = field(default_factory=Qol)
    access: Access = field(default_factory=Access)

    # ------------------------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> "Profile":
        data = data or {}
        p = cls()
        p.hostname = str(data.get("hostname", p.hostname))
        for name, klass in (("display", Display), ("moonlight", Moonlight), ("systems", Systems),
                            ("syncthing", Syncthing), ("qol", Qol), ("access", Access)):
            section = data.get(name) or {}
            obj = getattr(p, name)
            for k, v in section.items():
                if hasattr(obj, k):
                    setattr(obj, k, v)
                else:
                    raise ValueError(f"Unknown setting {name}.{k} in profile")
        net = data.get("network") or {}
        for k, v in net.items():
            if k == "mounts":
                p.network.mounts = [Mount(**m) for m in (v or [])]
            elif hasattr(p.network, k):
                setattr(p.network, k, v)
            else:
                raise ValueError(f"Unknown setting network.{k} in profile")
        return p

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True).encode()).hexdigest()[:16]

    @property
    def ssh_target(self) -> str:
        return self.access.ssh_host or f"{self.hostname}.local"

    # ------------------------------------------------------------------
    def validate(self) -> list[str]:
        """Return a list of problems. Also enforces the mandatory Genesis core."""
        errors: list[str] = []
        if not HOSTNAME_RE.match(self.hostname):
            errors.append(f"hostname '{self.hostname}' must be 1-63 letters, digits or hyphens")
        d = self.display
        if d.fan_curve not in FAN_CURVES:
            errors.append(f"display.fan_curve must be one of {', '.join(FAN_CURVES)}")
        if not re.match(r"^[A-Za-z0-9_.:@,-]+$", d.audio_device or ""):
            errors.append("display.audio_device contains invalid characters")
        m = self.moonlight
        if m.enabled:
            if not m.host or not HOST_RE.match(m.host):
                errors.append("moonlight.host must be an IP address or hostname")
            if m.mode not in ("native", "ports", "both"):
                errors.append("moonlight.mode must be native, ports or both")
            if m.codec not in ("hevc", "h264"):
                errors.append("moonlight.codec must be hevc or h264")
            if m.fps not in MOONLIGHT_FPS:
                errors.append("moonlight.fps must be 30, 60 or 120")
            if m.mode in ("native", "both") and m.bitrate_mbps not in MOONLIGHT_BITRATE_PRESETS:
                errors.append("moonlight.bitrate_mbps must be 5, 10, 20 or 50 for the native system")
            if not (1 <= int(m.bitrate_mbps) <= 150):
                errors.append("moonlight.bitrate_mbps must be between 1 and 150")
            if not m.app.strip() or "\n" in m.app or '"' in m.app:
                errors.append("moonlight.app must be a single line without double quotes")
        s = self.systems
        known_core = {c[0] for c in CORE_SYSTEMS}
        known_opt = {o[0] for o in OPTIONAL_SYSTEMS}
        for c in s.core:
            if c in ("megadrive", "megacd", "genesis"):
                continue
            if c not in known_core:
                errors.append(f"unknown core system '{c}'")
        for o in s.optional:
            if o not in known_opt:
                errors.append(f"unknown optional system '{o}'")
        for h in s.hidden:
            if not re.match(r"^[a-z0-9_-]+$", h):
                errors.append(f"hidden system '{h}' is not a valid system id")
        # Genesis is mandatory: strip any attempt to list it as core/optional,
        # the renderer always writes it from MANDATORY_SYSTEMS.
        s.core = [c for c in s.core if c not in ("megadrive", "megacd", "genesis")]
        if "megadrive" in s.hidden or "megacd" in s.hidden:
            errors.append("megadrive / megacd are mandatory and cannot be hidden")
        st = self.syncthing
        if st.enabled and st.host_device_id and not SYNCTHING_ID_RE.match(st.host_device_id.strip().upper()):
            errors.append("syncthing.host_device_id must look like XXXXXXX-XXXXXXX-... (8 groups of 7)")
        n = self.network
        if n.wifi and not n.wifi_ssid:
            errors.append("network.wifi_ssid is required when Wi-Fi is on")
        if n.wifi_ssid and ("\n" in n.wifi_ssid or len(n.wifi_ssid) > 32):
            errors.append("network.wifi_ssid must be one line, at most 32 characters")
        for i, mt in enumerate(n.mounts):
            if mt.kind not in ("smb", "nfs"):
                errors.append(f"mount {i + 1}: kind must be smb or nfs")
            if mt.kind == "smb" and not re.match(r"^//[^/\s]+/\S+$", mt.remote):
                errors.append(f"mount {i + 1}: SMB remote must look like //server/share")
            if mt.kind == "nfs" and not re.match(r"^[^:\s]+:/\S*$", mt.remote):
                errors.append(f"mount {i + 1}: NFS remote must look like server:/export/path")
            if not mt.mountpoint.startswith("/userdata/") or ".." in mt.mountpoint or " " in mt.mountpoint:
                errors.append(f"mount {i + 1}: mountpoint must be an absolute path under /userdata without spaces")
            if "|" in (mt.remote + mt.mountpoint + mt.options + mt.username):
                errors.append(f"mount {i + 1}: '|' is not allowed")
        q = self.qol
        if q.retroachievements and not q.retroachievements_user:
            errors.append("qol.retroachievements_user is required when RetroAchievements is on")
        if not re.match(r"^[A-Za-z0-9_.-]+$", q.shaderset):
            errors.append("qol.shaderset contains invalid characters")
        a = self.access
        if a.final_ssh not in ("keep", "password", "disable"):
            errors.append("access.final_ssh must be keep, password or disable")
        if a.ssh_host and not HOST_RE.match(a.ssh_host):
            errors.append("access.ssh_host must be an IP address or hostname")
        return errors


@dataclass
class Secrets:
    """Asked at runtime, never written to profile.yaml."""
    wifi_psk: str = ""
    retroachievements_password: str = ""
    tailscale_authkey: str = ""
    smb_passwords: dict[int, str] = field(default_factory=dict)
    root_password: str = ""
    ssh_password: str = "linux"    # login used by the SSH executor

    def all_values(self) -> list[str]:
        vals = [self.wifi_psk, self.retroachievements_password, self.tailscale_authkey,
                self.root_password, *self.smb_passwords.values()]
        return [v for v in vals if v]
