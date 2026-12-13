"""The setup assistant, machine manager and Dolphin entry point."""

import re
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import VERSION, hardware
from .machine import MIME_TYPES, check_host, command, rdp_ready
from .widgets import Banner, Preferences, button, label, message, row


class Job(QThread):
    def __init__(self, parent, fn):
        super().__init__(parent)
        self.fn = fn
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.fn()
        except Exception as exc:  # noqa: BLE001 - relay worker failures to the Qt thread
            self.error = str(exc) or type(exc).__name__


def page():
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setSpacing(16)
    layout.setContentsMargins(26, 22, 26, 20)
    return widget, layout


def divider():
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setFrameShadow(QFrame.Sunken)
    return line


def associate():
    command("xdg-mime", "default", "lsw.desktop", *MIME_TYPES)
    for mime in MIME_TYPES:
        if command("xdg-mime", "query", "default", mime) != "lsw.desktop":
            raise RuntimeError("Select Linux Subsystem for Windows in Plasma's File Associations settings.")


class Window(QMainWindow):
    def __init__(self, vm, args):
        super().__init__()
        self.vm = vm
        self.args = args
        self.job = self.poller = self.pending = None
        self.state = ""
        self.first_contact = None
        self.auto_scan = True
        self.setWindowTitle("Linux Subsystem for Windows")
        self.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.svg"))))
        self.setStyleSheet("""
            QPushButton { padding: 4px 12px }
            QPushButton#primary { padding: 6px 16px }
            QPushButton#primary:enabled { color: white; background: #2068bf;
                border-radius: 4px; border: 1px solid #1458a5 }
            QPushButton#primary:hover { background: #195aa6 }
            QPushButton#primary:focus { border: 2px solid #71c6ff }
            QListWidget#nav { background: transparent; border: none; outline: none }
            QListWidget#nav::item { padding: 10px 8px; border-radius: 4px }
            QListWidget#nav::item:selected { background: palette(highlight); color: palette(highlighted-text) }
            QListWidget#nav::item:hover:!selected { background: palette(midlight) }
        """)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedSize(115, 12)
        self.statusBar().addPermanentWidget(self.progress)
        self.progress.hide()
        self.timer = QTimer(self, interval=5000)
        self.timer.timeout.connect(self.poll)
        self.first_run = not self.vm.profile.exists()
        if not self.first_run:
            self.manager()
        else:
            self.setup()

    def work(self, text, fn, done=lambda _: None):
        if self.job:
            self.statusBar().showMessage("Wait for the current action to finish.")
            return
        self.statusBar().showMessage(text)
        self.progress.show()
        self.job = Job(self, fn)
        self.job.finished.connect(lambda: self.finished(done))
        self.job.start()

    def finished(self, done):
        job, self.job = self.job, None
        job.deleteLater()
        self.progress.hide()
        self.statusBar().clearMessage()
        if job.error:
            self.pending = None
            if not self.vm.profile.exists():
                self.form.runtime.setEnabled(True)
                self.recheck.setEnabled(True)
                self.allow_setup()
            message(self, "LSW couldn’t finish this action", job.error)
        else:
            done(job.result)

    def closeEvent(self, event):
        if self.job or self.poller:
            event.ignore()
            if self.job:
                self.statusBar().showMessage("Wait for the current action before closing LSW.")
            else:
                self.timer.stop()
                self.poller.finished.connect(self.close)
        else:
            self.timer.stop()
            super().closeEvent(event)

    def setup(self):
        widget, layout = page()
        self.setCentralWidget(widget)
        self.resize(730, 616)
        layout.addWidget(Banner("Set up Windows 11 Pro", f"Linux Subsystem for Windows   /   {VERSION}"))
        layout.addWidget(
            label(
                "LSW downloads Windows and installs it in a private virtual machine. "
                "You’ll need an internet connection and a Windows license.",
                wrap=True,
            )
        )
        self.check_text = label("Checking this computer…", wrap=True)
        self.recheck = button("Check again", self.check, "view-refresh")
        self.docker = button("Set up Docker…", self.setup_docker, "security-high")
        self.docker.hide()
        checks = row(self.check_text, self.docker, self.recheck)
        checks.setStretch(0, 1)
        layout.addLayout(checks)
        layout.addWidget(divider())
        self.form = Preferences(self.vm.settings, True)
        layout.addWidget(self.form)
        layout.addStretch()
        self.default = QCheckBox("Open EXE files from Dolphin with LSW and ask before running")
        self.default.setChecked(True)
        layout.addWidget(self.default)
        self.consent = QCheckBox("I accept the Microsoft license terms for Windows 11 Pro")
        layout.addLayout(
            row(
                self.consent,
                None,
                button(
                    "Read terms", lambda: QDesktopServices.openUrl(QUrl("https://www.microsoft.com/useterms"))
                ),
            )
        )
        if self.args.open:
            layout.addWidget(label("After setup, LSW will ask before opening your EXE.", wrap=True))
        self.install = button("Install Windows", self.install_windows, "download", primary=True)
        layout.addLayout(row(None, button("Cancel", self.close), self.install))
        self.consent.toggled.connect(self.allow_setup)
        self.form.runtime.currentTextChanged.connect(self.check)
        self.check()

    def check(self):
        if self.job:
            return
        self.ready = False
        self.allow_setup()
        self.recheck.setEnabled(False)
        self.docker.hide()
        self.form.runtime.setEnabled(False)
        self.check_text.setText("Checking this computer…")
        runtime = self.form.runtime.currentText().lower()
        self.work("Checking requirements…", lambda: check_host(runtime, self.vm.root), self.checked)

    def checked(self, checks):
        self.form.runtime.setEnabled(True)
        self.recheck.setEnabled(True)
        problems = [value for value in checks.values() if value]
        self.ready = not problems
        self.docker.setVisible(bool(checks.get("Docker")) and not checks.get("CachyOS"))
        self.check_text.setText("\n".join(problems) or "This computer is ready for Windows.")
        self.allow_setup()

    def setup_docker(self):
        if not message(
            self,
            "Enable Docker for this account?",
            "This starts Docker at boot and adds your account to the docker group. "
            "That gives every application running as you root-level access to this computer. "
            "Plasma will ask for administrator authorization.",
            "Enable Docker",
        ):
            return

        def enabled(_):
            message(
                self, "Docker is enabled", "Sign out of Plasma and sign back in to use your new permissions."
            )
            self.check()

        self.work(
            "Configuring Docker…",
            lambda: command(
                "/usr/bin/pkexec", "--disable-internal-agent", "/usr/lib/lsw/enable-docker", timeout=180
            ),
            enabled,
        )

    def allow_setup(self):
        self.install.setEnabled(self.ready and self.consent.isChecked())

    def install_windows(self):
        settings = self.form.values()
        use_default = self.default.isChecked()
        self.install.setEnabled(False)

        def prepare():
            self.vm.save(settings)
            if use_default:
                try:
                    associate()
                except (OSError, RuntimeError) as exc:
                    return str(exc)

        def configured(warning):
            if warning:
                message(self, "Couldn’t set the Dolphin file association", warning)
            self.manager()
            self.start()

        self.work("Preparing Windows storage…", prepare, configured)

    def manager(self):
        self.resize(914, 626)
        widget = QWidget()
        self.setCentralWidget(widget)
        nav = QListWidget()
        nav.setObjectName("nav")
        nav.setFixedWidth(173)
        nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.stack = QStackedWidget()
        for name, icon, build in (
            ("Overview", "computer", self.overview),
            ("Applications", "applications-all", self.applications),
            ("Devices", "drive-removable-media", self.devices),
            ("Settings", "configure", self.preferences),
        ):
            nav.addItem(QListWidgetItem(QIcon.fromTheme(icon), name))
            self.stack.addWidget(build())
        nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        nav.setCurrentRow(0)
        side = QVBoxLayout()
        side.setContentsMargins(10, 20, 2, 8)
        icon = label()
        icon.setPixmap(self.windowIcon().pixmap(35, 35))
        side.addLayout(row(icon, label("LSW", 6), None))
        side.addSpacing(12)
        side.addWidget(nav)
        side.addWidget(label(VERSION))
        container = row()
        container.addLayout(side)
        container.addWidget(self.stack, 1)
        widget.setLayout(container)
        self.timer.start()
        self.update_state("unknown", "")
        self.refresh_apps()
        if not self.first_run:
            QTimer.singleShot(0, self.initial_action)

    def initial_action(self):
        if self.args.open:
            self.open_exe(self.args.open)
        elif self.args.desktop:
            self.request("Opening Windows…", lambda s: s.desktop())
        elif self.args.app:
            self.request("Opening application…", lambda s: s.launch(self.args.app))
        elif self.vm.settings.auto_start:
            self.start()
        else:
            self.poll()

    def overview(self):
        widget, layout = page()
        self.banner = Banner("Windows 11 Pro", "Checking the virtual machine…")
        layout.addWidget(self.banner)
        self.desktop = button(
            "Open desktop",
            self.open_desktop,
            "video-display",
            primary=True,
        )
        self.full = button(
            "Full screen",
            lambda: self.open_desktop(True),
            "view-fullscreen",
        )
        self.power = button("Start", self.power_clicked, "system-shutdown")
        layout.addLayout(row(self.desktop, self.full, None, self.power))
        self.hint = label(wrap=True)
        layout.addWidget(self.hint)
        layout.addWidget(divider())
        self.capacity = label()
        self.live = label()
        layout.addWidget(label("Resources", 2))
        layout.addWidget(self.capacity)
        layout.addWidget(self.live)
        layout.addWidget(divider())
        layout.addLayout(
            row(label("Shared folder", 2), None, button("Open in Dolphin", self.browse_share, "folder-open"))
        )
        self.folder = label(wrap=True)
        self.folder.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.folder)
        layout.addStretch()
        self.console = button("Setup console", self.show_console, "utilities-terminal")
        self.discover = button("Finish setup", self.scan)
        layout.addLayout(
            row(self.console, button("View log", self.show_log, "text-x-log"), None, self.discover)
        )
        return widget

    def applications(self):
        widget, layout = page()
        layout.addLayout(
            row(
                label("Applications", 7),
                None,
                button("Refresh", self.scan, "view-refresh"),
                button("Open EXE…", self.open_exe, "document-open", primary=True),
            )
        )
        layout.addWidget(label("Double-click a Windows app to open it in its own Plasma window.", wrap=True))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search Windows apps")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_apps)
        layout.addWidget(self.search)
        self.apps = QListWidget()
        self.apps.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.apps.itemActivated.connect(self.launch)
        layout.addWidget(self.apps)
        self.app_count = label(wrap=True)
        self.pin_button = button("Add to Plasma menu", self.pin, "list-add")
        self.apps.currentItemChanged.connect(self.update_pin)
        layout.addLayout(
            row(
                self.app_count,
                None,
                self.pin_button,
                button("Open", lambda: self.launch(self.apps.currentItem()), "media-playback-start"),
            )
        )
        return widget

    def refresh_apps(self):
        self.apps.clear()
        if self.vm.installed:
            try:
                entries = self.vm.session().apps()
            except (OSError, ValueError, RuntimeError) as exc:
                self.app_count.setText(str(exc))
                return
            for key, title in sorted(entries.items(), key=lambda item: item[1].lower()):
                item = QListWidgetItem(QIcon.fromTheme("application-x-executable"), title)
                item.setData(Qt.UserRole, key)
                self.apps.addItem(item)
        self.filter_apps()

    def filter_apps(self):
        text = self.search.text().casefold()
        count = 0
        for i in range(self.apps.count()):
            item = self.apps.item(i)
            item.setHidden(text not in item.text().casefold())
            count += not item.isHidden()
        self.app_count.setText(
            f"{count} applications" if self.apps.count() else "Refresh to find Windows apps."
        )
        self.update_pin()

    def launch(self, item):
        if item and not item.isHidden():
            key = item.data(Qt.UserRole)
            self.request("Opening application…", lambda s: s.launch(key))

    def shortcut(self):
        item = self.apps.currentItem()
        if not item or item.isHidden():
            return None
        key = item.data(Qt.UserRole)
        if not re.fullmatch("[0-9a-f]{16}", key):
            return None
        return self.vm.root.parent / "applications" / f"lsw-{key}.desktop"

    def update_pin(self):
        path = self.shortcut()
        self.pin_button.setEnabled(bool(path))
        self.pin_button.setText("Remove from Plasma menu" if path and path.exists() else "Add to Plasma menu")

    def pin(self):
        path = self.shortcut()
        if not path:
            return
        item = self.apps.currentItem()
        key = item.data(Qt.UserRole)
        title = " ".join(item.text().replace("\\", " ").split())
        try:
            if path.exists():
                path.unlink()
            else:
                path.parent.mkdir(exist_ok=True)
                with path.open("x", encoding="utf-8") as file:
                    file.write(
                        f"[Desktop Entry]\nType=Application\nName={title} (LSW)\n"
                        f"Icon=lsw\nExec=lsw --app {key}\nCategories=Utility;\n"
                    )
            self.update_pin()
            self.statusBar().showMessage("Updated the Plasma application menu.", 6000)
        except OSError as exc:
            message(self, "Couldn’t update the launcher", str(exc))

    def preferences(self):
        widget, layout = page()
        layout.addWidget(label("Settings", 7))
        layout.addWidget(label("Shut down Windows before changing its configuration.", wrap=True))
        self.prefs = Preferences(self.vm.settings, False)
        layout.addWidget(self.prefs)
        layout.addWidget(divider())
        layout.addLayout(
            row(
                label("Ask before opening each EXE in Windows.", wrap=True),
                None,
                button(
                    "Set as EXE handler",
                    lambda: self.work(
                        "Setting the EXE handler…",
                        associate,
                        lambda _: self.statusBar().showMessage("Dolphin will use LSW for EXE files."),
                    ),
                ),
            )
        )
        layout.addStretch()
        self.save_prefs = button("Save settings", lambda: self.save(self.prefs.values()), primary=True)
        layout.addLayout(row(None, self.save_prefs))
        return widget

    def devices(self):
        widget, layout = page()
        layout.addLayout(row(label("Devices", 7), None, button("Rescan", self.rescan, "view-refresh")))
        self.device_note = label(wrap=True)
        layout.addWidget(self.device_note)
        layout.addWidget(label("NVIDIA graphics", 2))
        self.gpu = QComboBox()
        layout.addWidget(self.gpu)
        self.gpu_note = label(wrap=True)
        layout.addWidget(self.gpu_note)
        layout.addWidget(divider())
        layout.addWidget(label("USB passthrough", 2))
        layout.addWidget(label("Selected devices disconnect from Linux while Windows uses them.", wrap=True))
        self.usb = QListWidget()
        layout.addWidget(self.usb)
        self.save_devices = button("Save devices", self.assign, primary=True)
        layout.addLayout(row(None, self.save_devices))
        self.rescan()
        return widget

    def rescan(self):
        self.gpu.clear()
        self.gpu.addItem("Virtual display only", "")
        notes = []
        for dev in hardware.nvidia_gpus():
            if dev.problem:
                notes.append(f"{dev.name} — {dev.problem}")
            else:
                self.gpu.addItem(dev.name, dev.id)
        selected = self.gpu.findData(self.vm.settings.gpu)
        self.gpu.setCurrentIndex(max(0, selected))
        if selected < 0:
            notes.append("The saved GPU is unavailable. Save to clear it.")
        self.gpu_note.setText(
            "\n".join(notes) or "Use integrated graphics for Plasma. Only GPUs reserved for VFIO are listed."
        )
        self.usb.clear()
        missing = set(self.vm.settings.usb)
        for dev in hardware.usb_devices():
            item = QListWidgetItem(dev.name + (" — " + dev.problem if dev.problem else ""))
            item.setData(Qt.UserRole, dev.id)
            item.setCheckState(Qt.Checked if dev.id in missing and not dev.problem else Qt.Unchecked)
            if dev.problem:
                item.setFlags(Qt.NoItemFlags)
            else:
                missing.discard(dev.id)
            self.usb.addItem(item)
        if missing or not self.usb.count():
            note = "Save to clear unavailable devices." if missing else "No USB devices found."
            item = QListWidgetItem(note)
            item.setFlags(Qt.NoItemFlags)
            self.usb.addItem(item)

    def assign(self):
        devices = [self.usb.item(i) for i in range(self.usb.count())]
        ids = [item.data(Qt.UserRole) for item in devices if item.checkState() == Qt.Checked]
        gpu = self.gpu.currentData()
        if (ids or gpu) and not message(
            self,
            "Assign devices to Windows?",
            "Windows will have exclusive access on the next start. Keep a keyboard, mouse and display available for Plasma.",
            "Assign devices",
        ):
            return
        self.save(replace(self.vm.settings, usb=ids, gpu=gpu))

    def save(self, settings):
        def apply():
            hardware.passthrough(settings.usb, settings.gpu)
            self.vm.save(settings)

        def saved(_):
            self.prefs.settings = self.vm.settings
            self.statusBar().showMessage("Saved. Changes apply on the next start.", 6000)
            self.poll()

        self.work("Saving…", apply, saved)

    def poll(self):
        if self.poller or self.job:
            return

        def inspect():
            state = self.vm.status()
            usage = ""
            if state == "running":
                state = "ready" if rdp_ready(self.vm.port) else "booting"
                if self.vm.installed:
                    try:
                        usage = self.vm.usage()
                    except (RuntimeError, OSError):
                        usage = "Resource monitor unavailable"
            return state, usage

        self.poll_stale = False
        self.poller = Job(self, inspect)
        self.poller.finished.connect(self.polled)
        self.poller.start()

    def polled(self):
        job, self.poller = self.poller, None
        job.deleteLater()
        if self.job:
            return
        if self.poll_stale:
            self.poll()
            return
        if job.error:
            self.update_state("error", job.error)
            return
        state, usage = job.result
        self.update_state(state, usage)
        if state == "ready":
            if not self.vm.installed:
                if self.first_contact is None:
                    self.first_contact = time.monotonic()
                if self.auto_scan and time.monotonic() - self.first_contact >= 20:
                    self.scan()
            elif self.pending:
                self.dispatch()
        else:
            self.first_contact = None
            if state in ("exited", "stopped", "absent", "created"):
                self.pending = None

    def update_state(self, state, info):
        self.state = state
        ready = state == "ready"
        stopped = state in ("exited", "stopped", "created", "absent")
        running = ready or state == "booting"
        installed = self.vm.installed
        if state == "error":
            title, hint = "Unavailable", info
        elif stopped:
            title = "Shut down"
            hint = (
                "Opening a desktop or app starts Windows automatically."
                if installed
                else "Start Windows to continue setup. Check the log if it stopped unexpectedly."
            )
        elif ready and installed:
            title, hint = "Running", "Open the desktop here or choose a single window in Applications."
        elif running:
            title = "Starting Windows" if installed else "Installing Windows"
            hint = (
                "Waiting for Windows to accept a connection…"
                if installed
                else (
                    "Windows will restart several times. Open the setup console to follow progress."
                    if self.auto_scan
                    else "Check the desktop in the setup console, then choose Finish setup."
                )
            )
        else:
            title, hint = "Checking status…", ""
        self.banner.subtitle.setText(f"{title}    ·    {self.vm.settings.runtime.title()} / KVM")
        self.hint.setText(hint[:350])
        self.power.setText("Shut down" if running else "Start")
        self.power.setEnabled(running or stopped)
        for item in (self.desktop, self.full):
            item.setEnabled((ready or stopped) and installed or (ready and not self.auto_scan))
        self.discover.setVisible(not installed)
        self.discover.setEnabled(ready)
        self.console.setEnabled(running)
        self.prefs.setEnabled(stopped)
        self.save_prefs.setEnabled(stopped)
        devices = installed and stopped and self.vm.settings.runtime == "docker"
        for item in (self.save_devices, self.gpu, self.usb):
            item.setEnabled(devices)
        self.device_note.setText(
            "Finish setup and shut down Windows to change devices."
            if self.vm.settings.runtime == "docker" and not devices
            else "Changes apply on the next start."
            if devices
            else "Device passthrough requires Docker."
        )
        s = self.vm.settings
        self.live.setText(info if running else "")
        self.live.setVisible(bool(self.live.text()))
        self.capacity.setText(
            f"{s.cpus} virtual CPUs     ·     {s.ram} GiB memory     ·     {s.disk} GiB disk"
        )
        self.folder.setText(f"{s.share}\nWindows path    " + r"\\tsclient\Linux")

    def open_desktop(self, fullscreen=False):
        def connect(session):
            session.desktop(fullscreen)

        if self.vm.installed:
            self.request("Opening Windows…", connect)
        else:
            # Allow recovery if Windows accepts RDP but the guest helper failed.
            # This never marks provisioning complete or unlocks passthrough.
            self.work("Opening Windows…", lambda: self.invoke(connect))

    def power_clicked(self):
        if self.state in ("ready", "booting"):
            if message(
                self,
                "Shut down Windows?",
                "Save your work first. The VM may be forced off if Windows "
                "doesn’t respond. Interrupting setup can damage the installation.",
                "Shut down",
            ):
                self.pending = None
                self.work("Shutting down Windows…", self.vm.stop, lambda _: self.poll())
        else:
            self.start()

    def start(self):
        # A status read from before startup must not cancel a queued launch.
        self.poll_stale = True
        self.auto_scan = True
        self.work(
            "Starting Windows and downloading the VM image if needed…", self.vm.start, lambda _: self.poll()
        )

    def browse_share(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.vm.settings.share))

    def show_console(self):
        # Keep credentials out of browser history and process arguments.
        if message(
            self,
            "Open the local setup console?",
            "Sign in as LSW. The generated password is available under Show Details. Keep it private.",
            "Open console",
            details=self.vm.password,
        ):
            QDesktopServices.openUrl(QUrl(f"http://127.0.0.1:{self.vm.console_port}/"))

    def show_log(self):
        def display(log):
            view = QPlainTextEdit(self)
            view.setWindowFlag(Qt.Window)
            view.setAttribute(Qt.WA_DeleteOnClose)
            view.setWindowTitle("LSW machine log")
            view.setReadOnly(True)
            view.setPlainText(log)
            view.resize(760, 430)
            view.show()
            view.verticalScrollBar().setValue(view.verticalScrollBar().maximum())

        self.work("Reading the machine log…", self.vm.logs, display)

    def request(self, text, fn):
        if self.pending or self.job:
            return self.statusBar().showMessage("An action is already waiting for Windows.")
        self.pending = (text, fn)
        self.start()

    def invoke(self, action):
        # Multiple Dolphin launches can each open a manager. Serialise the private
        # exchange just until Windows acknowledges the request.
        with self.vm.exclusive():
            if self.vm.status() != "running":
                raise RuntimeError("Windows stopped before it could open this request.")
            return action(self.vm.session())

    def dispatch(self):
        (text, fn), self.pending = self.pending, None

        def complete(_):
            self.refresh_apps()
            self.statusBar().showMessage("Connected to Windows.", 4000)
            if self.args.app or self.args.open or self.args.desktop:
                self.close()

        self.work(text, lambda: self.invoke(fn), complete)

    def scan(self):
        if self.job:
            return
        if not self.vm.installed and self.state != "ready":
            return self.statusBar().showMessage("Start Windows and wait for setup to finish.")
        self.auto_scan = False

        def scanned(_):
            (self.vm.root / "installed").touch(mode=0o600)
            self.refresh_apps()
            self.statusBar().showMessage("Windows app list updated.", 5000)
            if self.first_run:
                self.first_run = False
                self.initial_action()
            else:
                self.poll()

        if not self.vm.installed:
            self.work("Checking the Windows connection…", lambda: self.invoke(lambda s: s.scan()), scanned)
        else:
            self.request("Finding Windows applications…", lambda s: s.scan())

    def open_exe(self, path=None):
        from .bridge import inspect_exe

        if not path:
            path, _ = QFileDialog.getOpenFileName(
                self, "Open in Windows", str(Path.home() / "Downloads"), "Windows programs (*.exe *.EXE)"
            )
            if not path:
                return
        path = Path(path).absolute()

        def confirm(digest):
            display = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in str(path))
            if message(
                self,
                "Run this file in Windows?",
                f"{display}\n\nOnly run programs you trust. This program can change Windows and your "
                f"shared files in {self.vm.settings.share}.",
                "Run in Windows",
                details=f"SHA-256\n{digest}",
            ):
                self.request("Opening the installer in Windows…", lambda s: s.install(path, digest))
            elif self.args.open:
                self.close()

        self.work("Checking the executable…", lambda: inspect_exe(path), confirm)
