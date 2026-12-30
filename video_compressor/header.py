"""Shared Qt window frame with an integrated workspace header."""
from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QRegion
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QMainWindow, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from .model import display_fps
from .widgets import button, time_font


class ElidedLabel(QLabel):
    def __init__(self, mode):
        super().__init__()
        self.mode = mode
        self.compact = ()
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def set_details(self, size, fps, duration, amount):
        resolution = f"{size[0]} × {size[1]}"
        rate = f"{display_fps(fps)} fps"
        self.setText(" · ".join((resolution, rate, duration, amount)))
        self.setToolTip(self.text())
        short = resolution.replace(" ", "")
        self.compact = (" · ".join((short, rate, duration, amount)),
                        " · ".join((short, rate, amount)), " · ".join((short, amount)))

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setPen(self.palette().windowText().color())
            metrics = self.fontMetrics()
            text = self.text()
            for shorter in self.compact:
                if metrics.horizontalAdvance(text) <= self.width():
                    break
                text = shorter
            text = metrics.elidedText(text, self.mode, self.width())
            painter.drawText(self.rect(), self.alignment(), text)


def window_icon(action):
    pixmap = QPixmap(32, 32)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor("#ededed"), 1.5))
        if action == "Close":
            painter.drawLine(QPointF(4, 4), QPointF(12, 12))
            painter.drawLine(QPointF(4, 12), QPointF(12, 4))
        elif action == "Minimize":
            painter.drawLine(QPointF(4, 12), QPointF(12, 12))
        elif action == "Maximize":
            painter.drawRect(QRectF(4, 4, 8, 8))
        else:
            painter.drawRect(QRectF(3, 6, 7, 7))
            painter.drawLine(6, 3, 13, 3)
            painter.drawLine(13, 3, 13, 10)
    return QIcon(pixmap)


class HeaderBar(QFrame):
    def __init__(self, window, choose, cancel):
        super().__init__(window, objectName="header")
        self.setFocusPolicy(Qt.ClickFocus)
        self.press = None
        self.drag_offset = None
        self.filename = ElidedLabel(Qt.ElideMiddle)
        self.filename.setObjectName("heading")
        self.fileinfo = ElidedLabel(Qt.ElideRight)
        self.fileinfo.setObjectName("muted")
        self.fileinfo.hide()
        self.output = ElidedLabel(Qt.ElideRight)
        self.output.setObjectName("heading")
        self.outputinfo = ElidedLabel(Qt.ElideLeft)
        self.fileinfo.setFont(time_font())
        self.outputinfo.setFont(time_font())
        self.outputinfo.setObjectName("muted")
        output_details = QVBoxLayout()
        output_details.setSpacing(0)
        for label in (self.output, self.outputinfo):
            label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            output_details.addWidget(label)
        self.setMinimumHeight(40)
        details = QVBoxLayout()
        details.setSpacing(0)
        details.addWidget(self.filename)
        details.addWidget(self.fileinfo)
        self.logo = QPushButton(objectName="windowControl")
        self.logo.setIcon(window.windowIcon())
        if self.logo.icon().isNull():
            self.logo.hide()
        self.logo.setIconSize(QSize(28, 28))
        self.logo.setFixedSize(34, 34)
        self.logo.setAccessibleName("Video Stager Home")
        self.logo.setToolTip("Go to Home")
        self.logo.setCursor(Qt.PointingHandCursor)
        source = QHBoxLayout()
        source.setSpacing(7)
        source.addWidget(self.logo)
        source.addWidget(choose)
        source.addLayout(details, 1)
        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(cancel)
        self.update_button = QPushButton("Update…")
        self.update_button.hide()
        right.addWidget(self.update_button)
        right.addSpacing(8)
        self.minimize = self.control("Minimize", window.showMinimized)
        self.maximize = self.control("Maximize", self.toggle_maximized)
        self.close_button = self.control("Close", window.close)
        self.close_button.setStyleSheet("border-top-right-radius:9px")
        for control in (self.minimize, self.maximize, self.close_button):
            right.addWidget(control)
        window.installEventFilter(self)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(7, 0, 0, 0)
        layout.setSpacing(12)
        end = QHBoxLayout()
        end.setSpacing(12)
        end.addLayout(output_details, 1)
        end.addLayout(right)
        layout.addLayout(source, 4)
        layout.addLayout(end, 6)

    @staticmethod
    def control(action, callback):
        widget = button("", callback, action)
        widget.setObjectName("closeCaption" if action == "Close" else "caption")
        widget.setAccessibleName(action)
        widget.setFixedWidth(46)
        widget.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        widget.setIcon(window_icon(action))
        return widget

    def toggle_maximized(self):
        window = self.window()
        if window.isMaximized():
            window.showNormal()
        else:
            window.showMaximized()

    def update_maximize(self):
        window = self.window()
        action = "Restore" if window.isMaximized() else "Maximize"
        self.maximize.setAccessibleName(window.lang(action))
        self.maximize.setToolTip(window.lang(action))
        self.maximize.setIcon(window_icon(action))

    def eventFilter(self, obj, event):
        if event.type() == QEvent.WindowStateChange:
            self.update_maximize()
            self.close_button.setStyleSheet("" if obj.isMaximized() or obj.isFullScreen() else "border-top-right-radius:9px")
        return False

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.press = event.position()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.press is not None and event.buttons() & Qt.LeftButton:
            if (event.position() - self.press).manhattanLength() >= QApplication.startDragDistance():
                if not self.window().windowHandle().startSystemMove() and not self.window().isMaximized():
                    self.drag_offset = self.mapTo(self.window(), self.press)
                self.press = None
        if self.drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.window().move((event.globalPosition() - self.drag_offset).toPoint())

    def mouseReleaseEvent(self, event):
        self.press = self.drag_offset = None

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.press = None
            self.toggle_maximized()
        else:
            super().mouseDoubleClickEvent(event)


class FramedWindow(QMainWindow):
    """Paint only the outer frame. Video playback never passes through a blur effect."""
    INSET = 13
    RADIUS = 9
    RESIZE_INSIDE = 6
    CORNER = 20

    def __init__(self):
        super().__init__()
        self.setWindowFlag(Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMouseTracking(True)
        # A transparent rim passes mouse events to the window even where the
        # header, preview or trim controls would normally receive them first.
        self.rim = QWidget(self)
        self.rim.setMouseTracking(True)
        self.update_frame()

    def update_frame(self):
        inset = 0 if self.isMaximized() or self.isFullScreen() else self.INSET
        self.setContentsMargins(inset, inset, inset, inset)
        self.unsetCursor()
        self.resize_edge = Qt.Edge(0)
        self.update_rim()
        self.update()

    def update_rim(self):
        if not self.contentsMargins().left():
            self.rim.hide()
            return
        n = self.RESIZE_INSIDE
        self.interior = self.contentsRect().adjusted(n, n, -n, -n)
        self.rim.setGeometry(self.rect())
        mask = QRegion(self.rect()).subtracted(QRegion(self.interior))
        if hasattr(self, "header"):
            # Keep the entire caption clickable. The outer shadow still resizes.
            area = self.contentsRect()
            width = self.header.minimize.width() * 3
            caption = QRect(area.right() + 1 - width, area.top(), width, self.header.height())
            mask -= QRegion(caption)
        self.rim.setMask(mask)
        self.rim.raise_()
        self.rim.show()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_rim()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            self.update_frame()

    def paintEvent(self, event):
        face = self.contentsRect()
        with QPainter(self) as painter:
            if not self.contentsMargins().left() or face.adjusted(10, 10, -10, -10).contains(event.rect()):
                painter.fillRect(event.rect(), QColor("#222222"))
                return
            painter.setRenderHint(QPainter.Antialiasing)
            border = QRectF(face).adjusted(-.5, -.5, .5, .5)
            shadow = border.translated(0, 2)
            painter.setBrush(QColor(0, 0, 0, 100))
            for i, alpha in enumerate((90, 75, 58, 44, 32, 22, 14, 8, 4, 2), 1):
                painter.setPen(QColor(0, 0, 0, alpha))
                painter.drawRoundedRect(shadow.adjusted(-i, -i, i, i), self.RADIUS + i, self.RADIUS + i)
                painter.setBrush(Qt.NoBrush)
            painter.setPen(QColor("#585858"))
            painter.setBrush(QColor("#222222"))
            painter.drawRoundedRect(border, self.RADIUS, self.RADIUS)

    def edges_at(self, pos):
        area = self.contentsRect()
        edges = Qt.Edge(0)
        if self.contentsMargins().left() and not self.interior.contains(pos):
            if pos.x() < area.left() + self.CORNER:
                edges |= Qt.LeftEdge
            elif pos.x() > area.right() - self.CORNER:
                edges |= Qt.RightEdge
            if pos.y() < area.top() + self.CORNER:
                edges |= Qt.TopEdge
            elif pos.y() > area.bottom() - self.CORNER:
                edges |= Qt.BottomEdge
        return edges

    def mouseMoveEvent(self, event):
        if self.resize_edge and event.buttons() & Qt.LeftButton:
            delta = event.globalPosition().toPoint() - self.resize_start
            rect = self.resize_rect
            dx = min(delta.x(), rect.width() - self.minimumWidth())
            dy = min(delta.y(), rect.height() - self.minimumHeight())
            self.setGeometry(rect.adjusted(
                dx if self.resize_edge & Qt.LeftEdge else 0,
                dy if self.resize_edge & Qt.TopEdge else 0,
                delta.x() if self.resize_edge & Qt.RightEdge else 0,
                delta.y() if self.resize_edge & Qt.BottomEdge else 0))
            return
        edge = self.edges_at(event.position().toPoint())
        if edge in (Qt.TopEdge, Qt.BottomEdge):
            self.setCursor(Qt.SizeVerCursor)
        elif edge in (Qt.LeftEdge, Qt.RightEdge):
            self.setCursor(Qt.SizeHorCursor)
        elif edge in (Qt.TopEdge | Qt.LeftEdge, Qt.BottomEdge | Qt.RightEdge):
            self.setCursor(Qt.SizeFDiagCursor)
        elif edge:
            self.setCursor(Qt.SizeBDiagCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self, event):
        edge = self.edges_at(event.position().toPoint())
        if edge and event.button() == Qt.LeftButton:
            # Some Qt backends cannot initiate interactive window resizing.
            if not self.windowHandle().startSystemResize(edge):
                self.resize_edge = edge
                self.resize_start = event.globalPosition().toPoint()
                self.resize_rect = self.geometry()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self.resize_edge = Qt.Edge(0)
        super().mouseReleaseEvent(event)
