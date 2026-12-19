# Batocera Raspberry Pi 5 provisioner

Configures an official Batocera (v44 or newer) image for the Raspberry Pi 5 from a guided console wizard. It never unpacks the read-only SquashFS. Instead it works in two phases:

1. **Phase 1, the card.** After you flash the image, the tool writes boot settings and a provisioning bundle to the FAT32 `BATOCERA` partition. Batocera runs `/boot/postshare.sh` on first boot, which applies the bundle once.
2. **Phase 2, SSH.** The tool connects to the running Pi as `root`, backs up every file it touches, applies the same bundle, pairs Moonlight and handles the final SSH choice.

Both phases use one script (`provision.sh`), so running both is safe: the second run only changes what is still different.

Every command accepts `--dry-run`, which shows each file diff and setting change and writes nothing.

## Requirements

- A host PC with Windows 11, Linux or WSL, and Python 3.10 or newer (3.12 recommended).
- `pip install -r requirements.txt` (paramiko, rich, PyYAML).
- A Raspberry Pi 5 with an official Batocera v44+ `bcm2712` image, flashed with Raspberry Pi Imager or balenaEtcher.
- Wired Ethernet is recommended (needed for SSH and Moonlight at 20 Mbps).

## Quick start

```
pip install -r requirements.txt
python provision_batocera.py
```

The wizard asks what to set up, then walks through eight sections: name, display, Moonlight, systems, Syncthing, network, controllers, SSH. Enter accepts the default shown in brackets. Answers are saved to `profile.yaml`. Secrets (Wi-Fi passphrase, RetroAchievements password, SMB passwords, Tailscale auth key, a new root password) are asked each run and never saved.

### Before first boot (Phase 1)

1. Flash the Batocera Pi 5 image (`.img` or `.img.gz`) to the SD card or SSD.
2. Unplug and replug the card. Windows shows a drive called `BATOCERA`. Ignore any offer to format another partition: that one is the ext4 `SHARE` partition, and Windows cannot read it.
3. Run `python provision_batocera.py` and choose **A freshly flashed SD card**. Add `--dry-run` first if you want to see the changes.
   - It finds the drive by its label. If it finds none or several, pass `--boot-drive E:`.
4. Eject the card, put it in the Pi, connect Ethernet and the TV, and power on.

First boot resizes the card, then runs the provisioner before EmulationStation appears. The result goes to `/userdata/system/logs/provision.log`. The hook then renames itself `postshare.sh.done` and deletes the secrets file from the card. If it fails three boots in a row, it gives up so the Pi still boots.

What Phase 1 writes to the card:

| File on BATOCERA | Change |
| --- | --- |
| `cmdline.txt` | adds `video=HDMI-A-1:1920x1080@60D` (forces HDMI on at 1080p60) |
| `batocera-boot.conf` | `splash.screen.enabled=0`, `es.resolution=max-1920x1080` |
| `config.txt` | optional fan curve between `# >>> provisioner` markers |
| `network-connman.config` | only if Wi-Fi is on; deleted after first boot |
| `postshare.sh` | the first-boot hook |
| `provision/` | the bundle: `provision.sh`, `lib.sh`, `provision.env`, `files/` |

Each existing file is first copied to `<file>.bak.<timestamp>` on the card, and to `~/.batocera-provisioner/backups/boot-<timestamp>/` on the PC.

### After first boot (Phase 2, SSH)

```
python provision_batocera.py apply-ssh --profile profile.yaml --dry-run   # preview against the live files
python provision_batocera.py apply-ssh --profile profile.yaml             # apply
```

`--host 192.168.1.50` overrides the default `pi5-arcade.local`. The default login is `root` / `linux`. If you installed your SSH key, no password is needed.

Phase 2 does the following, in order:

1. Checks the name and port 22, retrying three times.
2. Stops EmulationStation so it cannot overwrite settings.
3. Uploads the bundle and runs it.
4. Reads `batocera-resolution listModes`. If your TV offers `1920x1080.60000`, it locks that exact mode. Otherwise it keeps `max-1920x1080`.
5. Pairs Moonlight. The tool shows a 4-digit PIN: type it into the Sunshine or Apollo web page on your PC.
6. Copies the Pi's log to `logs/` on your PC.
7. Applies your final SSH choice, then offers to reboot.

## What gets configured

| Area | Setting |
| --- | --- |
| Sega Genesis / Mega Drive, Mega CD | `libretro` / `genesisplusgx`. Always written and cannot be switched off. |
| Core set (on by default) | NES `mesen`, SNES `snes9x`, GB/GBC `gambatte`, GBA `mgba`, PS1 `duckstation`, N64 `mupen64plus`/`gliden64`, Dreamcast `flycast`, PSP `ppsspp`, Arcade/Neo Geo `fbneo` |
| Optional | 32X `picodrive` (pre-ticked), PC Engine `pce_fast` (pre-ticked), DS `melonds`, Saturn `yabasanshiro`, MAME, ScummVM, Atari 2600/7800/Lynx, GameCube/Wii `dolphin` (off by default) |
| Hidden systems | `HiddenSystems` in `es_settings.cfg` (default `ps2`) |
| Display | `global.videomode`, `es.resolution`, splash off, `audio.device`, `system.cec.standby` |
| Moonlight | Batocera's own Moonlight system (`moonlight.moonlight_codec=h265`, 1080p, 60 fps, 20 Mbps preset). Optionally a `roms/ports/Moonlight.sh` entry and auto-launch at boot. |
| Syncthing | `syncthing` service, `/userdata/saves/.stignore` (save states excluded), and optionally your PC added as a device |
| Network | Wi-Fi (`wifi.*`), `tailscale_svc`, `netmount_svc` for SMB/NFS with wait-for-network |
| Quality of life | Bluetooth on/off, RetroAchievements, shader set. Hotkeys stay on Batocera's defaults. |
| SSH | your public key in `/userdata/system/.ssh/authorized_keys`, then keep / change root password / disable |

## Verify each component

- **1080p at 60 Hz.** Over SSH, run `batocera-resolution currentMode`. It should print `1920x1080.60000`, or a 1080p mode if your TV lacks 60.000 Hz. In the menu, System Settings shows the video mode. Also check `grep videomode /userdata/system/batocera.conf`.
- **Sega Genesis core lock.** Run `grep -E '^(megadrive|megacd)\.' /userdata/system/batocera.conf`. It should show `libretro` and `genesisplusgx`. In EmulationStation, start a Genesis game, open the RetroArch menu (HOTKEY + B on most pads) and check that the core reads *Genesis Plus GX*.
- **Moonlight.** The *Moonlight* system lists your PC's apps (`batocera-moonlight list`). Launch one: the stream runs at 1080p60 and HEVC. HOTKEY + START, or the host's quit shortcut, returns you to EmulationStation. Ports mode has a *Moonlight (PC streaming)* entry under Ports.
- **Syncthing web UI.** Open `http://pi5-arcade.local:8384`. With *Enforce Security* on, use `ssh -L 8384:127.0.0.1:8384 root@pi5-arcade.local` and open `http://localhost:8384`. Set a GUI password. If you gave your PC's device ID, accept the Pi on the PC; the Pi's own ID is in `provision.log`.
- **Tailscale.** Run `/userdata/system/tailscale/bin/tailscale --socket=/run/tailscale/tailscaled.sock status`. The Pi should appear in your tailnet admin page. Without an auth key, the login URL is in `/userdata/system/logs/tailscale.log`.
- **Network mounts.** Run `mount | grep -E 'cifs|nfs'` and check `/userdata/system/logs/netmount.log`.
- **Hotkeys.** Controller Settings, then your pad, then *Hotkey*. HOTKEY + START should exit a game.
- **Services.** `batocera-services list` shows `syncthing`, `tailscale_svc` and `netmount_svc` as enabled.

## Dry run, backups and rollback

- `--dry-run` works for the wizard, `apply-boot`, `apply-ssh` and `rollback`. Over SSH it uploads the bundle to `/tmp`, compares it against the live files, prints the diffs, and deletes it again. Secret values are always shown as `********`.
- On the Pi, every changed file is copied to `<file>.bak.<timestamp>`. It is also copied to `/userdata/system/provision/backups/<timestamp>/` with a `MANIFEST`.
- Undo the last Pi run: `python provision_batocera.py rollback --host pi5-arcade.local` (or add `--timestamp 20261218-153000`). On the Pi itself: `bash /userdata/system/provision/bundle/provision.sh --rollback <timestamp>`, then reboot.
- Undo Phase 1 on the card: `python provision_batocera.py rollback --boot-drive E:`, which restores the newest host-side backup. To undo it by hand, copy each `.bak.<timestamp>` file back, then delete `postshare.sh` and `provision/`.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| "No BATOCERA boot partition found" | Replug the card. Pass `--boot-drive E:` (or `/media/<you>/BATOCERA`). |
| "postshare.sh already exists" | It wasn't written by this tool. Move it aside, or merge it by hand. |
| SSH: name lookup failed | `.local` names need Windows 11 mDNS. Use the Pi's IP (Network Settings in the menu). |
| SSH: port 22 not answering | First boot can take a few minutes while it resizes. Check the Ethernet link. SSH may be disabled. |
| "host key changed" | Normal after re-flashing. Delete the Pi's line in `~/.batocera-provisioner/known_hosts`. |
| Login refused | The root password was changed. The tool asks for the current one. |
| Moonlight pairing failed | Keep the Sunshine/Apollo PIN page open and retry with `batocera-moonlight pair <pc>`. |
| Video stays at another mode | Run `apply-ssh` once the TV is on; first boot can only use the `max-1920x1080` fallback. |

## Known limits (not verifiable without a Pi 5 on v44)

- `system.ssh.enabled=0` is in Batocera's default `batocera.conf`, but I did not find the script that reads it. After choosing *disable*, confirm SSH is really off after the reboot.
- A custom root password only takes effect with `system.security.enabled=1`, so the tool turns that on. That also password-protects the network share.
- Auto-launching Moonlight uses EmulationStation's `global.bootgame.path` / `.cmd` settings.
- `netmount_svc` asks EmulationStation to reload game lists through `http://127.0.0.1:1234/reloadgames`. If that endpoint is missing, use *Update gamelists* in the menu.
- The `HDMI-A-1` connector name is assumed for the HDMI port next to USB-C (HDMI0).

## Tests

```
python -m pytest -q
```

The tests run the renderers. They also run `provision.sh` in a fake Pi root covering dry-run, apply, a second idempotent apply, rollback, and first-boot secret scrubbing. No Pi is needed.

## Layout

```
provision_batocera.py       entry point
provisioner/                wizard, model, plan/dry-run, renderers, targets (boot partition, SSH)
templates/pi/               provision.sh, lib.sh, postshare.sh  (run on the Pi)
templates/services/         tailscale_svc, netmount_svc, provisioner_once
templates/moonlight/        Moonlight.sh, gamelist entry (ports mode)
templates/syncthing/        .stignore
profiles/default.yaml       the recommended defaults
tests/                      pytest suite and fixtures
```
