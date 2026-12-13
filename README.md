# Linux Subsystem for Windows

LSW runs one Windows 11 Pro virtual machine alongside KDE Plasma on x86-64 CachyOS. The Qt manager installs Windows, opens a full desktop or individual apps, and handles EXE files from Dolphin.

**Alpha 0.01 is a development build.** Full Windows setup, RemoteApp, and physical device passthrough still need validation on CachyOS. Use a test machine and files you can replace. See the [hardware test plan](docs/validation.md) for the release criteria and remaining WinBoat gaps.

![LSW manager showing a shut-down Windows 11 Pro guest](docs/images/LSW-Manager.png)

The manager, [setup screen](docs/images/LSW-Setup.png) and [EXE confirmation](docs/images/LSW-Trust.png) were captured from the installed Qt app with simulated machine state.

## Install on CachyOS

Use a current stock Plasma session with Dolphin and XWayland, hardware virtualization enabled in firmware, at least two CPU threads, at least 8 GiB of host RAM recommended, and 64 GiB of free storage. Leave extra space for Windows updates, the download and applications. The 96 GiB default virtual disk grows as it is used. You need an internet connection and a Windows 11 Pro license.

Install the local package with your package manager or run this from the directory containing the archive.

```sh
sudo pacman -U ./lsw-0.01alpha1-2-x86_64.pkg.tar.zst
```

To build and install from a checkout instead, install `base-devel` and run `makepkg -si` as a regular user at the project root. The local PKGBUILD uses files from this checkout. No Windows image or license is bundled.

1. Open **Linux Subsystem for Windows** from the Plasma application menu. Run `lsw --doctor` for a terminal report.
2. Choose Docker for NVIDIA and USB support. If the Docker check fails, **Set up Docker** offers to enable the system service and add your account to the Docker group through polkit. This grants [root-level access](https://docs.docker.com/engine/install/linux-postinstall/) to programs running as you. Sign out of Plasma and back in after changing membership. You can also use an existing rootless Podman installation with crun and access to `/dev/kvm` for software display and RDP devices.
3. Choose resources, a shared folder and whether LSW should open EXEs by default. Review the Windows terms, then click **Install Windows**. The first startup downloads the VM runtime and Windows. The machine can restart several times.
4. Follow progress in **View log** or **Setup console**. The protected console uses the Windows account `LSW`. Show the generated password in the console dialog. Once Windows accepts RDP, LSW requests the app list. If it is still starting, wait for the Windows desktop in the console and click **Finish setup**.
5. Choose **Open desktop** or **Full screen**. In **Applications**, double-click a Windows app or add it to Plasma's menu. Opening a shortcut starts the guest if needed. Switching between the desktop and an app may reconnect the same Windows session. Save work before changing views.

## If the VM runtime download times out

LSW checks the local image store first. If the runtime is missing, it tries Docker Hub and then the [publisher’s GitHub registry](https://github.com/dockur/windows/blob/v6.05/.github/workflows/build.yml) with the same pinned digest. After upgrading LSW, reopen the manager and click **Start**. Keep your existing profile and disk.

If both registries are unavailable, transfer the trusted x86-64 runtime archive to the CachyOS machine. Check its SHA-256 against the supplied checksum before importing it. Run the following as the same desktop user who runs LSW with Docker, then click **Start**.

```sh
docker --host=unix:///var/run/docker.sock image load -i ./lsw-runtime-6.05-amd64.tar
```

To prepare the archive yourself on another machine with registry access and Docker 28 or newer, run these commands there.

```sh
image=ghcr.io/dockur/windows@sha256:0cff9eb0e7aee9953e55bc682852ca4fdca233145a58ae1ec94f0b0c01a2ed30
docker pull --platform linux/amd64 "$image"
docker image save --platform linux/amd64 -o lsw-runtime-6.05-amd64.tar "$image"
sha256sum lsw-runtime-6.05-amd64.tar
```

The archive contains the VM runtime only. Windows setup still needs access to the Windows download servers.

## Install a Windows application

Double-click a trusted, self-contained x86 or x64 EXE in Dolphin, or choose **Applications → Open EXE**. If another handler owns the association, use **Settings → Set as EXE handler**. LSW shows the file path, with SHA-256 under Details. Cancel leaves it unopened. Approval starts Windows when needed, stages only the selected EXE and verifies its digest again in Windows before launch. A matching hash checks file identity. It cannot tell you whether a program is safe.

Complete the vendor's installer, then select **Refresh** to discover newly installed applications. A program that needs adjacent data files should be installed from a complete folder in the shared directory using the full desktop. LSW never guesses silent-install switches or accepts third-party agreements.

The default `~/LSW Shared` folder appears at `\\tsclient\Linux` in Windows during an RDP connection. The browser console cannot display redirected drives on its own. The guest has read and write access to this folder. Use a dedicated directory and avoid links to sensitive data. LSW refuses to share its private state or a directory containing it. Clipboard sharing defaults on. Microphone and smart cards are opt-in.

## Graphics and USB

Install Windows first. Shut it down from **Overview**, then open **Devices**.

- **NVIDIA** requires integrated graphics driving Plasma, IOMMU enabled, and a dedicated card with every function already reserved for `vfio-pci`. LSW checks each group for unrelated devices and refuses the boot display. It never changes the bootloader, initramfs or host drivers. See the [Arch VFIO guide](https://wiki.archlinux.org/title/PCI_passthrough_via_OVMF) for the machine-specific preparation. After assigning the GPU, install its NVIDIA driver inside Windows and check Device Manager and a real workload. Seeing an RDP display alone proves nothing about acceleration.
- **USB** assigns selected device nodes exclusively for the next boot. Unmount storage first. Keep a keyboard and mouse for Plasma. The manager blocks hubs and detected active storage. Reconnect devices to the same port or rescan and save the selection again if identity changed. Clear a selection before booting without that device.
- Neither assignment is hot-plug. Stopping Windows releases USB devices. A card reserved for VFIO stays reserved.

## How it works

LSW uses [dockurr/windows 6.05](https://github.com/dockur/windows/tree/v6.05), pinned by image digest, to provision QEMU/KVM with host CPU features, Secure Boot and a virtual TPM. The Linux container manages the emulator. Windows runs on the guest disk. LSW uses user-mode networking with loopback port publishing, a password-protected console and FreeRDP 3 under XWayland. It does not request a privileged container, expose all USB buses, publish SMB or mount the host home directory as the guest filesystem.

The first boot copies a [guest helper](docs/bridge.md) to `C:\OEM`. RemoteApp requests use a private redirected drive for responses and installer transfer. No separate network command service runs in Windows. The upstream [Windows setup script](https://github.com/dockur/windows/blob/v6.05/assets/win11x64.cmd) enables unlisted RemoteApps, and [unattended setup](https://github.com/dockur/windows/blob/v6.05/assets/win11x64.xml) configures an administrator account and automatic login. Use trusted software only.

The [first-login script](lsw/oem/install.bat) requests [hardware rendering for RDP](https://learn.microsoft.com/windows/client-management/mdm/policy-csp-admx-terminalserver#ts-dx-use-full-hwgpu), re-enables UAC, removes the image's automatic Windows Update restriction and restores SMB signing. Restart Windows once after provisioning and check these settings before installing applications.

The manager stores settings, the generated Windows password, logs, app catalog and persistent disk under `$XDG_DATA_HOME/lsw` (normally `~/.local/share/lsw`). The password is stored in the owner-only profile and is available to the container engine. Keep that directory private. Shut down Windows and back it up as a unit before testing changes. Package removal leaves your data, file associations and any Docker setup changes in place. Use Plasma's File Associations settings to choose another EXE handler. Closing a viewer or the manager leaves the VM running. Use **Shut down** to stop it.

## Develop

```sh
uv venv --python 3.12
uv pip install PySide6-Essentials pytest ruff
.venv/bin/python -m pytest -q
.venv/bin/ruff check lsw tests
.venv/bin/python -m lsw --doctor
.venv/bin/python -m lsw
```

The Qt tests use the offscreen platform. VM and hardware tests use temporary state, simulated devices and a local protocol fixture. They do not download Windows or attach real hardware. The host report exits with status 1 when a required check fails.
