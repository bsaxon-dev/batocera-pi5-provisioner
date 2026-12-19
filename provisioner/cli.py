"""Command line entry point.

    python provision_batocera.py                     guided wizard (default)
    python provision_batocera.py --dry-run           wizard, then preview only
    python provision_batocera.py apply-boot  --profile profile.yaml [--boot-drive E:] [--dry-run]
    python provision_batocera.py apply-ssh   --profile profile.yaml [--host 192.168.1.50] [--dry-run]
    python provision_batocera.py rollback    --host pi5-arcade.local [--timestamp 20261218-153000]
    python provision_batocera.py rollback    --boot-drive E: --backup-dir <host backup folder>
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from . import ui, wizard
from .model import TOOL_VERSION, Profile, Secrets
from .render import bundle
from .targets import boot_partition

STATE_DIR = Path.home() / ".batocera-provisioner"
EXIT_OK, EXIT_FAIL, EXIT_ABORT, EXIT_UNREACHABLE = 0, 1, 2, 3


# ---------------------------------------------------------------------------
def load_profile(path: Path) -> Profile:
    import yaml
    if not path.exists():
        return Profile()
    with open(path, encoding="utf-8") as fh:
        return Profile.from_dict(yaml.safe_load(fh))


def save_profile(p: Profile, path: Path) -> None:
    import yaml
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("# Pi 5 provisioner profile. Secrets are never stored here.\n")
        yaml.safe_dump(p.to_dict(), fh, sort_keys=False)
    ui.ok(f"Saved answers to {path}")


def check(p: Profile) -> None:
    problems = p.validate()
    if problems:
        for prob in problems:
            ui.err(prob)
        raise SystemExit(EXIT_FAIL)


def pubkey_for(p: Profile) -> str:
    if not p.access.install_ssh_key:
        return ""
    _path, key = wizard.find_pubkey(p.access.ssh_pubkey_path)
    return key


# ---------------------------------------------------------------------------
def do_boot(p: Profile, secrets: Secrets, boot_drive: str | None, dry_run: bool) -> int:
    try:
        root = boot_partition.find(boot_drive)
        ui.ok(f"Found Batocera boot partition at {root}")
        plan = boot_partition.build_plan(root, p, secrets, pubkey_for(p))
    except boot_partition.BootPartitionError as exc:
        ui.err(str(exc))
        return EXIT_UNREACHABLE
    if plan.show() == 0:
        ui.ok("Nothing to do: the card already matches this profile.")
        return EXIT_OK
    if dry_run:
        ui.info("Dry run: nothing was written.")
        return EXIT_OK
    if not ui.ask_bool(f"Write these changes to {root}", True):
        return EXIT_ABORT
    backup = boot_partition.apply(plan, root, STATE_DIR / "backups")
    ui.ok(f"Card ready. Host-side backup: {backup}")
    ui.info("Next: eject the card safely, put it in the Pi 5, connect Ethernet and power on.")
    ui.info("First boot resizes the card, then runs the provisioner (log: /userdata/system/logs/provision.log).")
    ui.info(f"Afterwards, run: python provision_batocera.py apply-ssh --profile <profile> --host {p.ssh_target}")
    return EXIT_OK


def do_ssh(p: Profile, secrets: Secrets, host: str, dry_run: bool) -> int:
    from .targets import ssh
    mask = secrets.all_values()
    try:
        addr = ssh.check_reachable(host)
        ui.ok(f"{host} answers on port 22 ({addr})")
        try:
            sess = ssh.Session(host, password=secrets.ssh_password, known_hosts=STATE_DIR / "known_hosts")
        except ssh.SshError as exc:
            if "refused" not in str(exc):
                raise
            ui.warn(str(exc))
            secrets.ssh_password = ui.ask_secret("Current root password")
            sess = ssh.Session(host, password=secrets.ssh_password, known_hosts=STATE_DIR / "known_hosts")
    except ssh.SshError as exc:
        ui.err(str(exc))
        return EXIT_UNREACHABLE
    try:
        sess.preflight()
        files = bundle.build(p, secrets, pubkey_for(p))
        if dry_run:
            remote = f"/tmp/provision-dryrun-{datetime.now():%Y%m%d-%H%M%S}"
            sess.upload(files, remote)
            ui.header(f"Dry run on {host} (diffs against the live files)")
            code = sess.provision(remote, dry_run=True, mask=mask)
            sess.cleanup(remote)
            ui.info("Dry run: nothing on the Pi was changed.")
            return EXIT_OK if code == 0 else EXIT_FAIL
        remote = sess.new_remote_dir()
        sess.upload(files, remote)
        ui.header(f"Applying on {host}")
        code = sess.provision(remote, dry_run=False, mask=mask)
        if code != 0:
            sess.cleanup(remote)   # removes the uploaded secrets too
            ui.err("Provisioning stopped on the Pi. Earlier steps were backed up; to undo them run:")
            ui.info(f"  python provision_batocera.py rollback --host {host}")
            return EXIT_FAIL
        if p.moonlight.enabled and p.moonlight.pair_during_ssh:
            sess.pair_moonlight(p.moonlight.host)
        log_dir = Path("logs")
        log_dir.mkdir(exist_ok=True)
        local_log = log_dir / f"provision-{p.hostname}-{datetime.now():%Y%m%d-%H%M%S}.log"
        local_log.write_text(sess.read(ssh.LOG), encoding="utf-8")
        ui.ok(f"Copied the Pi's log to {local_log}")
        if p.access.final_ssh != "keep":
            ui.header("Final step: SSH access")
            if p.access.final_ssh == "disable" and not ui.ask_bool(
                    "Turn SSH off now? This tool cannot reach the Pi again until you turn it back on", True):
                ui.skip("SSH left on")
            elif sess.final_ssh_step(remote, mask) != 0:
                ui.warn("The SSH step reported a problem; see the output above.")
        sess.cleanup(remote)
        if ui.ask_bool("Reboot the Pi now so every change takes effect", True):
            sess.reboot()
            ui.ok("Rebooting. Give it about a minute.")
        else:
            sess.run("nohup /etc/init.d/S31emulationstation start >/dev/null 2>&1 &", stream=False)
            ui.warn("Some changes (video mode, services, SSH) only apply after a reboot.")
        return EXIT_OK
    except ssh.SshError as exc:
        ui.err(str(exc))
        return EXIT_FAIL
    finally:
        sess.close()


def do_rollback(args: argparse.Namespace) -> int:
    if args.boot_drive:
        try:
            root = boot_partition.find(args.boot_drive)
            backups = sorted((STATE_DIR / "backups").glob("boot-*"))
            target = Path(args.backup_dir) if args.backup_dir else (backups[-1] if backups else None)
            if not target:
                ui.err(f"No backups in {STATE_DIR / 'backups'}")
                return EXIT_FAIL
            ui.info(f"Restoring {root} from {target}")
            if not args.dry_run:
                boot_partition.rollback(root, target)
            return EXIT_OK
        except boot_partition.BootPartitionError as exc:
            ui.err(str(exc))
            return EXIT_FAIL
    from .targets import ssh
    host = args.host
    try:
        ssh.check_reachable(host)
        sess = ssh.Session(host, password=ui.ask_secret("Root password (Enter for 'linux')", required=False) or "linux",
                           known_hosts=STATE_DIR / "known_hosts")
    except ssh.SshError as exc:
        ui.err(str(exc))
        return EXIT_UNREACHABLE
    try:
        stamps = sess.list_backups()
        if not stamps:
            ui.err("No provisioner backups on the Pi.")
            return EXIT_FAIL
        ts = args.timestamp or stamps[-1]
        if ts not in stamps:
            ui.err(f"No backup {ts}. Available: {', '.join(stamps)}")
            return EXIT_FAIL
        if args.dry_run:
            ui.info(f"Would restore backup {ts}: {sess.read(f'{ssh.REMOTE_BASE}/backups/{ts}/MANIFEST')}")
            return EXIT_OK
        code = sess.rollback(ts)
        if code == 0 and ui.ask_bool("Reboot the Pi now", True):
            sess.reboot()
        return EXIT_OK if code == 0 else EXIT_FAIL
    finally:
        sess.close()


# ---------------------------------------------------------------------------
def do_wizard(args: argparse.Namespace) -> int:
    ui.header(f"Batocera Raspberry Pi 5 provisioner {TOOL_VERSION}")
    profile_path = Path(args.profile)
    p = load_profile(profile_path)
    if profile_path.exists():
        ui.ok(f"Loaded defaults from {profile_path}")
    target = ui.ask_choice("What do you want to set up", [
        ("card", "A freshly flashed SD card (before first boot)"),
        ("ssh", "A Pi that is already running Batocera (over SSH)"),
        ("plan", "Nothing yet: just save a profile")], "card")
    host = args.host or ""
    if target == "ssh":
        host = ui.ask("Pi hostname or IP", host or p.ssh_target, wizard._v_host)
        p.access.ssh_host = host if host != f"{p.hostname}.local" else ""

        def ssh_audio() -> list[str]:
            from .targets import ssh
            try:
                ssh.check_reachable(host, attempts=1)
                s = ssh.Session(host, known_hosts=STATE_DIR / "known_hosts")
                try:
                    return s.audio_devices()
                finally:
                    s.close()
            except Exception:
                return []
    p = wizard.run(p, ssh_audio if target == "ssh" else None)
    check(p)
    save_profile(p, profile_path)
    if target == "plan":
        return EXIT_OK
    secrets = wizard.collect_secrets(p)
    if target == "card":
        return do_boot(p, secrets, args.boot_drive, args.dry_run)
    return do_ssh(p, secrets, host or p.ssh_target, args.dry_run)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="provision_batocera.py",
                                 description="Pre-provision Batocera (v44+) for Raspberry Pi 5.")
    ap.add_argument("--version", action="version", version=TOOL_VERSION)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--profile", default="profile.yaml", help="profile file (default: profile.yaml)")
    common.add_argument("--dry-run", action="store_true", help="show every change, write nothing")
    common.add_argument("--yes", action="store_true", help="accept all defaults (secrets still prompt)")
    common.add_argument("--no-color", action="store_true")
    common.add_argument("--boot-drive", help="BATOCERA partition, e.g. E: or /media/me/BATOCERA")
    common.add_argument("--host", help="Pi hostname or IP for SSH")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("wizard", parents=[common], help="guided setup (default)")
    sub.add_parser("apply-boot", parents=[common], help="Phase 1: write a profile to a flashed card")
    sub.add_parser("apply-ssh", parents=[common], help="Phase 2: apply a profile to a running Pi")
    rb = sub.add_parser("rollback", parents=[common], help="restore a backup")
    rb.add_argument("--timestamp", help="backup to restore on the Pi (default: newest)")
    rb.add_argument("--backup-dir", help="host backup folder for --boot-drive rollback (default: newest)")
    return ap


COMMANDS = ("wizard", "apply-boot", "apply-ssh", "rollback")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not any(a in COMMANDS for a in argv) and not any(a in ("-h", "--help", "--version") for a in argv):
        argv.insert(0, "wizard")
    args = build_parser().parse_args(argv)
    ui.ASSUME_YES = args.yes
    if args.no_color:
        ui.set_no_color()
    try:
        if args.cmd in (None, "wizard"):
            return do_wizard(args)
        if args.cmd == "rollback":
            if not (args.host or args.boot_drive):
                ui.err("rollback needs --host or --boot-drive")
                return EXIT_FAIL
            return do_rollback(args)
        p = load_profile(Path(args.profile))
        if not Path(args.profile).exists():
            ui.err(f"{args.profile} not found. Run the wizard first, or pass --profile.")
            return EXIT_FAIL
        check(p)
        secrets = wizard.collect_secrets(p)
        if args.cmd == "apply-boot":
            return do_boot(p, secrets, args.boot_drive, args.dry_run)
        return do_ssh(p, secrets, args.host or p.ssh_target, args.dry_run)
    except KeyboardInterrupt:
        ui.warn("Stopped by user.")
        return EXIT_ABORT


if __name__ == "__main__":
    sys.exit(main())
