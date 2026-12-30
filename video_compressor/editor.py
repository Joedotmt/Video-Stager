"""Trim and crop workspace, transport and keyboard commands."""
from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QSignalBlocker, QSize, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QFont, QShortcut
from PySide6.QtMultimedia import QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSizePolicy,
                               QSlider, QVBoxLayout, QWidget)

from .encoder import expression, number
from .model import Crop, Cuts, Geometry, PreviewFrames, clamp, parse_time
from .motion import ViewMotion
from .playback import PreviewAudio
from .preview import Canvas
from .shortcuts import Bindings
from .timeline import SeekSlider, Timeline, TrackGrip
from .widgets import ComboBox, VolumeSlider, button, field, reset_button, row, time_font, transport_icon


WORKFLOWS = {
    "Timeline": "M2 5h7v5H2z M15 5h7v5h-7z M2 13h7v5H2z M15 13h5v5h-5z M9 2h6l-2 3v17h-2V5z",
    "Crop": "M5 2h3v14h14v3H5z M2 5h2v3H2z M9 5h10v10h-3V8H9z M16 20h3v2h-3z",
    "Scale": "M13 3h8v8h-2.5V7.3L14 12l-2-2 4.7-4.5H13z M3 13h2.5v3.7L10 12l2 2-4.7 4.5H11V21H3z",
    "Export": "M10.5 15V7.6L7.7 10.4 6 8.7l6-6 6 6-1.7 1.7-2.8-2.8V15z M3 14h2.5v4.5h13V14H21v7H3z",
}


class TimelineMenu(QMenu):
    """A child overlay keeps the first outside click with its original target."""

    def __init__(self, editor, split, delete):
        track = editor.timeline
        super().__init__(editor)
        self.setWindowFlags(Qt.Widget)
        self.setAttribute(Qt.WA_NoMousePropagation)
        self.setObjectName("timelineMenu")
        self.editor = editor
        self.motion = ViewMotion(self, QEasingCurve.OutCubic)
        self.motion.changed.connect(self.animate)
        self.hide()
        self.stamp = self.addAction("")
        self.stamp.setEnabled(False)
        self.stamp.setFont(time_font())
        self.addSeparator()
        self.mark_out = self.addAction("Set Out", editor.mark_out.click)
        self.mark_in = self.addAction("Set In", editor.mark_in.click)
        self.divider = self.addSeparator()
        self.split = self.addAction("Split", split.click)
        self.remove = self.addAction("Delete", delete.click)
        self.commands = {"delete": self.remove, "split": self.split,
                         "mark_in": self.mark_in, "mark_out": self.mark_out}
        self.triggered.connect(self.hide)
        track.menu_requested.connect(self.open_at)

    def sync_playhead(self):
        track = self.editor.timeline
        frame = track.playhead
        self.stamp.setText(track.source.timecode(track.source.seconds(frame)))
        self.mark_in.setEnabled(frame < track.source.frames)
        self.mark_out.setEnabled(frame > 0)
        self.remove.setEnabled(track.cuts.selected is not None)
        if track.cuts.ranges:
            index = track.cuts.index_at(frame)
            self.split.setEnabled(index is not None and frame > track.cuts.ranges[index].start)
        else:
            self.split.setEnabled(0 < frame < track.source.frames)
        if self.isVisible() and track.scrubbing:
            self.target.setX(self.playhead_x())
            self.move(self.target.x(), self.y())

    def playhead_x(self):
        track = self.editor.timeline
        x = track.mapTo(self.editor, QPoint(round(track.x(track.playhead)), 0)).x()
        return clamp(x - self.width() // 2, 6, self.editor.width() - self.width() - 6)

    def open_at(self, pos):
        track = self.editor.timeline
        if not track.on_timeline(pos):
            return
        # Keep the rows stationary when the playhead crosses a gap.
        has_segments = bool(track.cuts.ranges)
        if self.remove.isVisible() != has_segments:
            self.remove.setVisible(has_segments)
            self.divider.setVisible(has_segments)
            self.insertAction(self.remove if has_segments else self.mark_out, self.split)
        self.sync_playhead()
        self.resize(self.sizeHint())
        anchor = track.mapTo(self.editor, pos)
        self.target = QPoint(self.playhead_x(), max(6, anchor.y() - self.height() - 10))
        self.held_at = None
        self.setActiveAction(None)
        self.animate(0)
        self.raise_()
        self.show()
        self.motion.start(115)
        QApplication.instance().installEventFilter(self)

    def animate(self, t):
        self.move(self.target + QPoint(0, round(8 * (1 - t))))
        if self.held_at is not None:
            self.highlight_held()

    def highlight_held(self):
        action = self.actionAt(self.mapFromGlobal(self.held_at))
        self.setActiveAction(action if action and action.isEnabled() and not action.isSeparator() else None)

    def finish_drag(self):
        self.held_at = None
        if self.editor.timeline.scrubbing:
            self.editor.timeline.end_drag()
            self.editor.finish_scrub()

    def hideEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        self.motion.stop()
        self.finish_drag()
        super().hideEvent(event)

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            if not self.rect().contains(self.mapFromGlobal(event.globalPosition().toPoint())):
                self.hide()
        elif obj is self.editor.timeline and (
                (kind == QEvent.MouseMove and event.buttons() & Qt.RightButton) or
                (kind == QEvent.MouseButtonRelease and event.button() == Qt.RightButton)):
            # Let the timeline scrub horizontally. Moving up into the menu
            # freezes the playhead so aiming at a row cannot change the edit.
            point = event.globalPosition().toPoint()
            local = self.mapFromGlobal(point)
            # Keep the gap below the menu even during the opening animation.
            if not self.rect().contains(local) or local.y() + self.y() >= self.target.y() + self.height():
                if self.held_at is not None:
                    self.held_at = None
                    self.setActiveAction(None)
                return False
            self.held_at = point
            self.highlight_held()
            if kind == QEvent.MouseButtonRelease:
                self.finish_drag()
                action = self.activeAction()
                if action:
                    action.trigger()
            return True
        elif kind in (QEvent.Wheel, QEvent.Shortcut, QEvent.WindowDeactivate):
            self.hide()
        elif kind in (QEvent.Resize, QEvent.Hide) and obj == self.editor.timeline:
            self.hide()
        elif kind == QEvent.KeyPress and isinstance(obj, QWidget):
            if event.key() == Qt.Key_Escape:
                self.hide()
                return True
            action = self.commands.get(self.editor.bindings.match(event))
            if action:
                if action.isVisible() and action.isEnabled():
                    action.trigger()
                return True
            if event.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Return, Qt.Key_Enter):
                super().keyPressEvent(event)
                return True
            if event.key() not in (Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta):
                self.hide()
        return False


class Editor(QWidget):
    changed = Signal()
    workflow_changed = Signal(str)
    notice = Signal(str)
    make_preview = Signal()

    def __init__(self, lang):
        super().__init__()
        self.lang = lang
        self.source = None
        self.bindings = Bindings()
        self.bound_buttons = {}
        self.held_buttons = {}
        self.errors = {}
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.audio = PreviewAudio(self.player)
        self.loading = False
        self.player.setVideoSink(self.sink)
        self.canvas = Canvas(lang)
        self.timeline = Timeline(lang)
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
        self.power_user = False
        self.before_export = None
        self.density = 0
        self.zoom_controls = self.tools()
        self.build_strip()
        layout.addWidget(self.canvas, 1)
        self.scrubber = SeekSlider(lang)
        self.scrubber.sliderMoved.connect(lambda frame: self.seek_display(frame, False))
        self.scrubber.sliderReleased.connect(self.finish_scrub)
        self.scrubber.valueChanged.connect(self.scrub_input)
        self.tracks = QFrame(objectName="tracks")
        self.tracks.setFocusPolicy(Qt.ClickFocus)
        tracks = QVBoxLayout(self.tracks)
        tracks.setContentsMargins(0, 0, 0, 0)
        tracks.setSpacing(0)
        tracks.addWidget(self.scrubber)
        self.grip = TrackGrip(self.canvas, self.timeline)
        self.grip.hide()
        tracks.addWidget(self.grip)
        tracks.addWidget(self.timeline)
        self.build_trim(tracks)
        self.scrubber.hide()
        self.canvas.setMinimumHeight(190 + self.zoom_controls.sizeHint().height() + 141 + self.trim_bar.sizeHint().height())
        self.canvas.set_panels(self.zoom_controls, self.tracks)
        self.playback = self.transport()
        layout.addWidget(self.playback)
        self.player.playbackStateChanged.connect(self.play_state)
        self.player.errorOccurred.connect(self.preview_error)
        self.player.mediaStatusChanged.connect(self.media_status)
        QApplication.instance().installEventFilter(self)

    def retranslate(self):
        for index, name in enumerate(("Free", "Original")):
            self.ratio.setItemText(index, self.lang(name))
        if self.source and self.cuts.selection:
            self.label.setText(self.lang("Segment {number}", number=self.cuts.selected + 1))
        self.volume_caption(self.volume.value())
        self.space_trim()
        self.timeline.set_density(self.density)
        self.timeline.update()
        self.scrubber.update()
        self.canvas.update()

    def navigation(self, logo, resume):
        group = QButtonGroup(self)
        # Home is reached through the logo. It clears the active workflow tab.
        group.addButton(logo)
        logo.setCheckable(True)
        logo.setChecked(True)
        self.tabs = {}
        for name, shape in WORKFLOWS.items():
            tab = QPushButton(name, checkable=True, objectName="workflow")
            tab.setIcon(transport_icon(shape))
            tab.setIconSize(QSize(16, 16))
            tab.setMinimumSize(104, 32)
            tab.setCursor(Qt.PointingHandCursor)
            group.addButton(tab)
            tab.clicked.connect(lambda checked, page=name: resume(page))
            self.tabs[name] = tab
        return row(None, *self.tabs.values(), None, name="workflows", margin=6, spacing=5)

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
                   button("Fit", self.canvas.fit, binding="fit_preview"), None, name="bar", margin=6, spacing=5)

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
                              reset_button(self.reset_crop, "Reset crop"), name="strip", margin=5)
        self.scale_strip = row("Width", self.scale_fields[0], "Height", self.scale_fields[1], self.scale_result,
                               self.lock, reset_button(self.reset_scale, "Reset scale"), name="strip", margin=5)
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

    @property
    def workflows(self):
        return ("Crop", "Scale") if self.power_user else tuple(WORKFLOWS)

    @property
    def uses_timeline(self):
        return self.power_user or self.workflow == "Timeline"

    def show_workflow(self, name, animate=True, *, relayout=False):
        changing = self.workflow != name
        framing = None
        if relayout:
            self.before_export = None
        elif changing and animate:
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
        timeline = self.uses_timeline
        editing = name in ("Crop", "Scale")
        self.timeline.setVisible(timeline)
        self.grip.setVisible(timeline and self.density > 0)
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
        elif changing or relayout or not animate:
            self.canvas.fit(animate=animate)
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
        self.volume = VolumeSlider()
        self.volume.valueChanged.connect(self.set_volume)
        speaker = "M2 9h4l5-4v14l-5-4H2z"
        self.sound_icon = transport_icon(speaker + " M14 8a5 5 0 0 1 0 8v-2.5a3 3 0 0 0 0-3z"
                                        " M16 4a9 9 0 0 1 0 16v-2.3a7 7 0 0 0 0-11.4z")
        self.muted_icon = transport_icon(speaker + " M14 9l1.4-1.4 3 3 3-3L23 9l-3.1 3 3.1 3-1.6 1.4-3-3-3 3L14 15l3-3z")
        self.mute = button("", self.toggle_mute)
        self.mute.setObjectName("mute")
        self.mute.setFixedWidth(36)
        self.mute.setCursor(Qt.PointingHandCursor)
        self.mute.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self.volume_box = row(self.mute, self.volume, name="volume", margin=0, spacing=0)
        self.volume_box.layout().setContentsMargins(0, 0, 0, 0)
        self.volume_box.setFixedHeight(26)
        self.previous_volume = 100
        self.set_volume(self.volume.value())
        self.proxy = button("Create preview", lambda: self.make_preview.emit(),
                            "Create a temporary, easier to seek copy. Export always uses the source.")
        self.duration.setObjectName("muted")
        self.time_controls = row(None, self.position, self.duration, name="time", margin=0)
        self.sound_controls = row(self.volume_box, self.proxy, None, name="view", margin=0)
        self.shuttle = (back, self.play_button, forward)
        bar = row(self.time_controls, *self.shuttle, self.sound_controls, name="playback", margin=7)
        bar.layout().setStretch(0, 1)
        bar.layout().setStretch(4, 1)
        return bar

    def build_trim(self, layout):
        self.label = QLabel(objectName="segmentName")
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
        self.duration_caption = QLabel("Duration", objectName="muted")
        self.duration_caption.hide()
        delete = button("", self.delete, binding="delete")
        delete.setAccessibleName("Delete selected segment")
        delete.setIcon(transport_icon("M5 7h14l-1 14H6z M3 4h6V2h6v2h6v2H3z M9 10v8h2v-8z M13 10v8h2v-8z"))
        self.inspector = row(self.label, "In", self.boundaries[0], "Out", self.boundaries[1],
                             self.duration_caption, self.length, delete, name="inspector", margin=0, spacing=4)
        self.inspector.setAccessibleName("Selected segment")
        self.inspector.layout().setContentsMargins(5, 1, 2, 1)
        self.inspector.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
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
        split = button("Split", self.split, binding="split")
        self.timeline_menu = TimelineMenu(self, split, delete)
        self.trim_actions = (self.mark_in, self.mark_out, split,
                             reset_button(self.reset_trim, "Clear trim points"))
        self.clear_marks = self.trim_actions[-1]
        self.timeline_zoom = (button("−", lambda: self.zoom_timeline(.5), binding="zoom_out"),
                              button("+", lambda: self.zoom_timeline(2), binding="zoom_in"),
                              button("Fit", lambda: self.timeline.zoom_to(1), binding="fit_timeline"))
        self.trim_bar = row(name="trimBar", spacing=3)
        self.trim_bar.layout().setContentsMargins(9, 3, 9, 3)
        self.trim_bar.setMinimumHeight(self.mark_in.sizeHint().height() + 12)
        self.arrange_trim(0)
        self.trim_bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        layout.addWidget(self.trim_bar)
        # Measure the compact layout with both time fields present.
        self.trim_bar.setMinimumWidth(self.trim_bar.minimumSizeHint().width())

    def arrange_trim(self, density):
        layout = self.trim_bar.layout()
        while layout.count():
            layout.takeAt(0)
        if density:
            left, right = QHBoxLayout(), QHBoxLayout()
            left.setSpacing(12)
            left.addStretch()
            left.addWidget(self.clear_marks)
            left.addWidget(self.mode)
            left.addWidget(self.kept_only)
            left.addWidget(self.divider)
            left.addSpacing(10)
            right.addWidget(self.inspector)
            right.addStretch()
            gap = 5 + density
            items = (left, gap, self.mark_in, gap, self.mark_out, gap, self.trim_actions[2], 38,
                     self.timeline_zoom[0], gap, self.timeline_zoom[1], gap, self.timeline_zoom[2], 36, right)
        else:
            items = (*self.trim_actions, self.divider, self.mode, self.kept_only,
                     None, self.inspector, None, *self.timeline_zoom)
        for item in items:
            if item is None:
                layout.addStretch()
            elif isinstance(item, int):
                layout.addSpacing(item)
            elif isinstance(item, QHBoxLayout):
                layout.addLayout(item, 1)
            else:
                layout.addWidget(item)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.space_trim()

    def space_trim(self):
        # Reserve room for the selected segment even when the head is in a gap.
        # Otherwise controls jump back and forth during playback.
        room = self.width() - self.trim_bar.minimumWidth()
        label_room = room - 110  # Allow for the expanded mode selector and spacing.
        compact = label_room < 0
        self.timeline_zoom[-1].setText(self.lang("Fit timeline" if self.density else "Fit"))
        actions = ("Keep", "Remove") if compact else ("Keep marked", "Remove marked")
        for i, action in enumerate(actions):
            self.mode.setItemText(i, self.lang(action))
        metrics = self.mode.fontMetrics()
        self.mode.setFixedWidth(max(metrics.horizontalAdvance(self.mode.itemText(i)) for i in (0, 1)) + 41)
        self.trim_bar.layout().setSpacing(0 if self.density else 3 if compact else 5)
        sample = self.lang("Segment {number}", number=99)
        self.label.setVisible(label_room >= self.label.fontMetrics().horizontalAdvance(sample))
        # Keep the center buttons stationary when a segment becomes selected.
        long_times = self.source and self.source.duration >= 3600
        show_length = (self.width() >= (1910 if long_times else 1730)
                       if self.density else room >= 410)
        self.duration_caption.setVisible(show_length)
        self.length.setVisible(show_length)

    def size_time_fields(self):
        sample = self.source.timecode(self.source.duration) if self.source else "00:00:00.000"
        for field in [self.position, *self.boundaries]:
            field.ensurePolished()
            field.setFixedWidth(field.fontMetrics().horizontalAdvance(sample) + 22 + 2 * self.density)

    def load(self, path, source):
        self.before_export = None
        self.source = source
        self.size_time_fields()
        self.space_trim()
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
        self.show_workflow(self.workflows[0], animate=False)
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
        self.mute.setIcon(self.sound_icon if value else self.muted_icon)
        self.volume_caption(value)

    def volume_caption(self, value):
        tip = self.lang("Mute preview" if value else "Unmute preview")
        self.mute.setToolTip(tip)
        self.mute.setAccessibleName(tip)
        self.volume.setToolTip(self.lang("Preview volume {value}%", value=value))

    def toggle_mute(self):
        self.volume.setValue(0 if self.volume.value() else self.previous_volume)

    def play_state(self):
        self.play_button.setIcon(self.pause_icon if self.player.isPlaying() else self.play_icon)

    @property
    def trimmed(self):
        return not self.uses_timeline and bool(self.cuts.ranges)

    def sync_preview(self):
        # A visible timeline always addresses the source, including cut material.
        source = self.source if self.uses_timeline else self.kept
        self.duration.setText("/ " + self.source.timecode(source.duration))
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
        if self.timeline_menu.isVisible():
            self.timeline_menu.sync_playhead()
        if not self.uses_timeline and not self.scrubber.isSliderDown():
            with QSignalBlocker(self.scrubber):
                self.scrubber.setValue(frame)
        if force or not self.position.hasFocus():
            duration = self.kept.duration if self.trimmed else self.source.duration
            self.position.setText(self.source.timecode(min(frame / self.source.fps, duration)))

    def seek_display(self, frame, final=True):
        if self.trimmed:
            frame = self.kept.source_frame(frame)
        if frame is not None:
            self.seek(frame, final)

    def set_head(self, frame, *, seeking=False):
        self.timeline.set_playhead(clamp(frame, 0, self.source.frames), seeking=seeking)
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
        self.set_head(frame, seeking=True)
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
        self.inspector.setObjectName("removedSegment" if index else "inspector")
        self.inspector.style().unpolish(self.inspector)
        self.inspector.style().polish(self.inspector)
        self.label.setStyleSheet("color:#ffb8b8" if index else "")
        self.update_cuts()

    def update_inspector(self):
        self.clear_errors("Trim", self.boundaries)
        s = self.cuts.selection
        self.inspector.setVisible(s is not None)
        seconds = self.source.seconds
        if s:
            self.label.setText(self.lang("Segment {number}", number=self.cuts.selected + 1))
            self.boundaries[0].setText(self.source.timecode(seconds(s.start)))
            self.boundaries[1].setText(self.source.timecode(seconds(s.end)))
            self.length.setText(self.source.timecode(seconds(s.end) - seconds(s.start)))

    def update_cuts(self):
        self.update_inspector()
        visible = bool(self.cuts.ranges) or self.cuts.remove or self.kept_only.isChecked()
        for control in (self.mode, self.kept_only, self.divider):
            control.setVisible(visible)
        self.clear_marks.setVisible(not self.density or bool(self.cuts.ranges))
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
        if self.cuts.split(self.timeline.playhead):
            self.update_cuts()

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

    def show_key(self, key, button):
        if button and button.isVisible() and button.isEnabled():
            if self.held_buttons.get(key) is not button:
                self.release_key(key)
            self.held_buttons[key] = button
            button.setDown(True)

    def release_key(self, key):
        button = self.held_buttons.pop(key, None)
        if button and button not in self.held_buttons.values():
            button.setDown(False)

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Shortcut and isinstance(obj, QShortcut) and not event.isAmbiguous():
            button = self.bound_buttons.get(obj.property("binding"))
            if button and obj.parent().window() is self.window():
                self.show_key(event.key()[0].key(), button)
                if button.isDown():
                    button.repaint()
        if kind == QEvent.KeyRelease and not event.isAutoRepeat() and self.held_buttons:
            self.release_key(event.key())
            if event.nativeScanCode():
                self.release_key(-event.nativeScanCode())
        if self.held_buttons and kind in (QEvent.Hide, QEvent.EnabledChange):
            for key, btn in tuple(self.held_buttons.items()):
                if obj == btn and (kind == QEvent.Hide or not btn.isEnabled()):
                    self.release_key(key)
        if kind == QEvent.WindowDeactivate and obj is self.window():
            for key in tuple(self.held_buttons):
                self.release_key(key)
            self.canvas.space = False
            self.timeline.end_drag()
        if (kind not in (QEvent.KeyPress, QEvent.KeyRelease) or not self.source
                or not self.isVisible() or not self.isEnabled() or QApplication.activeWindow() != self.window()
                or QApplication.activePopupWidget()):
            return False
        # A modifier can be released before the key that started a pan.
        if kind == QEvent.KeyRelease:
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
        # A physical key can produce a different character after Shift is released.
        key = -event.nativeScanCode() or event.key()
        if not action and event.modifiers() == Qt.ControlModifier and Qt.Key_1 <= event.key() <= Qt.Key_4:
            index = event.key() - Qt.Key_1
            if index >= len(self.workflows):
                return False
            self.show_workflow(self.workflows[index])
            self.show_key(key, self.tabs[self.workflow])
            return True
        if action == "play":
            if not event.isAutoRepeat():
                self.show_key(key, self.play_button)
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
            if not self.uses_timeline and action in ("mark_in", "mark_out", "split", "delete", "zoom_in", "zoom_out", "fit_timeline"):
                self.show_workflow("Timeline")
            self.show_key(key, self.bound_buttons.get(action))
            actions[action]()
            return True
        return False
