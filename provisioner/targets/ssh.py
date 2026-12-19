"""Phase 2: talk to a running Batocera Pi over SSH.

Files travel as a tar stream over the SSH channel (no SFTP needed: Batocera
uses Dropbear). Output from the Pi is streamed live.
"""
from __future__ import annotations

import io
import secrets as pysecrets
import socket
import tarfile
import time
from datetime import datetime
from pathlib import Path

from .. import ui
from ..render.bundle import BundleFile

REMOTE_BASE = "/userdata/system/provision"
LOG = "/userdata/system/logs/provision.log"


class SshError(RuntimeError):
    pass


def check_reachable(host: str, port: int = 22, attempts: int = 3) -> str:
    """Resolve and open TCP port 22, with backoff. Returns the resolved address."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        hint = (" mDNS names (.local) need Windows 11 or Bonjour; try the Pi's IP address instead."
                if host.endswith(".local") else "")
        raise SshError(f"Step 1/2 (name lookup) failed for '{host}': {exc}.{hint}") from exc
    addr = infos[0][4][0]
    delay = 2
    last: Exception | None = None
    for i in range(1, attempts + 1):
        try:
            with socket.create_connection((addr, port), timeout=5):
                return addr
        except OSError as exc:
            last = exc
            if i < attempts:
                ui.warn(f"Port {port} on {addr} not answering (attempt {i}/{attempts}); retrying in {delay}s")
                time.sleep(delay)
                delay *= 2
    raise SshError(
        f"Step 2/2 (TCP port {port}) failed for {host} ({addr}): {last}. Check the Ethernet link, "
        "that first boot has finished (the first boot resizes the card and can take a few minutes), "
        "and that SSH has not been disabled.")


class Session:
    def __init__(self, host: str, password: str = "linux", key_path: str | None = None,
                 known_hosts: Path | None = None):
        import paramiko
        self.host = host
        self.client = paramiko.SSHClient()
        self.known_hosts = known_hosts
        if known_hosts and known_hosts.exists():
            self.client.load_host_keys(str(known_hosts))
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            self.client.connect(host, username="root", password=password, key_filename=key_path,
                                timeout=10, banner_timeout=20, auth_timeout=20,
                                look_for_keys=key_path is None, allow_agent=True)
        except paramiko.BadHostKeyException as exc:
            raise SshError(
                f"The host key for {host} changed (normal after re-flashing the card). Remove the "
                f"line for {host} from {known_hosts} and run again.") from exc
        except paramiko.AuthenticationException as exc:
            raise SshError(f"Login as root@{host} was refused. Check the root password "
                           "(default 'linux') or your SSH key.") from exc
        except (OSError, paramiko.SSHException) as exc:
            raise SshError(f"SSH connection to {host} failed: {exc}") from exc
        if known_hosts:
            known_hosts.parent.mkdir(parents=True, exist_ok=True)
            self.client.save_host_keys(str(known_hosts))

    def close(self) -> None:
        self.client.close()

    # ------------------------------------------------------------------
    def run(self, command: str, stream: bool = True, pty: bool = False, stdin_bytes: bytes | None = None,
            timeout: float | None = None, mask: list[str] | None = None) -> tuple[int, str]:
        """Run a command; stream its output. Returns (exit code, output)."""
        chan = self.client.get_transport().open_session()  # type: ignore[union-attr]
        if pty:
            chan.get_pty(term="xterm", width=120)
        if timeout:
            chan.settimeout(timeout)
        chan.exec_command(command)
        if stdin_bytes is not None:
            chan.sendall(stdin_bytes)
            chan.shutdown_write()
        out: list[str] = []
        buf = ""
        try:
            while True:
                data = chan.recv(4096)
                if not data:
                    break
                text = data.decode("utf-8", errors="replace")
                out.append(text)
                if stream:
                    buf += text
                    *lines, buf = buf.split("\n")
                    for line in lines:
                        for m in mask or []:
                            line = line.replace(m, "********") if m else line
                        ui.raw(line)
        except socket.timeout:
            chan.close()
            raise SshError(f"Command timed out after {timeout}s: {command.split()[0]} ...")
        if stream and buf:
            ui.raw(buf)
        code = chan.recv_exit_status()
        return code, "".join(out)

    def upload(self, files: list[BundleFile], remote_dir: str) -> None:
        mem = io.BytesIO()
        with tarfile.open(fileobj=mem, mode="w:gz") as tar:
            for f in files:
                data = f.content.encode("utf-8")
                info = tarfile.TarInfo(f.path)
                info.size = len(data)
                info.mode = 0o600 if f.secret else (0o755 if f.executable else 0o644)
                info.mtime = int(time.time())
                tar.addfile(info, io.BytesIO(data))
        code, out = self.run(f"umask 077 && mkdir -p '{remote_dir}' && tar -xzf - -C '{remote_dir}'",
                             stream=False, stdin_bytes=mem.getvalue())
        if code != 0:
            raise SshError(f"Upload to {remote_dir} failed: {out.strip()}")

    def read(self, path: str) -> str:
        code, out = self.run(f"cat '{path}'", stream=False)
        return out if code == 0 else ""

    # ------------------------------------------------------------------
    def preflight(self) -> None:
        code, out = self.run("cat /usr/share/batocera/batocera.version; "
                             "tr -d '\\0' </proc/device-tree/model; echo", stream=False)
        if code != 0 or not out.strip():
            raise SshError("This host does not look like Batocera (/usr/share/batocera/batocera.version missing).")
        ui.info(f"Connected: {' / '.join(l for l in out.splitlines() if l.strip())}")

    def audio_devices(self) -> list[str]:
        code, out = self.run(". /etc/profile >/dev/null 2>&1; batocera-audio list", stream=False)
        return [l.strip() for l in out.splitlines() if l.strip()] if code == 0 else []

    def new_remote_dir(self) -> str:
        return f"{REMOTE_BASE}/incoming/{datetime.now().strftime('%Y%m%d-%H%M%S')}"

    def provision(self, remote_dir: str, dry_run: bool, mask: list[str]) -> int:
        mode = "--dry-run" if dry_run else "--apply"
        code, _ = self.run(f"bash '{remote_dir}/provision.sh' {mode} --source '{remote_dir}' --ssh-mode",
                           mask=mask)
        return code

    def pair_moonlight(self, host: str) -> bool:
        pin = f"{pysecrets.randbelow(10000):04d}"
        ui.header("Moonlight pairing")
        ui.info(f"Open the Sunshine/Apollo web page on {host} (PIN tab) and enter this PIN when asked: {pin}")
        ui.info("Waiting up to 3 minutes for the host to accept the PIN...")
        env = ". /etc/profile >/dev/null 2>&1;"
        try:
            code, out = self.run(f"{env} moonlight-qt pair '{host}' --pin {pin}", pty=True, timeout=200)
        except SshError as exc:
            ui.warn(str(exc))
            code, out = 1, ""
        if code != 0:
            ui.warn("moonlight-qt did not accept --pin here. Falling back to batocera-moonlight pair: "
                    "read the PIN shown on the TV and type it into Sunshine/Apollo.")
            try:
                code, out = self.run(f"{env} batocera-moonlight pair '{host}'", pty=True, timeout=200)
            except SshError as exc:
                ui.err(str(exc))
                return False
        if code != 0:
            ui.err("Pairing failed. You can retry later with: batocera-moonlight pair " + host)
            return False
        ui.ok("Paired. Fetching the host's app list.")
        self.run(f"{env} batocera-moonlight sync '{host}'")
        return True

    def final_ssh_step(self, remote_dir: str, mask: list[str]) -> int:
        code, _ = self.run(f"bash '{remote_dir}/provision.sh' --final-ssh --source '{remote_dir}' --ssh-mode",
                           mask=mask)
        return code

    def cleanup(self, remote_dir: str) -> None:
        self.run(f"rm -rf '{remote_dir}'", stream=False)

    def reboot(self) -> None:
        try:
            self.run("(sleep 2; reboot) >/dev/null 2>&1 &", stream=False, timeout=10)
        except Exception:  # connection drop is expected
            pass

    def rollback(self, timestamp: str) -> int:
        code, _ = self.run(f"bash {REMOTE_BASE}/bundle/provision.sh --rollback '{timestamp}'")
        return code

    def list_backups(self) -> list[str]:
        code, out = self.run(f"ls -1 {REMOTE_BASE}/backups 2>/dev/null", stream=False)
        return out.split() if code == 0 else []
