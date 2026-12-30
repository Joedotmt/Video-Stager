"""Qt video surface with a source-pixel crop and an independent viewing transform."""
from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, Signal, QEvent
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtMultimedia import QVideoFrame
from PySide6.QtWidgets import QWidget

from .model import anchor, clamp
from .motion import ViewMotion


class Canvas(QWidget):
    edited = Signal()
    zoomed = Signal(float)
    selection = Signal(bool)
    pause = Signal()
    panels_moved = Signal()

    def __init__(self, lang):
        super().__init__()
        self.lang = lang
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(190)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.grabGesture(Qt.PinchGesture)
        self.frame = QVideoFrame()
        self.options = QVideoFrame.PaintOptions()
        self.options.aspectRatioMode = Qt.IgnoreAspectRatio
        self.model = None
        self.space = self.panned = False
        self.locked = False
        self.drag = None
        self.tool = "Crop"
        self.selected = True
        self.strip = None
        self.right_inset = 0
        self.top_inset = self.bottom_inset = 0
        self.top_panel = self.bottom_panel = None
        self.motion = ViewMotion(self, QEasingCurve.OutExpo)
        self.motion.changed.connect(self.interpolate_view)
        self.message = ""
        self.density = 0

    def set_panels(self, top, bottom):
        self.top_panel, self.bottom_panel = top, bottom
        for panel in (top, bottom):
            panel.setParent(self)
            panel.setAttribute(Qt.WA_NoMousePropagation)
            panel.setCursor(Qt.ArrowCursor)
            panel.show()
        self.position_panels()

    def position_panels(self):
        if self.top_panel is None:
            return
        self.top_inset = 0 if self.density else self.top_panel.sizeHint().height()
        self.bottom_panel.layout().activate()
        self.bottom_inset = max(self.bottom_panel.minimumSizeHint().height(),
                                min(self.bottom_panel.sizeHint().height(), self.height() - self.top_inset - 190))
        if not self.density:
            self.top_panel.setGeometry(0, 0, self.width(), self.top_inset)
        self.bottom_panel.setGeometry(0, self.height() - self.bottom_inset, self.width(), self.bottom_inset)
        self.panels_moved.emit()

    def reset(self, geometry):
        self.motion.stop()
        self.model = geometry
        self.frame = QVideoFrame()
        self.drag = None
        self.tool = "Crop"
        self.selected = True
        self.ratio = 0
        self.locked = False
        self.message = "Loading preview…"
        self.fit(animate=False)

    def present(self, frame):
        if frame.isValid():
            self.frame = QVideoFrame(frame)
            self.message = ""
            # The next animation frame will already draw the latest video.
            if not self.motion.active:
                self.update_video()

    def update_video(self):
        # Both full-width panels are opaque. Leave their contents untouched.
        self.update(0, self.top_inset, self.width(), self.height() - self.top_inset - self.bottom_inset)

    def select(self, selected):
        self.selected = selected and self.tool != "Hand"
        self.selection.emit(self.selected)
        self.refresh()

    def fit(self, *, animate=True):
        if not self.model:
            return
        self.fit_source = self.tool == "Crop"
        self.automatic = True
        self.auto_fit(animate)

    def view_height(self):
        padding = 112 + self.density * 10 if self.strip else 40
        return max(1, self.height() - self.top_inset - self.bottom_inset - padding)

    def auto_fit(self, animate=False):
        m, c = self.model, self.model.crop
        w, h = (m.source.width, m.source.height) if self.fit_source else (c.w, c.h)
        x, y = (0, 0) if self.fit_source else (c.x, c.y)
        scale = max(.0001, min((self.width() - self.right_inset - 40) / (w * m.sx), self.view_height() / (h * m.sy)))
        origin = self.center() - QPointF((x + w / 2) * m.sx, (y + h / 2) * m.sy) * scale
        self.move_view(scale, origin, animate)

    def move_view(self, scale, origin, animate):
        if (animate and self.motion.active
                and self.end_scale == scale and self.end_origin == origin):
            return
        self.end_scale, self.end_origin = scale, origin
        if (animate and self.isVisible() and self.frame.isValid()
                and (self.origin != origin or self.scale != scale)):
            self.start_scale, self.start_origin = self.scale, QPointF(self.origin)
            self.motion.start(280)
        else:
            self.motion.stop()
            self.interpolate_view(1)

    def interpolate_view(self, t):
        if t >= 1:
            self.scale, self.origin = self.end_scale, QPointF(self.end_origin)
        else:
            self.scale = self.start_scale + (self.end_scale - self.start_scale) * t
            self.origin = self.start_origin + (self.end_origin - self.start_origin) * t
        self.zoomed.emit(self.scale)
        self.refresh()

    def framing(self):
        # Use the target when switching again mid-animation so repeated
        # switches don't accumulate changes to the zoom or pan.
        scale, origin = (self.end_scale, self.end_origin) if self.motion.active else (self.scale, self.origin)
        return (self.center() - origin) / scale, self.view_height() / scale

    def reframe(self, framing):
        focus, visible_height = framing
        scale = clamp(self.view_height() / visible_height, .0001, 64)
        if self.automatic and self.strip:
            # A narrow window can run out of horizontal room first.
            width = self.model.source.width if self.fit_source else self.model.crop.w
            scale = min(scale, (self.width() - self.right_inset - 40) / (width * self.model.sx))
        # Keep the same point in the video under the center of the preview.
        self.move_view(scale, self.center() - focus * scale, animate=True)

    def center(self):
        return QPointF((self.width() - self.right_inset) / 2,
                       (self.height() + self.top_inset - self.bottom_inset) / 2)

    def reserve_right(self, width):
        self.right_inset = width

    def refresh(self):
        if self.model and self.strip:
            rect = self.crop_rect()
            hint = self.strip.sizeHint()
            room = self.width() - self.right_inset
            self.strip.resize(min(hint.width(), room - 12), hint.height())
            left = rect.center().x() - self.strip.width() / 2 if self.density or self.right_inset else rect.left()
            self.strip.move(int(clamp(left, 6, max(6, room - self.strip.width() - 6))),
                            int(clamp(rect.top() - self.strip.height() - 10, self.top_inset + 4,
                                      self.height() - self.bottom_inset - self.strip.height() - 4)))
        self.update_video()

    def resizeEvent(self, event):
        old_center = self.center()
        self.position_panels()
        if self.model:
            if self.automatic:
                self.auto_fit()
            elif event.oldSize().isValid():
                self.motion.stop()
                diff = event.size() - event.oldSize()
                self.origin += self.center() - old_center + QPointF(diff.width() / 2, diff.height() / 2)
            self.refresh()

    def hideEvent(self, event):
        self.motion.finish()
        super().hideEvent(event)

    def zoom(self, value, point=None):
        if not self.model or self.drag:
            return
        point = point if point is not None else self.center()
        new = clamp(value, .0001, 64)
        origin = point + (self.origin - point) * (new / self.scale)
        self.automatic = False
        self.move_view(new, origin, animate=True)

    def zoom_by(self, factor, point=None):
        if self.model and factor > 0 and factor != 1:
            scale = self.end_scale if self.motion.active else self.scale
            self.zoom(scale * factor, point)

    def wheelEvent(self, event):
        self.zoom_by(1.25 ** (event.angleDelta().y() / 120), event.position())

    def event(self, event):
        if event.type() == QEvent.Gesture and self.model:
            pinch = event.gesture(Qt.PinchGesture)
            if pinch:
                self.drag = None
                self.zoom_by(pinch.scaleFactor(), pinch.centerPoint())
                event.accept(pinch)
                return True
        return super().event(event)

    def crop_rect(self):
        m, c = self.model, self.model.crop
        sx, sy = self.scale * m.sx, self.scale * m.sy
        return QRectF(self.origin.x() + c.x * sx, self.origin.y() + c.y * sy, c.w * sx, c.h * sy)

    def handles(self):
        rect = self.crop_rect()
        for edge in ("nw", "ne", "sw", "se", "n", "s", "w", "e"):
            fx, fy = anchor(edge)
            yield edge, QPointF(rect.right() - rect.width() * fx, rect.bottom() - rect.height() * fy)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#101010"))
            # A playhead or zoom readout change can dirty only a panel.
            if (not self.model or event.rect().bottom() < self.top_inset
                    or event.rect().top() >= self.height() - self.bottom_inset):
                return
            m = self.model
            box = self.crop_rect()
            stage = QRectF(self.origin.x(), self.origin.y(), m.source.width * self.scale * m.sx,
                           m.source.height * self.scale * m.sy)
            if self.tool == "Scale":
                reference = QRectF(box.x(), box.y(), m.source.width * self.scale, m.source.height * self.scale)
                p.fillRect(reference, QColor("#272727"))
                p.setPen(QPen(QColor("#777"), 1, Qt.DashLine))
                p.drawRect(reference)
            if self.frame.isValid():
                p.save()
                if self.tool != "Crop":
                    p.setClipRect(box)
                p.setRenderHint(QPainter.SmoothPixmapTransform, not self.drag)
                self.frame.paint(p, stage, self.options)
                p.restore()
            if self.tool != "Hand":
                if self.selected and self.tool == "Crop":
                    outside = QPainterPath()
                    outside.addRect(stage)
                    outside.addRect(box)
                    p.fillPath(outside, QColor(0, 0, 0, 125))
                p.setPen(QPen(QColor("#eeeeee" if self.selected else "#888888"), 1))
                p.drawRect(box)
                if self.selected:
                    p.setPen(QColor(255, 255, 255, 68))
                    for f in (1 / 3, 2 / 3):
                        x, y = box.left() + box.width() * f, box.top() + box.height() * f
                        p.drawLine(QPointF(x, box.top()), QPointF(x, box.bottom()))
                        p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))
                    p.setPen(QColor("#232323"))
                    p.setBrush(Qt.white)
                    r = 4 + self.density
                    for _, point in self.handles():
                        p.drawRect(QRectF(point.x() - r, point.y() - r, r * 2, r * 2))
            if self.message:
                p.setPen(Qt.white)
                p.drawText(self.rect().adjusted(20, self.top_inset, -20 - self.right_inset, -self.bottom_inset),
                           Qt.AlignCenter | Qt.TextWordWrap, self.lang(self.message))

    def hit(self, point):
        if self.space or self.tool == "Hand":
            return "pan"
        if self.selected:
            for edge, pos in self.handles():
                if max(abs(point.x() - pos.x()), abs(point.y() - pos.y())) <= 8 + self.density * 2:
                    return edge
        return "move" if self.crop_rect().contains(point) else None

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and self.model and self.hit(event.position()) in ("pan", "move"):
            self.drag = None
            self.fit()
        else:
            self.mousePressEvent(event)

    def mousePressEvent(self, event):
        if event.button() not in (Qt.LeftButton, Qt.MiddleButton, Qt.RightButton):
            return
        if self.motion.active:
            self.motion.stop()
            self.update_video()
        self.setFocus()
        self.start = event.position()
        edge = self.hit(self.start) if event.button() == Qt.LeftButton else "pan"
        if edge == "pan":
            self.setCursor(Qt.ClosedHandCursor)
            self.panned = True
            self.automatic = False
        elif not edge or not self.selected:
            self.select(bool(edge))
            return
        elif self.tool == "Scale" and edge == "move":
            return
        else:
            self.pause.emit()
        self.drag = edge
        self.initial_origin = QPointF(self.origin)
        self.original = self.model.crop
        self.original_size = self.model.size
        self.initial_box = self.crop_rect()

    def mouseMoveEvent(self, event):
        if not self.drag:
            edge = self.hit(event.position())
            cursor = {"pan": Qt.OpenHandCursor, "move": Qt.SizeAllCursor, "n": Qt.SizeVerCursor,
                      "s": Qt.SizeVerCursor, "w": Qt.SizeHorCursor, "e": Qt.SizeHorCursor,
                      "nw": Qt.SizeFDiagCursor, "se": Qt.SizeFDiagCursor,
                      "ne": Qt.SizeBDiagCursor, "sw": Qt.SizeBDiagCursor}
            self.setCursor(cursor.get(edge, Qt.ArrowCursor))
            return
        delta = event.position() - self.start
        if self.drag == "pan":
            self.origin = self.initial_origin + delta
            self.refresh()
            return
        m = self.model
        dx, dy = delta.x() / self.scale, delta.y() / self.scale
        if self.tool == "Scale":
            m.drag_scale(self.original_size, self.drag, dx, dy, self.locked or event.modifiers() & Qt.ShiftModifier)
            self.anchor_resize(self.initial_box, self.drag)
        else:
            m.crop = self.original.drag(self.drag, dx / m.sx, dy / m.sy, m.source, self.ratio)
        self.refresh()
        self.edited.emit()

    def anchor_resize(self, previous, edge="se"):
        self.motion.stop()
        self.automatic = False
        current = self.crop_rect()
        fx, fy = anchor(edge)
        self.origin += previous.topLeft() - current.topLeft() + QPointF(
            fx * (previous.width() - current.width()), fy * (previous.height() - current.height()))
        self.refresh()

    def mouseReleaseEvent(self, event):
        self.drag = None
        self.unsetCursor()
        self.refresh()

    def nudge(self, dx, dy):
        m = self.model
        if self.tool == "Scale":
            box = self.crop_rect()
            m.drag_scale(m.size, "se", dx * 2, dy * 2, self.locked)
            self.anchor_resize(box)
        else:
            m.crop = m.crop.drag("move", dx, dy, m.source)
        self.refresh()
        self.edited.emit()
