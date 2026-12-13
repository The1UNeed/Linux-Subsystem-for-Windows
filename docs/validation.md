# Alpha 0.01 validation

The target is stock KDE Plasma and Dolphin on a physical x86-64 CachyOS host. Record the CachyOS kernel, Plasma, FreeRDP and runtime versions, CPU model and GPU driver alongside results. Start with an empty LSW profile on a separate test account. Never discard an existing guest to repeat setup.

## Before calling this a release

All rows below require a run on the target. No physical test is implied by the presence of code or passing unit tests.

| Test | Expected result |
| --- | --- |
| Install the package and launch from Plasma | The manager opens as the desktop user. Missing prerequisites give actions. No installation begins without consent. |
| Run `lsw --doctor` with and without KVM available | A missing KVM device blocks setup. On the target the report identifies both the desktop environment and device readiness. |
| Provision Windows 11 Pro with Docker | The VM boots unattended, the protected console shows Windows, and Applications fills from the guest. No USB device is passed during installation. Confirm the VM process uses KVM. |
| Shut down and restart twice | The same Windows profile, machine settings, virtual TPM and installed apps persist. No installer restarts. Check the disk and boot marker before enabling hardware. |
| Open desktop, resize and use full screen | Audio, display scale, clipboard, keyboard layout, resolution and focus work under XWayland. Check a second monitor and disabled redirection options separately. |
| Open two Start menu apps and switch views | Verify separate Plasma windows and record any session reconnection, focus or application-lifetime issues. Add and remove a Plasma launcher. |
| Double-click a benign signed EXE in Dolphin | Cancel first, then approve. Check that Windows starts only on approval and the correct installer appears. Complete installation, refresh apps and launch the new app. Also try spaces and Unicode in the filename, a renamed text file and a modified file after confirmation. |
| Share a disposable folder | Create, rename and edit a file in both directions via `\\tsclient\Linux`. Confirm other home folders and the VM profile are absent. |
| Assign an expendable USB device | A selected device appears in Windows after boot and returns to Linux on shutdown. Verify a different device remains on Linux. Check mounted storage rejection, stale identity and removal. |
| Assign a separate NVIDIA GPU | Plasma continues using integrated graphics. Verify all expected functions and the NVIDIA driver inside Windows. Exercise a 3D app and verify nonzero GPU engine usage, then shut down and boot again. |
| Rootless Podman | Repeat setup, desktop, apps and sharing on a separate account. Verify USB and PCI assignment remain unavailable. |
| Recovery | Interrupt a test download, inspect logs and retry. Test a stopped Docker daemon, busy port, missing share and missing VFIO device. Verify no unrelated container or existing disk is deleted. |

## Compatibility baseline

The comparison uses [WinBoat's documented features](https://github.com/winboat-org/winboat/tree/v0.9.2) and [release history](https://github.com/winboat-org/winboat/releases). This is a scope comparison, not certification of equivalent behavior or performance.

| Area | LSW implementation and remaining differences |
| --- | --- |
| Installation and management | Automatic Windows 11 Pro, one guest, configurable CPU, RAM and initial disk, optional auto-start, logs and protected local console. Other editions, custom images, disk migration and reset workflows remain outside this build. |
| Desktop and individual apps | FreeRDP desktop, fullscreen, RemoteApp discovery, search, Plasma shortcuts and EXE handoff. Custom app definitions, extracted icons, arbitrary FreeRDP overrides and separate per-app scaling are outstanding. |
| Integration | One selected read/write folder over RDP, clipboard, sound, microphone, display scale, multiple monitors and smart cards. Whole-home SMB mounting is intentionally excluded. Only self-contained EXEs are staged. |
| Devices and metrics | Docker USB and dedicated NVIDIA VFIO assignment at boot. CPU and memory values are container measurements and disk allocation is host-side. Live USB attachment, guest-internal telemetry and broad device compatibility remain open. |
| Distribution | Local x86-64 CachyOS package. No other distro packages, signed update feed or automatic updater. |

Before claiming an improvement over WinBoat, compare cold boot, warm app launch, idle memory, file transfer and display latency with the same Windows version, hardware, workload and VM resource allocation. Record failures as well as timing.
