"""Read Linux device state without detaching a host driver or granting bus access."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

_SYS = Path("/sys")
_PROC = Path("/proc")


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    problem: str = ""
    _nodes: tuple[str, ...] = ()
    _devices: tuple[str, ...] = ()


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return ""


def _character(node: str) -> bool:
    return Path(node).is_char_device()


def _storage_problem(usb: Path) -> str:
    # Include partitions and any LUKS, LVM or RAID users of those partitions.
    try:
        usb = usb.resolve()
        disks = (p.resolve() for p in (_SYS / "class/block").iterdir())
        disk_paths = [p for p in disks if p.is_relative_to(usb)]
        if not disk_paths:
            return ""
        mounts = (_PROC / "self/mountinfo").read_text(errors="replace").splitlines()
        mounted = {line.split()[2] for line in mounts}
        swaps = (_PROC / "swaps").read_text(errors="replace").splitlines()[1:]
        active = {Path(line.split()[0]).name for line in swaps}
        # Btrfs mountinfo can report a synthetic device number.
        btrfs = {p.resolve() for p in (_SYS / "fs/btrfs").glob("*/devices/*")}
        for disk in disk_paths:
            if (
                disk.joinpath("dev").read_text().strip() in mounted
                or disk.name in active
                or disk in btrfs
                or any((disk / "holders").iterdir())
            ):
                return "This drive is in use. Unmount it in Linux first."
    except OSError:
        return "Could not verify whether this drive is in use."
    return ""


def usb_devices() -> list[Device]:
    devices = []
    for path in sorted((_SYS / "bus/usb/devices").glob("*-*")):
        if not re.fullmatch(r"[0-9]+-[0-9.]+", path.name):
            continue  # Skip root hubs and individual interfaces.
        if _read(path / "bDeviceClass") in ("", "09"):
            continue
        vendor, product = _read(path / "idVendor"), _read(path / "idProduct")
        if not re.fullmatch("[0-9a-f]{4}:[0-9a-f]{4}", f"{vendor}:{product}"):
            continue
        try:
            bus, address = int(_read(path / "busnum")), int(_read(path / "devnum"))
        except ValueError:
            continue  # Hot-unplug during discovery.
        if not (1 <= bus <= 255 and 1 <= address <= 127):
            continue
        node = f"/dev/bus/usb/{bus:03}/{address:03}"
        serial = _read(path / "serial")
        # Without a serial, consent expires on device renumbering or reboot.
        identity = serial or f"{_read(_PROC / 'sys/kernel/random/boot_id')}:{address}"
        token = hashlib.sha256(identity.encode()).hexdigest()[:16]
        key = f"{path.name}:{vendor}:{product}:{token}"
        # Device descriptors are untrusted, including when used as Qt labels.
        product_name = _read(path / "product")
        name = "".join(c for c in product_name if c.isprintable() and c not in "<>")[:80]
        name = name.strip() or "USB device"
        label = f"{name} ({vendor}:{product}, port {path.name})"
        problem = _storage_problem(path) if _character(node) else "USB device unavailable."
        devices.append(Device(key, label, problem, (node,), (f"usb-host,hostdevice={node}",)))
    return devices


def _gpu(path: Path) -> Device:
    device = _read(path / "device").removeprefix("0x")
    label = f"NVIDIA {device} ({path.name})"
    slot = path.name.rsplit(".", 1)[0]
    functions = sorted(path.parent.glob(f"{slot}.[0-7]"))
    names = {p.name for p in functions}
    groups = set()
    options = ["pcie-root-port,id=lsw-gpu,bus=pcie.0,chassis=1"]
    if _read(path / "boot_vga") == "1":
        return Device(path.name, label, "Keep the boot display available to Plasma.")
    for function in functions:
        if _read(function / "vendor") != "0x10de" or (function / "driver").resolve().name != "vfio-pci":
            return Device(path.name, label, "Reserve every GPU function for vfio-pci first.")
        group = (function / "iommu_group").resolve()
        if not re.fullmatch("[0-9]+", group.name):
            return Device(path.name, label, "Enable IOMMU in firmware and Linux first.")
        members = {p.name for p in (group / "devices").glob("*")}
        if function.name not in members or not members <= names:
            return Device(path.name, label, "The IOMMU group includes other devices.")
        groups.add(group.name)
        number = function.name[-1]
        option = f"vfio-pci,host={function.name},bus=lsw-gpu,addr=0.{number}"
        if number == "0" and len(functions) > 1:
            option += ",multifunction=on"
        options.append(option)
    nodes = ("/dev/vfio/vfio", *(f"/dev/vfio/{n}" for n in sorted(groups)))
    if path.name not in names or not all(map(_character, nodes)):
        return Device(path.name, label, "VFIO device nodes unavailable.")
    return Device(path.name, label, "", nodes, tuple(options))


def nvidia_gpus() -> list[Device]:
    return [
        _gpu(path)
        for path in sorted((_SYS / "bus/pci/devices").glob("*.0"))
        if re.fullmatch("[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f][.]0", path.name)
        and _read(path / "vendor") == "0x10de"
        and _read(path / "class").startswith("0x03")
    ]


def passthrough(usb: list[str], gpu: str) -> tuple[list[str], list[str]]:
    """Rebuild every argument from live sysfs, never from saved user input."""
    if not isinstance(usb, list) or not all(isinstance(i, str) for i in usb):
        raise ValueError("Invalid USB selection.")
    # The pinned image provides seven xHCI ports and uses one for its tablet.
    if len(set(usb)) != len(usb) or len(usb) > 6:
        raise ValueError("Select up to six different USB devices.")
    nodes, args = [], []
    for keys, discover in [(usb, usb_devices), ([gpu] if gpu else [], nvidia_gpus)]:
        if not keys:
            continue
        available = {d.id: d for d in discover()}
        for key in keys:
            if not isinstance(key, str) or key not in available:
                raise ValueError("A selected device changed or disconnected. Select it again.")
            device = available[key]
            if device.problem:
                raise ValueError(f"{device.name} — {device.problem}")
            nodes.extend(device._nodes)
            for option in device._devices:
                args.extend(["-device", option])
    return nodes, args
