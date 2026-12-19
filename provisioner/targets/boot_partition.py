"""Phase 1: write to the FAT32 BATOCERA partition of a freshly flashed card.

The volume is found by its label (BATOCERA) and must hold config.txt and
batocera-boot.conf. --boot-drive overrides the search but the same checks apply.
"""
from __future__ import annotations

import os
import platform
import shutil
import string
from datetime import datetime
from pathlib import Path

from .. import ui
from ..model import Profile, Secrets
from ..plan import FileChange, Plan
from ..render import boot, bundle

LABEL = "BATOCERA"
REQUIRED = ("config.txt", "batocera-boot.conf")
POSTSHARE_MARKER = "# provisioner-first-boot-hook"


class BootPartitionError(RuntimeError):
    pass


def _windows_volumes() -> list[tuple[Path, str]]:
    import ctypes
    found = []
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()  # type: ignore[attr-defined]
    for i, letter in enumerate(string.ascii_uppercase):
        if not bitmask & (1 << i):
            continue
        root = f"{letter}:\\"
        name = ctypes.create_unicode_buffer(261)
        fs = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
            ctypes.c_wchar_p(root), name, 261, None, None, None, fs, 261)
        if ok:
            found.append((Path(root), name.value))
    return found


def _linux_volumes() -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    by_label = Path("/dev/disk/by-label")
    label_dev = {}
    if by_label.is_dir():
        for link in by_label.iterdir():
            label_dev[os.path.realpath(link)] = link.name.replace("\\x20", " ")
    try:
        with open("/proc/mounts", encoding="utf-8") as fh:
            for line in fh:
                dev, mnt, fstype = line.split()[:3]
                if fstype in ("vfat", "msdos", "fat", "exfat", "fuseblk", "9p", "drvfs"):
                    mnt = mnt.replace("\\040", " ")
                    found.append((Path(mnt), label_dev.get(os.path.realpath(dev), "")))
    except OSError:
        pass
    return found


def candidate_volumes() -> list[tuple[Path, str]]:
    system = platform.system()
    if system == "Windows":
        return _windows_volumes()
    vols = _linux_volumes()
    if "microsoft" in platform.release().lower():   # WSL: Windows drives under /mnt/<letter>
        for letter in string.ascii_lowercase:
            p = Path(f"/mnt/{letter}")
            if p.is_dir() and (p / "batocera-boot.conf").exists():
                vols.append((p, ""))
    return vols


def is_boot_partition(path: Path) -> bool:
    return all((path / f).is_file() for f in REQUIRED)


def find(boot_drive: str | None) -> Path:
    if boot_drive:
        p = Path(boot_drive if not boot_drive.endswith(":") else boot_drive + "\\")
        if not p.is_dir():
            raise BootPartitionError(f"{boot_drive} is not a mounted volume.")
        if not is_boot_partition(p):
            raise BootPartitionError(
                f"{boot_drive} does not look like a Batocera boot partition (needs {', '.join(REQUIRED)}).")
        return p
    vols = candidate_volumes()
    matches = [p for p, label in vols if is_boot_partition(p) and (label.upper() == LABEL or not label)]
    if len(matches) == 1:
        return matches[0]
    seen = ", ".join(f"{p} ({label or 'no label'})" for p, label in vols) or "none"
    if not matches:
        raise BootPartitionError(
            "No BATOCERA boot partition found. Flash the image, reinsert the card, then retry "
            f"or pass --boot-drive. Volumes seen: {seen}")
    raise BootPartitionError(f"More than one BATOCERA partition found ({seen}); pass --boot-drive.")


def _read(p: Path) -> str | None:
    return p.read_text(encoding="utf-8", errors="surrogateescape") if p.exists() else None


def build_plan(root: Path, profile: Profile, secrets: Secrets, pubkey: str) -> Plan:
    plan = Plan(f"Phase 1: boot partition at {root}", secrets=secrets.all_values())
    for name, render in (("config.txt", boot.render_config_txt), ("cmdline.txt", boot.render_cmdline),
                         ("batocera-boot.conf", boot.render_bootconf)):
        before = _read(root / name)
        if before is None and name != "cmdline.txt":
            raise BootPartitionError(f"{root / name} is missing.")
        plan.changes.append(FileChange(str(root / name), before, render(before or "", profile)))
    if profile.network.wifi:
        plan.changes.append(FileChange(str(root / "network-connman.config"), _read(root / "network-connman.config"),
                                       boot.connman_wifi(profile.network.wifi_ssid, secrets.wifi_psk), secret=True))
    existing_hook = _read(root / "postshare.sh")
    if existing_hook is not None and POSTSHARE_MARKER not in existing_hook:
        raise BootPartitionError(
            f"{root / 'postshare.sh'} already exists and was not written by this tool. "
            "Move it away (or merge it by hand) and run again.")
    plan.changes.append(FileChange(str(root / "postshare.sh"), existing_hook, bundle.postshare_script(), executable=True))
    for bf in bundle.build(profile, secrets, pubkey):
        target = root / "provision" / bf.path
        plan.changes.append(FileChange(str(target), _read(target), bf.content, secret=bf.secret,
                                       executable=bf.executable, quiet=bf.path in ("provision.sh", "lib.sh")))
    return plan


def apply(plan: Plan, root: Path, backup_root: Path) -> Path:
    """Write the plan. Every existing file is backed up next to itself and on the host."""
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    host_backup = backup_root / f"boot-{ts}"
    for c in plan.changes:
        if not c.changed:
            continue
        path = Path(c.path)
        if c.before is not None:
            bak = path.with_name(f"{path.name}.bak.{ts}")
            shutil.copy2(path, bak)
            rel = path.relative_to(root)
            dest = host_backup / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        # FAT32 + Linux: keep LF line endings, Batocera reads these files as-is.
        with open(tmp, "w", encoding="utf-8", errors="surrogateescape", newline="\n") as fh:
            fh.write(c.after)
        os.replace(tmp, path)
        ui.ok(f"wrote {path}" + (" (secret)" if c.secret else ""))
    manifest = host_backup / "MANIFEST.txt"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text("".join(f"{c.path}|{'existed' if c.before is not None else 'new'}\n"
                                for c in plan.changes if c.changed), encoding="utf-8")
    return host_backup


def rollback(root: Path, backup_dir: Path) -> None:
    manifest = backup_dir / "MANIFEST.txt"
    if not manifest.exists():
        raise BootPartitionError(f"No MANIFEST.txt in {backup_dir}")
    for line in manifest.read_text(encoding="utf-8").splitlines():
        path_s, state = line.rsplit("|", 1)
        path = Path(path_s)
        if state == "existed":
            src = backup_dir / path.relative_to(root)
            shutil.copy2(src, path)
            ui.ok(f"restored {path}")
        elif path.exists():
            path.unlink()
            ui.ok(f"removed {path}")
    # Remove directories this run created and that are now empty.
    prov = root / "provision"
    if prov.is_dir():
        for d in sorted((p for p in prov.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            if not any(d.iterdir()):
                d.rmdir()
        if not any(prov.iterdir()):
            prov.rmdir()
