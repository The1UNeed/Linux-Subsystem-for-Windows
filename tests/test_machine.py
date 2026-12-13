import os
import socket
import stat
import threading
from dataclasses import replace
from unittest.mock import Mock

import pytest

from lsw import machine


@pytest.fixture
def vm(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    monkeypatch.setattr(machine, "total_memory", lambda: 24)
    monkeypatch.setattr(machine, "check_host", lambda *args: {"KVM": ""})
    guest = machine.Machine(tmp_path / "Private machine")
    guest.save(machine.Settings(share=str(tmp_path / "Guest files")))
    return guest


def test_private_durable_settings(vm):
    assert stat.S_IMODE(vm.profile.stat().st_mode) == 0o600
    assert stat.S_IMODE(vm.root.stat().st_mode) == 0o700
    assert machine.Machine(vm.root).data() == vm.data()
    assert vm.port != vm.console_port
    assert len(vm.password) > 30
    assert vm.password not in " ".join(vm.arguments())
    assert vm.settings.share not in " ".join(vm.arguments())
    assert all("127.0.0.1:" in arg for arg in vm.arguments() if "tcp" in arg)
    assert {"SAMBA=N", "PROTECT=Y", "VERSION=11", "KVM=Y", "CPU_MODEL=host", "/dev/kvm"} <= set(
        vm.arguments()
    )
    assert "--privileged" not in vm.arguments()


def test_reconfigure_preserves_disk_and_credentials(vm, monkeypatch):
    other = machine.Machine(vm.root)
    monkeypatch.setattr(vm, "status", lambda: "exited")
    vm.save(replace(vm.settings, ram=9, cpus=6, microphone=True))
    assert "CPU_CORES=6" in vm.arguments()
    assert "RAM_SIZE=9G" in vm.arguments()
    assert vm.password == other.password
    with pytest.raises(RuntimeError, match="Another LSW"):
        other.start()
    with pytest.raises(ValueError, match="set during installation"):
        vm.save(replace(vm.settings, disk=1024))


@pytest.mark.parametrize(
    "settings",
    [
        {"cpus": 1},
        {"cpus": 24},
        {"ram": 24},
        {"disk": 32},
        {"runtime": "wrong"},
        {"share": "/"},
        {"share": "relative"},
        {"scale": 111},
        {"usb": ["untrusted"]},
        {"gpu": "test"},
    ],
)
def test_invalid_choices(vm, settings):
    with pytest.raises(ValueError):
        vm.save(replace(vm.settings, **settings))


def test_reject_nested_state_share(vm):
    with pytest.raises(ValueError, match="private"):
        vm.save(replace(vm.settings, share=str(vm.root / "storage")))


def test_foreign_container_is_never_changed(vm):
    vm.run = Mock(return_value="exited /another/storage")
    with pytest.raises(RuntimeError, match="another installation"):
        vm.start()
    assert vm.run.call_count == 1


def test_starts_without_removing_foreign_or_running_machines(vm):
    vm.run = Mock(side_effect=[RuntimeError("Error: No such container: lsw-1000"), "", "pulled", "id"])
    vm.start()
    launched = vm.run.call_args
    assert launched.args[:2] == ("run", "-d")
    assert launched.args[-1] == machine.IMAGE
    assert launched.kwargs["env"]["PASSWORD"] == vm.password
    vm.run = Mock(return_value=f"running {vm.root.resolve()}")
    vm.start()
    assert vm.run.call_count == 1
    vm.stop()
    vm.run.assert_called_with("stop", "-t", "135", vm.name, timeout=155)


def test_registry_timeout_uses_same_digest_from_github(vm):
    vm.run = Mock(side_effect=[RuntimeError("No such container"), "", RuntimeError("i/o timeout"), "", "id"])
    vm.start()
    mirror = machine.IMAGE.replace("docker.io/dockurr", "ghcr.io/dockur")
    assert [c.args for c in vm.run.call_args_list[2:4]] == [("pull", machine.IMAGE), ("pull", mirror)]
    assert vm.run.call_args.args[-1] == mirror


def test_unreachable_registries_leave_stopped_guest_alone(vm):
    vm.run = Mock(side_effect=[f"exited {vm.root.resolve()}", "", TimeoutError(), RuntimeError("offline")])
    with pytest.raises(RuntimeError, match="Docker Hub.*GitHub"):
        vm.start()
    assert [c.args[0] for c in vm.run.call_args_list] == ["container", "images", "pull", "pull"]


def test_loaded_amd64_archive_starts_without_registry_access(vm):
    digest = "32cc92715a6c5dc1f63142d3be11059279d64d0faa7519618a07290b3076f9f2"
    vm.run = Mock(side_effect=[RuntimeError("No such container"), f"sha256:{digest}", "id"])
    vm.start()
    assert vm.run.call_args.args[-1] == digest
    assert "--pull=never" in vm.run.call_args.args


def test_device_recheck_blocks_a_damaged_install(vm):
    (vm.root / "installed").touch()
    vm.run = Mock(return_value=f"exited {vm.root.resolve()}")
    with pytest.raises(RuntimeError, match="boot marker"):
        vm.start()
    assert vm.run.call_count == 1


def test_start_with_selected_devices(vm, monkeypatch):
    (vm.root / "installed").touch()
    storage = vm.root / "storage"
    storage.mkdir()
    for name in ("data.img", "windows.boot"):
        (storage / name).touch()
    vm.run = Mock(return_value=f"exited {vm.root.resolve()}")
    vm.save(replace(vm.settings, usb=["abc"], gpu="0000:01:00.0"))
    check = Mock(
        return_value=(["/dev/vfio/15", "/dev/bus/usb/001/002"], ["-device", "vfio-pci,host=0000:01:00.0"])
    )
    monkeypatch.setattr(machine.hardware, "passthrough", check)
    vm.start()
    check.assert_called_once_with(["abc"], "0000:01:00.0")
    assert vm.run.call_args_list[-2].args == ("rm", vm.name)
    args = vm.run.call_args.args
    assert "/dev/vfio/15" in args and "memlock=-1:-1" in args
    assert "/dev/bus/usb/001/002" in args and "/dev/bus/usb" not in args
    assert "ARGUMENTS=-device vfio-pci,host=0000:01:00.0" in args


def test_no_launch_if_kvm_missing(vm, monkeypatch):
    monkeypatch.setattr(machine, "check_host", lambda *args: {"KVM": "KVM unavailable"})
    vm.run = Mock(return_value=f"exited {vm.root.resolve()}")
    with pytest.raises(RuntimeError, match="KVM unavailable"):
        vm.start()
    assert vm.run.call_count == 1


def test_resume_before_app_discovery_does_not_need_another_64_gib(tmp_path, monkeypatch):
    monkeypatch.setattr(machine, "command", Mock())
    monkeypatch.setattr(machine.shutil, "disk_usage", lambda _: Mock(free=44 * machine.GIB))
    storage = tmp_path / "storage"
    storage.mkdir()
    (storage / "data.img").touch()
    assert machine.check_host("docker", tmp_path)["Storage"]
    (storage / "windows.boot").touch()
    assert not machine.check_host("docker", tmp_path).get("Storage")


def test_podman(vm):
    vm.settings.runtime = "podman"
    assert "keep-groups" in vm.arguments()
    (vm.root / "installed").touch()
    vm.settings.usb = ["x"]
    with pytest.raises(ValueError, match="Docker"):
        vm.arguments()


@pytest.mark.parametrize(
    ("reply", "success"),
    [
        (b"Not an RDP service!", False),
        (b"", False),
        (bytes.fromhex("030000130ed000001234000200080002000000"), True),
        (bytes.fromhex("030000130ed000001234000300080002000000"), False),
    ],
)
def test_rdp_negotiation(reply, success):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(3)

        def serve():
            with server.accept()[0] as client:
                request = client.recv(19, socket.MSG_WAITALL)
                assert request[5] == 0xE0
                client.sendall(reply)

        thread = threading.Thread(target=serve)
        thread.start()
        assert machine.rdp_ready(server.getsockname()[1]) == success
        thread.join(3)
