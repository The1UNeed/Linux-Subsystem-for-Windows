"""Qt controls shared by the setup screen and the manager."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QIcon, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


def label(text="", size=0, *, wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    widget.setWordWrap(wrap)
    if size:
        font = widget.font()
        font.setPointSizeF(font.pointSizeF() + size)
        font.setWeight(QFont.DemiBold)
        widget.setFont(font)
    return widget


def button(text, callback, icon="", *, primary=False):
    widget = QPushButton(text)
    if icon:
        widget.setIcon(QIcon.fromTheme(icon))
    widget.clicked.connect(lambda: callback())
    widget.setMinimumHeight(34)
    if primary:
        widget.setObjectName("primary")
    return widget


def row(*widgets):
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(10)
    for w in widgets:
        if w is None:
            layout.addStretch()
        else:
            layout.addWidget(w)
    return layout


def message(parent, title, text, action=None, *, details=""):
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("Linux Subsystem for Windows")
    dialog.setTextFormat(Qt.PlainText)
    dialog.setText(title)
    dialog.setInformativeText(text)
    if details:
        dialog.setDetailedText(details)
    if action:
        dialog.setIcon(QMessageBox.Warning)
        accept = dialog.addButton(action, QMessageBox.AcceptRole)
        dialog.setDefaultButton(dialog.addButton(QMessageBox.Cancel))
        dialog.exec()
        return dialog.clickedButton() == accept
    dialog.setIcon(QMessageBox.Information)
    dialog.exec()


class Banner(QWidget):
    def __init__(self, title, subtitle):
        super().__init__()
        self.art = QSvgRenderer(str(Path(__file__).with_name("summit.svg")))
        self.setMinimumHeight(146)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 18, 16, 18)
        layout.setSpacing(7)
        layout.addStretch()
        self.title = label(title, 10)
        self.subtitle = label(subtitle)
        for item in (self.title, self.subtitle):
            item.setStyleSheet("color:white; background:transparent")
            layout.addWidget(item)
        layout.addStretch()

    def paintEvent(self, event):
        painter = QPainter(self)
        self.art.render(painter)
        painter.end()


class Preferences(QWidget):
    def __init__(self, settings, setup):
        super().__init__()
        self.settings = settings
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(14)
        form.setHorizontalSpacing(20)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.runtime = QComboBox()
        self.runtime.addItems(["Docker", "Podman"])
        self.runtime.setCurrentText(settings.runtime.title())
        if setup:
            form.addRow("Virtual machine engine", self.runtime)
        self.cpus, self.ram, self.disk = QSpinBox(), QSpinBox(), QSpinBox()
        for widget, value, low, high, unit in (
            (self.cpus, settings.cpus, 2, 256, " CPUs"),
            (self.ram, settings.ram, 4, 1024, " GiB RAM"),
            (self.disk, settings.disk, 64, 4096, " GiB disk"),
        ):
            widget.setRange(low, high)
            widget.setSuffix(unit)
            widget.setValue(value)
            widget.setMinimumHeight(30)
        self.disk.setEnabled(setup)
        form.addRow("Resources", row(self.cpus, self.ram, self.disk))
        self.share = QLineEdit(settings.share)
        self.share.setMinimumHeight(30)
        self.share.setCursorPosition(0)
        form.addRow("Shared folder", row(self.share, button("Browse…", self.choose_folder, "folder-open")))
        hint = label("Windows can read and change files in this folder while connected.", wrap=True)
        form.addRow("", hint)
        self.clipboard = QCheckBox("Share the clipboard")
        self.microphone = QCheckBox("Use the microphone")
        self.smartcard = QCheckBox("Connect smart card readers")
        self.multimon = QCheckBox("Use all monitors in full screen")
        self.auto_start = QCheckBox("Start Windows when I open the manager")
        self.scale = QComboBox()
        self.scale.addItems(["100%", "140%", "180%"])
        if not setup:
            for key in ("auto_start", "clipboard", "microphone", "smartcard", "multimon"):
                box = getattr(self, key)
                box.setChecked(getattr(settings, key))
                form.addRow("", box)
            self.scale.setCurrentText(f"{settings.scale}%")
            form.addRow("Display scale", self.scale)
        else:
            self.clipboard.setChecked(settings.clipboard)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose a shared folder", self.share.text())
        if folder:
            self.share.setText(folder)

    def values(self):
        return replace(
            self.settings,
            runtime=self.runtime.currentText().lower(),
            cpus=self.cpus.value(),
            ram=self.ram.value(),
            disk=self.disk.value(),
            share=self.share.text(),
            scale=int(self.scale.currentText()[:-1]),
            clipboard=self.clipboard.isChecked(),
            smartcard=self.smartcard.isChecked(),
            microphone=self.microphone.isChecked(),
            multimon=self.multimon.isChecked(),
            auto_start=self.auto_start.isChecked(),
        )
