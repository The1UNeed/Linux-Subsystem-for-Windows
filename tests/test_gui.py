import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from lsw import gui, machine


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def wait_for(app, predicate):
    end = time.monotonic() + 8
    while not predicate():
        assert time.monotonic() < end, "Qt action did not finish"
        app.processEvents()
        time.sleep(0.005)


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    vm = machine.Machine(tmp_path / "lsw")
    vm.settings = machine.Settings(share=str(tmp_path / "LSW Shared"), ram=4, cpus=2)
    args = SimpleNamespace(open=None, desktop=False, app=None)
    monkeypatch.setattr(machine, "total_memory", lambda: 16)
    monkeypatch.setattr(gui, "check_host", lambda *args: {"KVM": ""})
    monkeypatch.setattr(gui, "associate", Mock())
    monkeypatch.setattr(gui, "message", Mock(return_value=True))
    monkeypatch.setattr(gui, "rdp_ready", lambda port: True)
    monkeypatch.setattr(gui.hardware, "usb_devices", list)
    monkeypatch.setattr(gui.hardware, "nvidia_gpus", list)
    guest = Mock()
    guest.apps.return_value = {"0123456789abcdef": "Text editor"}
    vm.status = Mock(return_value="running")
    vm.usage = Mock(return_value="Test usage")
    vm.start = Mock()
    vm.session = Mock(return_value=guest)
    w = gui.Window(vm, args)
    w.show()
    wait_for(app, lambda: not w.job)
    yield w
    w.timer.stop()
    wait_for(app, lambda: not w.job and not w.poller)
    w.close()
    app.processEvents()


def test_setup_waits_for_confirmation_and_guest(app, window):
    w = window
    assert not w.install.isEnabled()
    w.consent.setChecked(True)
    assert w.install.isEnabled()
    w.install.click()
    wait_for(app, lambda: w.state == "ready")
    assert not w.vm.installed
    assert not w.save_devices.isEnabled()
    w.discover.click()
    wait_for(app, lambda: w.vm.installed and not w.poller)
    assert w.apps.item(0).text() == "Text editor"
    assert not w.save_devices.isEnabled()
    w.vm.status.return_value = "exited"
    w.poll()
    wait_for(app, lambda: w.save_devices.isEnabled())
    assert w.desktop.isEnabled()
    w.search.setText("missing app")
    assert w.apps.item(0).isHidden()


def test_setup_failure_cannot_enable_passthrough(app, window):
    w = window
    w.vm.session().scan.side_effect = RuntimeError("No guest response")
    w.consent.setChecked(True)
    w.install.click()
    wait_for(app, lambda: w.state == "ready")
    w.scan()
    wait_for(app, lambda: not w.job)
    assert "No guest response" in gui.message.call_args.args
    assert not w.vm.installed
    assert not w.save_devices.isEnabled()
    w.poll()
    wait_for(app, lambda: not w.poller)
    w.desktop.click()
    wait_for(app, lambda: not w.job)
    w.vm.session().desktop.assert_called_once_with(False)
    assert not w.vm.installed


def test_pending_exe_survives_setup_and_association_failure(app, window, monkeypatch, tmp_path):
    from lsw import bridge

    w = window
    w.args.open = tmp_path / "my example.exe"
    monkeypatch.setattr(bridge, "inspect_exe", lambda path: "a" * 64)
    gui.associate.side_effect = RuntimeError("No default handler")
    w.consent.setChecked(True)
    w.install.click()
    wait_for(app, lambda: w.state == "ready")
    gui.associate.assert_called_once()
    w.vm.session().install.assert_not_called()
    w.scan()
    wait_for(app, lambda: not w.job and not w.poller and not w.isVisible())
    assert gui.message.call_count == 2
    assert str(w.args.open) in gui.message.call_args.args[2]
    w.vm.session().install.assert_called_once_with(w.args.open, "a" * 64)


def test_declining_exe_does_not_start_vm(app, window, monkeypatch, tmp_path):
    from lsw import bridge

    monkeypatch.setattr(bridge, "inspect_exe", lambda path: "d" * 64)
    gui.message.return_value = False
    window.open_exe(tmp_path / "untrusted.exe")
    wait_for(app, lambda: not window.job)
    window.vm.start.assert_not_called()
    window.vm.session().install.assert_not_called()


def test_preboot_status_cannot_cancel_a_launch(app, window):
    w = window
    w.vm.save(w.vm.settings)
    (w.vm.root / "installed").touch()
    w.manager()
    w.timer.stop()
    release = threading.Event()

    def preboot_status():
        w.vm.status.side_effect = None
        release.wait(5)
        return "exited"

    w.vm.status.side_effect = preboot_status
    w.poll()
    w.open_desktop()
    wait_for(app, lambda: not w.job)
    release.set()
    wait_for(app, lambda: not w.poller and not w.job)
    w.vm.session().desktop.assert_called_once_with(False)


def test_rejected_configuration_can_be_corrected(app, window):
    w = window
    w.consent.setChecked(True)
    w.form.share.setText(str(w.vm.root))
    w.install.click()
    wait_for(app, lambda: not w.job)
    assert w.install.isEnabled()
    w.vm.start.assert_not_called()
    assert not w.vm.profile.exists()


def test_plasma_shortcut_never_interprets_guest_text(app, window):
    w = window
    w.vm.session().apps.return_value = {"0123456789abcdef": "Text editor\nExec=bad"}
    w.consent.setChecked(True)
    w.install.click()
    wait_for(app, lambda: w.state == "ready")
    w.scan()
    wait_for(app, lambda: w.vm.installed and not w.poller)
    w.apps.setCurrentRow(0)
    assert w.pin_button.isEnabled()
    w.pin_button.click()
    launcher = w.shortcut()
    assert [line for line in launcher.read_text().splitlines() if line.startswith("Exec=")] == [
        "Exec=lsw --app 0123456789abcdef"
    ]
    w.pin_button.click()
    assert not launcher.exists()
