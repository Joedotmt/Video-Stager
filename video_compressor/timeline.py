"""Source timeline and joined preview scrubber."""
from bisect import bisect_right
import math

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QContextMenuEvent, QFontMetrics, QPainter, QPen, QPixmap, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QCheckBox, QScrollBar, QSlider, QWidget

from .localization import Language
from .model import clamp, nearest
from .motion import ViewMotion
from .waveform import Waveform
from .widgets import time_font


def ruler_steps(source):
    """Each finer division keeps all the ticks from the previous one."""
    steps = [1, 5, 10, 30, 60, 300, 600, 1800, 3600]
    while steps[-1] < source.duration:
        steps.append(steps[-1] * 2)
    steps.reverse()
    frames = max(1, round(source.fps))
    for divisor in (2, 3, 5):
        while frames % divisor == 0:
            steps.append(steps[-1] / divisor)
            frames //= divisor
    if frames > 1:
        steps.append(steps[-1] / frames)
    return steps


class SeekSlider(QSlider):
    """Seek in the joined output, drawing a separate block for each retained piece."""

    def __init__(self, lang):
        super().__init__(Qt.Horizontal, objectName="scrubber")
        self.lang = lang
        self.ends = ()
        self.setAccessibleName("Seek video")
        self.setFixedHeight(42)
        self.setCursor(Qt.PointingHandCursor)

    def set_segments(self, ends):
        self.ends = ends
        with QSignalBlocker(self):
            self.setRange(0, ends[-1] if ends else 0)
        self.setEnabled(bool(ends))
        self.update()

    def paintEvent(self, event):
        if not self.ends:
            return super().paintEvent(event)
        with QPainter(self) as p:
            unit = (self.width() - 36) / self.maximum()
            offset = 0
            frame = min(self.value(), self.maximum() - 1)
            for i, end in enumerate(self.ends, 1):
                length = end - offset
                box = QRectF(18 + unit * offset, 9, max(1, unit * length - 2), self.height() - 16)
                active = offset <= frame < end
                p.setPen(QColor("#b7cdff" if active else "#88919c"))
                p.setBrush(QColor("#345a92" if active else "#373a40"))
                p.drawRect(box)
                if box.width() >= 32:
                    p.setPen(QColor("#ecf3ff"))
                    label = self.lang("Segment {number}", number=i) if box.width() >= 108 else str(i)
                    p.drawText(box.adjusted(10, 0, -4, 0), Qt.AlignVCenter, label)
                offset = end
            x = 18 + self.value() * unit
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#73b6ff"))
            p.drawRect(QRectF(x - 1, 5, 2, self.height() - 8))
            p.drawRect(QRectF(x - 4, 4, 8, 5))

    def scrub(self, event):
        width = max(1, self.width() - 36)
        self.setSliderPosition(round(self.maximum() * (event.position().x() - 18) / width))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setFocus()
            self.setSliderDown(True)
            self.scrub(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self.scrub(event)

    def mouseReleaseEvent(self, event):
        if self.isSliderDown():
            self.scrub(event)
            self.setSliderDown(False)


class TrackGrip(QWidget):
    """Resize the waveform without interrupting playback or seeking on the ruler."""

    def __init__(self, canvas, timeline):
        super().__init__()
        self.canvas, self.timeline = canvas, timeline
        self.setFixedHeight(10)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setCursor(Qt.SizeVerCursor)
        self.setAccessibleName("Resize timeline")
        self.start = None

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#222"))
            p.fillRect(self.width() // 2 - 27, 4, 54, 2, QColor("#a6c4ff" if self.underMouse() else "#686868"))

    def enterEvent(self, event):
        self.update()

    def leaveEvent(self, event):
        self.update()

    def adjust(self, value):
        t, c = self.timeline, self.canvas
        value = clamp(value, -12 * t.density, min(120 * t.density, c.height() // 4))
        if t.extra == value:
            return
        old = c.center()
        t.extra = value
        t.setMaximumHeight(t.sizeHint().height())
        t.updateGeometry()
        c.position_panels()
        if c.automatic:
            c.auto_fit()
        else:
            c.motion.finish()
            c.origin += c.center() - old
            c.refresh()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.start = event.globalPosition().y()
            self.initial = self.timeline.extra

    def mouseMoveEvent(self, event):
        if self.start is not None:
            self.adjust(self.initial + round(self.start - event.globalPosition().y()))

    def mouseReleaseEvent(self, event):
        self.start = None

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.start = None
            self.adjust(0)


class TrackDivider(QWidget):
    """A wide hit area around the thin divider keeps resizing separate from seeking."""

    def __init__(self, timeline):
        super().__init__(timeline)
        self.setCursor(Qt.SplitHCursor)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setAccessibleName("Resize track names")
        self.setToolTip("Drag to resize track names. Double-click to restore automatic width.")
        self.setAttribute(Qt.WA_Hover)
        self.offset = None

    def paintEvent(self, event):
        x = self.width() // 2
        active = self.underMouse() or self.offset is not None
        with QPainter(self) as p:
            p.fillRect(x, 0, 1, self.height(), QColor("#6684ae" if active else "#393939"))
            p.fillRect(x - 1, self.height() // 2 - 13, 3, 26, QColor("#a6c4ff" if active else "#656565"))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.offset = event.position().x() - self.width() // 2
            self.update()

    def mouseMoveEvent(self, event):
        if self.offset is not None:
            self.parentWidget().set_label_width(round(self.x() + event.position().x() - self.offset))

    def mouseReleaseEvent(self, event):
        self.offset = None
        self.update()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.offset = None
            self.parentWidget().set_label_width(None)


class AudioRow(QCheckBox):
    """Include this track in playback and export, keeping its waveform visible."""

    def __init__(self, parent, track):
        super().__init__(parent)
        self.track = track
        self.waveform = None
        self.cache = None
        self.finished = False
        self.setFocusPolicy(Qt.TabFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        self.setChecked(track.index == 0)

    def retranslate(self):
        parent = self.parentWidget()
        track = self.track
        name = track.title or track.language
        number = track.index + 1
        if name:
            self.label = f"{number}  {name}"
        else:
            self.label = parent.lang("Audio" if len(parent.audio_rows) == 1 else "Audio {number}", number=number)
        description = parent.lang("Play and export audio track {number}", number=number)
        if name:
            description += f" · {name}"
        self.setAccessibleName(description)
        self.setToolTip(f"{description} · {track.kbps} kbps")

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        timeline = self.parentWidget()
        size = timeline.check_size
        top = (self.height() - size) // 2
        active = self.underMouse() or self.hasFocus()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor("#c9dcff" if active else "#9ca4af"), 1.5))
            p.setBrush(QColor("#41464e" if active else "#242424"))
            if self.isChecked():
                p.setPen(QPen(QColor("#cee0ff" if active else "#86aaff"), 1.5))
                p.setBrush(QColor("#527ef8" if active else "#3964cf"))
            p.drawRoundedRect(QRectF(1, top + 1, size - 2, size - 2), 3, 3)
            if self.isChecked():
                p.setPen(QPen(Qt.white, 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawPolyline(QPolygonF([QPointF(size * u, top + size * v)
                                          for u, v in ((.24, .52), (.43, .71), (.76, .31))]))
            p.setPen(QColor("#ffffff" if active else "#dedede"))
            left = timeline.label_left - self.x()
            p.drawText(self.rect().adjusted(left, 0, 0, 0), Qt.AlignVCenter | Qt.TextHideMnemonic, self.text())

    def refresh(self):
        self.cache = None
        self.parentWidget().update()

    def done(self):
        self.finished = True
        self.refresh()
        self.parentWidget().start_next_waveform()

    def stop(self):
        if self.waveform:
            self.waveform.close()
        self.hide()
        self.deleteLater()


class EdgeGlow:
    """Feedback at a scroll limit without moving the time coordinates."""

    def __init__(self, timeline, side):
        self.timeline, self.side = timeline, side
        self.motion = ViewMotion(timeline, QEasingCurve.OutCubic)
        self.motion.changed.connect(self.animate)
        self.strength = self.target = 0
        self.held = False

    def trigger(self, distance=65):
        if not self.timeline.isVisible() or not self.timeline.window().windowHandle():
            return
        self.held = bool(self.timeline.drag)
        level = min(1., .48 + abs(distance) / 235)
        if self.target == level:
            return
        self.start, self.target = self.strength, level
        self.motion.start(85)

    def release(self, *, retract=False):
        self.held = False
        if self.target and (retract or not self.motion.active):
            self.start, self.target = self.strength, 0
            self.motion.start(190 if retract else 550)

    def clear(self):
        self.motion.stop()
        self.held = False
        self.strength = self.target = 0

    def animate(self, t):
        self.strength = self.start + (self.target - self.start) * t
        track = self.timeline
        x = track.gutter if self.side == 1 else track.gutter + track.viewport - 84
        track.update(x, 0, 84, track.height())
        if t >= 1 and not self.held:
            self.release()

    def paint(self, painter, x, top, bottom):
        if not self.strength:
            return
        height = (bottom - top) / 2
        depth = (32 + 8 * self.timeline.density) * (.24 + .76 * self.strength)
        painter.save()
        painter.translate(x, top + height)
        painter.scale(self.side * depth, height)
        painter.setOpacity(self.strength)
        glow = QRadialGradient(0, 0, 1)
        glow.setColorAt(0, QColor(194, 222, 255, 195))
        glow.setColorAt(.46, QColor(126, 177, 255, 116))
        glow.setColorAt(.84, QColor(96, 148, 255, 59))
        glow.setColorAt(1, QColor(91, 138, 248, 0))
        painter.fillRect(QRectF(0, -1, 1, 2), glow)
        painter.restore()


class Timeline(QWidget):
    seek = Signal(int, bool)  # frame, final
    menu_requested = Signal(QPoint)
    scrub_finished = Signal()
    changed = Signal()
    audio_changed = Signal()
    track_top = 34
    gap = 3

    def __init__(self, lang=None):
        super().__init__()
        self.lang = lang or Language()
        self.audio_rows = []
        self.density = 0
        self.extra = 0
        self.nav_hover = None
        self._previous_viewport = 0
        self.label_width = None
        self.divider = TrackDivider(self)
        self.track_scroll = QScrollBar(Qt.Vertical, self, objectName="trackScroll")
        self.track_scroll.setAccessibleName("Scroll audio tracks")
        self.track_scroll.setFocusPolicy(Qt.TabFocus)
        self.track_scroll.valueChanged.connect(self._position_rows)
        self.track_scroll.hide()
        self.set_density(0)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAccessibleName("Video timeline")
        self.source = None
        self.drag = None
        self.playhead = 0
        self.motion = ViewMotion(self, QEasingCurve.OutCubic)
        self.motion.changed.connect(self.interpolate_view)
        self.start_glow, self.end_glow = EdgeGlow(self, 1), EdgeGlow(self, -1)
        self.zoom = self.target_zoom = 1.0
        self.offset = self.target_offset = 0.0

    def reset(self, source, cuts, path=None):
        self.start_glow.clear()
        self.end_glow.clear()
        self.clear_audio()
        self.source, self.cuts = source, cuts
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.ruler_steps = ruler_steps(source)
        self.nav_hover = None
        self.playhead = 0
        self.drag = None
        self.motion.stop()
        self.zoom = self.target_zoom = 1.0
        self.offset = self.target_offset = 0.0
        self._previous_viewport = 0
        self.path = path
        for track in source.audio_tracks:
            row = AudioRow(self, track)
            row.toggled.connect(self._audio_toggled)
            self.audio_rows.append(row)
        self.track_scroll.setValue(0)
        self.set_density(self.density)
        self.next_track = 0
        if path is not None:
            # Limit parallel FFmpeg processes on sources with many tracks.
            for _ in range(min(3, len(self.audio_rows))):
                self.start_next_waveform()

    def start_next_waveform(self):
        if self.next_track < len(self.audio_rows):
            row = self.audio_rows[self.next_track]
            self.next_track += 1
            row.waveform = Waveform(row, self.source.duration)
            row.waveform.updated.connect(row.refresh)
            row.waveform.complete.connect(row.done)
            row.waveform.load(self.path, row.track.index)

    def clear_audio(self):
        rows, self.audio_rows = self.audio_rows, []
        self.visible_rows = []
        for row in rows:
            row.stop()

    @property
    def selected_audio(self):
        return tuple(row.track.index for row in self.audio_rows if row.isChecked())

    def select_audio(self, indices):
        for row in self.audio_rows:
            with QSignalBlocker(row):
                row.setChecked(row.track.index in indices)
        self._audio_toggled()

    def _audio_toggled(self):
        self.audio_changed.emit()
        self.update()

    def set_density(self, level):
        if self.density != level:
            self.extra = 0
        self.density = level
        self.check_size = 18 + 2 * level
        self.label_left = 10 + self.check_size + 8
        self.track_top = 34 + level * 4
        self.padding = 14 + level * 2
        self.caption_font = self.font()
        self.caption_font.setPointSizeF(max(9, self.font().pointSizeF() - 1))
        self.ruler_font = time_font()
        self.ruler_font.setPointSizeF(max(8, self.ruler_font.pointSizeF() - 1) + level)
        total = len(self.audio_rows)
        count = "No audio" if not total else "1 audio track" if total == 1 else "{count} audio tracks"
        self.track_count = self.lang(count, count=total)
        self.min_labels = max(100, QFontMetrics(self.caption_font).horizontalAdvance(self.track_count) + 24)
        self.auto_labels = self.min_labels
        for row in self.audio_rows:
            # Newly created checkboxes inherit the workspace font at polish time.
            row.retranslate()
            row.ensurePolished()
            width = self.label_left + row.fontMetrics().horizontalAdvance(row.label) + 12
            self.auto_labels = max(self.auto_labels, width)
        self._layout_tracks()
        self.updateGeometry()

    def set_label_width(self, width):
        if width is not None:
            width = clamp(width, self.min_labels, self.width() // 2)
        if self.label_width != width:
            self.label_width = width
            self._layout_columns()

    def sizeHint(self):
        count = len(self.audio_rows)
        height = 112 if not count else 141 if count == 1 else 98 + min(4, count) * 35
        height += self.density * (14 if not count else 26 if count == 1 else 14 + min(4, count) * 9)
        if count > 4:
            # Keep rows readable, using extra space for more tracks before scrolling.
            rows = min(count, 5 + 2 * self.density)
            height = max(height, 98 + 12 * self.density + rows * (28 + 2 * self.density))
        return QSize(0, height + self.extra)

    def _layout_tracks(self):
        count = len(self.audio_rows)
        self.setMinimumHeight(141 if count else 112)
        self.setMaximumHeight(self.sizeHint().height())
        # Use shorter rows before introducing a scrollbar on small screens.
        compact = count > 1 and self.height() < 98 + min(count, 3) * 27
        self.video_bottom = 54 if compact else 66 if count else 80
        self.video_bottom += self.density * 10
        self.audio_top = self.video_bottom + self.gap
        self.track_bottom = self.height() - (26 if compact else 32 + self.density * 2)
        if not count:
            self.video_bottom = self.track_bottom
            self.audio_top = self.video_bottom + self.gap
        space = self.track_bottom - self.video_bottom
        row_height = max(21 if compact else 27, max(self.check_size, self.fontMetrics().height()) + self.gap)
        visible = min(count, max(1, space // row_height))
        self.audio_height = space // max(visible, 1) - self.gap if count else 0
        # A peak is one byte. Reuse its pixel height across tracks and zoom frames.
        if count:
            half = self.audio_height // 2 - 2
            self.peak_heights = [max(1, round(peak * half / 255)) for peak in range(256)]
        self.track_scroll.setRange(0, count - visible)
        self.track_scroll.setPageStep(visible)
        self.track_scroll.setVisible(count > visible)
        self._layout_columns()

    def _layout_columns(self):
        # Long names can use more space when the user explicitly widens the column.
        width = self.label_width
        if width is None:
            width = min(self.auto_labels, self.width() // 4, 320)
        width = clamp(width, self.min_labels, self.width() // 2)
        self.gutter = width + self.padding
        self.divider.setGeometry(width - 6, 0, 12, self.height())
        for row in self.audio_rows:
            text = row.fontMetrics().elidedText(row.label, Qt.ElideRight, width - self.label_left - 10)
            row.setText(text.replace("&", "&&"))
        self._position_rows()
        if self._previous_viewport and self.viewport != self._previous_viewport:
            self.stop_motion()
            self.offset = self.target_offset = clamp(self.offset * self.viewport / self._previous_viewport,
                                                     0, self.viewport * (self.zoom - 1))
        self._previous_viewport = self.viewport

    def _position_rows(self):
        width = self.track_scroll.sizeHint().width()
        self.track_scroll.setGeometry(self.width() - width, self.audio_top, width, self.track_bottom - self.audio_top)
        first = self.track_scroll.value()
        self.visible_rows = self.audio_rows[first:first + self.track_scroll.pageStep()]
        total = len(self.audio_rows)
        if len(self.visible_rows) < total:
            self.audio_summary = self.lang("{first}–{last} of {total}", first=first + 1,
                                           last=first + len(self.visible_rows), total=total)
        else:
            self.audio_summary = self.track_count
        self.setAccessibleDescription(self.audio_summary)
        for i, row in enumerate(self.audio_rows):
            if first <= i < first + len(self.visible_rows):
                y = self.audio_top + (i - first) * (self.audio_height + self.gap)
                row.setGeometry(10, y, self.divider.x() - 10, self.audio_height)
                row.show()
            else:
                row.hide()
        self.update()

    @property
    def viewport(self):
        return max(1, self.width() - self.gutter - self.padding -
                   (0 if self.track_scroll.isHidden() else self.track_scroll.width() + 2))

    @property
    def pps(self):
        return self.viewport * self.zoom / self.source.duration

    def x(self, frame):
        if frame == self.source.frames:
            return self.gutter + self.viewport + (self.viewport * (self.zoom - 1) - self.offset)
        return self.gutter + self.source.seconds(frame) * self.pps - self.offset

    @property
    def at_start(self):
        return self.offset <= .001

    @property
    def at_end(self):
        return self.viewport * (self.zoom - 1) - self.offset <= .001

    def at(self, x):
        # Both pixels of an end line seek to the exact boundary, even for a
        # fractional final frame or a long clip with many frames per pixel.
        if self.at_start and x <= self.gutter + 1:
            return 0
        if self.at_end and x >= self.gutter + self.viewport - 1:
            return self.source.frames
        return self.source.index((x - self.gutter + self.offset) / self.pps)

    def on_timeline(self, pos):
        return 0 <= pos.y() <= self.track_bottom and self.gutter <= pos.x() <= self.gutter + self.viewport

    def set_playhead(self, frame, *, seeking=False):
        previous, self.playhead = self.playhead, frame
        if not self.isVisible():
            return
        # A seek can push against an endpoint without moving the playhead.
        if seeking or previous != frame:
            if frame == 0 and self.at_start:
                self.start_glow.trigger()
            elif frame == self.source.frames and self.at_end:
                self.end_glow.trigger()
        if previous != frame:
            # Only the two cursor positions change during normal playback.
            for position in (previous, frame):
                self.update(round(self.x(position)) - 10, 16, 20, self.track_bottom - 8)

    def interpolate_view(self, t):
        was_start, was_end = self.at_start, self.at_end
        if t >= 1:
            self.zoom, self.offset = self.target_zoom, self.target_offset
        else:
            z, x = self.from_zoom, self.from_offset
            # Use equal zoom ratios, then interpolate the offset by the same
            # change in scale so that the time under the cursor stays fixed.
            self.zoom = z * (self.target_zoom / z) ** t
            if abs(self.target_zoom - z) > 1e-8:
                t = (self.zoom - z) / (self.target_zoom - z)
            self.offset = x + (self.target_offset - x) * t
        fitted = self.zoom == 1 and not self.drag
        if not self.at_start:
            self.start_glow.clear()
        elif fitted or not was_start:
            self.start_glow.trigger()
        if not self.at_end:
            self.end_glow.clear()
        elif fitted or not was_end:
            self.end_glow.trigger()
        self.update()

    def move_view(self, zoom, offset):
        offset = clamp(offset, 0, self.viewport * (zoom - 1))
        if (zoom, offset) == (self.target_zoom, self.target_offset):
            return
        self.from_zoom, self.from_offset = self.zoom, self.offset
        self.target_zoom, self.target_offset = zoom, offset
        if not self.isVisible() or self.drag in ("track", "ruler", "segment", "in", "out"):
            self.motion.stop()
            self.interpolate_view(1)
            return
        self.motion.start(60 if self.drag else 160)

    def stop_motion(self):
        self.motion.stop()
        self.target_zoom, self.target_offset = self.zoom, self.offset

    def pan(self, offset):
        excess = offset - self.viewport * (self.target_zoom - 1)
        if offset < 0 and self.at_start:
            self.end_glow.release(retract=True)
            self.start_glow.trigger(-offset)
        elif excess > 0 and self.at_end:
            self.start_glow.release(retract=True)
            self.end_glow.trigger(excess)
        self.move_view(self.target_zoom, offset)

    def zoom_to(self, zoom, anchor=None, seconds=None):
        if not self.source:
            return
        if zoom <= 1 and self.zoom == self.target_zoom == 1 and not self.drag:
            self.start_glow.trigger()
            self.end_glow.trigger()
            return
        if anchor is None:
            anchor = self.viewport / 2
            seconds = self.source.seconds(self.playhead)
        if seconds is None:
            seconds = (self.target_offset + anchor) * self.source.duration / (self.viewport * self.target_zoom)
        zoom = clamp(zoom, 1, 4096)
        self.move_view(zoom, seconds * self.viewport * zoom / self.source.duration - anchor)

    def hideEvent(self, event):
        self.drag = None
        self.nav_hover = None
        self.motion.finish()
        self.start_glow.clear()
        self.end_glow.clear()
        super().hideEvent(event)

    def resizeEvent(self, event):
        self._layout_tracks()

    def nav(self):
        w = max(38, self.viewport / self.zoom)
        fraction = self.offset / (self.viewport * (self.zoom - 1)) if self.zoom > 1 else 0
        top = min(self.track_bottom + 12, self.height() - 18)
        return QRectF(self.gutter + fraction * (self.viewport - w), top, w, 14 + self.density * 2)

    def overview_x(self, frame):
        return self.gutter + self.viewport * self.source.seconds(frame) / self.source.duration

    def _draw_waveform(self, p, width, row):
        if width <= 0:
            return
        key = (width, self.audio_height, self.pps, self.offset, self.lang.code)
        if row.cache is None or row.cache[0] != key:
            image = QPixmap(width, self.audio_height)
            image.fill(QColor("#213b39"))
            mid = self.audio_height // 2
            with QPainter(image) as wave:
                # Distinguish unprocessed audio from a decoded silent passage.
                seconds = row.waveform.decoded_seconds if row.waveform else 0
                ready = clamp(math.ceil(seconds * self.pps - self.offset), 0, width)
                wave.fillRect(ready, 0, width - ready, self.audio_height, QColor("#293233"))
                wave.setPen(QPen(QColor("#5c7072"), 1, Qt.DotLine))
                wave.drawLine(ready, mid, width, mid)
                wave.setPen(QColor("#46756c"))
                wave.drawLine(0, mid, ready, mid)
                wave.setPen(QColor("#73d4b8"))
                columns = row.waveform.columns(self.offset, self.pps, width) if row.waveform else ()
                for x, peak in enumerate(columns):
                    if peak:
                        height = self.peak_heights[peak]
                        wave.drawLine(x, mid - height, x, mid + height)
                if row.finished and not row.waveform.levels[0]:
                    wave.setPen(QColor("#bdbdbd"))
                    wave.drawText(image.rect(), Qt.AlignCenter, self.lang("Waveform unavailable"))
            row.cache = (key, image)
        if not row.isChecked():
            p.setOpacity(.64)
        p.drawPixmap(self.gutter, row.y(), row.cache[1])
        p.setOpacity(1)

    def paintEvent(self, event):
        if not self.source:
            return
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#1b1b1b"))
            labels = self.gutter - self.padding
            p.fillRect(0, 0, labels, self.height(), QColor("#242424"))
            p.fillRect(0, 0, self.width(), self.track_top - 6, QColor("#222222"))
            p.setPen(QColor("#dedede"))
            video_height = self.video_bottom - self.track_top
            p.drawText(self.label_left, self.track_top, labels - self.label_left, video_height,
                       Qt.AlignLeft | Qt.AlignVCenter, self.lang("Video"))
            p.setFont(self.caption_font)
            p.setPen(QColor("#bdbdbd" if self.track_scroll.isHidden() else "#f2cb96"))
            p.drawText(0, self.track_bottom, labels, self.height() - self.track_bottom, Qt.AlignCenter,
                       self.audio_summary)
            p.fillRect(0, self.track_bottom + 2, labels, 1, QColor("#383838"))
            if event.rect().top() <= self.track_top - 6:
                self._ruler(p)
            p.save()
            p.setClipRect(self.gutter, self.track_top - 1, self.viewport, self.track_bottom - self.track_top + 2)
            width = self.viewport
            p.fillRect(self.gutter, self.track_top, width, video_height, QColor("#373a40"))
            for row in self.visible_rows:
                self._draw_waveform(p, width, row)
            if self.cuts.remove:
                fill, tint = QColor("#784146"), QColor(216, 72, 81, 110)
                edge, grip, notch = "#ffb8b8", "#c68386", "#51262b"
            else:
                fill, tint = QColor("#345a92"), QColor(68, 128, 232, 65)
                edge, grip, notch = "#c1d5ff", "#9aa9bd", "#273648"
            for i, segment in enumerate(self.cuts.ranges):
                left, right = self.x(segment.start), self.x(segment.end)
                if left > self.gutter + width:
                    break
                if right < self.gutter:
                    continue
                selected = self.cuts.selected == i
                rect = QRectF(max(self.gutter - 2, left), self.track_top,
                              min(self.gutter + width + 2, right) - max(self.gutter - 2, left), video_height)
                accent = QColor(edge if selected else grip)
                p.fillRect(rect, fill)
                for row in self.visible_rows:
                    p.fillRect(QRectF(rect.left(), row.y(), rect.width(), self.audio_height), tint)
                p.setPen(QPen(accent, 2 if selected else 1))
                p.drawRect(rect)
                if rect.width() > 44 + 4 * self.density:
                    p.setPen(Qt.white)
                    text = str(i + 1)
                    if self.density and rect.width() >= 230:
                        duration = self.source.seconds(segment.end) - self.source.seconds(segment.start)
                        text = self.lang("Segment {number}", number=i + 1) + "   " + self.source.timecode(duration)
                    p.drawText(rect.adjusted(14 + self.density * 4, 0, -14, 0), Qt.AlignVCenter, text)
                for x, direction in ((left, 1), (right, -1)):
                    if self.gutter <= x <= self.gutter + width:
                        w = min(9 + 2 * self.density, max(2, (right - left) / 2))
                        p.fillRect(QRectF(x, self.track_top, direction * w, video_height).normalized(), accent)
                        p.fillRect(QRectF(x + direction * w / 2, rect.center().y() - 7, 1, 14), QColor(notch))
            p.restore()
            bar = self.nav()
            if event.rect().bottom() >= bar.top():
                self._overview(p, bar)
            top = self.track_top - 15
            self.start_glow.paint(p, self.gutter, top, bar.bottom())
            self.end_glow.paint(p, self.gutter + width, top, bar.bottom())
            x = self.x(self.playhead)
            if self.gutter - .01 <= x <= self.gutter + width + .01:
                tip = self.track_top - 6
                r = 5 + self.density
                p.setPen(QPen(QColor("#73b6ff"), 2 + self.density // 2))
                p.drawLine(QPointF(x, tip - 4), QPointF(x, self.track_bottom + 5))
                p.setBrush(QColor("#73b6ff"))
                p.drawPolygon(QPolygonF([QPointF(x - r, tip - 8), QPointF(x + r, tip - 8), QPointF(x, tip)]))

    def _overview(self, p, bar):
        y = int(bar.center().y())
        p.setPen(Qt.NoPen)
        p.fillRect(self.gutter, y - 2, self.viewport, 4, QColor("#414141"))
        dragging = self.drag in ("nav", "left", "right")
        active = self.drag if dragging else self.nav_hover
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor("#6b727c" if dragging else "#646970" if active else "#5c6066"))
        p.drawRoundedRect(bar, 4, 4)
        if self.zoom > 1:
            color = QColor("#ef969b" if self.cuts.remove else "#91adff")
            for segment in self.cuts.ranges:
                x = self.overview_x(segment.start)
                p.fillRect(QRectF(x, y - 2, max(1, self.overview_x(segment.end) - x - 1), 4), color)
        grip = bar.height() - 8
        for side, x in (("left", bar.left() + 8), ("right", bar.right() - 8)):
            p.setBrush(QColor("#22262b" if active == side else "#32363b"))
            p.drawRoundedRect(QRectF(x - 1.25, y - grip / 2, 2.5, grip), 1.25, 1.25)
        p.restore()

    def hover_nav(self, part):
        if part != self.nav_hover:
            self.nav_hover = part
            self.update(0, self.track_bottom + 7, self.width(), self.height() - self.track_bottom - 7)

    def leaveEvent(self, event):
        self.hover_nav(None)
        super().leaveEvent(event)

    def _ruler(self, p):
        p.setFont(self.ruler_font)
        metrics = p.fontMetrics()
        pps, width = self.pps, self.viewport
        end = self.source.duration
        edge_width = metrics.horizontalAdvance(self.source.timecode(end)) + 2
        whole_gap = metrics.horizontalAdvance(self.source.timecode(0).removesuffix(".000")) + 30
        bottom = self.track_top - 6
        major_top = bottom - 10 - self.density
        inset = 6
        # At extreme zoom two distinct positions can round to the same millisecond.
        margin = max(edge_width + 10, pps / 1000)
        p.save()
        p.translate(self.gutter, 0)

        # Reserve a fixed width on both sides so the moving ruler never
        # competes with the timestamps of the visible range.
        for x, direction, boundary in ((0, 1, self.at_start), (width, -1, self.at_end)):
            seconds = min(end, (self.offset + x) / pps)
            p.setPen(QColor("#e2e2e2" if boundary else "#aec7ff"))
            p.drawText(width - edge_width - inset if x else inset, 0, edge_width, bottom - 8,
                       Qt.AlignVCenter, self.source.timecode(seconds))
            p.drawLine(x, major_top, x, bottom)
            if not boundary:
                tip = x - direction * 7
                y = (bottom - 8) // 2
                p.drawLine(tip, y, tip + direction * 4, y - 4)
                p.drawLine(tip, y, tip + direction * 4, y + 4)

        # Draw only the new subdivisions at each level. Fade them in as the
        # space opens up, so zooming never swaps one grid for another.
        minor = QColor("#777777")
        major = QColor("#bdbdbd")
        previous = None
        for step in self.ruler_steps:
            spacing = step * pps
            if spacing <= 12:
                break
            stride = round(previous / step) if previous else 0
            previous = step
            gap = whole_gap if step >= 1 else edge_width + 20
            tick = min(1., (spacing - 12) / 14)
            text = clamp((spacing - gap) / (gap * .55), 0., 1.)
            height = round(3 + 2 * min(1., spacing / gap))
            first = max(1, math.ceil(self.offset / spacing))
            stop = min(math.ceil(end / step), math.ceil((self.offset + width) / spacing))
            p.setOpacity(tick)
            p.setPen(minor)
            for i in range(first, stop):
                if stride and i % stride == 0:
                    continue
                x = i * spacing - self.offset
                center = round(x)
                p.drawLine(center, bottom - height, center, bottom)
                if not text:
                    continue
                label = self.source.timecode(i * step).removesuffix(".000")
                half = (metrics.horizontalAdvance(label) + 2) // 2
                room = min(x, width - x) - half - inset - margin
                alpha = min(text, room / 32)
                if alpha > 0:
                    p.setOpacity(alpha)
                    p.setPen(major)
                    p.drawLine(center, major_top, center, bottom)
                    p.drawText(center - half, 0, 2 * half + 1, bottom - 8, Qt.AlignCenter, label)
                    p.setOpacity(tick)
                    p.setPen(minor)
        p.restore()

    def segment_at(self, x):
        # Hit-test the drawn edges before rounding the pointer to a frame.
        ranges = self.cuts.ranges
        i = bisect_right(ranges, x, key=lambda segment: self.x(segment.end))
        if i < len(ranges) and self.x(ranges[i].start) <= x:
            return i
        return None

    def hit(self, pos):
        x, y = pos.x(), pos.y()
        if x < self.gutter - self.padding or x > self.gutter + self.viewport + self.padding:
            return "label", None
        if y >= self.track_bottom + 8:
            nav = self.nav()
            if abs(x - nav.left()) <= 12:
                return "left", None
            if abs(x - nav.right()) <= 12:
                return "right", None
            return "nav", None
        if self.track_top - 4 <= y < self.audio_top:
            i = self.segment_at(x)
            if i is None:
                return "track", None
            segment = self.cuts.ranges[i]
            left, right = self.x(segment.start), self.x(segment.end)
            if min(x - left, right - x) < min(10 + 2 * self.density, (right - left) / 3):
                return ("in" if x - left < right - x else "out"), i
            return "segment", i
        return "ruler", None

    @property
    def scrubbing(self):
        return self.drag in ("track", "ruler")

    def scrub(self, x):
        self.scrub_x = x
        self.seek.emit(self.at(x), False)

    def contextMenuEvent(self, event):
        # Mouse menus already opened on press, even on platforms that send
        # the context menu event on release.
        if event.reason() == QContextMenuEvent.Keyboard and self.source and not self.drag:
            self.menu_requested.emit(event.pos())
        event.accept()

    def mousePressEvent(self, event):
        if not self.source or event.button() not in (Qt.LeftButton, Qt.MiddleButton, Qt.RightButton):
            return
        menu = event.button() == Qt.RightButton
        if menu and (self.drag or not self.on_timeline(event.position())):
            return
        self.stop_motion()
        self.setFocus()
        x = event.position().x()
        kind, i = self.hit(event.position())
        if menu:
            # Scrub like the ruler even over a segment or its trim handles.
            kind, i = "ruler", None
        elif event.button() == Qt.MiddleButton:
            kind, i = "pan", None
        elif kind == "label":
            return
        elif kind == "nav" and not self.nav().contains(event.position()):
            travel = self.viewport - self.nav().width()
            if travel:
                self.pan((x - self.gutter - self.nav().width() / 2) / travel *
                         self.viewport * (self.zoom - 1))
        elif i is not None or kind == "track":
            self.cuts.selected = i
            self.changed.emit()
            self.update()
        self.drag = kind
        if kind in ("nav", "left", "right"):
            self.hover_nav(None)
            self.update(self.nav().toAlignedRect())
        if self.scrubbing:
            self.scrub(x)
        if menu:
            self.menu_requested.emit(event.position().toPoint())
        self.start_x, self.start_offset = x, self.target_offset
        self.start_pps, self.start_nav = self.pps, self.nav()
        self.moved = False
        if i is not None:
            self.original = self.cuts.selection.end if kind == "out" else self.cuts.selection.start

    def mouseMoveEvent(self, event):
        if not self.source:
            return
        if not self.drag:
            kind, _ = self.hit(event.position())
            self.hover_nav(kind if kind in ("nav", "left", "right") else None)
            self.setCursor(Qt.SizeHorCursor if kind in ("in", "out", "left", "right")
                           else Qt.OpenHandCursor if kind == "segment" or (kind == "nav" and self.zoom > 1)
                           else Qt.ArrowCursor)
            return
        x = event.position().x()
        dx = x - self.start_x
        if self.drag in ("track", "ruler", "in", "out", "segment"):
            if x > self.gutter + 12:
                self.start_glow.release(retract=True)
            if x < self.gutter + self.viewport - 12:
                self.end_glow.release(retract=True)
        if self.drag == "pan":
            self.pan(self.start_offset - dx)
        elif self.drag == "nav":
            travel = self.viewport - self.start_nav.width()
            if travel:
                self.pan(self.start_offset + dx * self.viewport * (self.zoom - 1) / travel)
            elif abs(dx) > 2:
                self.pan(dx)
        elif self.drag in ("left", "right"):
            domain = self.source.duration
            span = self.viewport / self.start_pps
            left = self.start_offset / self.start_pps
            right = left + span
            delta = dx * span / self.start_nav.width()
            if self.drag == "left":
                if left + delta < 0 and self.at_start:
                    self.start_glow.trigger(dx)
                left = clamp(left + delta, 0, right - domain / 4096)
            else:
                if right + delta > domain and self.at_end:
                    self.end_glow.trigger(dx)
                right = clamp(right + delta, left + domain / 4096, domain)
            self.zoom_to(domain / (right - left), 0, left)
        else:
            if x < self.gutter + 12:
                self.pan(self.offset - 12)
            if x > self.gutter + self.viewport - 12:
                self.pan(self.offset + 12)
            if self.scrubbing:
                self.scrub(x)
                return
            delta = dx + self.offset - self.start_offset
            if not self.moved and abs(delta) < 3:
                return
            self.moved = True
            frame = self.original + nearest(delta / self.pps * self.source.fps)
            i = self.cuts.selected
            if self.drag == "segment":
                self.cuts.move(i, frame)
            else:
                self.cuts.boundary(i, self.drag == "in", frame, drag=True)
            self.changed.emit()
            self.update()

    def mouseReleaseEvent(self, event):
        x = event.position().x()
        if self.scrubbing and x == self.scrub_x:
            # A shortcut may have stepped, zoomed or started playback since
            # the last mouse move. Only flush an outstanding preview seek.
            self.scrub_finished.emit()
        elif self.scrubbing or (self.drag == "segment" and not self.moved):
            self.seek.emit(self.at(x), True)
        moving_bar = self.drag in ("nav", "left", "right")
        self.end_drag()
        if moving_bar:
            kind, _ = self.hit(event.position())
            self.hover_nav(kind if self.underMouse() and kind in ("nav", "left", "right") else None)
            self.update(self.nav().toAlignedRect())

    def end_drag(self):
        self.drag = None
        self.start_glow.release()
        self.end_glow.release()

    def mouseDoubleClickEvent(self, event):
        if event.position().y() >= self.track_bottom + 8:
            self.end_drag()
            self.zoom_to(1)
        else:
            self.mousePressEvent(event)

    def wheelEvent(self, event):
        if not self.source or self.drag:
            return
        delta = event.angleDelta().y() or event.angleDelta().x()
        if not delta:
            return
        if event.modifiers() & Qt.AltModifier:
            self.zoom_to(self.target_zoom * 1.25 ** (delta / 120), event.position().x() - self.gutter)
        elif self.track_scroll.isVisible() and (event.position().x() < self.gutter or
              self.target_zoom == 1 and self.audio_top <= event.position().y() < self.track_bottom):
            self.track_scroll.wheelEvent(event)
        else:
            self.pan(self.target_offset - delta)
