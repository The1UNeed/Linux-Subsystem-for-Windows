"""Host side of the LSW host/guest bridge.

There is no network agent in the guest.  Every request is one ``xfreerdp3``
connection that starts ``C:\\OEM\\lsw.ps1`` as a RemoteApp.  Its command line
only ever carries host-generated lowercase hex; everything else travels over a
redirected drive backed by ``<root>/exchange``, where the guest leaves a small
JSON answer that is treated as hostile input.  See ``docs/bridge.md``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import struct
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

_FREERDP = "xfreerdp3"
_POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
_SCRIPT = r"C:\OEM\lsw.ps1"
_WM_CLASS = "lsw-windows"

_APP_ID = re.compile(r"[0-9a-f]{16}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MACHINES = {0x014C, 0x8664}  # x86 and x64; the guest is x64 Windows
_EXECUTABLE, _DLL = 0x0002, 0x2000

_CHUNK = 1 << 20
_REPLY_LIMIT = 1 << 20
_POLL = 0.2  # seconds between looks at the exchange folder
_TIMEOUT = 120.0  # connect, log on, start PowerShell and answer
_COPY_RATE = 1 << 20  # slowest redirected-drive copy still tolerated, bytes/s
_GRACE = 3.0  # how long a desktop connection is watched for an early failure


def inspect_exe(path: Path) -> str:
    """Check that *path* is a Windows program and return its SHA-256 in hex.

    Show the path and this digest to the user, then hand both to
    :meth:`Session.install`, which re-reads the file and refuses any change.
    """
    return _read_exe(path)


def _read_exe(path: Path, copy: BinaryIO | None = None) -> str:
    """Hash *path* in one pass, so *copy* receives exactly the hashed bytes."""
    sha = hashlib.sha256()
    with _open_regular(path) as source:
        chunk = source.read(_CHUNK)
        _check_pe(path, chunk)
        while chunk:
            sha.update(chunk)
            if copy:
                copy.write(chunk)
            chunk = source.read(_CHUNK)
    return sha.hexdigest()


def _check_pe(path: Path, head: bytes) -> None:
    try:
        (offset,) = struct.unpack_from("<I", head, 0x3C)
        signature, machine, flags = struct.unpack_from("<4sH16xH", head, offset)
    except struct.error:
        signature = b""
    if head[:2] != b"MZ" or signature != b"PE\0\0":
        raise RuntimeError(f"{path} is not a Windows program (.exe)")
    if machine not in _MACHINES:
        raise RuntimeError(f"{path} is not built for x86 or x64 Windows")
    if not flags & _EXECUTABLE or flags & _DLL:
        raise RuntimeError(f"{path} is a library, not a program that can be run")


def _open_regular(path: Path, flags: int = 0) -> BinaryIO:
    """Open for reading without ever blocking on, or reading from, a non-file."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | flags)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise RuntimeError(f"{path} is not a regular file")
    return os.fdopen(fd, "rb")


def _clean(text: object, limit: int) -> str:
    """Flatten guest-supplied text to one bounded line of printable characters."""
    printable = "".join(c if c.isprintable() else " " for c in str(text)[: limit * 4])
    return " ".join(printable.split())[:limit]


def _catalog(raw: object) -> dict[str, str]:
    """Validate an ``{id: name}`` mapping and order it by name."""
    valid = isinstance(raw, dict) and all(
        _APP_ID.fullmatch(app_id) and isinstance(name, str) for app_id, name in raw.items()
    )
    if not valid:
        raise RuntimeError("Windows sent a malformed app list")
    apps = {app_id: name for app_id, text in raw.items() if (name := _clean(text, 100))}
    return dict(sorted(apps.items(), key=lambda app: (app[1].casefold(), app[0])))


def _read_reply(path: Path) -> dict | None:
    """Read the guest's answer; ``None`` while it has not been written yet."""
    try:
        file = _open_regular(path, os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with file:
        raw = file.read(_REPLY_LIMIT + 1)
    with contextlib.suppress(ValueError, RecursionError):
        if len(raw) <= _REPLY_LIMIT and isinstance(reply := json.loads(raw), dict):
            return reply
    raise RuntimeError("Windows sent a malformed answer")


def _drive(name: str, path: Path) -> str:
    if not path.is_dir():
        raise RuntimeError(f"{path} is not a folder")
    if any(c in ",\"'\\" or not c.isprintable() for c in str(path)):
        raise RuntimeError(
            f"{str(path)!r} cannot be shared with Windows: FreeRDP does not accept "
            "commas, quotes, backslashes or control characters in a folder path"
        )
    return f"/drive:{name},{path}"


@dataclass(kw_only=True)
class Session:
    """One Windows guest reachable over RDP on ``127.0.0.1:port`` as user LSW.

    ``root`` is private state (answers, staged programs, the app catalog and
    ``freerdp.log``); ``share`` is the user's folder, visible in Windows as
    ``\\\\tsclient\\Linux``.  Everything except :meth:`apps` blocks and belongs
    on a worker thread.  Callers run one request per guest at a time: Windows
    has a single session, and each request empties the exchange folder.
    """

    root: Path
    share: Path
    port: int
    password: str = field(repr=False)
    smartcard: bool
    microphone: bool
    clipboard: bool
    scale: int
    multimon: bool

    def desktop(self, fullscreen: bool = False) -> None:
        """Open the full Windows desktop; raise if FreeRDP fails right away."""
        window = (
            ["/f", "/floatbar:sticky:off,default:visible,show:fullscreen"]
            if fullscreen
            else ["/dynamic-resolution"]
        )
        child = self._spawn(self._exchange(), "/t:Windows", *window)
        try:
            status = child.wait(_GRACE)
        except subprocess.TimeoutExpired:
            return
        if status:
            raise RuntimeError(self._failure(status))

    def scan(self) -> dict[str, str]:
        """Refresh the catalog from the Windows Start menu and return it."""
        apps = _catalog(self._request(self._exchange(), "scan").get("apps"))
        fresh = self.root / "apps.json.new"
        fresh.write_text(json.dumps(apps, ensure_ascii=False), encoding="utf-8")
        os.replace(fresh, self.root / "apps.json")
        return apps

    def apps(self) -> dict[str, str]:
        """Return ``{app id: display name}`` from the last scan, without I/O to Windows."""
        try:
            return _catalog(json.loads((self.root / "apps.json").read_bytes()))
        except FileNotFoundError:
            return {}

    def launch(self, app_id: str) -> None:
        """Start a catalogued app as a RemoteApp; return once Windows started it."""
        if not _APP_ID.fullmatch(app_id):
            raise ValueError(f"invalid app id {app_id!r}")
        if app_id not in self.apps():
            raise RuntimeError("This app is not in the catalog; scan Windows again.")
        self._request(self._exchange(), "launch", app_id)

    def install(self, path: Path, digest: str) -> None:
        """Run the approved program in Windows; return once Windows started it.

        *digest* is what :func:`inspect_exe` returned and the user confirmed.
        The file is hashed again while it is staged, and Windows hashes its own
        copy before running it, so only the approved bytes can be executed.
        """
        digest = digest.lower()
        if not _DIGEST.fullmatch(digest):
            raise ValueError("digest must be a SHA-256 hex string")
        staged = self._exchange() / f"{digest}.exe"
        try:
            with open(staged, "xb") as copy:
                actual = _read_exe(path, copy)
                size = copy.tell()
            if actual != digest:
                raise RuntimeError(f"{path} changed after it was approved (SHA-256 is now {actual})")
            self._request(staged.parent, "install", digest, size / _COPY_RATE)
        finally:
            with contextlib.suppress(OSError):
                staged.unlink()

    def _exchange(self) -> Path:
        """Create the guest-writable folder and drop whatever is left in it."""
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        exchange = self.root.resolve() / "exchange"
        exchange.mkdir(mode=0o700, exist_ok=True)
        if exchange.is_symlink():
            raise RuntimeError(f"{exchange} must not be a symbolic link")
        with os.scandir(exchange) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.unlink(entry.path)
        return exchange

    def _arguments(self, exchange: Path) -> list[str]:
        if not 0 < self.port < 65536:
            raise ValueError(f"invalid RDP port {self.port}")
        if self.scale not in (100, 140, 180):
            raise ValueError("scale must be 100, 140 or 180")
        if not self.password or not self.password.isprintable():
            raise ValueError("the password must be non-empty and free of control characters")
        arguments = [
            f"/v:127.0.0.1:{self.port}",
            "/u:LSW",
            f"/p:{self.password}",
            "/cert:tofu",
            _drive("Linux", self.share.resolve()),
            _drive("LSW", exchange),
            f"/scale:{self.scale}",
            f"/wm-class:{_WM_CLASS}",
            "/sound",
            "+clipboard" if self.clipboard else "-clipboard",
        ]
        optional = {
            "/microphone": self.microphone,
            "/smartcard": self.smartcard,
            "/multimon": self.multimon,
        }
        return arguments + [flag for flag, enabled in optional.items() if enabled]

    def _spawn(self, exchange: Path, *extra: str) -> subprocess.Popen:
        """Start FreeRDP in its own session so it outlives the manager.

        Arguments, including the password, go through stdin: they never show
        up in ``/proc/<pid>/cmdline`` and no shell is involved.
        """
        if not os.environ.get("DISPLAY"):
            raise RuntimeError("xfreerdp3 needs XWayland, but DISPLAY is not set")
        arguments = [*self._arguments(exchange), *extra]
        log = os.open(self.root / "freerdp.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_TRUNC, 0o600)
        try:
            child = subprocess.Popen(
                [_FREERDP, "/args-from:stdin"],
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except FileNotFoundError:
            raise RuntimeError("xfreerdp3 is not installed (package: freerdp)") from None
        finally:
            os.close(log)
        with contextlib.suppress(BrokenPipeError):  # died already; reported by the caller
            child.stdin.write("\n".join(arguments).encode() + b"\n")
            child.stdin.close()
        return child

    def _request(self, exchange: Path, verb: str, argument: str = "", extra: float = 0) -> dict:
        """Run one guest request and wait ``_TIMEOUT + extra`` seconds for its answer file."""
        token = secrets.token_hex(16)
        command = (
            "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden "
            f"-File {_SCRIPT} {verb} {token} {argument}"
        ).rstrip()
        child = self._spawn(exchange, f"/app:program:{_POWERSHELL},cmd:{command}")
        answer = exchange / f"{token}.json"
        timeout = _TIMEOUT + extra
        deadline = time.monotonic() + timeout
        exited = False
        while (reply := _read_reply(answer)) is None:
            if exited:  # the answer was looked for once more after the exit
                raise RuntimeError(self._failure(child.returncode))
            if time.monotonic() > deadline:
                child.terminate()
                raise RuntimeError(
                    f"Windows did not answer within {timeout:.0f} seconds; "
                    "it may still be starting or setting up"
                )
            exited = child.poll() is not None
            if not exited:
                time.sleep(_POLL)
        with contextlib.suppress(OSError):
            answer.unlink()
        # The connection is left alone: it may now be the one showing the user's apps.
        if reply.get("ok") is not True:
            raise RuntimeError(f"Windows refused: {_clean(reply.get('error'), 300)}")
        return reply

    def _failure(self, status: int) -> str:
        try:
            with open(self.root / "freerdp.log", "rb") as log:
                log.seek(max(0, os.fstat(log.fileno()).st_size - 4096))
                lines = log.read().decode(errors="replace").splitlines()[-4:]
        except OSError:
            lines = []
        detail = _clean(" | ".join(lines), 600) or "no output"
        return f"FreeRDP exited with status {status} before Windows answered: {detail}"
