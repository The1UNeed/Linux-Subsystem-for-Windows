import pytest

from lsw import hardware


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{value}\n")


@pytest.fixture
def sysfs(tmp_path, monkeypatch):
    sys = tmp_path / "sys"
    proc = tmp_path / "proc"
    monkeypatch.setattr(hardware, "_SYS", sys)
    monkeypatch.setattr(hardware, "_PROC", proc)
    monkeypatch.setattr(hardware, "_character", lambda path: True)
    (sys / "class/block").mkdir(parents=True)
    write(proc / "self/mountinfo", "30 25 8:1 / / rw - ext4 /dev/sda1 rw")
    write(proc / "swaps", "Filename Type Size Used Priority")
    write(proc / "sys/kernel/random/boot_id", "boot-1")
    return sys


@pytest.fixture
def usb(sysfs):
    path = sysfs / "bus/usb/devices/2-4.1"
    for name, value in {
        "busnum": 2,
        "devnum": 8,
        "idVendor": "18d1",
        "idProduct": "4ee1",
        "product": "Camera",
        "serial": "abc",
        "bDeviceClass": "00",
    }.items():
        write(path / name, value)
    return path


def test_usb_scoped_to_one_current_device(usb):
    key = hardware.usb_devices()[0].id
    write(usb / "devnum", "10")
    assert hardware.passthrough([key], "") == (
        ["/dev/bus/usb/002/010"],
        ["-device", "usb-host,hostdevice=/dev/bus/usb/002/010"],
    )
    write(usb / "serial", "replacement")
    with pytest.raises(ValueError, match="changed"):
        hardware.passthrough([key], "")


def test_serialless_usb_renumbered_or_rebooted(usb):
    (usb / "serial").unlink()
    key = hardware.usb_devices()[0].id
    write(usb / "devnum", "9")
    with pytest.raises(ValueError):
        hardware.passthrough([key], "")
    write(usb / "devnum", "8")
    write(hardware._PROC / "sys/kernel/random/boot_id", "boot-2")
    with pytest.raises(ValueError):
        hardware.passthrough([key], "")


def test_usb_hub_or_missing_node(usb, monkeypatch):
    key = hardware.usb_devices()[0].id
    monkeypatch.setattr(hardware, "_character", lambda path: False)
    with pytest.raises(ValueError, match="unavailable"):
        hardware.passthrough([key], "")
    write(usb / "bDeviceClass", "09")
    assert hardware.usb_devices() == []


@pytest.mark.parametrize("usage", ["mount", "swap", "holder", "btrfs"])
def test_storage_rechecked_at_start(sysfs, usb, usage):
    partition = usb / "2-4.1:1.0/host1/target1/block/sdb/sdb1"
    write(partition / "dev", "8:17")
    (partition / "holders").mkdir()
    (sysfs / "class/block/sdb1").symlink_to(partition)
    (sysfs / "class/block/sda1").symlink_to(sysfs / "devices/sda1")
    selected = hardware.usb_devices()[0]
    assert not selected.problem
    if usage == "mount":
        write(
            hardware._PROC / "self/mountinfo",
            "31 25 8:17 / /mnt rw - ext4 /dev/sdb1 rw",
        )
    if usage == "swap":
        write(
            hardware._PROC / "swaps",
            "Filename Type Size Used Priority\n/dev/sdb1 partition 4096 0 -2",
        )
    if usage == "holder":
        (partition / "holders/dm-0").touch()
    if usage == "btrfs":
        devices = sysfs / "fs/btrfs/uuid/devices"
        devices.mkdir(parents=True)
        (devices / "sdb1").symlink_to(partition)
    with pytest.raises(ValueError, match="in use"):
        hardware.passthrough([selected.id], "")


@pytest.fixture
def gpu(sysfs):
    vfio = sysfs / "bus/pci/drivers/vfio-pci"
    vfio.mkdir(parents=True)
    group = sysfs / "kernel/iommu_groups/16"
    (group / "devices").mkdir(parents=True)
    for number, code in enumerate(["0x030000", "0x040300"]):
        path = sysfs / f"bus/pci/devices/0000:01:00.{number}"
        write(path / "vendor", "0x10de")
        write(path / "device", "0x2345")
        write(path / "class", code)
        write(path / "boot_vga", 0)
        (path / "driver").symlink_to(vfio)
        (path / "iommu_group").symlink_to(group)
        (group / "devices" / path.name).symlink_to(path)
    return sysfs / "bus/pci/devices/0000:01:00.0"


def test_gpu_slot_keeps_all_functions_in_one_guest_slot(gpu):
    assert len(hardware.nvidia_gpus()) == 1
    assert hardware.passthrough([], gpu.name) == (
        ["/dev/vfio/vfio", "/dev/vfio/16"],
        [
            "-device",
            "pcie-root-port,id=lsw-gpu,bus=pcie.0,chassis=1",
            "-device",
            "vfio-pci,host=0000:01:00.0,bus=lsw-gpu,addr=0.0,multifunction=on",
            "-device",
            "vfio-pci,host=0000:01:00.1,bus=lsw-gpu,addr=0.1",
        ],
    )


def test_gpu_separate_audio_group(sysfs, gpu):
    audio = gpu.with_suffix(".1")
    (audio / "iommu_group").unlink()
    (gpu / "iommu_group/devices" / audio.name).unlink()
    group = sysfs / "kernel/iommu_groups/17"
    (group / "devices").mkdir(parents=True)
    (group / "devices" / audio.name).symlink_to(audio)
    (audio / "iommu_group").symlink_to(group)
    nodes, _ = hardware.passthrough([], gpu.name)
    assert nodes == ["/dev/vfio/vfio", "/dev/vfio/16", "/dev/vfio/17"]


@pytest.mark.parametrize("unsafe", ["boot", "audio", "group", "other", "node"])
def test_gpu_fails_closed(gpu, unsafe, monkeypatch):
    selected = hardware.nvidia_gpus()[0]
    assert not selected.problem
    if unsafe == "boot":
        write(gpu / "boot_vga", "1")
    if unsafe == "audio":
        (gpu.with_suffix(".1") / "driver").unlink()
    if unsafe == "group":
        (gpu / "iommu_group").unlink()
    if unsafe == "other":
        (gpu / "iommu_group/devices/0000:00:00.1").touch()
    if unsafe == "node":
        monkeypatch.setattr(hardware, "_character", lambda path: False)
    assert hardware.nvidia_gpus()[0].problem
    with pytest.raises(ValueError):
        hardware.passthrough([], selected.id)


def test_no_device_or_untrusted_configuration(usb, gpu):
    assert hardware.passthrough([], "") == ([], [])
    key = hardware.usb_devices()[0].id
    for usb_ids, gpu_id in [
        ([key, key], ""),
        (["../../sda"], ""),
        ([], gpu.name + " -drive file=/dev/sda"),
        ([gpu.name], ""),
        ([], key),
    ]:
        with pytest.raises(ValueError):
            hardware.passthrough(usb_ids, gpu_id)
