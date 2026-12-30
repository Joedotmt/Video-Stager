"""Desktop application and file lifecycle."""
from pathlib import Path
import tempfile
import time

from PySide6.QtCore import QEvent, QLocale, QMimeDatabase, QPoint, QRectF, QSettings, QSize, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QPainterPath, QRegion, QShortcut
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QFrame, QLabel,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
                               QStackedWidget, QVBoxLayout, QWidget)

from . import BRAND, density
from .devices import CODECS, RenderDevices
from .editor import Editor
from .encoder import BYTES_PER_MB, command, preview_command
from .header import FramedWindow, HeaderBar
from .localization import CATALOG, Language, captions
from .preferences import LanguageDialog, Preferences
from .process import MediaProcess
from .settings import Settings, display_size
from .shortcuts import Bindings, read_shortcuts
from .widgets import button, flexible_label, row, time_font, transport_icon

TITLE = "Video Stager"
VIDEO_SUFFIXES = ".mp4 .mkv .webm .mov .avi .m4v .mts .m2ts .ts .wmv .mpg .mpeg .flv .ogv .mxf".split()
VIDEO_TYPES = " ".join("*" + ext for ext in VIDEO_SUFFIXES)


def add_logo(layout, icon, size):
    if not icon.isNull():
        logo = QLabel(objectName="appLogo", alignment=Qt.AlignCenter)
        logo.setPixmap(icon.pixmap(QSize(size, size), logo.devicePixelRatioF()))
        layout.addWidget(logo)


class DropZone(QPushButton):
    def __init__(self, choose, icon):
        super().__init__(objectName="drop")
        self.clicked.connect(choose)
        self.setAccessibleName("Choose video")
        self.setAccessibleDescription("Click to choose a file or drop a video anywhere in the window.")
        self.setCursor(Qt.PointingHandCursor)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter)
        layout.setSpacing(12)
        add_logo(layout, icon, 72)
        layout.addWidget(QLabel("Drop a video here", objectName="title", alignment=Qt.AlignCenter))
        layout.addWidget(QLabel("or click to choose a file", objectName="muted", alignment=Qt.AlignCenter))
        for label in self.findChildren(QLabel):
            label.setAttribute(Qt.WA_TransparentForMouseEvents)

    def sizeHint(self):
        return QSize(550, 265)


class ExportPanel(QFrame):
    def __init__(self, canvas, settings, export_button):
        super().__init__(canvas, objectName="exportPanel")
        self.setFocusPolicy(Qt.ClickFocus)
        self.settings = settings
        self.setAttribute(Qt.WA_NoMousePropagation)
        self.setCursor(Qt.ArrowCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(0)
        self.title = row(QLabel("Export settings", objectName="heading"), None, name="exportTitle", margin=7)
        layout.addWidget(self.title)
        self.scroll = QScrollArea(objectName="sidebar")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(settings)
        layout.addWidget(self.scroll, 1)
        self.footer = row(export_button, name="exportActions", margin=6)
        self.footer.layout().setContentsMargins(6, 0, 6, 6)
        layout.addWidget(self.footer)
        self.hide()
        settings.installEventFilter(self)
        settings.advanced.toggled.connect(self.reveal_advanced)
        canvas.panels_moved.connect(self.place)

    def reveal_advanced(self, expanded):
        # Settle the panel and viewport together before Qt paints the new controls.
        self.place()
        self.settings.layout().activate()
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum() if expanded else 0)

    def preferred_width(self):
        scrollbar = self.scroll.verticalScrollBar().sizeHint().width()
        return max(328 + 46 * self.parentWidget().density, self.settings.preferred_width() + scrollbar + 6)

    def place(self):
        if self.isHidden():
            return
        canvas = self.parentWidget()
        inset = 14 + 4 * canvas.density
        width = self.preferred_width()
        body_height = self.settings.sizeHint().height()
        height = body_height + self.title.sizeHint().height() + self.footer.sizeHint().height() + 6
        width = min(width, canvas.width() - 2 * inset)
        room = canvas.height() - canvas.top_inset - canvas.bottom_inset - 2 * inset
        overflow = height > room
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn if overflow else Qt.ScrollBarAlwaysOff)
        self.setGeometry(canvas.width() - width - inset, canvas.top_inset + inset, width, min(height, room))
        canvas.reserve_right(width + inset)
        self.settings.setFixedHeight(body_height)

    def showEvent(self, event):
        super().showEvent(event)
        self.place()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.LayoutRequest and self.isVisible():
            self.place()
        return False


class Window(FramedWindow):
    def __init__(self, config_dir=None):
        super().__init__()
        self.setWindowTitle(TITLE)
        self.lang = Language()
        logo = BRAND / "video-stager.svg"
        if logo.is_file():
            self.setWindowIcon(QIcon(str(logo)))
        self.resize(1150, 795)
        self.setAcceptDrops(True)
        self.path = None
        self.saved_edits = None
        self.output_path = None
        self.task = None
        self.closing = False
        self.updates = None
        self.preview_path = None
        self.previews = tempfile.TemporaryDirectory(prefix="video-preview-", ignore_cleanup_errors=True)
        self.runner = MediaProcess(self)
        self.runner.finished.connect(self.finished)
        self.runner.progress.connect(self.progress)
        self.timer = QTimer(self, singleShot=True, interval=60)
        self.timer.timeout.connect(self.validate)
        # A separate top-level window stays interactive while Settings blocks the editor.
        self.log_dialog = QDialog(None, Qt.Window)
        self.log_dialog.resize(780, 400)
        self.log_dialog.setWindowTitle("Console")
        self.logs = QPlainTextEdit(readOnly=True)
        self.logs.setFont(time_font())
        self.logs.setMaximumBlockCount(400)
        QVBoxLayout(self.log_dialog).addWidget(self.logs)
        self.runner.log.connect(self.logs.appendPlainText)
        root = QWidget()
        root.setFocusPolicy(Qt.ClickFocus)
        root.setCursor(Qt.ArrowCursor)
        self.setCentralWidget(root)
        self.drop_overlay = QFrame(root, objectName="dropOverlay")
        self.drop_overlay.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.drop_overlay.hide()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.settings_button = button("", self.show_settings, binding="settings")
        self.settings_button.setObjectName("settingsCog")
        self.settings_button.setAccessibleName("Settings")
        self.settings_button.setCursor(Qt.PointingHandCursor)
        self.settings_button.setIcon(transport_icon(
            "M10 1h4l.5 2.8 2 .9 2.4-1.6 2 2-1.6 2.4.9 2L23 10v4l-2.8.5-.9 2 1.6 2.4-2 2-2.4-1.6-2 .9L14 23h-4"
            "l-.5-2.8-2-.9-2.4 1.6-2-2 1.6-2.4-.9-2L1 14v-4l2.8-.5.9-2-1.6-2.4 2-2 2.4 1.6 2-.9z"
            "M12 7.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 1 0 0-9z"))
        self.settings_button.setIconSize(QSize(18, 18))
        self.settings_button.setFixedSize(36, 32)
        self.export_button = button("Export…", self.export, binding="export")
        self.export_button.setObjectName("primary")
        self.export_button.setEnabled(False)
        self.cancel = button("Cancel", lambda: self.runner.cancel())
        self.cancel.hide()
        self.open_button = button("Choose Video…", self.choose, binding="open")
        self.header = HeaderBar(self, self.open_button, self.cancel)
        self.header.logo.clicked.connect(self.go_home)
        self.header.filename.setText(TITLE)
        layout.addWidget(self.header)
        self.status = flexible_label()
        self.bar = QProgressBar()
        self.bar.setFixedWidth(200)
        self.reveal = button("Open folder", self.show_output)
        self.reveal.hide()
        self.dismiss = button("×", lambda: self.message(""), "Dismiss message")
        self.dismiss.setAccessibleName("Dismiss message")
        self.notification = row(self.status, self.bar, self.reveal, self.dismiss, name="notification", margin=3)
        self.notification.hide()
        layout.addWidget(self.notification)
        self.pages = QStackedWidget()
        self.editor = Editor(self.lang)
        self.settings = Settings(self.editor)
        self.export_panel = ExportPanel(self.editor.canvas, self.settings, self.export_button)
        self.editor.workflow_changed.connect(self.show_workflow)
        self.home_page = QWidget()
        self.drop_zone = DropZone(self.choose, self.windowIcon())
        QVBoxLayout(self.home_page).addWidget(self.drop_zone, alignment=Qt.AlignCenter)
        self.pages.addWidget(self.home_page)
        self.pages.addWidget(self.editor)
        self.pages.currentChanged.connect(self.page_changed)
        layout.addWidget(self.pages, 1)
        self.navigation = self.editor.navigation(self.header.logo, self.resume)
        self.navigation.layout().insertSpacing(0, 41)
        self.navigation.layout().addWidget(self.settings_button)
        layout.addWidget(self.navigation)
        self.tab_shortcuts = {}
        for name in self.editor.tabs:
            jump = QShortcut(self.home_page)
            self.tab_shortcuts[name] = jump
            jump.setContext(Qt.WidgetWithChildrenShortcut)
            jump.setProperty("binding", "tab_" + name.lower())
            jump.activated.connect(lambda page=name: self.resume(page))
        self.busy(None)
        self.editor.changed.connect(self.dirty)
        self.editor.notice.connect(self.message)
        self.editor.make_preview.connect(self.make_preview)
        self.settings.changed.connect(self.dirty)
        self.shortcuts = {}
        for name, callback in (("open", self.choose), ("export", self.export), ("settings", self.show_settings)):
            shortcut = QShortcut(self)
            shortcut.setProperty("binding", name)
            shortcut.activated.connect(callback)
            self.shortcuts[name] = shortcut
        if config_dir is None:
            config_dir = Path(QStandardPaths.writableLocation(QStandardPaths.AppConfigLocation))
            # Keep existing shortcuts and GPU preferences across the rename.
            previous = config_dir.with_name("Video Compressor")
            if not config_dir.exists() and previous.is_dir():
                config_dir = previous
        self.config = QSettings(str(config_dir / "settings.ini"), QSettings.IniFormat)
        self.captions = list(captions(self))
        self.set_power_user(self.config.value("workspace/powerUser", True, bool))
        self.set_language(self.config.value("workspace/language", QLocale.system().name().split("_")[0], str))
        self.shortcuts_path = config_dir / "shortcuts.txt"
        try:
            bindings = Bindings(read_shortcuts(self.shortcuts_path))
        except (OSError, ValueError):
            bindings = Bindings()
            self.message("Using default shortcuts. Check shortcuts.txt in Settings.", True)
        self.apply_bindings(bindings)
        self.devices = RenderDevices(self.config)
        self.devices.changed.connect(self.device_changed)
        if self.devices.selected:
            self.devices.refresh()
        self.resize(min(self.width(), self.screen().availableGeometry().width()),
                    min(self.height(), self.screen().availableGeometry().height() - 50))

    def message(self, text, error=False):
        self.reveal.hide()
        text = self.lang(text)
        self.status.setText(text)
        self.status.setToolTip(text)
        self.status.setStyleSheet("color:#ffab91" if error else "color:#bbb")
        self.notification.setVisible(bool(text))

    def choose_initial_language(self):
        if len(CATALOG) < 2 or self.config.value("workspace/language", "", str) in CATALOG:
            return
        # Closing the first-run prompt keeps the system default without asking again.
        code = LanguageDialog.choose(self, self.lang.code) or self.lang.code
        self.config.setValue("workspace/language", code)
        self.config.sync()
        self.set_language(code)
        self.apply_bindings(self.editor.bindings)
        if self.config.status() != QSettings.NoError:
            self.message("Could not save preferences in settings.ini.", True)

    def set_language(self, code):
        code = code if code in CATALOG else "en"
        if self.lang.code == code:
            return
        self.lang.code = code
        self.lang.apply(self.captions)
        self.log_dialog.setWindowTitle(self.lang("Console"))
        self.header.update_maximize()
        if self.header.output.text():
            self.bitrate_caption()
        self.editor.retranslate()
        self.settings.retranslate()
        self.update_tabs()
        if self.preview_path:
            self.preview_caption(self.editor.player.source() == QUrl.fromLocalFile(str(self.preview_path)))
        if self.updates:
            self.updates.retranslate()
        self.layout_workspace()

    def layout_workspace(self):
        canvas = self.editor.canvas
        # Leave space for both the crop controls and the export panel at the smallest window size.
        width = self.editor.trim_bar.minimumWidth()
        if self.editor.power_user:
            strip = self.editor.crop_strip.minimumSizeHint().width()
            width = max(width, strip + self.export_panel.preferred_width() + 26)
        canvas.setMinimumWidth(width)
        canvas.position_panels()
        if canvas.model:
            if canvas.automatic:
                canvas.auto_fit()
            else:
                canvas.refresh()

    def update_tabs(self):
        names = self.editor.workflows
        for name, tab in self.editor.tabs.items():
            visible = name in names
            tab.setVisible(visible)
            shortcut = self.tab_shortcuts[name]
            shortcut.setEnabled(visible)
            if visible:
                key = f"Ctrl+{names.index(name) + 1}"
                shortcut.setKey(key)
                tab.setToolTip(f"{self.lang(name)} ({key})")

    def set_power_user(self, enabled):
        editor = self.editor
        editor.power_user = enabled
        self.update_tabs()
        self.layout_workspace()
        if self.path:
            names = editor.workflows
            name = editor.workflow if editor.workflow in names else names[0]
            editor.show_workflow(name, relayout=True)
            if self.pages.currentWidget() is self.home_page:
                self.header.logo.setChecked(True)
                self.drop_zone.setFocus()

    def show_workflow(self, name):
        exporting = self.editor.power_user or name == "Export"
        self.export_panel.setVisible(exporting)
        if not exporting:
            self.editor.canvas.reserve_right(0)
        elif not self.export_panel.isVisible():
            self.export_panel.place()
        self.page_changed()

    def dirty(self):
        if self.path and not self.task:
            self.reveal.hide()
            if not self.timer.isActive():
                self.timer.start()

    def bitrate_caption(self):
        self.header.output.setText("MP4   ·   " + self.lang("{rate} kbps video", rate=self.output_rate))

    def validate(self):
        self.timer.stop()
        if not self.path or self.task:
            return None
        try:
            job = self.settings.validate()
            device = self.devices.current
            if self.devices.selected and self.devices.scanning:
                raise ValueError("Checking the saved GPU…")
            if self.devices.selected and not device:
                raise ValueError("The saved GPU is unavailable. Choose a render device in Settings.")
            if device and job.codec not in device.codecs:
                raise ValueError(self.lang("This GPU cannot encode {codec}. Change codec or choose CPU in Settings.",
                                           codec=CODECS[job.codec]))
            self.output_rate = f"{job.video_bps / 1000:,.0f}"
            self.bitrate_caption()
            self.header.outputinfo.set_details(job.size, job.fps, self.editor.source.timecode(job.duration),
                                               f"≈ {display_size(job.target_mb)}")
            self.message("")
            self.export_button.setEnabled(True)
            return job
        except ValueError as exc:
            self.header.output.clear()
            self.header.outputinfo.clear()
            self.header.outputinfo.setToolTip("")
            self.message(str(exc), True)
            self.export_button.setEnabled(False)
            return None

    def choose(self):
        if not self.task:
            filters = f"{self.lang('Videos')} ({VIDEO_TYPES});;{self.lang('All files')} (*)"
            name, _ = QFileDialog.getOpenFileName(self, self.lang("Choose Video"),
                                                  str(self.path.parent) if self.path else "", filters)
            if name:
                self.open_file(Path(name))

    def has_unexported_changes(self):
        if not self.path:
            return False
        # Commit an active numeric field before checking for unexported changes.
        focus = self.editor.focusWidget()
        if focus and focus.hasFocus():
            focus.clearFocus()
        return bool(self.editor.errors) or self.settings.edit_state() != self.saved_edits

    def go_home(self):
        if self.task or self.pages.currentWidget() is self.home_page:
            return
        self.editor.player.pause()
        self.editor.finish_scrub()
        self.editor.canvas.space = False
        self.timer.stop()
        self.header.logo.setChecked(True)
        self.pages.setCurrentWidget(self.home_page)
        self.notification.hide()
        self.drop_zone.setFocus()

    def resume(self, name):
        if self.task or not self.path:
            return
        returning = self.pages.currentWidget() is self.home_page
        self.pages.setCurrentWidget(self.editor)
        if returning and name == self.editor.workflow:
            self.editor.tabs[name].setChecked(True)
            self.show_workflow(name)
            self.editor.focus_workflow()
        else:
            self.editor.show_workflow(name)
        if returning:
            self.validate()

    def dropped_video(self, event):
        if self.task or not event.possibleActions() & Qt.CopyAction:
            return None
        for url in event.mimeData().urls():
            if url.isLocalFile():
                path = Path(url.toLocalFile())
                mime = QMimeDatabase().mimeTypeForFile(path.name, QMimeDatabase.MatchExtension)
                if path.suffix.lower() in VIDEO_SUFFIXES or mime.name().startswith("video/"):
                    return path
        return None

    def show_drop_highlight(self, active):
        if active:
            self.fit_drop_highlight()
            self.drop_overlay.raise_()
        self.drop_overlay.setVisible(active)

    def fit_drop_highlight(self):
        self.drop_overlay.setGeometry(self.centralWidget().rect())
        radius = self.RADIUS if self.contentsMargins().left() else 0
        self.drop_overlay.setStyleSheet(f"border-radius: {radius}px;")
        if self.pages.currentWidget() is self.home_page:
            # Keep the existing Home card at full contrast above the tint.
            origin = self.drop_zone.mapTo(self.centralWidget(), QPoint())
            card = QPainterPath()
            card.addRoundedRect(QRectF(self.drop_zone.rect().translated(origin)), 8, 8)
            cutout = QRegion(card.toFillPolygon().toPolygon())
            self.drop_overlay.setMask(QRegion(self.drop_overlay.rect()) - cutout)
        else:
            self.drop_overlay.clearMask()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        level = density.choose(self.contentsRect().size(), self.editor.density)
        if self.editor.density != level:
            density.restyle(self, level)
        if self.drop_overlay.isVisible():
            self.fit_drop_highlight()

    def dragEnterEvent(self, event):
        if not self.dropped_video(event):
            event.ignore()
            return
        self.show_drop_highlight(True)
        self.dragMoveEvent(event)

    def dragMoveEvent(self, event):
        if not self.task and event.possibleActions() & Qt.CopyAction:
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.show_drop_highlight(False)
        event.accept()

    def dropEvent(self, event):
        self.show_drop_highlight(False)
        path = self.dropped_video(event)
        if path:
            event.setDropAction(Qt.CopyAction)
            event.accept()
            self.open_file(path)
        else:
            event.ignore()

    def busy(self, task):
        self.task = task
        self.pages.setEnabled(not task)
        self.editor.zoom_controls.setEnabled(not task)
        self.open_button.setEnabled(not task)
        self.header.logo.setEnabled(not task)
        for tab in self.editor.tabs.values():
            tab.setEnabled(self.path is not None and not task)
        self.cancel.setVisible(bool(task))
        self.bar.setVisible(bool(task))
        self.dismiss.setVisible(not task)
        if task:
            self.show_drop_highlight(False)
            self.timer.stop()
            self.editor.player.pause()
            self.editor.seek_timer.stop()
            self.editor.timeline_menu.hide()
            self.editor.timeline.end_drag()
            self.editor.canvas.drag = None
            self.editor.canvas.space = False
            self.started = time.monotonic()
            self.bar.setRange(0, 0)
            self.logs.clear()
            self.reveal.hide()
            self.message(self.lang(task) + "…")

    def open_file(self, path):
        if self.task:
            return
        if not path.is_file():
            self.message("Choose a local video file.", True)
            return
        if self.path and path.resolve() == self.path.resolve():
            self.resume(self.editor.workflow)
            return
        if self.has_unexported_changes():
            playing = self.editor.player.isPlaying()
            self.editor.player.pause()
            question = self.lang("Discard unsaved changes to {current} and open {next}?",
                                 current=self.path.name, next=path.name)
            answer = QMessageBox.question(self, self.lang("Open another video"), question,
                                          QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel)
            if answer != QMessageBox.Discard:
                if playing:
                    self.editor.player.play()
                return
        self.pending = path.absolute()
        self.busy("Reading video")
        self.runner.probe(self.pending)

    def export(self):
        if not self.path or self.task or self.pages.currentWidget() is self.home_page:
            return
        focus = QApplication.focusWidget()
        if focus:
            focus.clearFocus()
        job = self.validate()
        if not job:
            return
        self.editor.player.pause()
        suggestion = self.path.with_name(self.path.stem + "_compressed.mp4")
        dialog = QFileDialog(self, self.lang("Export Video"), str(suggestion.parent), self.lang("MP4 video") + " (*.mp4)")
        dialog.setAcceptMode(QFileDialog.AcceptSave)
        dialog.setDefaultSuffix("mp4")
        dialog.selectFile(suggestion.name)
        if dialog.exec():
            path = Path(dialog.selectedFiles()[0])
            if path.suffix.lower() != ".mp4":
                self.message("Use an .mp4 filename.", True)
            else:
                self.render(path, command(job, self.path, self.devices.current), job.duration)
        dialog.deleteLater()

    def page_changed(self):
        editing = self.pages.currentWidget() is self.editor
        if self.editor.density:
            self.editor.zoom_controls.setVisible(editing)
        output = editing and not self.export_panel.isHidden()
        self.header.output.setVisible(output)
        self.header.outputinfo.setVisible(output)

    def make_preview(self):
        if not self.path or self.task:
            return
        if self.pages.currentWidget() is self.home_page:
            self.resume(self.editor.workflow)
        if self.preview_path:
            self.use_preview(self.editor.player.source() != QUrl.fromLocalFile(str(self.preview_path)))
            return
        path = Path(self.previews.name) / f"preview-{time.time_ns()}.mp4"
        self.render(path, preview_command(self.path), self.editor.source.duration, preview=True)

    def use_preview(self, enabled):
        self.editor.set_media(self.preview_path if enabled else self.path)
        self.preview_caption(enabled)

    def preview_caption(self, enabled):
        self.editor.proxy.setText(self.lang("Show original" if enabled else "Use preview"))
        self.editor.proxy.setToolTip(self.lang("Switch preview quality. Export always uses the source."))

    def clear_preview(self):
        if self.preview_path:
            try:
                self.preview_path.unlink(missing_ok=True)
            except OSError as exc:
                self.logs.appendPlainText(str(exc))
            self.preview_path = None
            self.editor.proxy.setText(self.lang("Create preview"))
            self.editor.proxy.setToolTip(self.lang("Create a temporary copy with frequent keyframes."))

    def render(self, path, args, duration, preview=False):
        self.busy("Creating preview" if preview else "Exporting")
        try:
            device = None if preview else self.devices.current
            if device:
                self.logs.appendPlainText(f"Encoding with {device.description}.")
            self.runner.render(self.path, path, args, duration, device.environment if device else None)
        except (OSError, RuntimeError, ValueError) as exc:
            self.finished(None, str(exc))

    def progress(self, fraction):
        self.bar.setRange(0, 1000)
        self.bar.setValue(int(fraction * 1000))
        elapsed = self.lang("{seconds} s elapsed", seconds=f"{time.monotonic() - self.started:.1f}")
        self.message(f"{self.lang(self.task)}   ·   {elapsed}   ·   {self.runner.destination.name}")

    def finished(self, result, error):
        task = self.task
        if self.closing:
            self.busy(None)
            QTimer.singleShot(0, self.close)
            return
        if not error and task == "Reading video":
            self.path = self.pending
            self.output_path = None
            self.editor.load(self.path, result)
            self.clear_preview()
            self.settings.load()
            self.setWindowTitle(self.path.name)
            self.header.filename.setText(self.path.name)
            self.header.filename.setToolTip(str(self.path))
            self.header.fileinfo.set_details((result.width, result.height), result.fps,
                                             result.timecode(result.duration), display_size(result.size_mb))
            self.header.fileinfo.show()
        if not error and task in ("Reading video", "Exporting"):
            self.saved_edits = self.settings.edit_state()
        self.busy(None)
        if self.path and not (error and self.pages.currentWidget() is self.home_page):
            self.pages.setCurrentWidget(self.editor)
            if task == "Reading video" and self.editor.power_user:
                self.editor.timeline.setFocus()
            else:
                self.editor.focus_workflow()
        self.validate()
        if error:
            self.message(error, error != "Cancelled.")
        elif task == "Creating preview":
            self.preview_path = result
            self.use_preview(True)
        elif task == "Exporting":
            self.output_path = result
            size = result.stat().st_size / BYTES_PER_MB
            delta = (size / self.editor.source.size_mb - 1) * 100
            saved = self.lang("Saved {file}", file=result.name)
            self.message(f"{saved}   ·   {display_size(size)}   ·   {delta:+.1f}%   ·   "
                         f"{time.monotonic() - self.started:.1f} s")
            self.status.setToolTip(str(result))
            self.reveal.show()

    def show_output(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output_path.parent)))

    def closeEvent(self, event):
        if self.runner.busy:
            event.ignore()
            if QMessageBox.question(self, TITLE, self.lang("Cancel processing and close the app?")) == QMessageBox.Yes:
                self.closing = True
                self.runner.cancel()
            return
        if self.updates and not self.updates.prepare_exit():
            event.ignore()
            return
        self.devices.stopped.set()
        self.log_dialog.close()
        self.editor.stop_media()
        self.previews.cleanup()
        super().closeEvent(event)

    def apply_bindings(self, bindings):
        self.editor.bindings = bindings
        for action, shortcut in self.shortcuts.items():
            shortcut.setKeys(bindings.keys[action])
        self.editor.bound_buttons = bindings.update_buttons(self)
        for name, tab in self.editor.tabs.items():
            self.editor.bound_buttons["tab_" + name.lower()] = tab
            if name in ("Crop", "Scale"):
                self.editor.bound_buttons[name.lower()] = tab

    def device_changed(self):
        self.settings.set_device(self.devices.current)
        self.validate()

    def show_console(self):
        if self.log_dialog.isMinimized():
            self.log_dialog.showNormal()
        else:
            self.log_dialog.show()
        self.log_dialog.raise_()
        self.log_dialog.activateWindow()

    def show_settings(self):
        self.editor.player.pause()
        dialog = Preferences(self, self.devices, self.shortcuts_path, self.editor.bindings)
        if dialog.exec():
            self.set_language(dialog.language_code)
            self.apply_bindings(dialog.bindings)
            if self.editor.power_user != dialog.power_user.isChecked():
                self.set_power_user(dialog.power_user.isChecked())
        dialog.deleteLater()
