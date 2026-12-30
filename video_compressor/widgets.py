"""Common compact controls and the dark workspace palette."""
from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygonF
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QApplication, QComboBox, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QListView, QPushButton, QSizePolicy, QSlider, QStyle)


class VolumeSlider(QSlider):
    """Make the entire track a drag target, including above and below the thumb."""
    def __init__(self):
        super().__init__(Qt.Horizontal)
        self.setRange(0, 100)
        self.setValue(100)
        self.setFixedWidth(148)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self.setAccessibleName("Preview volume")
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)

    def thumb(self):
        return 9 + QStyle.sliderPositionFromValue(0, 100, self.value(), self.width() - 21)

    def place(self, event):
        x = round(event.position().x() - self.offset)
        self.setSliderPosition(QStyle.sliderValueFromPosition(0, 100, x - 9, self.width() - 21))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            dx = event.position().x() - self.thumb()
            self.offset = dx if abs(dx) <= 7 else 0
            self.setSliderDown(True)
            self.place(event)
            self.update()

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self.place(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.isSliderDown():
            self.place(event)
            self.setSliderDown(False)
            self.update()

    def paintEvent(self, event):
        active = self.underMouse() or self.isSliderDown() or self.hasFocus()
        x, y = self.thumb(), self.height() / 2
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor("#5a5a5a"), 4, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(9, y), QPointF(self.width() - 12, y))
            p.setPen(QPen(QColor("#85a7ff" if active else "#628aff"), 4, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(9, y), QPointF(x, y))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#ffffff" if active else "#dadada"))
            r = 7 if active else 6
            p.drawEllipse(QPointF(x, y), r, r)


class ComboBox(QComboBox):
    """Keep Qt's keyboard and popup handling with a flat list and chevron."""

    def __init__(self):
        super().__init__()
        self.setView(QListView())
        self.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.view().setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view().setMouseTracking(True)

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.translate(self.width() - 13, self.height() / 2)
            if self.view().isVisible():
                painter.rotate(180)
            painter.setPen(QPen(self.palette().text(), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPolyline(QPolygonF([QPointF(-4, -2), QPointF(0, 2), QPointF(4, -2)]))


def svg_icon(svg, width, height):
    pixmap = QPixmap(width, height)
    pixmap.fill(Qt.transparent)
    with QPainter(pixmap) as painter:
        QSvgRenderer(svg.encode()).render(painter)
    return QIcon(pixmap)


def transport_icon(path):
    # The same glyphs as the web transport, with a light foreground on all platforms.
    return svg_icon('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
                    f'<path fill="#eee" d="{path}"/></svg>', 40, 40)


def button(text, action, tip="", *, binding=None):
    widget = QPushButton(text)
    widget.clicked.connect(action)
    if binding:
        widget.setProperty("binding", binding)
    widget.setToolTip(tip)
    return widget


def reset_button(action, description):
    widget = button("", action, description)
    widget.setObjectName("reset")
    widget.setAccessibleName(description)
    widget.setIcon(transport_icon("M2 3h2.3v4A9.2 9.2 0 1 1 3 14h2.4A6.9 6.9 0 1 0 6.2 8.3H10v2.3H2z"))
    widget.setIconSize(QSize(18, 18))
    return widget


def time_font():
    return QFontDatabase.systemFont(QFontDatabase.FixedFont)


def field(name, width=92):
    widget = QLineEdit()
    # Let video drops reach the window even when the pointer is over a field.
    widget.setAcceptDrops(False)
    widget.setAccessibleName(name)
    widget.setFixedWidth(width)
    widget.setAlignment(Qt.AlignRight)
    widget.setMaxLength(256)
    widget.setToolTip(name)
    return widget


def row(*items, name="bar", margin=6, spacing=6):
    frame = QFrame(objectName=name)
    frame.setFocusPolicy(Qt.ClickFocus)
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(margin + 3, margin, margin + 3, margin)
    layout.setSpacing(spacing)
    for item in items:
        if item is None:
            layout.addStretch()
        elif isinstance(item, str):
            layout.addWidget(QLabel(item))
        else:
            layout.addWidget(item, 1 if item.sizePolicy().horizontalPolicy() == QSizePolicy.Ignored else 0)
    return frame


def flexible_label():
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


def apply_theme(app: QApplication):
    app.setStyle("Fusion")
    palette = QPalette()
    for role, color in [(QPalette.Window, "#1b1b1b"), (QPalette.Base, "#2c2c2c"),
                        (QPalette.WindowText, "#dbdbdb"), (QPalette.Text, "#dbdbdb"),
                        (QPalette.Button, "#393939"), (QPalette.ButtonText, "#dbdbdb"),
                        (QPalette.Highlight, "#5681ff"), (QPalette.HighlightedText, "#ffffff"),
                        (QPalette.ToolTipBase, "#2c2c2c"), (QPalette.ToolTipText, "#f2f2f2")]:
        palette.setColor(role, QColor(color))
    for role in [QPalette.WindowText, QPalette.Text, QPalette.ButtonText]:
        palette.setColor(QPalette.Disabled, role, QColor("#828282"))
    app.setPalette(palette)
    app.setStyleSheet("""
        QFrame#bar, QFrame#panel {background:#222; border:1px solid #111;}
        QFrame#panel {border-radius:3px;}
        QFrame#strip {background:#222; border:1px solid #555; border-radius:4px;}
        QPushButton#drop {background:#222; border:2px dashed #555; border-radius:8px;}
        QPushButton#drop:hover, QPushButton#drop:focus {border-color:#888;}
        QPushButton#drop:pressed {background:#292e3c;}
        QFrame#dropOverlay {background:rgba(86, 129, 255, 75); border:3px solid #5681ff;}
        QLabel#muted {color:#afafaf;}
        QLabel#title {font-size:18px; font-weight:600; color:#f2f2f2;}
        QLabel#heading {font-weight:600; color:#f2f2f2;}
        QStackedWidget {background:#1b1b1b; border-bottom-left-radius:9px; border-bottom-right-radius:9px;}
        QFrame#header {border-bottom:1px solid #111;}
        QFrame#notification {background:#292929; border-bottom:1px solid #111;}
        QFrame#divider {background:#444;}
        QFrame#inspector, QFrame#removedSegment {
            background:#252525; border:2px solid #86acff; border-radius:5px;
        }
        QFrame#removedSegment {border-color:#f58d95;}
        QLabel#segmentName {font-weight:600; color:#bcd2ff;}
        QFrame#trimBar QLineEdit {background:#191919;}
        QToolButton#advanced {color:#f2f2f2; font-weight:600; border:1px solid transparent;
                              border-radius:3px; padding:3px; text-align:left;}
        QToolButton#advanced:hover {background:#333;}
        QToolButton#advanced:focus {border-color:#5681ff;}
        QFrame#exportPanel {background:#1b1b1b; border:1px solid #555; border-radius:4px;}
        QFrame#exportTitle {background:#292929; border-bottom:1px solid #111;}
        QScrollArea#sidebar {background:#1b1b1b; border:none;}
        QFrame#exportPanel QPushButton#primary {padding:5px 9px;}
        QPushButton#windowControl {background:transparent; border-color:transparent; padding:0;}
        QPushButton#windowControl:hover {background:#444;}
        QPushButton#windowControl:pressed {background:#323232;}
        QPushButton#windowControl:focus {border-color:#5681ff;}
        QPushButton#caption, QPushButton#closeCaption {
            background:transparent; border:0; border-radius:0; padding:0;
        }
        QPushButton#caption:hover {background:#444;}
        QPushButton#caption:pressed {background:#505050;}
        QPushButton#closeCaption:hover {background:#c42b36;}
        QPushButton#closeCaption:pressed {background:#9e252e;}
        QPushButton#caption:focus, QPushButton#closeCaption:focus {border-bottom:2px solid #5681ff;}
        QPushButton, QLineEdit, QComboBox {background:#393939; border:1px solid #444;
                      border-radius:3px; min-height:20px; padding:2px 9px;}
        QPushButton:hover {background:#444;}
        QPushButton:pressed, QPushButton:checked {background:#323232; border-color:#5681ff;}
        QPushButton#primary:enabled {background:#5681ff; color:white; border-color:#496dd8;}
        QPushButton#primary:enabled:hover {background:#668eff;}
        QLineEdit, QComboBox {background:#2c2c2c; padding:2px 6px;}
        QLineEdit:hover, QComboBox:hover {border-color:#6d6d6d;}
        QPushButton:focus, QLineEdit:focus, QComboBox:focus {border-color:#5681ff;}
        QPushButton#settingsCog {background:transparent; border-color:transparent; padding:0;}
        QPushButton#settingsCog:hover {background:#393939; border-color:#444;}
        QPushButton#settingsCog:focus {border-color:#5681ff;}
        QFrame#volume {background:#303030; border:1px solid #444; border-radius:4px;}
        QFrame#volume:hover {border-color:#666;}
        QFrame#volume QPushButton#mute {background:transparent; border:none; padding:0;}
        QFrame#volume QPushButton#mute:hover {background:#444;}
        QFrame#volume QPushButton#mute:focus {border:1px solid #5681ff;}
        QFrame#tracks {background:#1b1b1b; border:none;}
        QFrame#trimBar, QFrame#playback {border:none;}
        QFrame#trimBar QPushButton {padding:2px 6px;}
        QFrame#workflows {background:#222;
                          border-bottom-left-radius:9px; border-bottom-right-radius:9px;}
        QPushButton#workflow {padding:5px 10px;}
        QPushButton#workflow:checked {background:#2c2c2c; border-color:#5681ff; color:#fff;}
        QPushButton:pressed, QPushButton#workflow:pressed, QPushButton#settingsCog:pressed,
        QFrame#volume QPushButton#mute:pressed, QPushButton#primary:enabled:pressed {
            background:#385898; border-color:#86acff; color:#fff;
        }
        QSlider#scrubber {margin:0 12px;}
        ComboBox {background:#323232; padding:2px 6px 2px 8px; border-radius:4px;}
        ComboBox::drop-down {width:24px; border:none;}
        ComboBox::down-arrow {image:none;}
        ComboBox:hover, ComboBox:on {background:#393939; border-color:#686868;}
        ComboBox QAbstractItemView {background:#292929; border:1px solid #525252;
                                    padding:3px; outline:none; selection-background-color:#3e517c;}
        ComboBox QAbstractItemView::item {min-height:26px; padding:1px 7px; border-radius:3px;}
        ComboBox QAbstractItemView::item:hover {background:#414141;}
        ComboBox QAbstractItemView::item:selected {background:#3e517c; color:#fff;}
        QPushButton:disabled, QLineEdit:disabled, QComboBox:disabled {background:#222; color:#828282;}
        QProgressBar {background:#111; border:1px solid #111; border-radius:3px; text-align:center;}
        QProgressBar::chunk {background:#5681ff;}
        QMenu {background:#292929; border:1px solid #525252; padding:3px;}
        QMenu::item {padding:6px 24px 6px 10px; border-radius:3px;}
        QMenu::item:selected {background:#3e517c; color:#fff;}
        QMenu::separator {height:1px; background:#494949; margin:3px 6px;}
        QMenu#timelineMenu {border-radius:6px;}
        QMenu#timelineMenu::item {padding:4px 10px;}
        QMenu#timelineMenu::separator {margin:2px 6px;}
        QToolTip {color:#f2f2f2; background:#2c2c2c; border:1px solid #555;}
    """)
