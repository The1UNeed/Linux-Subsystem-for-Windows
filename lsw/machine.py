"""One private, persistent Windows guest per Linux user."""

import fcntl
import json
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import hardware

# dockurr/windows 6.05, including the pinned unattended setup and QEMU scripts.
INDEX = "0cff9eb0e7aee9953e55bc682852ca4fdca233145a58ae1ec94f0b0c01a2ed30"
IMAGE = f"docker.io/dockurr/windows@sha256:{INDEX}"
# The same release as a loaded linux/amd64 archive, classic image store, or OCI index.
LOCAL_IDS = (
    "32cc92715a6c5dc1f63142d3be11059279d64d0faa7519618a07290b3076f9f2",
    "35f527c021ffde4ed5b7706bf8927b565ab13b99579a9acbd5ea0c6464ed53b9",
    INDEX,
)
OEM = Path(__file__).resolve().with_name("oem")
LABEL = "io.lsw.owner"
GIB = 1024**3
MIME_TYPES = ("application/x-msdownload", "application/vnd.microsoft.portable-executable")


def data_dir():
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "lsw"


def total_memory():
    return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // GIB


def command(*args, timeout=12, **kwargs):
    """Use argv exclusively. Never include the process environment in errors."""
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, errors="replace", check=False, timeout=timeout, **kwargs
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"{args[0]} did not respond in {timeout} seconds.") from exc
    if result.returncode:
        raise RuntimeError(
            result.stderr.strip()[-1200:] or f"{args[0]} exited with code {result.returncode}."
        )
    return result.stdout.strip()


def engine(runtime):
    if runtime == "docker":
        return ["docker", "--host=unix:///var/run/docker.sock"]
    if runtime == "podman":
        return ["podman", "--remote=false"]
    raise ValueError("Select Docker or Podman.")


def has_guest_disk(root):
    return all((root / "storage" / file).is_file() for file in ("data.img", "windows.boot"))


def check_host(runtime, root):
    """Return actionable host requirements. Hardware passthrough is optional."""
    checks = {}
    try:
        os_id = platform.freedesktop_os_release()["ID"]
    except (OSError, KeyError):
        os_id = ""
    checks["CachyOS"] = (
        ""
        if os_id == "cachyos" and platform.machine() == "x86_64" and os.getuid() != 0
        else "Use an x86-64 CachyOS machine as a regular user."
    )
    kde = "KDE" in os.getenv("XDG_CURRENT_DESKTOP", "").upper().split(":")
    checks["Plasma"] = "" if kde and os.getenv("DISPLAY") else "Sign into Plasma with X11 or XWayland."
    kvm = Path("/dev/kvm")
    checks["KVM"] = "" if kvm.is_char_device() else "Enable Intel VT-x or AMD-V in firmware and load KVM."
    if runtime == "podman" and kvm.exists() and not os.access(kvm, os.R_OK | os.W_OK):
        checks["KVM"] = "Grant your user KVM access and sign in again."
    checks["FreeRDP"] = "" if shutil.which("xfreerdp3") else "Install freerdp with xfreerdp3."
    try:
        command(*engine(runtime), "info", timeout=8)
        checks[runtime.title()] = ""
    except (OSError, RuntimeError):
        checks[runtime.title()] = (
            "Start the Docker service and check access to its socket."
            if runtime == "docker"
            else "Install and configure rootless Podman with crun."
        )
    if not (root / "installed").exists() and not has_guest_disk(root):
        parent = next(p for p in (root, *root.parents) if p.exists())
        free = shutil.disk_usage(parent).free // GIB
        checks["Storage"] = "" if free >= 64 else f"Free at least 64 GiB for Windows. {free} GiB available."
    return checks


@dataclass
class Settings:
    cpus: int = field(default_factory=lambda: min(4, max(2, (os.cpu_count() or 2) // 2)))
    ram: int = field(default_factory=lambda: 8 if total_memory() >= 14 else 4)
    disk: int = 96
    runtime: str = "docker"
    share: str = field(default_factory=lambda: str(Path.home() / "LSW Shared"))
    usb: list[str] = field(default_factory=list)
    gpu: str = ""
    smartcard: bool = False
    microphone: bool = False
    clipboard: bool = True
    scale: int = 100
    multimon: bool = False
    auto_start: bool = False

    def validate(self, root):
        engine(self.runtime)
        if not 2 <= self.cpus <= (os.cpu_count() or 1):
            raise ValueError("Assign at least two available CPU threads.")
        if not 4 <= self.ram < total_memory():
            raise ValueError("Assign at least 4 GiB of RAM and leave memory for Plasma.")
        if not 64 <= self.disk <= 4096 or self.scale not in (100, 140, 180):
            raise ValueError("Check the disk capacity and display scale.")
        share = Path(self.share).resolve()
        if not Path(self.share).is_absolute() or any(
            c in ",\"'\\" or not c.isprintable() for c in str(share) + str(root.resolve())
        ):
            raise ValueError(
                "Choose a folder path without commas, quotes, backslashes or control characters."
            )
        state = root.resolve()
        if share.is_relative_to(state) or state.is_relative_to(share):
            raise ValueError("Keep the shared folder separate from LSW's private files.")
        if self.gpu or self.usb:
            if not (root / "installed").exists():
                raise ValueError("Finish Windows setup before connecting hardware.")
            if self.runtime != "docker":
                raise ValueError("Use Docker for hardware passthrough.")


def rdp_ready(port):
    """Require an RDP negotiation response, since Docker can accept TCP before boot."""
    request = bytes.fromhex("030000130ee000000000000100080003000000")
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5) as sock:
            sock.sendall(request)
            reply = sock.recv(19, socket.MSG_WAITALL)
            return len(reply) == 19 and reply[:2] == b"\x03\x00" and reply[5] == 0xD0 and reply[11] == 2
    except OSError:
        return False


class Machine:
    def __init__(self, root=None):
        self.root = root or data_dir()
        self.profile = self.root / "machine.json"
        self.name = f"lsw-{os.getuid()}"
        self.settings = Settings()
        self.password = ""
        self.port = 0
        self.console_port = 0
        if self.profile.exists():
            data = json.loads(self.profile.read_text())
            self.settings = Settings(**data["settings"])
            self.password = data["password"]
            self.port = data["port"]
            self.console_port = data["console_port"]

    @property
    def installed(self):
        return (self.root / "installed").exists()

    @contextmanager
    def exclusive(self):
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        with (self.root / "lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("LSW is already making a change. Try again shortly.") from None
            if self.profile.exists() and Machine(self.root).data() != self.data():
                raise RuntimeError("Another LSW window changed this machine. Reopen the manager.")
            yield

    def data(self):
        return {
            "settings": asdict(self.settings),
            "password": self.password,
            "port": self.port,
            "console_port": self.console_port,
        }

    def save(self, settings):
        with self.exclusive():
            settings.validate(self.root)
            if self.profile.exists():
                if settings.runtime != self.settings.runtime or settings.disk != self.settings.disk:
                    raise ValueError("The runtime and disk are set during installation.")
                if self.status() not in ("absent", "exited", "created", "stopped"):
                    raise RuntimeError("Shut down Windows before editing settings.")
            else:
                if (self.root / "storage").exists() and any((self.root / "storage").iterdir()):
                    raise RuntimeError(
                        "Existing Windows storage found. Restore machine.json before continuing."
                    )
                self.password = "Aa9" + secrets.token_hex(19)
                self.port = 30000 + secrets.randbelow(10000)
                self.console_port = 40000 + secrets.randbelow(9000)
            share = Path(settings.share)
            share.mkdir(mode=0o700, exist_ok=True, parents=True)
            if not os.access(share, os.R_OK | os.W_OK):
                raise ValueError(f"Cannot read and write {share}.")
            with tempfile.NamedTemporaryFile("w", dir=self.root, delete=False) as f:
                json.dump(dict(self.data(), settings=asdict(settings)), f, indent=2)
            os.replace(f.name, self.profile)
            self.settings = settings

    def run(self, *args, **kwargs):
        return command(*engine(self.settings.runtime), *args, **kwargs)

    def status(self):
        if not self.profile.exists():
            return "new"
        try:
            result = self.run(
                "container",
                "inspect",
                "--format",
                '{{.State.Status}} {{index .Config.Labels "' + LABEL + '"}}',
                self.name,
            )
        except RuntimeError as exc:
            if re.search(r"no such (object|container)|no container with name", str(exc), re.IGNORECASE):
                return "absent"
            raise
        state, _, owner = result.partition(" ")
        if owner != str(self.root.resolve()):
            raise RuntimeError(f"Container {self.name} belongs to another installation.")
        return state

    def runtime_image(self):
        local = self.run("images", "--quiet", "--no-trunc", "--all").splitlines()
        ids = {item.removeprefix("sha256:") for item in local}
        for digest in LOCAL_IDS:
            if digest in ids:
                return digest
        errors = []
        for image in (IMAGE, f"ghcr.io/dockur/windows@sha256:{INDEX}"):
            try:
                self.run("pull", image, timeout=900)
                return image
            except (RuntimeError, TimeoutError) as exc:
                errors.append(f"{image.split('/')[0]} — {str(exc)[-200:]}")
        raise RuntimeError(
            "Couldn’t download the VM runtime from Docker Hub or GitHub Container Registry. "
            "Check the container engine’s network or proxy settings, then choose Start. "
            "You can also load the runtime archive described in the README.\n\n" + "\n".join(errors)
        )

    def arguments(self):
        s = self.settings
        s.validate(self.root)
        nodes, extra = hardware.passthrough(s.usb, s.gpu)
        args = [
            "run",
            "-d",
            "--pull=never",
            "--name",
            self.name,
            "--label",
            f"{LABEL}={self.root.resolve()}",
            "--stop-timeout",
            "135",
            "--device",
            "/dev/kvm",
            "-p",
            f"127.0.0.1:{self.port}:3389/tcp",
            "-p",
            f"127.0.0.1:{self.console_port}:8006/tcp",
            "-v",
            f"{self.root / 'storage'}:/storage",
            "-v",
            f"{OEM}:/oem:ro",
            "-e",
            "PASSWORD",
        ]
        if s.runtime == "podman":
            args.extend(["--group-add", "keep-groups"])
        if s.gpu:
            args.extend(["--ulimit", "memlock=-1:-1"])
        for node in nodes:
            args.extend(["--device", node])
        env = {
            "VERSION": "11",
            "VERIFY": "Y",
            "USERNAME": "LSW",
            "PROTECT": "Y",
            "KVM": "Y",
            "CPU_MODEL": "host",
            "CPU_CORES": str(s.cpus),
            "RAM_SIZE": f"{s.ram}G",
            "DISK_SIZE": f"{s.disk}G",
            "BOOT_MODE": "windows_secure",
            "NETWORK": "user",
            "SAMBA": "N",
            "SHORTCUT": "N",
        }
        if extra:
            env["ARGUMENTS"] = " ".join(extra)
        for key, value in env.items():
            args.extend(["-e", f"{key}={value}"])
        return args

    def start(self):
        with self.exclusive():
            state = self.status()
            if state == "running":
                return
            if state not in ("absent", "exited", "created", "stopped"):
                raise RuntimeError(f"Cannot start Windows in state {state}.")
            issues = [v for v in check_host(self.settings.runtime, self.root).values() if v]
            if issues:
                raise RuntimeError("\n".join(issues))
            storage = self.root / "storage"
            if self.installed and not has_guest_disk(self.root):
                raise RuntimeError(
                    "The installed Windows disk or boot marker is missing. Restore storage before starting."
                )
            image = self.runtime_image()
            args = self.arguments()
            storage.mkdir(exist_ok=True, mode=0o700)
            if state != "absent":
                self.run("rm", self.name)
            self.run(*args, image, env=dict(os.environ, PASSWORD=self.password), timeout=900)

    def stop(self):
        with self.exclusive():
            if self.status() == "running":
                self.run("stop", "-t", "135", self.name, timeout=155)

    def logs(self):
        if self.status() in ("new", "absent"):
            return "No machine logs yet."
        result = subprocess.run(
            [*engine(self.settings.runtime), "logs", "--tail", "80", self.name],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=8,
        )
        return re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", result.stdout).replace(self.password, "••••")

    def usage(self):
        usage = self.run("stats", "--no-stream", "--format", "{{.CPUPerc}} CPU    {{.MemUsage}}", self.name)
        allocated = (self.root / "storage/data.img").stat().st_blocks * 512 / GIB
        return f"{usage.split(' / ')[0]} RAM    {allocated:.1f} GiB on disk"

    def session(self):
        from .bridge import Session

        s = self.settings
        s.validate(self.root)
        share = Path(s.share)
        if not share.is_dir():
            raise RuntimeError("The shared folder is missing. Check it in Settings.")
        return Session(
            root=self.root,
            share=share,
            port=self.port,
            password=self.password,
            smartcard=s.smartcard,
            microphone=s.microphone,
            clipboard=s.clipboard,
            scale=s.scale,
            multimon=s.multimon,
        )
