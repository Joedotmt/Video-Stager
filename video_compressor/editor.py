"""Trim and crop workspace, transport and keyboard commands."""
from PySide6.QtCore import QEvent, QSignalBlocker, QSize, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtMultimedia import QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QFrame,
                               QLabel, QLineEdit, QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget)

from .encoder import expression, number
from .model import Crop, Cuts, Geometry, PreviewFrames, clamp, parse_time, timecode
from .playback import PreviewAudio
from .preview import Canvas
from .shortcuts import Bindings
from .timeline import SeekSlider, Timeline
from .widgets import ComboBox, button, field, row, time_font, transport_icon


WORKFLOWS = {
    "Timeline": "M2 5h7v5H2z M15 5h7v5h-7z M2 13h7v5H2z M15 13h5v5h-5z M9 2h6l-2 3v17h-2V5z",
    "Crop": "M5 2h3v14h14v3H5z M2 5h2v3H2z M9 5h10v10h-3V8H9z M16 20h3v2h-3z",
    "Scale": "M13 3h8v8h-2.5V7.3L14 12l-2-2 4.7-4.5H13z M3 13h2.5v3.7L10 12l2 2-4.7 4.5H11V21H3z",
    "Export": "M10.5 15V7.6L7.7 10.4 6 8.7l6-6 6 6-1.7 1.7-2.8-2.8V15z M3 14h2.5v4.5h13V14H21v7H3z",
}


class Editor(QWidget):
    changed = Signal()
    workflow_changed = Signal(str)
    notice = Signal(str)
    make_preview = Signal()

    def __init__(self):
        super().__init__()
        self.source = None
        self.bindings = Bindings()
        self.errors = {}
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.audio = PreviewAudio(self.player)
        self.loading = False
        self.player.setVideoSink(self.sink)
        self.canvas = Canvas()
        self.timeline = Timeline()
        self.seek_timer = QTimer(self, singleShot=True, interval=45)
        self.seek_timer.timeout.connect(self.send_seek)
        self.timeline.seek.connect(self.seek)
        self.timeline.scrub_finished.connect(self.finish_scrub)
        self.timeline.changed.connect(self.update_cuts)
        self.timeline.audio_changed.connect(self.select_audio)
        self.canvas.edited.connect(self.sync_size)
        self.canvas.pause.connect(self.player.pause)
        self.sink.videoFrameChanged.connect(self.frame_changed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.workflow = "Timeline"
        self.before_export = None
        self.zoom_controls = self.tools()
        self.build_strip()
        layout.addWidget(self.canvas, 1)
        self.scrubber = SeekSlider()
        self.scrubber.sliderMoved.connect(lambda frame: self.seek_display(frame, False))
        self.scrubber.sliderReleased.connect(self.finish_scrub)
        self.scrubber.valueChanged.connect(self.scrub_input)
        self.tracks = QFrame(objectName="tracks")
        tracks = QVBoxLayout(self.tracks)
        tracks.setContentsMargins(0, 0, 0, 0)
        tracks.setSpacing(0)
        tracks.addWidget(self.scrubber)
        tracks.addWidget(self.timeline)
        self.build_trim(tracks)
        self.scrubber.hide()
        self.canvas.setMinimumWidth(self.trim_bar.minimumWidth())
        self.canvas.setMinimumHeight(190 + self.zoom_controls.sizeHint().height() + 141 + self.trim_bar.sizeHint().height())
        self.canvas.set_panels(self.zoom_controls, self.tracks)
        layout.addWidget(self.transport())
        self.player.playbackStateChanged.connect(self.play_state)
        self.player.errorOccurred.connect(self.preview_error)
        self.player.mediaStatusChanged.connect(self.media_status)
        QApplication.instance().installEventFilter(self)

    def navigation(self, go_home, resume):
        group = QButtonGroup(self)
        self.tabs = {}
        shapes = {"Home": "M12 2 1 11h3v10h6v-7h4v7h6V11h3z", **WORKFLOWS}
        for i, (name, shape) in enumerate(shapes.items()):
            tab = QPushButton(name, checkable=True, objectName="workflow")
            tab.setIcon(transport_icon(shape))
            tab.setIconSize(QSize(16, 16))
            tab.setMinimumSize(104, 32)
            tab.setCursor(Qt.PointingHandCursor)
            group.addButton(tab)
            if name == "Home":
                self.home = tab
                tab.setChecked(True)
                tab.clicked.connect(go_home)
            else:
                tab.setToolTip(f"{name} (Ctrl+{i})")
                tab.clicked.connect(lambda checked, page=name: resume(page))
                self.tabs[name] = tab
        return row(None, self.home, *self.tabs.values(), None, name="workflows", margin=6, spacing=5)

    def tools(self):
        self.zoom = field("Preview zoom percent", 72)
        zoom_font = time_font()
        zoom_font.setHintingPreference(QFont.PreferFullHinting)
        self.zoom.setFont(zoom_font)
        self.zoom.setFixedWidth(max(72, self.zoom.fontMetrics().horizontalAdvance("6400.00") + 22))
        self.zoom.editingFinished.connect(self.zoom_input)
        self.canvas.zoomed.connect(self.show_zoom)
        return row(None,
                   button("−", lambda: self.canvas.zoom_by(.8), "Zoom out"),
                   self.zoom, "%", button("+", lambda: self.canvas.zoom_by(1.25), "Zoom in"),
                   button("Fit", self.canvas.fit, binding="fit_preview"), name="bar", margin=6, spacing=5)

    def show_zoom(self, factor):
        if not (self.zoom.hasFocus() and self.zoom.isModified()):
            text = f"{factor * 100:.2f}"
            if text != self.zoom.text():
                self.zoom.setText(text)

    def zoom_input(self):
        if not self.zoom.isModified():
            return
        self.zoom.setModified(False)
        try:
            self.canvas.zoom(number(self.zoom.text(), "Zoom", .01, 6400) / 100)
        except ValueError as exc:
            self.notice.emit(str(exc))
            self.canvas.zoomed.emit(self.canvas.scale)

    def build_strip(self):
        self.crop_fields = [field(label, 66) for label in ("Crop X", "Crop Y", "Crop width", "Crop height")]
        for i, widget in enumerate(self.crop_fields):
            widget.editingFinished.connect(lambda index=i: self.crop_input(index))
        self.ratio = ComboBox()
        self.ratio.addItems(["Free", "Original", "1:1", "16:9", "9:16", "4:3", "3:4"])
        self.ratio.activated.connect(self.fit_ratio)
        self.scale_fields = [field("Output width", 78), field("Output height", 78)]
        for i, widget in enumerate(self.scale_fields):
            widget.textEdited.connect(lambda text, index=i: self.scale_input(index, live=True))
            widget.editingFinished.connect(lambda index=i: self.scale_input(index))
        self.scale_result = QLabel(objectName="muted")
        self.scale_result.hide()
        self.lock = QCheckBox("Keep ratio")
        self.lock.toggled.connect(lambda checked: setattr(self.canvas, "locked", checked))
        x, y, w, h = self.crop_fields
        self.crop_strip = row("X", x, "Y", y, "Width", w, "Height", h, self.ratio,
                              button("Reset", self.reset_crop), name="strip", margin=5)
        self.scale_strip = row("Width", self.scale_fields[0], "Height", self.scale_fields[1], self.scale_result,
                               self.lock, button("Reset", self.reset_scale), name="strip", margin=5)
        for widget in self.crop_fields + self.scale_fields:
            widget.setMinimumWidth(45)
        for strip in (self.crop_strip, self.scale_strip):
            strip.setParent(self.canvas)
            strip.hide()
        self.canvas.selection.connect(self.show_strip)

    def show_strip(self, selected):
        self.crop_strip.setVisible(selected and self.canvas.tool == "Crop")
        self.scale_strip.setVisible(selected and self.canvas.tool == "Scale")

    def scrub_input(self, value):
        if self.source and not self.scrubber.isSliderDown():
            self.seek_display(value)

    def focus_workflow(self):
        (self.timeline if self.workflow == "Timeline" else self.canvas).setFocus()

    def show_workflow(self, name, animate=True):
        changing = self.workflow != name
        framing = None
        if changing and animate:
            if name == "Export":
                self.before_export = (self.canvas.framing() if self.workflow in ("Crop", "Scale")
                                      and not self.canvas.automatic else None)
            elif self.workflow == "Export":
                if name != "Timeline" and self.before_export:
                    framing = self.before_export
                    self.canvas.automatic = False
                self.before_export = None
            elif "Timeline" in (self.workflow, name) or not self.canvas.automatic:
                framing = self.canvas.framing()
        self.workflow = name
        self.tabs[name].setChecked(True)
        timeline = name == "Timeline"
        editing = name in ("Crop", "Scale")
        self.timeline.setVisible(timeline)
        self.trim_bar.setVisible(timeline)
        self.scrubber.setVisible(not timeline)
        self.canvas.strip = {"Crop": self.crop_strip, "Scale": self.scale_strip}.get(name)
        self.canvas.tool = name if editing else "Hand"
        self.canvas.select(editing)
        self.sync_preview()
        self.canvas.position_panels()
        self.workflow_changed.emit(name)
        if framing is not None:
            self.canvas.reframe(framing)
        elif changing or not animate:
            self.canvas.fit(animate=animate and changing)
        self.focus_workflow()

    def tool(self, tool):
        if tool != "Hand":
            self.show_workflow(tool)
            return
        if self.workflow in ("Crop", "Scale"):
            self.canvas.tool = self.workflow if self.canvas.tool == "Hand" else "Hand"
            self.canvas.select(self.canvas.tool != "Hand")
        self.canvas.setFocus()

    def transport(self):
        self.position = field("Playhead time", 118)
        self.position.editingFinished.connect(self.time_input)
        self.duration = QLabel()
        self.position.setFont(time_font())
        self.duration.setFont(time_font())
        self.position.setFixedWidth(max(118, self.position.fontMetrics().horizontalAdvance("00:00:00.000") + 22))
        self.play_button = button("", self.play, "Play or pause", binding="play")
        self.play_icon = transport_icon("M8 5l11 7-11 7z")
        self.pause_icon = transport_icon("M6 5h4v14H6z M14 5h4v14h-4z")
        self.play_state()
        back = button("", lambda: self.step(-1), "Previous frame", binding="previous")
        forward = button("", lambda: self.step(1), "Next frame", binding="next")
        back.setIcon(transport_icon("M17 5h2v14h-2z M15 5v14L5 12z"))
        forward.setIcon(transport_icon("M5 5h2v14H5z M9 5l10 7-10 7z"))
        for btn in (back, forward, self.play_button):
            btn.setAccessibleName(btn.toolTip())
        self.volume = QSlider(Qt.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(100)
        self.volume.setFixedWidth(100)
        self.volume.setAccessibleName("Preview volume")
        self.volume.valueChanged.connect(self.set_volume)
        speaker = "M2 9h4l5-4v14l-5-4H2z"
        self.sound_icon = transport_icon(speaker + " M14 8a5 5 0 0 1 0 8v-2.5a3 3 0 0 0 0-3z"
                                        " M16 4a9 9 0 0 1 0 16v-2.3a7 7 0 0 0 0-11.4z")
        self.muted_icon = transport_icon(speaker + " M14 9l1.4-1.4 3 3 3-3L23 9l-3.1 3 3.1 3-1.6 1.4-3-3-3 3L14 15l3-3z")
        self.mute = button("", self.toggle_mute)
        self.previous_volume = 100
        self.set_volume(self.volume.value())
        self.proxy = button("Create preview", lambda: self.make_preview.emit(),
                            "Create a temporary, easier to seek copy. Export always uses the source.")
        self.time_controls = row(self.position, self.duration, self.proxy, None, name="time", margin=0)
        right = row(None, self.mute, self.volume, name="view", margin=0)
        bar = row(self.time_controls, back, self.play_button, forward, right, name="playback", margin=7)
        bar.layout().setStretch(0, 1)
        bar.layout().setStretch(4, 1)
        return bar

    def build_trim(self, layout):
        self.label = QLabel()
        self.label.hide()
        self.boundaries = [field(f"Selected segment {k}", 115) for k in ("In", "Out")]
        for i, widget in enumerate(self.boundaries):
            widget.setFont(time_font())
            widget.setFixedWidth(max(115, widget.fontMetrics().horizontalAdvance("00:00:00.000") + 22))
            widget.editingFinished.connect(lambda index=i: self.boundary_input(index))
        self.length = QLabel(objectName="muted")
        self.length.setFont(time_font())
        self.length.hide()
        self.length.setToolTip("Selected segment duration")
        delete = button("", self.delete, binding="delete")
        delete.setAccessibleName("Delete selected segment")
        delete.setIcon(transport_icon("M5 7h14l-1 14H6z M3 4h6V2h6v2h6v2H3z M9 10v8h2v-8z M13 10v8h2v-8z"))
        self.inspector = row(self.label, "In", self.boundaries[0], "Out", self.boundaries[1], self.length,
                             delete, name="inspector", margin=0, spacing=4)
        self.mode = ComboBox()
        self.mode.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.mode.addItems(["Keep", "Remove"])
        self.mode.setAccessibleName("Marked segments")
        self.mode.setToolTip("Choose whether the export keeps or removes the marked segments.")
        self.mode.currentIndexChanged.connect(self.mode_changed)
        self.kept_only = QCheckBox("Skip cuts")
        self.kept_only.setToolTip("Play only the parts that will appear in the export.")
        self.divider = QFrame(objectName="divider")
        self.divider.setFixedSize(1, 20)
        self.mark_in = button("Set In", lambda: self.mark(True), binding="mark_in")
        self.mark_out = button("Set Out", lambda: self.mark(False), binding="mark_out")
        self.trim_bar = row(self.mark_in, self.mark_out,
                            button("Split", self.split, binding="split"),
                            button("Reset", self.reset_trim, "Clear trim points"),
                            self.divider, self.mode, self.kept_only, None, self.inspector, None,
                            button("−", lambda: self.zoom_timeline(.5), binding="zoom_out"),
                            button("+", lambda: self.zoom_timeline(2), binding="zoom_in"),
                            button("Fit", lambda: self.timeline.zoom_to(1), binding="fit_timeline"),
                            name="trimBar", spacing=3)
        self.trim_bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        layout.addWidget(self.trim_bar)
        # Measure the compact layout with both time fields present.
        self.trim_bar.setMinimumWidth(self.trim_bar.minimumSizeHint().width())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Reserve room for the selected segment even when the head is in a gap.
        # Otherwise controls jump back and forth during playback.
        room = self.width() - self.trim_bar.minimumWidth()
        compact = room < 110
        for i, action in enumerate(("Keep", "Remove")):
            self.mode.setItemText(i, action if compact else f"{action} marked")
        self.trim_bar.layout().setSpacing(3 if compact else 5)
        self.label.setVisible(room >= 200)
        self.length.setVisible(room >= 290)

    def load(self, path, source):
        self.before_export = None
        self.source = source
        self.clear_errors("Trim", self.boundaries)
        self.canvas.space = False
        self.model = Geometry(source)
        self.cuts = Cuts(source.frames)
        self.timeline.reset(source, self.cuts, path)
        self.canvas.reset(self.model)
        self.mode.setCurrentIndex(0)
        self.kept_only.setChecked(False)
        self.lock.setChecked(False)
        self.ratio.setCurrentIndex(0)
        self.update_cuts()
        self.show_workflow("Timeline", animate=False)
        self.set_head(0)
        self.sync_size()
        self.set_media(path)

    def set_media(self, path):
        self.seek_timer.stop()
        self.player.stop()
        self.audio.clear()
        self.loading = True
        self.player.setSource(QUrl.fromLocalFile(str(path)))

    def stop_media(self):
        self.seek_timer.stop()
        self.loading = False
        self.player.stop()
        self.audio.clear()
        self.player.setSource(QUrl())
        self.timeline.clear_audio()

    def media_status(self, status):
        if status == QMediaPlayer.LoadedMedia and self.loading:
            self.loading = False
            self.select_audio()
            self.player.pause()
            self.send_seek()
        elif status == QMediaPlayer.EndOfMedia and self.source:
            self.set_head(self.kept.source_frame(self.kept.frames) if self.trimmed and self.kept.frames else self.source.frames)

    def preview_error(self, error, message):
        if not self.source:
            return
        self.canvas.message = "Playback unavailable. Use Create preview to make a compatible copy."
        self.canvas.update()
        self.notice.emit(message)

    def select_audio(self):
        if not self.loading:
            self.audio.select(self.timeline.selected_audio)

    def set_volume(self, value):
        if value:
            self.previous_volume = value
        self.audio.set_volume(value / 100)
        tip = "Mute preview" if value else "Unmute preview"
        self.mute.setIcon(self.sound_icon if value else self.muted_icon)
        self.mute.setToolTip(tip)
        self.mute.setAccessibleName(tip)
        self.volume.setToolTip(f"Preview volume {value}%")

    def toggle_mute(self):
        self.volume.setValue(0 if self.volume.value() else self.previous_volume)

    def play_state(self):
        self.play_button.setIcon(self.pause_icon if self.player.isPlaying() else self.play_icon)

    @property
    def trimmed(self):
        return self.workflow != "Timeline" and bool(self.cuts.ranges)

    def sync_preview(self):
        # The timeline always addresses the source. All other tabs show the
        # joined output, including one full-length segment before any edits.
        source = self.source if self.workflow == "Timeline" else self.kept
        self.duration.setText("/ " + timecode(source.duration))
        self.scrubber.set_segments(self.kept.ends)
        self.play_button.setEnabled(bool(source.frames))
        if not source.frames:
            self.player.pause()
            self.canvas.frame = QVideoFrame()
            self.canvas.message = "No segments to preview"
            self.canvas.update_video()
        elif self.trimmed:
            head = self.timeline.playhead
            target = self.kept.next_kept(head)
            if target is None:
                target = self.kept.source_frame(0)
            if target != head:
                self.set_head(target)
                self.send_seek()
                return
        elif self.canvas.message == "No segments to preview":
            self.canvas.message = ""
            self.send_seek()
        self.update_clock()

    def display_frame(self):
        head = self.timeline.playhead
        return self.kept.display_frame(head) if self.trimmed else head

    def update_clock(self, *, force=False):
        frame = self.display_frame()
        if self.workflow != "Timeline" and not self.scrubber.isSliderDown():
            with QSignalBlocker(self.scrubber):
                self.scrubber.setValue(frame)
        if force or not self.position.hasFocus():
            duration = self.kept.duration if self.trimmed else self.source.duration
            self.position.setText(timecode(min(frame / self.source.fps, duration)))

    def seek_display(self, frame, final=True):
        if self.trimmed:
            frame = self.kept.source_frame(frame)
        if frame is not None:
            self.seek(frame, final)

    def set_head(self, frame):
        self.timeline.set_playhead(clamp(frame, 0, self.source.frames))
        if self.timeline.drag not in ("segment", "in", "out"):
            index = self.cuts.index_at(self.timeline.playhead)
            if index != self.cuts.selected:
                self.cuts.selected = index
                if "Trim" in self.errors:
                    self.changed.emit()
                self.update_inspector()
                self.timeline.update()
        self.update_clock()

    def send_seek(self):
        self.seek_timer.stop()
        frame = self.timeline.playhead
        if self.trimmed and self.kept.frames:
            frame = min(frame, self.kept.ranges[-1][1] - 1)
        seconds = self.source.seconds(frame)
        # A seek on the exact boundary can display the previous frame. Seek
        # just inside the requested frame while keeping edit times exact.
        ms = int(seconds * 1000) + (1 if 0 < seconds < self.source.duration else 0)
        self.player.setPosition(ms)
        self.audio.sync(seek=True)

    def seek(self, frame, final=True):
        self.player.pause()
        self.set_head(frame)
        if final:
            self.send_seek()
        elif not self.seek_timer.isActive():
            self.seek_timer.start()

    def finish_scrub(self):
        if self.seek_timer.isActive():
            self.send_seek()

    def step(self, delta):
        self.seek_display(self.display_frame() + delta)

    def time_input(self):
        # Hiding a focused panel can briefly move focus through the clock.
        # Its old source time is not a user seek into the joined preview.
        if not self.position.isModified():
            self.update_clock(force=True)
            return
        try:
            seconds = parse_time(self.position.text())
            frame = self.source.index(seconds)
            if self.trimmed and seconds >= self.kept.duration:
                frame = self.kept.frames
            self.seek_display(frame)
        except ValueError as exc:
            self.notice.emit(str(exc))
        self.update_clock(force=True)

    def play(self):
        if self.player.isPlaying():
            self.player.pause()
            return
        if self.trimmed or self.kept_only.isChecked():
            if not self.kept.frames:
                self.notice.emit("Keep at least one segment to preview.")
                return
            frame = self.kept.next_kept(self.timeline.playhead)
            if frame != self.timeline.playhead:
                self.seek(frame if frame is not None else self.kept.source_frame(0))
        elif self.timeline.playhead == self.source.frames:
            self.seek(0)
        # Adding the first audio output can restart decoding mid-stream.
        # Re-seek once after attaching it so playback starts on the playhead.
        attaching = bool(self.audio.tracks) and not self.player.audioOutput()
        if attaching:
            self.audio.attach_output(self.player)
        if attaching or self.seek_timer.isActive():
            self.send_seek()
        self.player.play()

    def frame_changed(self, video):
        if not self.source or not video.isValid():
            return
        # Keep the mark shortcuts on the presented frame, including at high frame rates.
        seconds = video.startTime() / 1e6 if video.startTime() >= 0 else self.player.position() / 1000
        frame = self.source.index(seconds)
        playing = self.player.isPlaying()
        if self.trimmed or (playing and self.kept_only.isChecked()):
            following = self.kept.next_kept(frame)
            if following != frame:
                if playing:
                    if following is None:
                        self.player.pause()
                        if self.kept.frames:
                            self.set_head(self.kept.ranges[-1][1])
                    elif following != self.timeline.playhead:
                        self.set_head(following)
                        self.send_seek()
                return
        self.canvas.present(video)
        if playing and frame != self.timeline.playhead:
            self.set_head(frame)

    def invalid(self, group, widget, error):
        widget.setStyleSheet("border: 1px solid #e97878")
        self.errors[group] = str(error)
        self.changed.emit()

    def clear_errors(self, group, fields):
        if self.errors.pop(group, None):
            for widget in fields:
                widget.setStyleSheet("")

    def update_ratio(self):
        m = self.model
        aspect = (0, m.source.width / m.source.height, 1, 16/9, 9/16, 4/3, 3/4)[self.ratio.currentIndex()]
        self.canvas.ratio = aspect * m.sy / m.sx

    def fit_ratio(self):
        self.update_ratio()
        self.model.crop = Crop.fit(self.source, self.canvas.ratio)
        self.sync_size()

    def reset_crop(self):
        self.ratio.setCurrentIndex(0)
        self.fit_ratio()

    def reset_scale(self):
        self.resize_output(self.model.crop.w, self.model.crop.h)

    def sync_size(self, editing=None):
        self.clear_errors("Crop", self.crop_fields)
        self.clear_errors("Scale", self.scale_fields)
        self.update_ratio()
        c = self.model.crop
        for widget, value in zip(self.crop_fields + self.scale_fields, (c.x, c.y, c.w, c.h, *self.model.size)):
            if widget is not editing and widget.text() != str(value):
                widget.setText(str(value))
        w, h = self.model.size
        if editing is None:
            self.scale_base = (w, h)
            self.scale_result.hide()
        else:
            self.scale_result.setText(f"= {w} × {h} px")
            self.scale_result.show()
        self.canvas.refresh()
        self.changed.emit()

    def crop_input(self, i):
        try:
            values = [expression(w.text()) for w in self.crop_fields]
            if not all(v.is_integer() for v in values):
                raise ValueError("Crop coordinates must be whole pixels.")
            crop = Crop(*map(int, values))
            crop.validate(self.source)
            if i >= 2:
                self.ratio.setCurrentIndex(0)
            self.model.crop = crop
            self.sync_size()
        except ValueError as exc:
            self.invalid("Crop", self.crop_fields[i], exc)

    def resize_output(self, w, h, editing=None):
        before = self.canvas.crop_rect()
        self.model.resize(w, h)
        self.canvas.anchor_resize(before)
        self.sync_size(editing)

    def scale_input(self, i, live=False):
        field = self.scale_fields[i]
        try:
            # Always scale from the last committed pair. Intermediate rounded
            # dimensions would otherwise change the locked ratio as you type.
            size = list(self.scale_base)
            value = expression(field.text())
            if self.lock.isChecked():
                size[1 - i] *= value / size[i]
            size[i] = value
            self.resize_output(*size, editing=field if live else None)
        except ValueError as exc:
            self.scale_result.hide()
            self.canvas.refresh()
            if not live:
                self.invalid("Scale", field, exc)

    def boundary_input(self, i):
        if self.cuts.selected is None:
            return
        try:
            seconds = parse_time(self.boundaries[i].text())
            if seconds > self.source.duration + .0005:
                raise ValueError("Point must be within the video.")
            self.cuts.boundary(self.cuts.selected, i == 0, self.source.index(seconds))
            self.update_cuts()
        except ValueError as exc:
            self.invalid("Trim", self.boundaries[i], exc)

    def mode_changed(self, index):
        self.cuts.remove = bool(index)
        self.update_cuts()

    def update_inspector(self):
        self.clear_errors("Trim", self.boundaries)
        s = self.cuts.selection
        self.inspector.setVisible(s is not None)
        seconds = self.source.seconds
        if s:
            self.label.setText(f"Segment {self.cuts.selected + 1}")
            self.boundaries[0].setText(timecode(seconds(s.start)))
            self.boundaries[1].setText(timecode(seconds(s.end)))
            self.length.setText(timecode(seconds(s.end) - seconds(s.start)))

    def update_cuts(self):
        self.update_inspector()
        visible = bool(self.cuts.ranges) or self.cuts.remove or self.kept_only.isChecked()
        for control in (self.mode, self.kept_only, self.divider):
            control.setVisible(visible)
        self.kept = PreviewFrames(self.source, self.cuts)
        self.timeline.update()
        self.changed.emit()

    def mark(self, is_in):
        try:
            self.cuts.mark(self.timeline.playhead, is_in)
            self.update_cuts()
        except ValueError as exc:
            self.notice.emit(str(exc))

    def split(self):
        try:
            self.cuts.split(self.timeline.playhead)
            self.update_cuts()
        except ValueError as exc:
            self.notice.emit(str(exc))

    def delete(self):
        self.cuts.delete()
        self.update_cuts()

    def reset_trim(self):
        self.cuts = Cuts(self.source.frames)
        self.cuts.remove = bool(self.mode.currentIndex())
        self.timeline.cuts = self.cuts
        self.update_cuts()

    def zoom_timeline(self, factor):
        self.timeline.zoom_to(self.timeline.target_zoom * factor)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.WindowDeactivate and obj is self.window():
            self.canvas.space = False
            self.timeline.drag = None
        if (event.type() not in (QEvent.KeyPress, QEvent.KeyRelease) or not self.source
                or not self.isVisible() or not self.isEnabled() or QApplication.activeWindow() != self.window()
                or QApplication.activePopupWidget()):
            return False
        # A modifier can be released before the key that started a pan.
        if event.type() == QEvent.KeyRelease:
            if self.canvas.space and event.key() == self.pan_key:
                if not event.isAutoRepeat():
                    self.canvas.space = False
                    if not self.canvas.panned:
                        self.play()
                return True
            return False
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QComboBox)):
            return False
        if event.key() == Qt.Key_Space and focus in self.timeline.audio_rows:
            return False
        action = self.bindings.match(event)
        if not action and event.modifiers() == Qt.ControlModifier and Qt.Key_1 <= event.key() <= Qt.Key_4:
            self.show_workflow(list(WORKFLOWS)[event.key() - Qt.Key_1])
            return True
        if action == "play":
            if not event.isAutoRepeat():
                self.pan_key = event.key()
                self.canvas.space, self.canvas.panned = True, False
            return True
        if not action or self.canvas.drag:
            return False
        if self.timeline.drag and not self.timeline.scrubbing:
            return False
        if action in ("select", "deselect"):
            if focus != self.canvas and not self.timeline.scrubbing:
                return False
            self.canvas.select(action == "select")
            return True
        direction = action.removeprefix("fast_")
        if direction in ("left", "right", "up", "down"):
            dx = (direction == "right") - (direction == "left")
            dy = (direction == "down") - (direction == "up")
            fast = action.startswith("fast_")
            if focus == self.canvas and self.canvas.selected:
                n = 10 if fast else 1
                self.canvas.nudge(dx * n, dy * n)
            elif dx and not isinstance(focus, QSlider):
                self.seek_display(self.display_frame() + round(self.source.fps * dx * (5 if fast else 1)))
            else:
                return False
            return True
        actions = {"mark_in": lambda: self.mark(True), "mark_out": lambda: self.mark(False),
                   "split": self.split, "delete": self.delete,
                   "previous": lambda: self.step(-1), "next": lambda: self.step(1),
                   "zoom_in": lambda: self.zoom_timeline(2), "zoom_out": lambda: self.zoom_timeline(.5),
                   "fit_timeline": lambda: self.timeline.zoom_to(1),
                   "hand": lambda: self.tool("Hand"), "crop": lambda: self.tool("Crop"),
                   "scale": lambda: self.tool("Scale"), "fit_preview": self.canvas.fit,
                   "start": lambda: self.seek_display(0), "end": lambda: self.seek_display(self.source.frames)}
        if action in actions:
            if action in ("mark_in", "mark_out", "split", "delete", "zoom_in", "zoom_out", "fit_timeline") and self.workflow != "Timeline":
                self.show_workflow("Timeline")
            actions[action]()
            return True
        return False
