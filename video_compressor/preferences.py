"""Application settings, separate from the current video's compression options."""
from collections import Counter

from PySide6.QtCore import QSettings, QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (QCheckBox, QDialog, QFrame, QGridLayout, QHeaderView, QLabel, QPlainTextEdit,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from .devices import CODECS
from .localization import captions
from .shortcuts import ACTIONS, DEFAULT_TEXT, Bindings, read_shortcuts, save_shortcuts
from .widgets import ComboBox, button, reset_button, row, svg_icon, transport_icon


def flag_icon(code):
    if code == "en":
        shapes = '<path fill="#ce1126" d="M0 24h39V0h12v24h39v12H51v24H39V36H0z"/>'
    elif code == "mt":
        shapes = ('<path fill="#cf142b" d="M45 0h45v60H45z"/>'
                  '<path fill="#ccc" stroke="#cf142b" stroke-width=".6" '
                  'd="M8 3h6v4l1 1h4v6h-4l-1 1v4H8v-4l-1-1H3V8h4l1-1z"/>'
                  '<circle cx="11" cy="11" r="3.7" fill="#aaa" stroke="#666" stroke-width=".6"/>'
                  '<path stroke="#555" stroke-width=".7" d="m9 12 1-2 2 1 1 2m-3-4 3 3"/>')
    else:
        return QIcon()
    return svg_icon('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 90 60">'
                    f'<rect width="90" height="60" fill="white"/>{shapes}</svg>', 270, 180)


class LanguageDialog(QDialog):
    def __init__(self, parent, current):
        super().__init__(parent, windowTitle=parent.lang("Language"))
        self.code = current
        self.setWindowModality(Qt.WindowModal)
        self.setStyleSheet("""
            QToolButton {background:#282828; border:2px solid #404040; border-radius:6px; padding:19px 0 12px;
                         color:#f2f2f2; font-size:18px; font-weight:600;}
            QToolButton:hover {background:#333; border-color:#777;}
            QToolButton:focus {border-color:#7298ff;}
            QToolButton:pressed {background:#304472; border-color:#86acff;}
        """)
        layout = QGridLayout(self)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(14)
        heading = QLabel(parent.lang("Choose a language"), objectName="title", alignment=Qt.AlignCenter)
        layout.addWidget(heading, 0, 0, 1, 2)
        for i, (code, name) in enumerate(parent.lang.choices()):
            option = QToolButton(text=name, icon=flag_icon(code), objectName=code)
            option.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            option.setIconSize(QSize(108, 72))
            option.setMinimumSize(178, 154)
            option.setCursor(Qt.PointingHandCursor)
            option.clicked.connect(lambda checked, language=code: self.select(language))
            layout.addWidget(option, 1 + i // 2, i % 2)
            if code == current:
                option.setFocus()
        layout.setSizeConstraint(QGridLayout.SetFixedSize)

    def select(self, code):
        self.code = code
        self.accept()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and isinstance(self.focusWidget(), QToolButton):
            self.focusWidget().click()
        else:
            super().keyPressEvent(event)

    @classmethod
    def choose(cls, parent, current):
        dialog = cls(parent, current)
        selected = dialog.code if dialog.exec() else None
        dialog.deleteLater()
        return selected


class Preferences(QDialog):
    def __init__(self, parent, devices, path, bindings):
        super().__init__(parent)
        self.devices = devices
        self.path = path
        self.bindings = bindings
        self.lang = parent.lang
        self.setWindowTitle(self.lang("Settings"))
        self.setWindowModality(Qt.WindowModal)
        self.resize(575, 650)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        workspace = QFrame(objectName="panel")
        controls = QVBoxLayout(workspace)
        controls.setSpacing(4)
        self.language = button("", self.choose_language)
        self.language.setAccessibleName("Language")
        self.language.setIconSize(QSize(24, 16))
        self.set_language(self.lang.code)
        controls.addWidget(row(QLabel("Language", objectName="heading"), None, self.language,
                               name="head", margin=0))
        self.power_user = QCheckBox("Power user mode")
        self.power_user.setStyleSheet("QCheckBox {font-weight:600; spacing:6px;}"
                                      "QCheckBox::indicator {width:17px; height:17px;}")
        self.power_user.setChecked(parent.editor.power_user)
        self.power_user.setEnabled(not parent.task)
        self.power_user.setCursor(Qt.PointingHandCursor)
        controls.addWidget(self.power_user)
        hint = QLabel("Keep the timeline and export settings visible in Crop and Scale.",
                      objectName="muted", wordWrap=True)
        hint.setIndent(23)
        controls.addWidget(hint)
        layout.addWidget(workspace)

        panel = QFrame(objectName="panel")
        render = QVBoxLayout(panel)
        render.addWidget(QLabel("Render device", objectName="heading"))
        self.device = ComboBox()
        self.device.setAccessibleName("Render device")
        self.device.currentIndexChanged.connect(self.device_hint)
        self.refresh = button("Refresh", devices.refresh, "Check available GPUs and codecs")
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
                             reset_button(self.restore_defaults, "Restore default shortcuts"),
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
        self.console = button("Open Console", parent.show_console)
        self.console.setIcon(transport_icon("M3 5l7 7-7 7-1.6-1.6L6.8 12 1.4 6.6z M11 17h10v2h-10z"))
        checks = []
        if parent.updates:
            check = QToolButton()
            check.setToolButtonStyle(Qt.ToolButtonTextOnly)
            check.setDefaultAction(parent.updates.action)
            checks.append(check)
        layout.addWidget(row(self.console, *checks, None,
                             button("Cancel", self.reject), save, name="actions", margin=0))
        self.lang.apply(captions(self))
        self.reload()

    def choose_language(self):
        code = LanguageDialog.choose(self, self.language_code)
        if code:
            self.set_language(code)

    def set_language(self, code):
        self.language_code = code
        name = dict(self.lang.choices())[code]
        self.language.setText(f"  {name}…")
        self.language.setAccessibleDescription(name)
        self.language.setIcon(flag_icon(code))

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
            self.device.addItem(self.lang("Checking saved GPU…" if self.devices.scanning else "Unavailable GPU"), selected)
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
            hint = "This GPU is unavailable. Refresh the list or choose CPU to export."
        elif device:
            hint = ", ".join(CODECS[key] for key in device.codecs)
        elif self.devices.error:
            hint = self.lang("GPU check failed. {error}", error=self.devices.error)
        elif not self.devices.available:
            hint = "FFmpeg found no usable GPU encoders. CPU encoding is available."
        else:
            hint = ", ".join(CODECS.values())
        self.hint.setText(self.lang(hint))

    def show_device_details(self):
        lines = []
        for device in self.devices.tested:
            lines.append(device.description)
            if device.identity == "nvenc:auto":
                lines.append(self.lang("FFmpeg checks for NVENC even when no NVIDIA card is listed."))
            if device.codecs:
                lines.append(self.lang("Supported codecs") + "\n" + ", ".join(CODECS[key] for key in device.codecs))
            lines.extend(device.failures)
            lines.append("")
        if self.devices.error:
            lines.append(self.devices.error)
        dialog = QDialog(self, windowTitle=self.lang("GPU encoder tests"))
        dialog.resize(600, 360)
        layout = QVBoxLayout(dialog)
        output = QPlainTextEdit(readOnly=True)
        output.setPlainText("\n".join(lines).strip() or self.lang("No GPU devices found."))
        layout.addWidget(output)
        layout.addWidget(button(self.lang("Close"), dialog.accept), alignment=Qt.AlignRight)
        dialog.exec()
        dialog.deleteLater()

    def warn(self, message):
        self.warning.setText(self.lang(message))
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
            item = QTreeWidgetItem([self.lang(title), bindings.label(key) or self.lang("Disabled")])
            item.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            self.reference.addTopLevelItem(item)

    def open_shortcuts(self):
        try:
            if not self.path.exists():
                save_shortcuts(self.path, DEFAULT_TEXT)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path))):
                self.warn(self.lang("Could not open {path}", path=self.path))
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
            config = self.parent().config
            power = self.power_user.isChecked()
            if power != self.parent().editor.power_user:
                config.setValue("workspace/powerUser", power)
            if self.language_code != self.lang.code:
                config.setValue("workspace/language", self.language_code)
            config.sync()
            if config.status() != QSettings.NoError:
                raise OSError("Could not save preferences in settings.ini.")
        except (OSError, ValueError) as exc:
            self.warn(str(exc))
            return
        super().accept()
