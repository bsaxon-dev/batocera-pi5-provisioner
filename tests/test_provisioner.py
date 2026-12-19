"""Unit tests for the renderers, plus an end-to-end run of provision.sh in a fake Pi root.

Run: python -m pytest -q
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from provisioner.model import Mount, Profile, Secrets
from provisioner.render import boot, bundle
from provisioner.targets import boot_partition

HERE = Path(__file__).parent
FIX = HERE / "fixtures"
REPO = HERE.parent


def default_profile() -> Profile:
    return Profile.from_dict(yaml.safe_load((REPO / "profiles" / "default.yaml").read_text()))


def full_profile() -> tuple[Profile, Secrets]:
    p = default_profile()
    p.display.fan_curve = "quiet"
    p.moonlight.enabled = True
    p.moonlight.host = "192.168.1.20"
    p.moonlight.mode = "both"
    p.syncthing.enabled = True
    p.syncthing.host_device_id = "-".join(["ABCDEFG"] * 8)
    p.network.wifi = True
    p.network.wifi_ssid = "Home Net"
    p.network.tailscale = True
    p.network.mounts = [Mount("smb", "//nas/roms", "/userdata/roms/nas", "arcade", ""),
                        Mount("nfs", "nas:/vol/bios", "/userdata/bios/nas", "", "")]
    p.qol.retroachievements = True
    p.qol.retroachievements_user = "player1"
    s = Secrets(wifi_psk="s3cret-psk", retroachievements_password="pa$$#;x",
                tailscale_authkey="tskey-auth-XYZ", smb_passwords={1: "smbpw"})
    assert p.validate() == []
    return p, s


# ----------------------------------------------------------------- model
def test_default_profile_is_valid():
    assert default_profile().validate() == []


def test_genesis_is_always_written_even_if_removed():
    p = default_profile()
    p.systems.core = []
    p.systems.optional = []
    keys = dict(bundle.conf_keys(p))
    assert keys["megadrive.emulator"] == "libretro"
    assert keys["megadrive.core"] == "genesisplusgx"
    assert keys["megacd.core"] == "genesisplusgx"


def test_genesis_cannot_be_hidden():
    p = default_profile()
    p.systems.hidden = ["megadrive"]
    assert any("mandatory" in e for e in p.validate())


def test_gamecube_off_by_default():
    keys = dict(bundle.conf_keys(default_profile()))
    assert "gamecube.emulator" not in keys and "wii.emulator" not in keys
    assert keys["sega32x.core"] == "picodrive"


def test_native_moonlight_needs_a_preset_bitrate():
    p = default_profile()
    p.moonlight.enabled, p.moonlight.host, p.moonlight.bitrate_mbps = True, "pc", 25
    assert any("bitrate" in e for e in p.validate())


def test_bad_values_rejected():
    p = default_profile()
    p.hostname = "bad host"
    p.network.mounts = [Mount("smb", "nas/share", "/tmp/x", "u", "")]
    errors = " ".join(p.validate())
    assert "hostname" in errors and "SMB remote" in errors and "under /userdata" in errors


# ----------------------------------------------------------------- boot renderers
def test_boot_renderers_are_idempotent():
    p = default_profile()
    p.display.fan_curve = "cool"
    for name, fn in (("config.txt", boot.render_config_txt), ("cmdline.txt", boot.render_cmdline),
                     ("batocera-boot.conf", boot.render_bootconf)):
        src = (FIX / "boot" / name).read_text()
        once = fn(src, p)
        assert fn(once, p) == once, name


def test_cmdline_has_one_video_arg():
    p = default_profile()
    out = boot.render_cmdline((FIX / "boot" / "cmdline.txt").read_text() + "", p)
    out = boot.render_cmdline(out.replace("\n", " video=HDMI-A-1:1280x720@50\n"), p)
    assert out.count("video=HDMI-A-1:") == 1 and "video=HDMI-A-1:1920x1080@60D" in out
    assert out.count("\n") == 1


def test_bootconf_activates_commented_keys():
    out = boot.render_bootconf((FIX / "boot" / "batocera-boot.conf").read_text(), default_profile())
    assert "\nsplash.screen.enabled=0\n" in out and "#splash.screen.enabled" not in out
    assert out.index("es.resolution=") < out.index("### Below are copied values")


def test_fan_block_removed_for_stock():
    p = default_profile()
    p.display.fan_curve = "quiet"
    with_block = boot.render_config_txt((FIX / "boot" / "config.txt").read_text(), p)
    assert "fan_temp0=60000" in with_block
    p.display.fan_curve = "stock"
    assert boot.render_config_txt(with_block, p) == (FIX / "boot" / "config.txt").read_text()


def test_secrets_only_in_secret_files():
    p, s = full_profile()
    files = bundle.build(p, s, "ssh-ed25519 AAAA test")
    for f in files:
        for value in s.all_values():
            if value in f.content:
                assert f.secret, f"{value!r} leaked into {f.path}"


def test_moonlight_script_flags():
    p, _ = full_profile()
    script = bundle.render_moonlight_script(p)
    for flag in ("--fps 60", "--bitrate 20000", "--video-codec HEVC", "--video-decoder hardware",
                 "--display-mode fullscreen"):
        assert flag in script
    p.moonlight.codec = "h264"
    assert "--video-decoder auto" in bundle.render_moonlight_script(p)


# ----------------------------------------------------------------- Phase 1 against a fake card
def test_phase1_plan_and_apply(tmp_path):
    card = tmp_path / "card"
    shutil.copytree(FIX / "boot", card)
    p, s = full_profile()
    plan = boot_partition.build_plan(card, p, s, "")
    assert plan.show() > 0
    boot_partition.apply(plan, card, tmp_path / "backups")
    assert (card / "postshare.sh").read_text().startswith("#!/bin/bash")
    assert (card / "provision" / "files" / "secrets.env").exists()
    assert "Passphrase = s3cret-psk" in (card / "network-connman.config").read_text()
    # second plan: nothing left to change
    assert sum(c.changed for c in boot_partition.build_plan(card, p, s, "").changes) == 0


# ----------------------------------------------------------------- provision.sh in a fake Pi root
def make_root(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    shutil.copytree(FIX / "boot", root / "boot")
    shutil.copytree(FIX / "userdata", root / "userdata")
    (root / "usr/share/batocera").mkdir(parents=True)
    (root / "usr/share/batocera/batocera.version").write_text("44 2026/11/17\n")
    (root / "proc/device-tree").mkdir(parents=True)
    (root / "proc/device-tree/model").write_bytes(b"Raspberry Pi 5 Model B Rev 1.0\0")
    return root


def write_bundle(dest: Path, p: Profile, s: Secrets) -> None:
    for f in bundle.build(p, s, "ssh-ed25519 AAAATEST user@pc"):
        path = dest / f.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f.content)
        path.chmod(0o755 if f.executable else 0o644)


def run_pi(root: Path, src: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PROV_ROOT=str(root))
    return subprocess.run(["bash", str(src / "provision.sh"), *args, "--source", str(src)],
                          env=env, capture_output=True, text=True, timeout=60)


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_pi_dry_run_apply_idempotent_rollback(tmp_path):
    root = make_root(tmp_path)
    src = tmp_path / "bundle"
    p, s = full_profile()
    write_bundle(src, p, s)
    before = snapshot(root)

    dry = run_pi(root, src, "--dry-run", "--ssh-mode")
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert snapshot(root) == before, "dry run changed files"
    assert "s3cret-psk" not in dry.stdout and "tskey-auth-XYZ" not in dry.stdout

    first = run_pi(root, src, "--apply", "--ssh-mode")
    assert first.returncode == 0, first.stdout + first.stderr
    conf = (root / "userdata/system/batocera.conf").read_text()
    assert "megadrive.core=genesisplusgx" in conf
    assert "system.hostname=pi5-arcade" in conf
    assert "global.retroachievements.password=pa\\$\\$\\#\\;x" in conf
    assert "system.services=syncthing tailscale_svc netmount_svc provisioner_once" in conf
    assert "gamecube.emulator=dolphin" not in conf
    es = (root / "userdata/system/configs/emulationstation/es_settings.cfg").read_text()
    assert '<string name="HiddenSystems" value="ps2" />' in es
    assert "video=HDMI-A-1:1920x1080@60D" in (root / "boot/cmdline.txt").read_text()
    assert "es.resolution=max-1920x1080" in (root / "boot/batocera-boot.conf").read_text()
    assert (root / "userdata/saves/.stignore").exists()
    assert (root / "userdata/roms/ports/Moonlight.sh").exists()
    cred = root / "userdata/system/provision/creds/smb1.cred"
    assert cred.read_text() == "username=arcade\npassword=smbpw\n" and oct(cred.stat().st_mode)[-3:] == "600"
    assert list(root.glob("userdata/system/batocera.conf.bak.*")), "no .bak next to batocera.conf"
    assert (root / "userdata/system/logs/provision.log").exists()

    second = run_pi(root, src, "--apply", "--ssh-mode")
    assert second.returncode == 0
    assert "0 change(s) applied" in second.stdout, second.stdout

    ts = sorted(p.name for p in (root / "userdata/system/provision/backups").iterdir())[0]
    rb = subprocess.run(["bash", str(root / "userdata/system/provision/bundle/provision.sh"), "--rollback", ts],
                        env=dict(os.environ, PROV_ROOT=str(root)), capture_output=True, text=True)
    assert rb.returncode == 0, rb.stdout + rb.stderr
    assert (root / "userdata/system/batocera.conf").read_text() == (FIX / "userdata/system/batocera.conf").read_text()
    assert (root / "boot/cmdline.txt").read_text() == (FIX / "boot/cmdline.txt").read_text()
    assert not (root / "userdata/roms/ports/Moonlight.sh").exists()


def test_first_boot_scrubs_secrets(tmp_path):
    root = make_root(tmp_path)
    src = root / "boot" / "provision"
    p, s = full_profile()
    write_bundle(src, p, s)
    (root / "boot" / "network-connman.config").write_text("Passphrase = s3cret-psk\n")
    r = run_pi(root, src, "--apply", "--first-boot")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (src / "files" / "secrets.env").exists()
    assert not (root / "boot" / "network-connman.config").exists()
    assert not (root / "userdata/system/provision/bundle/files/secrets.env").exists()
    again = run_pi(root, root / "userdata/system/provision/bundle", "--apply", "--first-boot")
    assert "already applied" in again.stdout
