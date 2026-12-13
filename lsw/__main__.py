import argparse
import sys
from pathlib import Path

from . import VERSION
from .machine import Machine, check_host


def main():
    parser = argparse.ArgumentParser(prog="lsw", description="Linux Subsystem for Windows")
    parser.add_argument("--version", action="version", version=f"LSW {VERSION}")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--open", type=Path, nargs="?", help="ask to run a local Windows EXE")
    modes.add_argument("--desktop", action="store_true", help="open the Windows desktop")
    modes.add_argument("--app", metavar="ID", help="open a Start menu application")
    modes.add_argument("--doctor", action="store_true", help="check this host without starting Windows")
    args = parser.parse_args()
    if args.doctor:
        from . import hardware

        vm = Machine()
        checks = check_host(vm.settings.runtime, vm.root)
        for name, problem in checks.items():
            print(f"{name:12} {problem or 'OK'}")
        print(f"USB         {len(hardware.usb_devices())} devices detected")
        cards = hardware.nvidia_gpus()
        if not cards:
            print("NVIDIA      No dedicated adapter detected (optional)")
        for gpu in cards:
            print(f"NVIDIA      {gpu.name}  {gpu.problem or 'Ready for VFIO'}")
        return int(any(checks.values()))

    from PySide6.QtWidgets import QApplication

    from .gui import Window, message

    app = QApplication([sys.argv[0]])
    app.setApplicationName("Linux Subsystem for Windows")
    app.setDesktopFileName("lsw")
    try:
        window = Window(Machine(), args)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        message(None, "Cannot open LSW", str(exc))
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
