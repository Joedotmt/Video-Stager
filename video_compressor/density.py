"""Automatic workspace sizing in Qt logical pixels."""
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication, QFrame, QLineEdit


def choose(size, previous):
    # Leave an overlap so a small resize cannot flip the layout back and forth.
    for level, width, height in ((2, 2140, 1150), (1, 1530, 800)):
        inset = 42 if previous >= level else 0
        if size.width() >= width - inset and size.height() >= height - inset:
            return level
    return 0


def _style(level):
    if not level:
        return ""
    point = max(9, QApplication.font().pointSize()) + level
    return f"""
        QLabel, QPushButton, QComboBox, QToolButton, QLineEdit, QCheckBox, Timeline, SeekSlider {{
            font-size: {point}pt;
        }}
        QPushButton, QLineEdit, QComboBox, QToolButton#advanced {{
            min-height: {20 + 4 * level}px; border-radius: 4px;
        }}
        QPushButton#windowControl {{ min-height: 20px; }}
        QPushButton#caption, QPushButton#closeCaption {{ border-radius: 0; }}
        QFrame#header QFrame#bar {{ background: transparent; border: none; }}
        QFrame#trimBar QPushButton {{ padding: 2px {6 + 2 * level}px; }}
        ComboBox QAbstractItemView::item {{ min-height: {26 + 4 * level}px; }}
        QFrame#playback QPushButton, QFrame#bar QPushButton {{ padding: 2px {9 + 2 * level}px; }}
        QFrame#strip, QFrame#exportPanel {{ border-color: #505050; }}
        QLabel#title {{ font-size: {18 + 2 * level}px; }}
    """


def _navigation(window, level):
    editor, header = window.editor, window.header
    # The same zoom controls live above the canvas or in the center of the header.
    if level:
        if editor.zoom_controls.parentWidget() is not header:
            header.layout().insertWidget(1, editor.zoom_controls)
        editor.zoom_controls.setVisible(window.pages.currentWidget() is editor)
    else:
        editor.zoom_controls.setParent(editor.canvas)
        editor.zoom_controls.show()
    header.layout().setStretch(0, 6 if level else 4)
    header.setMinimumHeight(40 + 4 * level)
    icon = 16 + 2 * level
    for control in (header.minimize, header.maximize, header.close_button):
        control.setFixedWidth(46 + 2 * level)
        control.setIconSize(QSize(icon, icon))
    header.logo.setIconSize(QSize(icon + 12, icon + 12))
    header.logo.setFixedSize(icon + 18, icon + 18)
    window.update_rim()
    window.drop_zone.setMinimumSize(550 + 60 * level, 265 + 40 * level)

    for tab in (editor.home, *editor.tabs.values()):
        tab.setMinimumSize(104 + 14 * level, 32 + 4 * level)
        tab.setIconSize(QSize(icon, icon))
    cog = window.settings_button
    cog.setFixedSize(36 + 4 * level, 32 + 4 * level)
    cog.setIconSize(QSize(icon + 2, icon + 2))
    nav = window.navigation.layout()
    nav.setSpacing(5 + level)
    nav.setContentsMargins(9, 6 + level, 9, 6 + level)
    # Mirror the settings button on the left to keep the tabs centered.
    nav.itemAt(0).spacerItem().changeSize(cog.width() + nav.spacing(), 0)
    nav.invalidate()


def _transport(editor, level):
    editor.volume_box.setFixedHeight(26 + 4 * level)
    editor.volume.setFixedWidth(148 + 32 * level)
    editor.mute.setFixedWidth(36 + 4 * level)
    editor.mute.setIconSize(QSize(18 + 2 * level, 18 + 2 * level))
    editor.sound_controls.layout().setSpacing(6 + 3 * level)
    gap = 3 + 12 * level
    editor.time_controls.layout().setContentsMargins(3, 0, gap, 0)
    editor.sound_controls.layout().setContentsMargins(gap, 0, 3, 0)
    editor.playback.layout().setContentsMargins(10, 7 + level, 10, 7 + 2 * level)
    for button in editor.shuttle:
        play = button is editor.play_button
        size = 16 + level * (4 if play else 2)
        button.setIconSize(QSize(size, size))
        button.setMinimumWidth(40 + level * (11 if play else 4))
    editor.scrubber.setFixedHeight(42 + 5 * level)


def _trim(editor, level):
    inspector = editor.inspector.layout()
    inspector.setSpacing(4 + 2 * level)
    pad = max(1, level)
    inspector.setContentsMargins(5 + 3 * level, pad, 2 + level, pad)
    editor.label.setContentsMargins(0, 0, 4 * level, 0)
    editor.duration_caption.setContentsMargins(4 * level, 0, 0, 0)
    editor.length.setContentsMargins(0, 0, 4 * level, 0)
    fit = editor.timeline_zoom[-1]
    fit.setText("Fit timeline" if level else "Fit")
    fit.setMinimumWidth(90 + 10 * level if level else 0)
    for action in (editor.mark_in, editor.mark_out):
        action.setMinimumWidth(67 + 8 * level if level else 0)
    editor.clear_marks.setText("Reset cuts" if level else "Reset")
    editor.clear_marks.setVisible(not level or bool(editor.source and editor.cuts.ranges))
    editor.grip.setVisible(bool(level) and editor.uses_timeline)
    editor.arrange_trim(level)
    editor.space_trim()
    bar = editor.trim_bar
    bar.layout().setContentsMargins(9, (3, 5, 8)[level], 9, 3)
    # Allow for the inspector border even before a segment is selected.
    height = max(26 + 4 * level, editor.mark_in.sizeHint().height())
    bar.setMinimumHeight(height + (12, 14, 19)[level])
    editor.timeline.set_density(level)


def restyle(window, level):
    """Update metrics only on a level change, never on every resize or video frame."""
    editor, settings = window.editor, window.settings
    editor.density = editor.canvas.density = level
    _navigation(window, level)
    window.centralWidget().setStyleSheet(_style(level))
    editor.size_time_fields()
    editor.zoom.setFixedWidth(max(72, editor.zoom.fontMetrics().horizontalAdvance("6400.00") + 22 + 2 * level))
    _transport(editor, level)
    _trim(editor, level)
    for field in editor.crop_fields:
        field.setMaximumWidth(66 + 8 * level)
    for field in editor.scale_fields:
        field.setMaximumWidth(78 + 10 * level)
    for strip in (editor.crop_strip, editor.scale_strip):
        strip.layout().setSpacing(6 + 2 * level)
        x, y = 8 + 3 * level, 5 + level
        strip.layout().setContentsMargins(x, y, x, y)
    for panel in (settings, *settings.findChildren(QFrame, "panel")):
        panel.layout().setSpacing(6 + 2 * level)
    for field in settings.findChildren(QLineEdit):
        field.setFixedWidth(100 + 10 * level)
    canvas = editor.canvas
    canvas.position_panels()
    if canvas.model:
        if canvas.automatic:
            canvas.auto_fit()
        else:
            canvas.refresh()
