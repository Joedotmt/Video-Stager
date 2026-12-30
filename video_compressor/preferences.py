"""Application settings, separate from the current video's compression options."""
from collections import Counter

from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QDialog, QFrame, QHeaderView, QLabel, QPlainTextEdit,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from .devices import CODECS
from .shortcuts import ACTIONS, DEFAULT_TEXT, Bindings, read_shortcuts, save_shortcuts
from .widgets import ComboBox, button, row, transport_icon


class Preferences(QDialog):
    def __init__(self, parent, devices, path, bindings):
        super().__init__(parent)
        self.devices = devices
        self.path = path
        self.bindings = bindings
        self.setWindowTitle("Settings")
        self.resize(575, 610)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        workspace = QFrame(objectName="panel")
        controls = QVBoxLayout(workspace)
        controls.setSpacing(4)
        self.power_user = QCheckBox("Power user mode")
        self.power_user.setStyleSheet("QCheckBox {font-weight:600; spacing:6px;}"
                                      "QCheckBox::indicator {width:17px; height:17px;}")
        self.power_user.setChecked(parent.editor.power_user)
        self.power_user.setEnabled(not parent.task)
        self.power_user.setCursor(Qt.PointingHandCursor)
        controls.addWidget(self.power_user)
        hint = QLabel("Keep the timeline and export settings visible in Crop and Scale.", objectName="muted")
        hint.setIndent(23)
        controls.addWidget(hint)
        layout.addWidget(workspace)

        panel = QFrame(objectName="panel")
        render = QVBoxLayout(panel)
        render.addWidget(QLabel("Render device", objectName="heading"))
        self.device = ComboBox()
        self.device.setAccessibleName("Render device")
        self.device.currentIndexChanged.connect(self.device_hint)
        self.refresh = button("Rescan", devices.refresh, "Check available GPUs and codecs")
        self.details = button("Details…", self.show_device_details, "Show GPU encoder test results")
        controls = row(self.device, self.refresh, self.details, name="device", margin=0)
        controls.layout().setStretch(0, 1)
        render.addWidget(controls)
        self.hint = QLabel(objectName="muted", wordWrap=True)
        self.hint.setTextFormat(Qt.PlainText)
        render.addWidget(self.hint)
        layout.addWidget(panel)
        devices.changed.connect(self.populate_devices)
        self.populate_devices()
        if not devices.scanned:
            devices.refresh()

        self.open_file = button("Open shortcuts.txt", self.open_shortcuts, str(path))
        layout.addWidget(row(QLabel("Keyboard shortcuts", objectName="heading"), None,
                             button("Restore defaults", self.restore_defaults),
                             button("Reload", self.reload, "Read shortcuts.txt again"),
                             self.open_file, name="head", margin=0))
        self.reference = QTreeWidget()
        self.reference.setAccessibleName("Keyboard shortcuts")
        self.reference.setStyleSheet("QTreeWidget::item {padding: 3px 8px;}")
        self.reference.setRootIsDecorated(False)
        self.reference.setHeaderHidden(True)
        self.reference.setColumnCount(2)
        self.reference.header().setStretchLastSection(False)
        self.reference.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.reference.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        layout.addWidget(self.reference, 1)
        self.warning = QLabel(wordWrap=True)
        self.warning.setTextFormat(Qt.PlainText)
        self.warning.setStyleSheet("color:#ffab91")
        layout.addWidget(self.warning)
        save = button("Save", self.accept)
        save.setObjectName("primary")
        save.setDefault(True)
        self.console = button("Open Console", parent.log_dialog.exec)
        self.console.setIcon(transport_icon("M3 5l7 7-7 7-1.6-1.6L6.8 12 1.4 6.6z M11 17h10v2h-10z"))
        checks = []
        if parent.updates:
            check = QToolButton()
            check.setToolButtonStyle(Qt.ToolButtonTextOnly)
            check.setDefaultAction(parent.updates.action)
            checks.append(check)
        layout.addWidget(row(self.console, *checks, None,
                             button("Cancel", self.reject), save, name="actions", margin=0))
        self.reload()

    def populate_devices(self):
        selected = self.device.currentData() if self.device.count() else self.devices.selected
        self.device.blockSignals(True)
        self.device.clear()
        self.device.addItem("CPU", "")
        names = Counter(d.label for d in self.devices.available.values())
        for device in self.devices.available.values():
            name = device.description if names[device.label] > 1 else device.label
            self.device.addItem(name, device.identity)
            self.device.setItemData(self.device.count() - 1, device.details, Qt.ToolTipRole)
        if selected and selected not in self.devices.available:
            self.device.addItem("Checking saved GPU…" if self.devices.scanning else "Unavailable GPU", selected)
        self.device.setCurrentIndex(self.device.findData(selected))
        self.device.blockSignals(False)
        self.refresh.setEnabled(not self.devices.scanning)
        self.details.setEnabled(self.devices.scanned and not self.devices.scanning)
        self.device_hint()

    def device_hint(self):
        identity = self.device.currentData()
        device = self.devices.available.get(identity)
        if self.devices.scanning:
            hint = "Testing GPU encoders with FFmpeg…"
        elif identity and not device:
            hint = "This GPU is unavailable. Rescan or choose CPU to export."
        elif device:
            hint = ", ".join(CODECS[key] for key in device.codecs)
        elif self.devices.error:
            hint = f"GPU check failed. {self.devices.error}"
        elif not self.devices.available:
            hint = "FFmpeg found no usable GPU encoders. CPU encoding is available."
        else:
            hint = ", ".join(CODECS.values())
        self.hint.setText(hint)

    def show_device_details(self):
        lines = []
        for device in self.devices.tested:
            lines.append(device.description)
            if device.identity == "nvenc:auto":
                lines.append("FFmpeg checks for NVENC even when no NVIDIA card is listed.")
            if device.codecs:
                lines.append("Supported codecs\n" + ", ".join(CODECS[key] for key in device.codecs))
            lines.extend(device.failures)
            lines.append("")
        if self.devices.error:
            lines.append(self.devices.error)
        dialog = QDialog(self, windowTitle="GPU encoder tests")
        dialog.resize(600, 360)
        layout = QVBoxLayout(dialog)
        output = QPlainTextEdit(readOnly=True)
        output.setPlainText("\n".join(lines).strip() or "No GPU devices found.")
        layout.addWidget(output)
        layout.addWidget(button("Close", dialog.accept), alignment=Qt.AlignRight)
        dialog.exec()
        dialog.deleteLater()

    def warn(self, message):
        self.warning.setText(message)
        self.warning.show()

    def reload(self):
        self.reset_pending = False
        self.original = None
        self.invalid_shortcuts = False
        try:
            self.original = read_shortcuts(self.path)
            preview = Bindings(self.original)
        except (OSError, ValueError) as exc:
            self.invalid_shortcuts = True
            self.warn(str(exc))
            self.populate_reference(self.bindings)
        else:
            self.warning.hide()
            self.populate_reference(preview)

    def restore_defaults(self):
        self.reset_pending = True
        self.populate_reference(Bindings())
        self.warn("Save will replace shortcuts.txt with the defaults. Click Reload to undo.")

    def populate_reference(self, bindings):
        self.reference.clear()
        for key, (title, _) in ACTIONS.items():
            item = QTreeWidgetItem([title, bindings.label(key) or "Disabled"])
            item.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            self.reference.addTopLevelItem(item)

    def open_shortcuts(self):
        try:
            if not self.path.exists():
                save_shortcuts(self.path, DEFAULT_TEXT)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path))):
                self.warn(f"Could not open {self.path}")
        except OSError as exc:
            self.warn(str(exc))

    def accept(self):
        try:
            if self.original is not None:
                disk = read_shortcuts(self.path)
                if self.reset_pending:
                    if disk != self.original:
                        raise ValueError("The file changed on disk. Reload it before restoring defaults.")
                    save_shortcuts(self.path, DEFAULT_TEXT)
                    self.original = disk = DEFAULT_TEXT
                # An existing shortcuts error must not trap users on a missing
                # GPU. Still validate edits made while this dialog was open.
                if not self.invalid_shortcuts or disk != self.original:
                    self.bindings = Bindings(disk)
            self.devices.choose(self.device.currentData())
            if self.power_user.isChecked() != self.parent().editor.power_user:
                config = self.parent().config
                config.setValue("workspace/powerUser", self.power_user.isChecked())
                config.sync()
                if config.status() != QSettings.NoError:
                    raise OSError("Could not save Power user mode in settings.ini.")
        except (OSError, ValueError) as exc:
            self.warn(str(exc))
            return
        super().accept()
