import hashlib
import io
import json
import os
import re
import struct
import subprocess
from pathlib import Path

import pytest

from lsw import bridge

PASSWORD = "s3cret pass"
CALC, EDGE = "0123456789abcdef", "fedcba9876543210"


def pe(machine: int = 0x8664, flags: int = 0x0022, payload: bytes = b"payload") -> bytes:
    """A minimal PE image: DOS stub pointing at a COFF header."""
    dos = b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0x80)
    coff = struct.pack("<4sHHIIIHH", b"PE\0\0", machine, 1, 0, 0, 0, 0xF0, flags)
    return dos.ljust(0x80, b"\0") + coff + payload


class FreeRDP:
    """Stands in for ``subprocess.Popen`` and plays the Windows guest.

    *guest* is called as ``guest(exchange, verb, token, argument)`` once the
    arguments have been piped in, and returns the answer to leave behind.
    """

    def __init__(self, guest=None, status=None, output=b""):
        self.guest, self.status, self.output = guest, status, output
        self.argv = self.kwargs = self.arguments = None
        self.spawned = 0
        self.terminated = False

    def __call__(self, argv, **kwargs):
        self.spawned += 1
        self.argv, self.kwargs = argv, kwargs
        os.write(kwargs["stdout"], self.output)
        return _Process(self)

    @property
    def request(self) -> list[str]:
        """The words after ``-File <script>`` of the RemoteApp command line."""
        (app,) = [a for a in self.arguments if a.startswith("/app:")]
        return app.split(" -File ")[1].split(" ")[1:]

    @property
    def exchange(self) -> Path:
        (drive,) = [a for a in self.arguments if a.startswith("/drive:LSW,")]
        return Path(drive.removeprefix("/drive:LSW,"))


class _Process:
    def __init__(self, freerdp: FreeRDP):
        self.freerdp = freerdp
        self.stdin = _Stdin(freerdp)
        self.returncode = freerdp.status

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("xfreerdp3", timeout)
        return self.returncode

    def terminate(self):
        self.freerdp.terminated = True


class _Stdin(io.BytesIO):
    def __init__(self, freerdp: FreeRDP):
        super().__init__()
        self.freerdp = freerdp

    def close(self):
        freerdp = self.freerdp
        freerdp.arguments = self.getvalue().decode().splitlines()
        super().close()
        if freerdp.guest and any(a.startswith("/app:") for a in freerdp.arguments):
            verb, token, *argument = freerdp.request
            answer = freerdp.guest(freerdp.exchange, verb, token, "".join(argument))
            if answer is not None:
                (freerdp.exchange / f"{token}.json").write_text(json.dumps(answer))


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(bridge, "_POLL", 0.001)
    monkeypatch.setattr(bridge, "_GRACE", 0.001)


@pytest.fixture
def session(tmp_path):
    (tmp_path / "share").mkdir()
    return bridge.Session(
        root=tmp_path / "state",
        share=tmp_path / "share",
        port=3390,
        password=PASSWORD,
        smartcard=False,
        microphone=False,
        clipboard=True,
        scale=140,
        multimon=False,
    )


@pytest.fixture
def freerdp(monkeypatch):
    def install(**kwargs) -> FreeRDP:
        fake = FreeRDP(**kwargs)
        monkeypatch.setattr(bridge.subprocess, "Popen", fake)
        return fake

    return install


def ok(*_):
    return {"ok": True}


def with_catalog(session, apps):
    session.root.mkdir(exist_ok=True)
    (session.root / "apps.json").write_text(json.dumps(apps))


# --- inspect_exe -----------------------------------------------------------


def test_inspect_exe_returns_sha256_of_a_program(tmp_path):
    exe = tmp_path / "setup.exe"
    exe.write_bytes(pe())
    assert bridge.inspect_exe(exe) == hashlib.sha256(pe()).hexdigest()
    exe.write_bytes(pe(machine=0x014C))  # 32-bit programs run on x64 Windows too
    assert bridge.inspect_exe(exe) == hashlib.sha256(pe(machine=0x014C)).hexdigest()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "not a Windows program"),
        (b"#!/bin/sh\necho hi\n", "not a Windows program"),
        (b"MZ" + b"\0" * 10, "not a Windows program"),
        (pe()[:0x84], "not a Windows program"),  # header cut short
        (b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0xFFFFFF00), "not a Windows program"),
        (pe(machine=0xAA64), "not built for x86 or x64"),
        (pe(flags=0x2022), "library"),
        (pe(flags=0x0020), "library"),
    ],
)
def test_inspect_exe_rejects_everything_else(tmp_path, content, message):
    exe = tmp_path / "file.exe"
    exe.write_bytes(content)
    with pytest.raises(RuntimeError, match=message):
        bridge.inspect_exe(exe)


def test_inspect_exe_rejects_non_files(tmp_path):
    os.mkfifo(tmp_path / "pipe.exe")
    with pytest.raises(RuntimeError, match="not a regular file"):
        bridge.inspect_exe(tmp_path / "pipe.exe")  # and does not block on it
    with pytest.raises(FileNotFoundError):
        bridge.inspect_exe(tmp_path / "missing.exe")


# --- how FreeRDP is started ------------------------------------------------


def test_desktop_keeps_secrets_out_of_argv_and_detaches(session, freerdp, tmp_path):
    fake = freerdp()
    session.desktop()
    assert fake.argv == ["xfreerdp3", "/args-from:stdin"]
    assert fake.kwargs["start_new_session"] is True
    assert "shell" not in fake.kwargs
    assert fake.arguments == [
        "/v:127.0.0.1:3390",
        "/u:LSW",
        f"/p:{PASSWORD}",
        "/cert:tofu",
        f"/drive:Linux,{tmp_path.resolve() / 'share'}",
        f"/drive:LSW,{tmp_path.resolve() / 'state' / 'exchange'}",
        "/scale:140",
        "/wm-class:lsw-windows",
        "/sound",
        "+clipboard",
        "/t:Windows",
        "/dynamic-resolution",
    ]
    assert PASSWORD not in repr(session)
    assert (session.root / "exchange").stat().st_mode & 0o777 == 0o700
    assert (session.root / "freerdp.log").stat().st_mode & 0o777 == 0o600


def test_settings_become_freerdp_options(session, freerdp):
    session.smartcard = session.microphone = session.multimon = True
    session.clipboard = False
    fake = freerdp()
    session.desktop(fullscreen=True)
    assert {"/smartcard", "/microphone", "/multimon", "-clipboard", "/f"} <= set(fake.arguments)
    assert "+clipboard" not in fake.arguments
    assert "/dynamic-resolution" not in fake.arguments


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"scale": 125}, ValueError),
        ({"port": 0}, ValueError),
        ({"port": 70000}, ValueError),
        ({"password": ""}, ValueError),
        ({"password": "two\n/app:program:evil.exe"}, ValueError),
        ({"share": Path("/nonexistent/share")}, RuntimeError),
    ],
)
def test_bad_settings_never_reach_freerdp(session, freerdp, change, error):
    fake = freerdp()
    for name, value in change.items():
        setattr(session, name, value)
    with pytest.raises(error):
        session.desktop()
    assert not fake.spawned


@pytest.mark.parametrize("name", ["a,b", 'quo"te', "it's", "new\nline", "back\\slash"])
def test_share_paths_freerdp_would_misparse_are_refused(session, freerdp, tmp_path, name):
    fake = freerdp()
    session.share = tmp_path / name
    session.share.mkdir()
    with pytest.raises(RuntimeError, match="cannot be shared"):
        session.desktop()
    assert not fake.spawned


def test_desktop_reports_an_immediate_failure(session, freerdp):
    freerdp(status=131, output=b"[ERROR] first\n[ERROR] ERRCONNECT_CONNECT_FAILED\n")
    with pytest.raises(RuntimeError, match="status 131.*ERRCONNECT_CONNECT_FAILED"):
        session.desktop()


def test_missing_prerequisites_are_explained(session, monkeypatch):
    def absent(*_, **__):
        raise FileNotFoundError("xfreerdp3")

    monkeypatch.setattr(bridge.subprocess, "Popen", absent)
    with pytest.raises(RuntimeError, match="xfreerdp3 is not installed"):
        session.desktop()
    monkeypatch.delenv("DISPLAY")
    with pytest.raises(RuntimeError, match="XWayland"):
        session.desktop()


# --- scan and the catalog --------------------------------------------------


def test_scan_stores_a_validated_catalog(session, freerdp):
    apps = {EDGE: "Microsoft\u202e Edge\n", CALC: "  Calculator ", "00000000000000aa": "\t"}
    fake = freerdp(guest=lambda *_: {"ok": True, "apps": apps})
    assert session.apps() == {}
    assert session.scan() == {CALC: "Calculator", EDGE: "Microsoft Edge"}
    assert list(session.apps().items()) == [(CALC, "Calculator"), (EDGE, "Microsoft Edge")]
    assert not list((session.root / "exchange").iterdir())
    verb, token = fake.request
    assert verb == "scan" and re.fullmatch(r"[0-9a-f]{32}", token)
    (app,) = [a for a in fake.arguments if a.startswith("/app:")]
    assert app == (
        r"/app:program:C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe,"
        "cmd:-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden "
        rf"-File C:\OEM\lsw.ps1 scan {token}"
    )
    assert fake.kwargs["start_new_session"] is True
    assert not fake.terminated  # the connection may be carrying the user's apps


@pytest.mark.parametrize(
    "apps",
    [
        None,
        ["calc"],
        {"calc.exe": "Calculator"},
        {CALC.upper(): "Calculator"},
        {CALC + "\n": "Calculator"},
        {CALC: {"name": "Calculator"}},
    ],
)
def test_scan_rejects_a_malformed_catalog_and_keeps_the_old_one(session, freerdp, apps):
    with_catalog(session, {CALC: "Calculator"})
    freerdp(guest=lambda *_: {"ok": True, "apps": apps})
    with pytest.raises(RuntimeError, match="malformed app list"):
        session.scan()
    assert session.apps() == {CALC: "Calculator"}


def test_guest_errors_surface_as_one_clean_line(session, freerdp):
    freerdp(guest=lambda *_: {"ok": False, "error": "Access\r\ndenied\x1b[31m" + "!" * 999})
    with pytest.raises(RuntimeError) as failure:
        session.scan()
    message = str(failure.value)
    assert message.startswith("Windows refused: Access denied [31m!")
    assert message.isprintable() and len(message) < 330


def write_raw(content: bytes):
    def guest(exchange, _verb, token, _argument):
        (exchange / f"{token}.json").write_bytes(content)

    return guest


def link_to(target: Path):
    def guest(exchange, _verb, token, _argument):
        (exchange / f"{token}.json").symlink_to(target)

    return guest


def make_directory(exchange, _verb, token, _argument):
    (exchange / f"{token}.json").mkdir()


def test_hostile_answer_files_are_not_trusted(session, freerdp, tmp_path):
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"ok": True, "apps": {CALC: "Stolen"}}))
    for guest, error in [
        (link_to(secret), OSError),  # never followed out of the exchange folder
        (make_directory, RuntimeError),
        (write_raw(b"{not json"), RuntimeError),
        (write_raw(b"[" * 100_000), RuntimeError),
        (write_raw(b"\xff\xfe\xfd"), RuntimeError),
        (write_raw(b'"ok"'), RuntimeError),
        (write_raw(b'{"ok": true, "apps": {}}' + b" " * bridge._REPLY_LIMIT), RuntimeError),
    ]:
        freerdp(guest=guest)
        with pytest.raises(error):
            session.scan()
    assert session.apps() == {}


def test_a_truthy_ok_is_not_success(session, freerdp):
    freerdp(guest=lambda *_: {"ok": "yes", "apps": {}})
    with pytest.raises(RuntimeError, match="Windows refused"):
        session.scan()


def test_leftovers_in_the_exchange_folder_are_removed(session, freerdp):
    junk = session.root / "exchange" / "junk"
    (junk / "nested").mkdir(parents=True)
    (junk / "nested" / "file").write_text("x")
    (session.root / "exchange" / "stale.json").write_text("{}")
    freerdp(guest=lambda *_: {"ok": True, "apps": {}})
    session.scan()
    assert not list((session.root / "exchange").iterdir())


def test_exchange_folder_may_not_be_a_symlink(session, freerdp, tmp_path):
    fake = freerdp(guest=ok)
    session.root.mkdir()
    (session.root / "exchange").symlink_to(tmp_path / "share")
    with pytest.raises(RuntimeError, match="symbolic link"):
        session.scan()
    assert not fake.spawned


# --- failures of the connection itself -------------------------------------


def test_freerdp_exiting_before_the_answer_is_an_error(session, freerdp):
    freerdp(status=132, output=b"noise\n[ERROR] ERRCONNECT_LOGON_FAILURE\x00\n")
    with pytest.raises(RuntimeError, match="status 132.*ERRCONNECT_LOGON_FAILURE"):
        session.scan()


def test_an_answer_written_just_before_the_exit_still_counts(session, freerdp):
    freerdp(status=12, guest=lambda *_: {"ok": True, "apps": {CALC: "Calculator"}})
    assert session.scan() == {CALC: "Calculator"}


def test_silence_times_out_and_stops_the_connection(session, freerdp, monkeypatch):
    monkeypatch.setattr(bridge, "_TIMEOUT", 0.02)
    fake = freerdp()
    with_catalog(session, {CALC: "Calculator"})
    with pytest.raises(RuntimeError, match="did not answer"):
        session.launch(CALC)
    assert fake.terminated


# --- launch ----------------------------------------------------------------


def test_launch_sends_only_the_id(session, freerdp):
    with_catalog(session, {CALC: "Calculator"})
    fake = freerdp(guest=ok)
    session.launch(CALC)
    verb, token, app_id = fake.request
    assert (verb, app_id) == ("launch", CALC) and re.fullmatch(r"[0-9a-f]{32}", token)


@pytest.mark.parametrize(
    "app_id", ["", "calc.exe", CALC.upper(), CALC + " -x", CALC + "\n", f"{CALC},cmd:x", "../" * 5]
)
def test_launch_refuses_anything_but_a_well_formed_id(session, freerdp, app_id):
    with_catalog(session, {CALC: "Calculator"})
    fake = freerdp(guest=ok)
    with pytest.raises(ValueError, match="invalid app id"):
        session.launch(app_id)
    assert not fake.spawned


def test_launch_refuses_ids_missing_from_the_catalog(session, freerdp):
    with_catalog(session, {CALC: "Calculator"})
    fake = freerdp(guest=ok)
    with pytest.raises(RuntimeError, match="scan Windows again"):
        session.launch(EDGE)
    assert not fake.spawned


def test_launch_reports_what_windows_said(session, freerdp):
    with_catalog(session, {CALC: "Calculator"})
    freerdp(guest=lambda *_: {"ok": False, "error": "This app is no longer installed."})
    with pytest.raises(RuntimeError, match="no longer installed"):
        session.launch(CALC)


# --- install ---------------------------------------------------------------


def test_install_stages_exactly_the_approved_bytes(session, freerdp, tmp_path):
    exe = tmp_path / "My Setup, v2 & more.exe"
    exe.write_bytes(pe())
    digest = bridge.inspect_exe(exe)
    seen = {}

    def guest(exchange, verb, _token, argument):
        seen.update(verb=verb, argument=argument, staged=(exchange / f"{argument}.exe").read_bytes())
        return {"ok": True}

    fake = freerdp(guest=guest)
    session.install(exe, digest.upper())
    assert seen == {"verb": "install", "argument": digest, "staged": pe()}
    assert not list(fake.exchange.iterdir())  # the staged copy does not linger
    assert not any("Setup" in argument for argument in fake.arguments)


def test_install_refuses_a_file_that_changed_after_approval(session, freerdp, tmp_path):
    exe = tmp_path / "setup.exe"
    exe.write_bytes(pe())
    digest = bridge.inspect_exe(exe)
    exe.write_bytes(pe(payload=b"something else"))
    fake = freerdp(guest=ok)
    with pytest.raises(RuntimeError, match="changed after it was approved"):
        session.install(exe, digest)
    assert not fake.spawned
    assert not list((session.root / "exchange").iterdir())


def test_install_refuses_non_programs_and_bad_digests(session, freerdp, tmp_path):
    script = tmp_path / "setup.exe"
    script.write_bytes(b"#!/bin/sh\n")
    fake = freerdp(guest=ok)
    with pytest.raises(RuntimeError, match="not a Windows program"):
        session.install(script, hashlib.sha256(b"#!/bin/sh\n").hexdigest())
    for digest in ["", "abc", "g" * 64, "0" * 63, "0" * 64 + " x"]:
        with pytest.raises(ValueError, match="SHA-256"):
            session.install(script, digest)
    assert not fake.spawned
    assert not list((session.root / "exchange").iterdir())


def test_install_reports_a_mismatch_found_in_windows(session, freerdp, tmp_path):
    exe = tmp_path / "setup.exe"
    exe.write_bytes(pe())
    fake = freerdp(guest=lambda *_: {"ok": False, "error": "does not match the approved SHA-256"})
    with pytest.raises(RuntimeError, match="does not match the approved SHA-256"):
        session.install(exe, bridge.inspect_exe(exe))
    assert not list(fake.exchange.iterdir())


def test_large_programs_get_more_time(session, freerdp, tmp_path, monkeypatch):
    monkeypatch.setattr(bridge, "_COPY_RATE", 1)
    waits = []
    real = bridge.Session._request

    def spy(self, exchange, verb, argument="", extra=0):
        waits.append(extra)
        return real(self, exchange, verb, argument, extra)

    monkeypatch.setattr(bridge.Session, "_request", spy)
    exe = tmp_path / "setup.exe"
    exe.write_bytes(pe())
    freerdp(guest=ok)
    session.install(exe, bridge.inspect_exe(exe))
    assert waits == [len(pe())]


# --- guest files -----------------------------------------------------------


def test_oem_folder_matches_what_the_host_expects():
    oem = Path(bridge.__file__).with_name("oem")
    script = (oem / "lsw.ps1").read_bytes()
    setup = (oem / "install.bat").read_bytes()
    assert script.isascii() and setup.isascii()  # PowerShell 5.1 and cmd read ANSI
    assert bridge._SCRIPT == r"C:\OEM\lsw.ps1"
    assert rb"$Drive = '\\tsclient\LSW'" in script
    for verb in (b"'scan'", b"'launch'", b"'install'"):
        assert verb in script
    for value in (b"fAllowUnlistedRemotePrograms", b"fDisabledAllowList"):
        assert value in setup
