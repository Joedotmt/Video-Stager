"""Desktop application and file lifecycle."""
from pathlib import Path
import tempfile
import time

from PySide6.QtCore import QMimeDatabase, QPoint, QRectF, QSize, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QPainterPath, QRegion, QShortcut
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QFrame, QLabel, QMenu,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from . import BRAND
from .devices import CODECS, RenderDevices
from .editor import Editor
from .encoder import BYTES_PER_MB, command, preview_command
from .header import FramedWindow, HeaderBar
from .model import timecode
from .preferences import Preferences
from .process import MediaProcess
from .settings import Settings, display_size
from .shortcuts import Bindings, read_shortcuts
from .widgets import button, flexible_label, row, transport_icon

TITLE = "Video Stager"
VIDEO_SUFFIXES = ".mp4 .mkv .webm .mov .avi .m4v .mts .m2ts .ts .wmv .mpg .mpeg .flv .ogv .mxf".split()
VIDEO_FILTER = "Videos (" + " ".join("*" + ext for ext in VIDEO_SUFFIXES) + ");;All files (*)"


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
        self.setProperty("binding", "open")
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


class Window(FramedWindow):
    def __init__(self, config_dir=None):
        super().__init__()
        self.setWindowTitle(TITLE)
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
        self.log_dialog = QDialog(self)
        self.log_dialog.resize(780, 400)
        self.log_dialog.setWindowTitle("Processing Details")
        self.logs = QPlainTextEdit(readOnly=True)
        self.logs.setMaximumBlockCount(400)
        QVBoxLayout(self.log_dialog).addWidget(self.logs)
        self.runner.log.connect(self.logs.appendPlainText)
        root = QWidget()
        root.setCursor(Qt.ArrowCursor)
        self.setCentralWidget(root)
        self.drop_overlay = QFrame(root, objectName="dropOverlay")
        self.drop_overlay.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.drop_overlay.hide()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.menu_button = QPushButton(objectName="appMenu")
        self.menu_button.setAccessibleName("Menu")
        self.menu_button.setToolTip("Menu")
        self.menu_button.setIcon(transport_icon("M3 5h18v2H3z M3 11h18v2H3z M3 17h18v2H3z"))
        menu = QMenu(self.menu_button)
        menu.addAction("Processing Details", self.log_dialog.show)
        menu.addAction("Settings", self.show_settings)
        self.menu_button.setMenu(menu)
        self.home_button = button("", self.go_home, "Return to Home")
        self.home_button.setObjectName("home")
        self.home_button.setAccessibleName("Home")
        self.home_button.setIcon(transport_icon("M12 2 1 11h3v10h6v-7h4v7h6V11h3z"))
        self.open_button = button("Choose Video…", self.choose, binding="open")
        self.export_button = button("Export…", self.export, binding="export")
        self.export_button.setObjectName("primary")
        self.export_button.setEnabled(False)
        self.cancel = button("Cancel", lambda: self.runner.cancel())
        self.cancel.hide()
        self.header = HeaderBar(self, self.home_button, self.open_button, self.menu_button,
                                self.export_button, self.cancel)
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
        self.editor = Editor()
        self.settings = Settings(self.editor)
        self.sidebar = QScrollArea(objectName="sidebar")
        self.sidebar.setWidgetResizable(True)
        self.sidebar.setFrameShape(QFrame.NoFrame)
        self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sidebar.setWidget(self.settings)
        scrollbar_width = self.sidebar.verticalScrollBar().sizeHint().width()
        self.sidebar.setFixedWidth(self.settings.preferred_width() + scrollbar_width)
        self.settings.advanced.toggled.connect(self.reveal_advanced, Qt.QueuedConnection)
        self.sidebar_toggle = QToolButton(objectName="sidebarToggle", checkable=True)
        self.sidebar_toggle.setFixedWidth(16)
        self.sidebar_toggle.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self.sidebar_toggle.setCursor(Qt.PointingHandCursor)
        self.editor.preview_row.addWidget(self.sidebar_toggle)
        self.editor.preview_row.addWidget(self.sidebar)
        self.sidebar_toggle.toggled.connect(self.toggle_sidebar)
        self.sidebar_toggle.setChecked(True)
        self.home_page = QWidget()
        self.drop_zone = DropZone(self.choose, self.windowIcon())
        QVBoxLayout(self.home_page).addWidget(self.drop_zone, alignment=Qt.AlignCenter)
        self.pages.addWidget(self.home_page)
        self.pages.addWidget(self.editor)
        layout.addWidget(self.pages, 1)
        self.busy(None)
        self.editor.changed.connect(self.dirty)
        self.editor.notice.connect(self.message)
        self.editor.make_preview.connect(self.make_preview)
        self.settings.changed.connect(self.dirty)
        self.shortcuts = {}
        for name, callback in (("open", self.choose), ("export", self.export), ("settings", self.show_settings)):
            shortcut = QShortcut(self)
            shortcut.activated.connect(callback)
            self.shortcuts[name] = shortcut
        if config_dir is None:
            config_dir = Path(QStandardPaths.writableLocation(QStandardPaths.AppConfigLocation))
            # Keep existing shortcuts and GPU preferences across the rename.
            previous = config_dir.with_name("Video Compressor")
            if not config_dir.exists() and previous.is_dir():
                config_dir = previous
        self.shortcuts_path = config_dir / "shortcuts.txt"
        try:
            bindings = Bindings(read_shortcuts(self.shortcuts_path))
        except (OSError, ValueError):
            bindings = Bindings()
            self.message("Using default shortcuts. Check shortcuts.txt in Settings.", True)
        self.apply_bindings(bindings)
        self.devices = RenderDevices(config_dir)
        self.devices.changed.connect(self.device_changed)
        if self.devices.selected:
            self.devices.refresh()
        self.resize(min(self.width(), self.screen().availableGeometry().width()),
                    min(self.height(), self.screen().availableGeometry().height() - 50))

    def message(self, text, error=False):
        self.reveal.hide()
        self.status.setText(text)
        self.status.setToolTip(text)
        self.status.setStyleSheet("color:#ffab91" if error else "color:#bbb")
        self.notification.setVisible(bool(text))

    def toggle_sidebar(self, visible):
        self.sidebar.setVisible(visible)
        tip = "Hide compression settings" if visible else "Show compression settings"
        self.sidebar_toggle.setAccessibleName(tip)
        self.sidebar_toggle.setToolTip(tip)
        arrow = "M8 5l7 7-7 7-1.6-1.6 5.4-5.4-5.4-5.4z" if visible else "M16 5l-7 7 7 7 1.6-1.6-5.4-5.4 5.4-5.4z"
        self.sidebar_toggle.setIcon(transport_icon(arrow))

    def reveal_advanced(self, expanded):
        if expanded:
            self.sidebar.ensureWidgetVisible(self.settings.speed, 0, 20)

    def dirty(self):
        if self.path and not self.task:
            self.reveal.hide()
            if not self.timer.isActive():
                self.timer.start()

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
                raise ValueError(f"This GPU cannot encode {CODECS[job.codec]}. Change codec or choose CPU in Settings.")
            self.header.output.setText(f"MP4   ·   {job.video_bps / 1000:,.0f} kbps video")
            self.header.outputinfo.set_details(job.size, job.fps, timecode(job.duration),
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
            name, _ = QFileDialog.getOpenFileName(self, "Choose Video", str(self.path.parent) if self.path else "",
                                                  VIDEO_FILTER)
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
        if not self.path or self.task:
            return
        if self.has_unexported_changes():
            playing = self.editor.player.isPlaying()
            self.editor.player.pause()
            answer = QMessageBox.question(self, "Return to Home",
                                          "Discard unexported changes and return to Home?",
                                          QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel)
            if answer != QMessageBox.Discard:
                if playing:
                    self.editor.player.play()
                return
        self.timer.stop()
        self.pages.setCurrentWidget(self.home_page)
        self.editor.unload()
        self.clear_preview()
        self.path = self.pending = self.output_path = self.saved_edits = None
        self.setWindowTitle(TITLE)
        self.header.filename.setText(TITLE)
        self.header.filename.setToolTip("")
        self.header.fileinfo.hide()
        for label in (self.header.fileinfo, self.header.output, self.header.outputinfo):
            label.clear()
            label.setToolTip("")
        self.message("")
        self.busy(None)
        self.export_button.setEnabled(False)
        self.drop_zone.setFocus()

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
        self.open_button.setEnabled(not task)
        self.home_button.setVisible(self.path is not None)
        self.home_button.setEnabled(not task)
        self.sidebar_toggle.setVisible(self.path is not None)
        self.sidebar_toggle.setEnabled(not task)
        self.export_button.setVisible(self.path is not None and not task)
        self.header.divider.setVisible(bool(self.path or task))
        self.cancel.setVisible(bool(task))
        self.bar.setVisible(bool(task))
        self.dismiss.setVisible(not task)
        if task:
            self.show_drop_highlight(False)
            self.timer.stop()
            self.editor.player.pause()
            self.editor.seek_timer.stop()
            self.editor.timeline.drag = self.editor.canvas.drag = None
            self.editor.canvas.space = False
            self.started = time.monotonic()
            self.bar.setRange(0, 0)
            self.logs.clear()
            self.reveal.hide()
            self.message(task + "…")

    def open_file(self, path):
        if self.task:
            return
        if not path.is_file():
            self.message("Choose a local video file.", True)
            return
        self.pending = path.absolute()
        self.busy("Reading video")
        self.runner.probe(self.pending)

    def export(self):
        if not self.path or self.task:
            return
        focus = QApplication.focusWidget()
        if focus:
            focus.clearFocus()
        job = self.validate()
        if not job:
            return
        self.editor.player.pause()
        suggestion = self.path.with_name(self.path.stem + "_compressed.mp4")
        dialog = QFileDialog(self, "Export Video", str(suggestion.parent), "MP4 video (*.mp4)")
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

    def make_preview(self):
        if not self.path or self.task:
            return
        if self.preview_path:
            self.use_preview(self.editor.player.source() != QUrl.fromLocalFile(str(self.preview_path)))
            return
        path = Path(self.previews.name) / f"preview-{time.time_ns()}.mp4"
        self.render(path, preview_command(self.path), self.editor.source.duration, preview=True)

    def use_preview(self, enabled):
        self.editor.set_media(self.preview_path if enabled else self.path)
        self.editor.proxy.setText("Show original" if enabled else "Use preview")
        self.editor.proxy.setToolTip("Switch preview quality. Export always uses the source.")

    def clear_preview(self):
        if self.preview_path:
            try:
                self.preview_path.unlink(missing_ok=True)
            except OSError as exc:
                self.logs.appendPlainText(str(exc))
            self.preview_path = None
            self.editor.proxy.setText("Create preview")
            self.editor.proxy.setToolTip("Create a temporary copy with frequent keyframes.")

    def render(self, path, args, duration, preview=False):
        self.busy("Creating preview" if preview else "Exporting")
        try:
            device = None if preview else self.devices.current
            if device:
                self.logs.appendPlainText(f"Render device — {device.label}")
            self.runner.render(self.path, path, args, duration, device.environment if device else None)
        except (OSError, RuntimeError, ValueError) as exc:
            self.finished(None, str(exc))

    def progress(self, fraction):
        self.bar.setRange(0, 1000)
        self.bar.setValue(int(fraction * 1000))
        self.message(f"{self.task}   ·   {time.monotonic() - self.started:.1f} s elapsed   ·   "
                     f"{self.runner.destination.name}")

    def finished(self, result, error):
        task = self.task
        if self.closing:
            self.busy(None)
            QTimer.singleShot(0, self.close)
            return
        if not error and task == "Reading video":
            self.path = self.pending
            self.editor.load(self.path, result)
            self.clear_preview()
            self.settings.load()
            self.setWindowTitle(self.path.name)
            self.header.filename.setText(self.path.name)
            self.header.filename.setToolTip(str(self.path))
            self.header.fileinfo.set_details((result.width, result.height), result.fps,
                                             timecode(result.duration), display_size(result.size_mb))
            self.header.fileinfo.show()
        if not error and task in ("Reading video", "Exporting"):
            self.saved_edits = self.settings.edit_state()
        self.busy(None)
        if self.path:
            self.pages.setCurrentWidget(self.editor)
            self.editor.timeline.setFocus()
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
            self.message(f"Saved {result.name}   ·   {display_size(size)}   ·   {delta:+.1f}%   ·   "
                         f"{time.monotonic() - self.started:.1f} s")
            self.status.setToolTip(str(result))
            self.reveal.show()

    def show_output(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output_path.parent)))

    def closeEvent(self, event):
        if self.runner.busy:
            event.ignore()
            if QMessageBox.question(self, TITLE, "Cancel processing and close the app?") == QMessageBox.Yes:
                self.closing = True
                self.runner.cancel()
            return
        if self.updates and not self.updates.prepare_exit():
            event.ignore()
            return
        self.editor.stop_media()
        self.previews.cleanup()
        super().closeEvent(event)

    def apply_bindings(self, bindings):
        self.editor.bindings = bindings
        for action, shortcut in self.shortcuts.items():
            shortcut.setKeys(bindings.keys[action])
        bindings.update_buttons(self)

    def device_changed(self):
        self.settings.set_device(self.devices.current)
        self.validate()

    def show_settings(self):
        self.editor.player.pause()
        dialog = Preferences(self, self.devices, self.shortcuts_path, self.editor.bindings)
        if dialog.exec():
            self.apply_bindings(dialog.bindings)
        dialog.deleteLater()
