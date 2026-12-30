"""Offscreen interaction tests with a real FFmpeg, FFprobe, Qt player and save dialog."""
from array import array
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMimeData, QPoint, QPointF, QProcess, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import (QDesktopServices, QDragEnterEvent, QDragLeaveEvent,
                           QDropEvent, QPainter, QPixmap)
from PySide6.QtMultimedia import QAudioBufferOutput, QAudioFormat, QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QFileDialog, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QToolButton)

from video_compressor import BRAND
from video_compressor.__main__ import configure_file_picker
from video_compressor.devices import Device, RenderDevices
from video_compressor.encoder import command, ffmpeg
from video_compressor.localization import CATALOG, Language, read_catalog
from video_compressor.model import AudioTrack, Crop, Cuts, Segment, Source
from video_compressor.preferences import LanguageDialog, Preferences
from video_compressor.settings import display_size
from video_compressor.shortcuts import Bindings, DEFAULT_TEXT
from video_compressor.timeline import Timeline
from video_compressor.widgets import apply_theme
from video_compressor.window import Window


def probe(path):
    data = subprocess.check_output([os.environ.get("FFPROBE", "ffprobe"), "-v", "error",
                                    "-show_streams", "-of", "json", str(path)])
    return json.loads(data)["streams"]


class QtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not QApplication.instance():
            # Only the automated dialog tests need Qt widgets they can type into.
            QApplication.setAttribute(Qt.AA_DontUseNativeDialogs)
        cls.app = QApplication.instance() or QApplication([])
        apply_theme(cls.app)


class TimelineTests(QtTests):
    def test_track_divider_fits_styled_names_and_preserves_view(self):
        t = Timeline()
        self.addCleanup(t.close)
        t.setStyleSheet("QCheckBox { font-size: 15pt; }")
        t.resize(1500, 200)
        t.show()
        source = Source(640, 480, 25, 30, 1, (AudioTrack(0, 128, "SoundHandle"),), "h264")
        t.reset(source, Cuts(source.frames))
        t.set_playhead(375)
        t.zoom_to(3)
        t.motion.finish()
        row = t.audio_rows[0]
        initial = t.gutter
        self.assertEqual(row.text(), row.label)
        self.assertGreaterEqual(row.width() + row.x() - t.label_left, row.fontMetrics().horizontalAdvance(row.text()))
        left = t.offset / t.pps

        def divider():
            return t.divider.mapTo(t, t.divider.rect().center())

        def drag(dx):
            point = divider()
            dest = point + QPoint(dx, 0)
            QTest.mousePress(t.windowHandle(), Qt.LeftButton, pos=point)
            QTest.mouseMove(t.windowHandle(), dest)
            QTest.mouseRelease(t.windowHandle(), Qt.LeftButton, pos=dest)
            self.assertAlmostEqual(t.offset / t.pps, left)
            self.assertEqual((t.playhead, t.zoom, t.selected_audio), (375, 3, (0,)))

        drag(80)
        self.assertEqual(t.gutter, initial + 80)
        drag(-200)
        self.assertIn("…", row.text())
        self.assertIn("SoundHandle", row.toolTip())
        QTest.mouseDClick(t.windowHandle(), Qt.LeftButton, pos=divider())
        self.assertEqual(t.gutter, initial)
        self.assertEqual(row.text(), row.label)

    def test_auto_track_width_uses_available_space_for_long_names(self):
        t = Timeline()
        self.addCleanup(t.close)
        name = "Dialogue and room microphones (original stereo recording)"
        source = Source(640, 480, 25, 30, 1, (AudioTrack(0, 128, name),), "h264")
        t.reset(source, Cuts(source.frames))
        row = t.audio_rows[0]
        text_width = row.fontMetrics().horizontalAdvance(row.label)
        t.resize(2 * text_width, 200)
        t.show()
        self.assertLessEqual(t.gutter - t.padding, t.width() // 4)
        self.assertIn("…", row.text())
        self.assertIn(name, row.toolTip())
        t.resize(4 * (t.label_left + text_width + 20), t.height())
        self.assertEqual(row.text(), row.label)
        self.assertGreaterEqual(row.x() + row.width() - t.label_left, text_width)

    def test_scrolling_audio_rows_keeps_hidden_selections(self):
        timeline = Timeline()
        self.addCleanup(timeline.close)
        tracks = tuple(AudioTrack(i, 128) for i in range(8))
        source = Source(640, 480, 25, 5, 1, tracks, "h264")
        timeline.reset(source, Cuts(source.frames))
        timeline.resize(900, timeline.sizeHint().height())
        timeline.show()
        self.assertTrue(timeline.track_scroll.isVisible())
        self.assertTrue(timeline.audio_rows[-1].isHidden())
        self.assertEqual(timeline.audio_summary, f"1–{len(timeline.visible_rows)} of 8")
        timeline.track_scroll.setValue(timeline.track_scroll.maximum())
        self.assertTrue(timeline.audio_summary.endswith("–8 of 8"))
        self.assertTrue(timeline.audio_rows[-1].isVisible())
        QTest.mouseClick(timeline.audio_rows[-1], Qt.LeftButton)
        self.assertEqual(timeline.selected_audio, (0, 7))
        timeline.reset(source, Cuts(source.frames))
        self.assertEqual(timeline.track_scroll.value(), 0)
        self.assertEqual(timeline.selected_audio, (0,))

    def test_full_timeline_and_fractional_last_frame_reach_both_ends(self):
        timeline = Timeline()
        self.addCleanup(timeline.close)
        source = Source(1920, 1080, 30, 3720.012, 2, (), "h264")
        timeline.reset(source, Cuts(source.frames))
        timeline.resize(1150, timeline.sizeHint().height())
        timeline.show()
        start, end = timeline.gutter, timeline.gutter + timeline.viewport
        self.assertEqual(timeline.x(0), start)
        self.assertEqual(timeline.x(source.frames), end)
        self.assertEqual(timeline.at(start + 1), 0)
        self.assertEqual(timeline.at(end - 1), source.frames)
        self.assertEqual(timeline.nav().width(), timeline.viewport)
        self.assertEqual(timeline.hit(timeline.nav().center()), ("nav", None))
        timeline.zoom_to(.8)
        self.assertTrue(timeline.start_glow.motion.active and timeline.end_glow.motion.active)
        timeline.hide()
        self.assertFalse(timeline.start_glow.motion.active or timeline.end_glow.motion.active)

    def test_waveform_failure_keeps_export_toggle(self):
        timeline = Timeline()
        source = Source(640, 480, 25, 5, 1, (AudioTrack(0, 128),), "h264")
        original_height = timeline.height()
        with patch("video_compressor.waveform.ffmpeg", return_value="/invalid/missing/ffmpeg"):
            timeline.reset(source, Cuts(source.frames), Path("clip.mp4"))
            QTest.qWait(100)
        self.assertTrue(timeline.audio_rows[0].finished)
        self.assertEqual(timeline.selected_audio, (0,))
        self.assertGreater(timeline.height(), original_height)
        self.assertEqual(timeline.hit(QPointF(250, 50)), ("track", None))

    def test_ruler_labels_clear_both_edge_timestamps(self):
        timeline = Timeline()
        source = Source(1920, 1080, 30, 36, 2, (AudioTrack(0, 128),), "h264")
        timeline.reset(source, Cuts(source.frames))
        timeline.resize(924, 112)
        surface = QPixmap(timeline.size())
        for level, zoom, offset in [(0, 1, 0), (2, 2, 0), (0, 5, 24), (1, 8, 400)]:
            with self.subTest(level=level, zoom=zoom, offset=offset), QPainter(surface) as painter:
                timeline.set_density(level)
                timeline.zoom_to(zoom, 0, 0)
                timeline.pan(offset)
                with patch.object(painter, "drawText") as draw:
                    timeline._ruler(painter)
                labels = [call.args for call in draw.call_args_list]
                self.assertGreater(len(labels), 2)
                if offset == 0:
                    self.assertEqual(labels[0][-1], "00:00.000")
                if zoom == 1:
                    self.assertEqual(labels[1][-1], "00:36.000")
                bounds = sorted((painter.boundingRect(*args) for args in labels), key=lambda r: r.left())
                for left, right in zip(bounds, bounds[1:]):
                    self.assertGreaterEqual(right.left() - left.right(), 6)


class HeaderTests(QtTests):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name)

    def test_workspace_defaults_and_saved_opt_out(self):
        window = Window(self.config)
        self.addCleanup(window.close)
        self.assertTrue(window.editor.power_user)
        self.assertEqual(window.editor.workflows, ("Crop", "Scale"))
        window.devices.finished.emit([], "")
        dialog = Preferences(window, window.devices, window.shortcuts_path, window.editor.bindings)
        self.assertTrue(dialog.power_user.isChecked())
        dialog.power_user.setChecked(False)
        dialog.set_language("mt")
        dialog.accept()
        restored = Window(self.config)
        self.addCleanup(restored.close)
        self.assertFalse(restored.editor.power_user)
        self.assertEqual(restored.lang.code, "mt")
        self.assertEqual(restored.open_button.text(), CATALOG["mt"]["Choose Video…"])
        self.assertEqual(restored.drop_zone.findChild(QLabel, "title").text(), restored.lang("Drop a video here"))

    def test_first_launch_language_chooser_remembers_the_selection(self):
        window = Window(self.config)
        self.addCleanup(window.close)
        window.show()
        choices = {}

        def select():
            dialog = self.app.activeModalWidget()
            for option in dialog.findChildren(QToolButton):
                choices[option.objectName()] = (option.text(), not option.icon().isNull())
            option = dialog.findChild(QToolButton, "mt")
            option.setFocus()
            QTest.keyClick(option, Qt.Key_Return)
            if dialog.isVisible():
                dialog.reject()

        QTimer.singleShot(20, select)
        window.choose_initial_language()
        self.assertEqual(choices["en"], ("English", True))
        self.assertEqual(choices["mt"], ("Malti", True))
        self.assertEqual(window.lang.code, "mt")
        self.assertEqual(window.config.value("workspace/language"), "mt")
        self.assertEqual(window.editor.tabs["Scale"].text(), window.lang("Scale"))
        self.assertIn(window.lang("Fit preview"), window.editor.bound_buttons["fit_preview"].toolTip())
        restored = Window(self.config)
        self.addCleanup(restored.close)
        with patch.object(LanguageDialog, "choose") as choose:
            restored.choose_initial_language()
            choose.assert_not_called()
        self.assertEqual(restored.lang.code, "mt")

    def test_dismissing_first_launch_keeps_current_language(self):
        window = Window(self.config)
        self.addCleanup(window.close)
        default = window.lang.code
        with patch.object(LanguageDialog, "choose", return_value=None) as choose:
            window.choose_initial_language()
            window.choose_initial_language()
            choose.assert_called_once()
        self.assertEqual(window.config.value("workspace/language"), default)

    def test_translation_fallbacks(self):
        path = self.config / "test.csv"
        path.write_text('en,mt\n"Hello, {name}","Bonġu, {name}"\nBlank,\nTrack {n},Binarju {x}\n',
                        encoding="utf-8-sig")
        with patch("video_compressor.localization.CATALOG", read_catalog(path)):
            lang = Language()
            lang.code = "mt"
            self.assertEqual(lang("Hello, {name}", name="Joe"), "Bonġu, Joe")
            self.assertEqual(lang("Blank"), "Blank")
            self.assertEqual(lang("Unknown"), "Unknown")
            self.assertEqual(lang("Track {n}", n=2), "Track 2")

    @unittest.skipUnless((BRAND / "video-stager.svg").is_file(), "Build without app artwork")
    def test_application_icon_and_drop_zone(self):
        window = Window(self.config)
        self.addCleanup(window.close)
        self.assertFalse(window.windowIcon().pixmap(32, 32).isNull())
        self.assertEqual(window.header.logo.icon().cacheKey(), window.windowIcon().cacheKey())
        logo = window.drop_zone.findChild(QLabel, "appLogo")
        self.assertFalse(logo.pixmap().isNull())

    def test_window_without_brand_assets(self):
        with tempfile.TemporaryDirectory() as directory, patch("video_compressor.window.BRAND", Path(directory)):
            window = Window(self.config)
            self.addCleanup(window.close)
            self.assertIsNone(window.drop_zone.findChild(QLabel, "appLogo"))
            self.assertTrue(window.header.logo.isHidden())

    def test_home_drag_keeps_the_drop_zone_above_the_highlight(self):
        window = Window(self.config)
        self.addCleanup(window.close)
        window.show()
        QTest.qWait(20)
        zone = window.drop_zone
        zone.setFocus()
        QTest.mouseMove(zone, zone.rect().center())
        self.app.processEvents()
        root = window.centralWidget()
        content = zone.rect().adjusted(10, 10, -10, -10)

        def card_image():
            return root.grab(content.translated(zone.mapTo(root, QPoint()))).toImage()

        before = card_image()
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(Path.cwd() / "clip.mp4"))])
        event = QDragEnterEvent(QPointF(60, 80), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        self.app.sendEvent(window, event)
        self.assertTrue(event.isAccepted())
        self.assertTrue(window.drop_overlay.isVisible())
        self.assertEqual(window.drop_overlay.geometry(), window.centralWidget().rect())
        self.assertFalse(window.drop_overlay.children())
        self.assertTrue(zone.isVisible())
        self.assertEqual(card_image(), before)
        edge = root.grab(zone.rect().translated(zone.mapTo(root, QPoint()))).toImage()
        for x in range(edge.width() // 3, 2 * edge.width() // 3):
            color = edge.pixelColor(x, 1)
            self.assertEqual(color.red(), color.blue())
        window.resize(1150, 765)
        self.app.processEvents()
        self.assertEqual(window.drop_overlay.geometry(), window.centralWidget().rect())
        self.assertEqual(card_image(), before)
        self.app.sendEvent(window, QDragLeaveEvent())
        self.assertFalse(window.drop_overlay.isVisible())
        self.assertTrue(window.drop_zone.isVisible())

    def test_empty_window_and_clickable_drop_zone(self):
        window = Window(self.config)
        self.addCleanup(window.close)
        window.show()
        QTest.qWait(20)
        self.assertTrue(window.header.logo.isChecked())
        self.assertFalse(any(b.text() == "Home" for b in window.navigation.findChildren(QPushButton)))
        self.assertTrue(all(not tab.isEnabled() for tab in window.editor.tabs.values()))
        self.assertFalse(window.export_panel.isVisible())
        self.assertFalse(window.header.output.text())
        self.assertFalse(window.header.outputinfo.text())
        self.assertFalse(window.export_button.isVisible())
        self.assertFalse(window.editor.proxy.isVisible())
        self.assertTrue(window.open_button.isVisible())
        self.assertEqual(window.open_button.text(), "Choose Video…")
        self.assertTrue(window.header.isAncestorOf(window.open_button))
        self.assertTrue(window.settings_button.isVisible())
        self.assertTrue(window.navigation.isAncestorOf(window.settings_button))
        self.assertFalse(window.notification.isVisible())
        self.assertEqual(window.status.text(), "")
        zone = window.drop_zone
        self.assertFalse(zone.findChildren(QPushButton))
        self.assertGreater(zone.height(), 200)
        with patch.object(QFileDialog, "getOpenFileName", return_value=("", "")) as choose:
            for point in (QPoint(10, 10), zone.rect().center(), zone.rect().bottomRight() - QPoint(9, 9)):
                self.assertIs(window.childAt(zone.mapTo(window, point)), zone)
                QTest.mouseClick(zone, Qt.LeftButton, pos=point)
            self.assertEqual(choose.call_count, 3)
        window.busy("Reading video")
        self.assertTrue(window.notification.isVisible())
        self.assertTrue(window.bar.isVisible())
        window.finished(None, "Unreadable file")
        self.assertEqual(window.status.text(), "Unreadable file")
        self.assertFalse(window.bar.isVisible())
        window.dismiss.click()
        self.assertFalse(window.notification.isVisible())
        self.assertFalse(window.export_panel.isVisible())
        self.assertFalse(window.export_button.isVisible())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux desktop integration")
    def test_gnome_picker_uses_portal(self):
        with patch.dict(os.environ, XDG_CURRENT_DESKTOP="GNOME", QT_QPA_PLATFORMTHEME="gtk3"):
            configure_file_picker()
            self.assertEqual(os.environ["QT_QPA_PLATFORMTHEME"], "xdgdesktopportal")

    def test_move_and_resize_when_system_actions_are_unavailable(self):
        window = Window(self.config)
        self.addCleanup(window.close)
        window.resize(900, 680)
        window.show()
        QTest.qWait(20)
        handle = window.windowHandle()
        origin = window.pos()
        with patch.object(handle, "startSystemMove", return_value=False):
            QTest.mousePress(window.header, Qt.LeftButton, pos=QPoint(160, 10))
            QTest.mouseMove(window.header, QPoint(190, 25))
            QTest.mouseRelease(window.header, Qt.LeftButton)
            self.assertEqual(window.pos(), origin + QPoint(30, 15))
        with patch.object(handle, "startSystemResize", return_value=False):
            # The layout minimum depends on the platform's fonts and style.
            window.resize(window.width() + 40, window.height() + 30)
            size = window.size()
            start = QPoint(size.width() - 4, size.height() - 4)
            QTest.mousePress(window, Qt.LeftButton, pos=start)
            QTest.mouseMove(window, start - QPoint(20, 15))
            QTest.mouseRelease(window, Qt.LeftButton)
            self.assertEqual(window.width(), size.width() - 20)
            self.assertEqual(window.height(), size.height() - 15)

    def test_header_controls_and_resize(self):
        window = Window(self.config)
        self.addCleanup(window.close)
        window.show()
        QTest.qWait(20)
        header = window.header
        self.assertEqual(header.filename.text(), "Video Stager")
        self.assertEqual(window.windowTitle(), "Video Stager")
        self.assertEqual(header.y(), 0)
        self.assertTrue(header.isAncestorOf(header.logo))
        for control in (header.minimize, header.maximize, header.close_button):
            self.assertEqual(control.y(), 0)
            self.assertIs(window.childAt(control.mapTo(window, QPoint(1, 1))), control)
        self.assertEqual(header.minimize.geometry().right() + 1, header.maximize.x())
        self.assertEqual(header.maximize.geometry().right() + 1, header.close_button.x())
        self.assertEqual(header.close_button.geometry().right(), header.width() - 1)
        self.assertFalse(header.isAncestorOf(window.export_button))
        handle = window.windowHandle()
        with patch.object(handle, "startSystemMove") as move:
            QTest.mousePress(header.filename, Qt.LeftButton, pos=QPoint(5, 6))
            QTest.mouseMove(header.filename, QPoint(45, 6))
            QTest.mouseRelease(header.filename, Qt.LeftButton, pos=QPoint(45, 6))
            move.assert_called_once()
        # The same transparent margin that carries the shadow provides resize targets.
        rect = window.contentsRect()
        self.assertGreater(rect.left(), 0)
        x, y = rect.center().x(), rect.center().y()
        with patch.object(handle, "startSystemResize") as resize:
            for px, side in [(2, Qt.LeftEdge), (x, Qt.Edge(0)), (window.width() - 2, Qt.RightEdge)]:
                for py, end in [(2, Qt.TopEdge), (y, Qt.Edge(0)), (window.height() - 2, Qt.BottomEdge)]:
                    if side or end:
                        QTest.mouseClick(window, Qt.LeftButton, pos=QPoint(px, py))
                        resize.assert_called_with(side | end)
            # A press just inside the visible edge should reach the frame even
            # when a child widget, such as the header, fills that area.
            for pos, edge, cursor in [
                (QPoint(rect.left() + 5, y), Qt.LeftEdge, Qt.SizeHorCursor),
                (QPoint(x, rect.top() + 4), Qt.TopEdge, Qt.SizeVerCursor),
                (QPoint(rect.right() - 3, rect.bottom() - 15), Qt.RightEdge | Qt.BottomEdge, Qt.SizeFDiagCursor),
                (QPoint(rect.left() + 15, rect.bottom() - 4), Qt.LeftEdge | Qt.BottomEdge, Qt.SizeBDiagCursor),
            ]:
                target = window.childAt(pos)
                local = target.mapFrom(window, pos)
                QTest.mouseMove(handle, pos)
                self.assertEqual(target.cursor().shape(), cursor)
                QTest.mouseClick(target, Qt.LeftButton, pos=local)
                resize.assert_called_with(edge)
            close = header.close_button
            self.assertIs(window.childAt(close.mapTo(window, close.rect().center())), close)
        frame = window.grab().toImage()

        def alpha(x, y):
            scale = frame.devicePixelRatio()
            return frame.pixelColor(round(x * scale), round(y * scale)).alpha()

        self.assertLess(alpha(rect.left(), rect.top()), 255)
        self.assertLess(alpha(rect.left(), rect.bottom()), 255)
        self.assertLess(alpha(rect.right(), rect.bottom()), 255)
        self.assertEqual(alpha(rect.left() - 1, y), 255)
        self.assertTrue(0 < alpha(x, rect.bottom() + 5) < alpha(x, rect.bottom() + 2) < 255)
        QTest.mouseDClick(header.filename, Qt.LeftButton)
        self.app.processEvents()
        self.assertTrue(window.isMaximized())
        self.assertEqual(window.contentsRect(), window.rect())
        self.assertFalse(window.edges_at(QPoint(2, 2)))
        self.assertFalse(window.rim.isVisible())
        self.assertEqual(header.maximize.accessibleName(), "Restore")
        header.maximize.click()
        self.app.processEvents()
        self.assertFalse(window.isMaximized())
        self.assertEqual(window.contentsRect().left(), rect.left())
        self.assertTrue(window.rim.isVisible())
        header.minimize.click()
        self.assertTrue(window.isMinimized())
        window.showNormal()
        header.close_button.click()
        self.assertFalse(window.isVisible())


class DesktopTests(QtTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.tmp.name)
        cls.source = cls.folder / "movie with spaces.mp4"
        cls.silent = cls.folder / "silent.mp4"
        subprocess.run([ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "4",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", cls.source], check=True)
        subprocess.run([ffmpeg(), "-v", "error", "-i", cls.source, "-an", "-c:v", "copy", cls.silent], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def wait(self, condition, seconds=8):
        limit = time.monotonic() + seconds
        while not condition() and time.monotonic() < limit:
            QTest.qWait(15)
        self.assertTrue(condition(), self.w.logs.toPlainText())

    def setUp(self):
        self.config = self.folder / self._testMethodName
        # Exercise the four individual workflows unless a test enables the combined layout.
        config = QSettings(str(self.config / "settings.ini"), QSettings.IniFormat)
        config.setValue("workspace/powerUser", False)
        config.setValue("workspace/language", "en")
        self.w = Window(self.config)
        self.w.resize(1150, 795)
        self.w.show()
        self.w.open_file(self.source)
        self.wait(lambda: self.w.task is None)
        self.e = self.w.editor
        self.assertEqual(self.w.path, self.source)
        self.assertEqual(self.w.windowTitle(), self.source.name)
        self.assertEqual(self.w.header.filename.text(), self.source.name)
        self.wait(lambda: self.e.canvas.frame.isValid())

    def tearDown(self):
        if self.w.runner.busy:
            self.w.runner.cancel()
            self.wait(lambda: not self.w.runner.busy)
        self.w.close()
        self.w.deleteLater()
        QTest.qWait(10)

    def test_edit_shortcuts_from_settings(self):
        w, e = self.w, self.e
        w.devices.finished.emit([], "")
        e.timeline.setFocus()
        e.seek(25)
        opened = []

        def edit():
            dialog = self.app.activeModalWidget()
            opened.append(isinstance(dialog, Preferences))
            dialog.open_file.click()
            w.shortcuts_path.write_text("mark_in = K\nmark_out = Ctrl+L\nsettings = F2\nopen = \n")
            dialog.accept()
            if dialog.isVisible():
                dialog.reject()

        with patch.object(QDesktopServices, "openUrl", return_value=True) as launch:
            QTimer.singleShot(30, edit)
            QTest.keyClick(e.timeline, Qt.Key_F1)
            launch.assert_called_once_with(QUrl.fromLocalFile(str(w.shortcuts_path)))
        self.assertEqual(opened, [True])
        self.assertFalse(e.cuts.ranges)
        w.activateWindow()  # The offscreen plugin has no window manager to restore focus.
        self.wait(lambda: self.app.activeWindow() == w)
        e.timeline.setFocus()
        QTest.keyClick(e.timeline, Qt.Key_I)
        self.assertFalse(e.cuts.ranges)
        QTest.keyClick(e.timeline, Qt.Key_K)
        e.seek(75)
        QTest.keyClick(e.timeline, Qt.Key_L, Qt.ControlModifier)
        self.assertEqual(e.cuts.kept(), [(25, 75)])
        self.assertEqual(e.mark_in.text(), "Set In")
        self.assertEqual(e.mark_out.text(), "Set Out")
        self.assertEqual(e.mark_in.toolTip(), "Set In at playhead (K)")
        self.assertIn(e.bindings.label("mark_out"), e.mark_out.toolTip())
        self.assertFalse(w.shortcuts["open"].keys())
        self.assertEqual(w.shortcuts["settings"].keys()[0].toString(), "F2")
        e.tabs["Crop"].click()
        e.crop_fields[2].setFocus()
        QTest.keyClick(e.crop_fields[2], Qt.Key_K)
        self.assertEqual(e.cuts.kept(), [(25, 75)])
        restored = Window(self.config)
        self.assertEqual(restored.editor.bindings.label("mark_in"), "K")
        restored.close()
        restored.deleteLater()

    def test_window_wide_drop_feedback_and_replacement(self):
        w = self.w
        w.editor.tabs["Export"].click()
        self.assertTrue(w.export_panel.isVisible())
        self.assertTrue(w.export_button.isVisible())
        mime = QMimeData()
        header = QPointF(36, 25)

        def enter(point, url):
            mime.setUrls([url])
            event = QDragEnterEvent(point, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
            self.app.sendEvent(w, event)
            return event.isAccepted()

        self.assertFalse(enter(header, QUrl("https://example.com/movie.mp4")))
        self.assertFalse(enter(header, QUrl.fromLocalFile(str(self.folder / "note.txt"))))
        self.assertFalse(w.drop_overlay.isVisible())
        url = QUrl.fromLocalFile(str(self.silent))
        self.assertTrue(enter(header, url))
        self.assertTrue(w.drop_overlay.isVisible())
        self.assertEqual(w.drop_overlay.geometry(), w.centralWidget().rect())
        self.assertFalse(w.drop_overlay.findChildren(QLabel))
        self.assertTrue(w.drop_overlay.mask().isEmpty())
        self.assertFalse(w.drop_zone.isVisible())
        self.app.sendEvent(w, QDragLeaveEvent())
        self.assertFalse(w.drop_overlay.isVisible())
        self.assertEqual(w.path, self.source)
        target = w.settings.target
        self.assertFalse(target.acceptDrops())
        pos = QPointF(target.mapTo(w, target.rect().center()))
        self.assertTrue(enter(pos, url))
        drop = QDropEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        self.app.sendEvent(w, drop)
        self.assertTrue(drop.isAccepted())
        self.assertFalse(w.drop_overlay.isVisible())
        self.assertFalse(enter(header, url))
        self.wait(lambda: w.task is None)
        self.assertEqual(w.path, self.silent)

    def test_choose_video_asks_before_discarding_edits(self):
        w, e = self.w, self.e
        e.seek(15)
        e.mark(True)
        e.tabs["Scale"].click()
        choices = [("", ""), (str(self.source), ""), (str(self.silent), ""), (str(self.silent), "")]
        with (patch.object(QFileDialog, "getOpenFileName", side_effect=choices),
              patch.object(QMessageBox, "question", side_effect=[QMessageBox.Cancel, QMessageBox.Discard]) as ask):
            w.open_button.click()  # Cancel the picker.
            w.open_button.click()  # Pick the same video.
            ask.assert_not_called()
            w.open_button.click()
            self.assertIn("Discard unsaved changes", ask.call_args.args[2])
            self.assertEqual(ask.call_args.args[3], QMessageBox.Discard | QMessageBox.Cancel)
            self.assertEqual(w.path, self.source)
            self.assertEqual(e.workflow, "Scale")
            self.assertEqual(e.cuts.kept(), [(15, 100)])
            w.open_button.click()
            self.assertEqual(ask.call_count, 2)
        self.wait(lambda: w.task is None)
        self.assertEqual(w.path, self.silent)
        self.assertFalse(e.cuts.ranges)
        self.assertFalse(w.has_unexported_changes())

    def test_rounded_source_rate_preserves_export_precision_until_edited(self):
        w, e, s = self.w, self.e, self.w.settings
        e.tabs["Export"].click()
        for fps, label in [(31750 / 1323, "24"), (24000 / 1001, "23.976"),
                           (30000 / 1001, "29.97"), (60000 / 1001, "59.94"), (25, "25")]:
            with self.subTest(fps=fps):
                e.source = replace(e.source, fps=fps)
                s.reset_fps()
                self.assertEqual(s.fps.text(), label)
                self.assertEqual(w.validate().fps, fps)
                self.assertIn(f"{label} fps", w.header.outputinfo.text())
                original = s.edit_state()
                s.fps.setFocus()
                s.fps.selectAll()
                QTest.keyClicks(s.fps, label)
                job = w.validate()
                self.assertIsNotNone(job, w.status.text())
                self.assertEqual(job.fps, float(label))
                s.reset_fps()
                self.assertEqual(s.edit_state(), original)

    def test_home_pauses_and_keeps_video_until_replacement(self):
        w, e = self.w, self.e
        self.assertTrue(w.open_button.isVisible())
        self.assertIs(e.bound_buttons["open"], w.open_button)
        e.seek(15)
        # Decode into a buffer so this test runs without a desktop audio server.
        e.player.setAudioBufferOutput(QAudioBufferOutput(e.player))
        e.player.play()
        self.wait(e.player.isPlaying)
        with patch.object(QMessageBox, "question") as confirm:
            QTest.mouseClick(w.header.logo, Qt.LeftButton)
            confirm.assert_not_called()
        self.assertTrue(w.drop_zone.isVisible())
        self.assertTrue(w.header.logo.isChecked())
        self.assertFalse(any(tab.isChecked() for tab in e.tabs.values()))
        self.assertFalse(w.export_button.isVisible())
        self.assertFalse(w.notification.isVisible())
        self.assertEqual(w.header.filename.text(), self.source.name)
        self.assertTrue(w.header.fileinfo.isVisible())
        self.assertEqual(w.path, self.source)
        self.assertFalse(e.player.isPlaying())
        self.assertFalse(e.seek_timer.isActive())
        self.assertTrue(e.canvas.frame.isValid())
        self.assertTrue(e.timeline.audio_rows)
        self.assertEqual(e.audio.tracks, (0,))
        self.assertFalse(e.proxy.isVisible())
        self.assertTrue(self.source.exists())
        w.open_file(self.silent)
        self.wait(lambda: not w.task and e.canvas.frame.isValid())
        self.assertEqual(w.path, self.silent)
        self.assertTrue(w.open_button.isVisible())
        self.assertTrue(w.export_button.isEnabled())
        self.assertFalse(e.cuts.ranges)

    def test_home_protects_edits_and_releases_the_temporary_preview(self):
        w, e = self.w, self.e
        e.seek(15)
        e.mark(True)
        w.make_preview()
        self.assertFalse(w.header.logo.isEnabled())
        self.assertFalse(w.open_button.isEnabled())
        w.go_home()
        self.assertEqual(w.path, self.source)
        self.wait(lambda: w.task is None and not e.loading)
        preview = w.preview_path
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel) as confirm:
            w.header.logo.click()
            self.assertTrue(w.drop_zone.isVisible())
            self.assertTrue(preview.exists())
            w.open_file(self.source)
            self.assertTrue(e.isVisible())
            w.header.logo.click()
            confirm.assert_not_called()
            w.open_file(self.silent)
            confirm.assert_called_once()
        self.assertTrue(w.drop_zone.isVisible())
        self.assertTrue(preview.exists())
        self.assertEqual(e.cuts.kept(), [(15, 100)])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Discard):
            bad = self.folder / "bad.mp4"
            bad.write_bytes(b"not a video")
            w.open_file(bad)
            self.wait(lambda: w.task is None)
            self.assertTrue(w.drop_zone.isVisible())
            self.assertEqual(w.path, self.source)
            self.assertTrue(preview.exists())
            self.assertEqual(e.cuts.kept(), [(15, 100)])
            w.open_file(self.silent)
            self.wait(lambda: w.task is None)
        self.assertEqual(w.path, self.silent)
        self.assertFalse(preview.exists())
        self.assertIsNone(w.preview_path)
        self.assertEqual(e.proxy.text(), "Create preview")
        self.assertTrue(self.source.exists())

    def test_home_checks_active_field_and_recognizes_reverted_edits(self):
        self.e.tabs["Crop"].click()
        width = self.e.crop_fields[2]
        width.setFocus()
        width.selectAll()
        QTest.keyClicks(width, "120")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel) as confirm:
            self.w.header.logo.click()
            confirm.assert_not_called()
            self.assertEqual(self.e.model.crop.w, 120)
            self.w.open_file(self.silent)
            confirm.assert_called_once()
            self.e.tabs["Crop"].click()
            self.e.reset_crop()
            self.w.go_home()
            self.w.open_file(self.silent)
            confirm.assert_called_once()
        self.wait(lambda: self.w.task is None)
        self.assertEqual(self.w.path, self.silent)

    def test_live_scale_expressions_and_locked_ratio(self):
        e = self.e
        e.tool("Scale")
        e.lock.setChecked(True)
        width, height = e.scale_fields
        width.setFocus()
        width.selectAll()
        QTest.keyClicks(width, "160/")
        self.assertEqual(width.text(), "160/")
        self.assertFalse(e.scale_result.isVisible())
        QTest.keyClicks(width, "2")
        self.assertEqual(width.text(), "160/2")
        self.assertEqual(height.text(), "60")
        self.assertEqual(e.model.size, (80, 60))
        self.assertTrue(e.scale_result.isVisible())
        self.assertIn("80 × 60", e.scale_result.text())
        self.assertEqual(self.w.validate().size[0], 80)
        QTest.keyClick(width, Qt.Key_Return)
        self.assertEqual(width.text(), "80")
        self.assertFalse(e.scale_result.isVisible())
        height.setFocus()
        height.selectAll()
        QTest.keyClicks(height, "3*20")
        self.assertEqual(e.model.size, (80, 60))
        QTest.keyClicks(height, "/0")
        QTest.keyClick(height, Qt.Key_Return)
        self.assertIsNone(self.w.validate())
        self.assertEqual(height.text(), "3*20/0")

    def test_workflows_share_canvas_transport_and_edits(self):
        w, e, s = self.w, self.e, self.w.settings
        self.assertTrue(e.canvas.isVisible() and e.timeline.isVisible())
        self.assertFalse(s.target.isVisible())
        self.assertTrue(e.isAncestorOf(s))
        self.assertEqual(e.timeline.width(), e.width())
        self.assertFalse(w.notification.isVisible())
        self.assertEqual(w.status.text(), "")
        self.assertEqual(w.navigation.geometry().bottom(), w.centralWidget().height() - 1)
        self.assertLess(w.header.logo.geometry().right(), w.open_button.x())
        self.assertLess(w.open_button.geometry().right(), w.header.filename.x())
        for field in (e.zoom, e.position, e.duration, *e.boundaries):
            metrics = field.fontMetrics()
            self.assertEqual(metrics.horizontalAdvance("111.11"), metrics.horizontalAdvance("888.88"))
        self.assertFalse(e.mode.isVisible())
        self.assertFalse(e.kept_only.isVisible())
        self.assertEqual(e.trim_bar.frameWidth(), 0)
        self.assertEqual(e.play_button.parentWidget().frameWidth(), 0)
        canvas = e.canvas.geometry()
        transport = e.play_button.mapTo(w, QPoint())
        for name, tab in e.tabs.items():
            tab.click()
            self.app.processEvents()
            self.assertEqual(e.workflow, name)
            self.assertEqual(e.canvas.geometry(), canvas)
            self.assertTrue(e.canvas.isVisible())
            self.assertEqual(e.play_button.mapTo(w, QPoint()), transport)
            self.assertTrue(e.proxy.isVisible())
            self.assertTrue(e.zoom_controls.isVisible())
            self.assertEqual(e.timeline.isVisible(), name == "Timeline")
            self.assertEqual(e.scrubber.isVisible(), name != "Timeline")
            self.assertEqual(e.trim_bar.isVisible(), name == "Timeline")
            self.assertEqual(e.crop_strip.isVisible(), name == "Crop")
            self.assertEqual(e.scale_strip.isVisible(), name == "Scale")
            self.assertEqual(s.isVisible(), name == "Export")
            self.assertEqual(w.export_button.isVisible(), name == "Export")
            self.assertLess(e.tracks.mapTo(w, e.tracks.rect().bottomLeft()).y(), transport.y())
            if name != "Timeline":
                self.assertEqual(e.scrubber.ends, [e.source.frames])
        self.assertTrue(w.export_panel.isAncestorOf(w.export_button))
        self.assertTrue(e.canvas.isAncestorOf(w.export_panel))
        for control in (e.mark_in, e.mark_out, e.mode, e.kept_only, e.inspector):
            self.assertTrue(e.trim_bar.isAncestorOf(control))
        self.assertEqual(set(s.findChildren(QLineEdit)), {s.fps, s.target, s.speed, s.audio_kbps})
        self.assertFalse(any("Numeric fields accept" in label.text() or "Crop 160" in label.text()
                             for label in w.findChildren(QLabel)))
        e.resize_output(80, 60)
        s.fps.setText("15")
        s.reset_fps()
        self.assertEqual(w.validate().size, (80, 60))
        self.assertEqual(w.validate().fps, e.source.fps)
        self.assertIn("80 × 60", w.header.outputinfo.text())
        self.assertIn("kbps video", w.header.output.text())
        self.assertTrue(w.header.outputinfo.alignment() & Qt.AlignRight)
        s.target.setText("1.5")
        e.seek(15)
        e.mark(True)
        before = w.validate()
        e.tabs["Timeline"].click()
        self.assertFalse(s.isVisible())
        self.assertTrue(e.mode.isVisible())
        self.assertEqual(w.validate(), before)
        e.tabs["Export"].click()
        self.assertTrue(s.isVisible())
        self.assertEqual(w.validate(), before)

    def test_timeline_zoom_keeps_anchor_and_pan_stops_on_hide(self):
        t = self.e.timeline
        x = t.viewport / 3
        seconds = x / t.pps
        t.zoom_to(2, x)
        t.zoom_to(3, x)
        self.assertTrue(t.motion.active)
        self.wait(lambda: not t.motion.active)
        self.assertEqual(t.zoom, 3)
        self.assertAlmostEqual(seconds * t.pps - t.offset, x)
        t.pan(50)
        self.assertTrue(t.motion.active)
        self.e.tabs["Crop"].click()
        self.assertFalse(t.motion.active)
        self.assertEqual(t.offset, 50)

    def test_resizing_preserves_edits_and_repositions_zoom_controls(self):
        w, e = self.w, self.e
        e.seek(15)
        e.mark(True)
        edits = w.settings.edit_state()
        for width, height, level in [(1640, 960, 1), (2560, 1440, 2), (1150, 795, 0)]:
            w.resize(width, height)
            self.app.processEvents()
            self.assertEqual(e.density, level)
            self.assertIs(e.zoom_controls.parentWidget(), w.header if level else e.canvas)
            self.assertEqual(e.grip.isVisible(), bool(level))
            self.assertTrue(e.zoom_controls.isVisible())
            self.assertTrue(e.inspector.isVisible())
            self.assertEqual(w.settings.edit_state(), edits)
            self.assertLessEqual(e.trim_bar.minimumSizeHint().width(), e.trim_bar.width())
            if level:
                height_before = e.timeline.height()
                e.grip.adjust(45)
                self.assertEqual(e.timeline.height(), height_before + 45)
                QTest.mouseDClick(e.grip, Qt.LeftButton)
                self.assertEqual(e.timeline.height(), height_before)
                self.assertEqual(e.timeline.playhead, 15)

    def test_language_switch_preserves_edit_and_encoder_state(self):
        w, e, s = self.w, self.e, self.w.settings
        w.devices.finished.emit([], "")

        def choose(code, save=True):
            def select():
                picker = self.app.activeModalWidget()
                picker.findChild(QToolButton, code).click()

            def change():
                dialog = self.app.activeModalWidget()
                QTimer.singleShot(10, select)
                dialog.language.click()
                if save:
                    dialog.accept()
                else:
                    dialog.reject()

            QTimer.singleShot(20, change)
            w.settings_button.click()
            self.app.processEvents()

        choose("mt", save=False)
        self.assertEqual(w.lang.code, "en")
        self.assertEqual(w.config.value("workspace/language"), "en")
        choose("mt")
        self.assertEqual(w.lang.code, "mt")
        self.assertFalse(w.has_unexported_changes())
        self.assertEqual(e.mark_in.text(), CATALOG["mt"]["Set In"])
        self.assertEqual(e.timeline_menu.mark_in.text(), e.mark_in.text())
        self.assertIn(w.lang("Set In at playhead"), e.mark_in.toolTip())
        self.assertIn("I  /  Q", e.mark_in.toolTip())
        self.assertEqual(w.header.filename.text(), self.source.name)
        self.assertEqual(e.timeline.track_count, w.lang("1 audio track"))
        self.assertEqual(e.timeline.audio_rows[0].label, w.lang("Audio"))
        w.set_power_user(True)
        e.seek(15)
        e.mark(True)
        s.codec.setCurrentIndex(1)
        self.assertEqual(s.preset.currentData(), "medium")
        s.preset.setCurrentIndex(1)
        s.tune.setCurrentIndex(1)
        self.assertEqual(s.tune.currentText(), w.lang("Animation"))
        self.app.processEvents()
        self.assertLessEqual(e.trim_bar.minimumSizeHint().width(), e.trim_bar.width())
        edits = s.edit_state()
        choose("en")
        self.assertEqual(e.mark_in.text(), "Set In")
        self.assertEqual(e.timeline_menu.mark_in.text(), "Set In")
        self.assertEqual(e.timeline.playhead, 15)
        self.assertEqual(e.label.text(), "Segment 1")
        self.assertEqual(s.tune.currentText(), "Animation")
        self.assertTrue(w.header.output.text().endswith("kbps video"))
        self.assertEqual(s.edit_state(), edits)

    def test_power_user_setting_persists_and_shares_source_time(self):
        w, e = self.w, self.e
        w.devices.finished.emit([], "")
        e.seek(25)
        e.mark(True)
        e.tabs["Export"].click()
        edits = w.settings.edit_state()

        def enable():
            dialog = self.app.activeModalWidget()
            dialog.power_user.setChecked(True)
            dialog.accept()

        QTimer.singleShot(20, enable)
        w.settings_button.click()
        w.activateWindow()
        self.wait(lambda: self.app.activeWindow() is w)
        self.assertEqual([name for name, tab in e.tabs.items() if tab.isVisible()], ["Crop", "Scale"])
        self.assertEqual(e.workflow, "Crop")
        self.assertTrue(w.export_panel.isVisible() and e.timeline.isVisible())
        self.assertFalse(e.scrubber.isVisible())
        e.seek(12)
        self.assertEqual(e.position.text(), "00:00.480")
        w.header.logo.click()
        self.assertFalse(w.export_panel.isVisible() or e.proxy.isVisible())
        QTest.keyClick(w.drop_zone, Qt.Key_2, Qt.ControlModifier)
        self.assertEqual(e.workflow, "Scale")
        self.assertEqual(e.timeline.playhead, 12)
        self.assertTrue(e.timeline.isVisible() and w.export_button.isVisible())
        self.assertEqual(w.settings.edit_state(), edits)
        restored = Window(self.config)
        self.addCleanup(restored.close)
        self.assertTrue(restored.editor.power_user)
        w.set_power_user(False)
        self.assertFalse(e.timeline.isVisible() or w.export_panel.isVisible())
        self.assertTrue(e.trimmed)
        self.assertEqual(w.settings.edit_state(), edits)

    def test_timeline_menu_drag_to_act_and_click_through(self):
        e, win = self.e, self.w.windowHandle()
        t, menu = e.timeline, e.timeline_menu

        def point(frame):
            return t.mapTo(self.w, QPoint(round(t.x(frame)), t.track_top + 9))

        e.seek(60)
        e.split()
        e.seek(80)
        QTest.mousePress(win, Qt.RightButton, pos=point(20))
        self.assertTrue(menu.isVisible())
        self.assertTrue(t.scrubbing)
        self.assertEqual(t.playhead, 20)
        self.assertEqual(e.cuts.selected, 0)
        self.assertIsNone(self.app.activePopupWidget())
        self.assertEqual([a.text() for a in menu.actions() if a.isVisible() and not a.isSeparator()],
                         ["00:00.800", "Set Out", "Set In", "Split", "Delete"])
        QTest.mouseMove(win, point(80))
        self.assertEqual(t.playhead, 80)
        self.assertEqual(e.cuts.selected, 1)
        self.assertEqual(menu.stamp.text(), "00:03.200")
        self.assertEqual(e.cuts.kept(merge=False), [(0, 60), (60, 100)])
        self.assertAlmostEqual(menu.mapTo(self.w, menu.rect().center()).x(), point(80).x(), delta=1)
        target = menu.mapTo(self.w, menu.actionGeometry(menu.remove).center()) + QPoint(18, 0)
        QTest.mouseMove(win, target)
        self.assertIs(menu.activeAction(), menu.remove)
        QTest.mouseRelease(win, Qt.RightButton, pos=target)
        self.assertFalse(t.scrubbing or e.seek_timer.isActive())
        self.assertFalse(menu.isVisible())
        self.assertEqual(e.cuts.kept(), [(0, 60)])
        self.assertEqual(t.playhead, 80)
        QTest.mouseClick(win, Qt.RightButton, pos=point(75))
        QTest.mouseMove(win, point(90))
        self.assertTrue(menu.isVisible())
        self.assertFalse(menu.remove.isEnabled() or menu.split.isEnabled())
        self.assertEqual(menu.stamp.text(), "00:03.000")
        QTest.mouseClick(win, Qt.LeftButton, pos=point(10))
        self.assertFalse(menu.isVisible())
        self.assertEqual(t.playhead, 10)
        QTest.mouseClick(win, Qt.RightButton, pos=point(35))
        target = menu.mapTo(self.w, menu.actionGeometry(menu.split).center())
        QTest.mouseClick(win, Qt.LeftButton, pos=target)
        self.assertEqual(e.cuts.kept(merge=False), [(0, 35), (35, 60)])
        self.assertEqual(t.playhead, 35)

    def test_timeline_menu_marks_at_live_playhead_in_both_layouts(self):
        w, e = self.w, self.e
        t, menu = e.timeline, e.timeline_menu
        for power in (False, True):
            w.set_power_user(power)
            e.reset_trim()
            e.seek(0)
            for frame, action in [(20, menu.mark_in), (65, menu.mark_out)]:
                pos = t.mapTo(w, QPoint(round(t.x(90)), 12))
                QTest.mousePress(w.windowHandle(), Qt.RightButton, pos=pos)
                self.assertTrue(menu.isVisible())
                self.assertEqual(t.playhead, 90)
                dest = t.mapTo(w, QPoint(round(t.x(frame)), 12))
                QTest.mouseMove(w.windowHandle(), dest)
                QTest.mouseRelease(w.windowHandle(), Qt.RightButton, pos=dest)
                self.assertFalse(t.scrubbing or e.seek_timer.isActive())
                self.assertTrue(menu.isVisible())
                self.assertEqual(t.playhead, frame)
                self.assertAlmostEqual(menu.mapTo(w, menu.rect().center()).x(), dest.x(), delta=1)
                self.assertEqual(menu.stamp.text(), e.position.text())
                point = menu.mapTo(w, menu.actionGeometry(action).center())
                with patch.object(e, "seek") as seek:
                    QTest.mouseClick(w.windowHandle(), Qt.LeftButton, pos=point)
                    seek.assert_not_called()
                self.assertFalse(menu.isVisible())
                self.assertEqual(t.playhead, frame)
            self.assertEqual(e.cuts.kept(), [(20, 65)])

    def test_shortcut_feedback_and_clicking_off_time_fields(self):
        e, t = self.e, self.e.timeline
        t.setFocus()
        QTest.keyPress(t, Qt.Key_Z)
        self.assertTrue(e.bound_buttons["fit_preview"].isDown())
        QTest.keyRelease(t, Qt.Key_Z)
        self.assertFalse(e.bound_buttons["fit_preview"].isDown())
        e.seek(10)
        e.mark(True)
        for field, text in zip([*e.boundaries, e.position], ["0.8", "00:02", "1.2"]):
            field.setFocus()
            field.selectAll()
            QTest.keyClicks(field, text)
            QTest.mouseClick(e.playback, Qt.LeftButton, pos=QPoint(5, 5))
            self.assertFalse(field.hasFocus())
        self.assertEqual(e.cuts.kept(), [(20, 50)])
        self.assertEqual(t.playhead, 30)
        QTest.keyClick(t, Qt.Key_X)
        self.assertFalse(e.cuts.ranges)

    def test_joined_preview_scrubs_steps_and_plays_only_kept_frames(self):
        e, t = self.e, self.e.timeline
        t.select_audio(())
        for frame, mark in [(5, True), (20, False), (60, True), (75, False)]:
            e.seek(frame)
            e.mark(mark)
        e.seek(0)
        e.tabs["Crop"].click()
        self.assertEqual(t.playhead, 5)
        self.assertEqual(e.duration.text(), "/ 00:01.200")
        self.assertEqual(e.scrubber.ends, [15, 30])
        QTest.mouseClick(e.scrubber, Qt.LeftButton, pos=QPoint(e.scrubber.width() // 2, 20))
        self.assertEqual(t.playhead, 60)
        e.step(-1)
        self.assertEqual(t.playhead, 19)
        self.wait(lambda: round(e.canvas.frame.startTime() * 25 / 1e6) == 19)
        e.tabs["Scale"].click()
        e.play()
        self.wait(lambda: not e.player.isPlaying())
        self.assertEqual(e.display_frame(), 30)
        self.assertEqual(t.playhead, 75)
        self.assertLess(e.canvas.frame.startTime(), 3_000_000)
        e.step(-1)
        self.assertEqual(t.playhead, 74)
        e.tabs["Timeline"].click()
        self.assertEqual(e.duration.text(), "/ 00:04.000")
        e.mode.setCurrentIndex(1)
        e.tabs["Export"].click()
        self.assertEqual(e.scrubber.ends, [5, 45, 70])
        self.assertEqual(t.playhead, 75)
        e.position.setFocus()
        e.position.selectAll()
        QTest.keyClicks(e.position, "0.2")
        QTest.keyClick(e.position, Qt.Key_Return)
        self.assertEqual(t.playhead, 20)
        e.tabs["Timeline"].click()
        e.cuts.ranges = [Segment(0, 100)]
        e.cuts.selected = None
        e.update_cuts()
        e.tabs["Scale"].click()
        self.assertFalse(e.scrubber.isEnabled())
        self.assertFalse(e.play_button.isEnabled())
        self.assertFalse(e.canvas.frame.isValid())
        e.tabs["Timeline"].click()
        self.wait(lambda: e.canvas.frame.isValid())
        self.assertTrue(e.play_button.isEnabled())

    def test_preview_follows_current_framing_and_stops_when_hidden(self):
        e, c = self.e, self.e.canvas
        e.tabs["Crop"].click()
        self.wait(lambda: not c.motion.active)
        scale = c.scale
        point = QPointF(400, 180)
        anchor = (point - c.origin) / scale
        c.zoom_by(1.25, point)
        c.zoom_by(1.25, point)
        self.assertTrue(c.motion.active)
        self.wait(lambda: not c.motion.active)
        self.assertAlmostEqual(c.scale, scale * 1.25 ** 2)
        self.assertLess(((point - c.origin) / c.scale - anchor).manhattanLength(), 1e-6)
        for button in (Qt.MiddleButton, Qt.RightButton):
            old = QPointF(c.origin)
            start = c.center().toPoint()
            delta = QPoint(36, -12)
            QTest.mousePress(c, button, pos=start)
            QTest.mouseMove(c, start + delta)
            QTest.mouseRelease(c, button, pos=start + delta)
            self.assertEqual(c.origin, old + delta)
        framing = c.framing()
        zoom, center = c.scale, c.center()
        for name in ("Timeline", "Scale", "Timeline"):
            e.tabs[name].click()
            self.assertTrue(c.motion.active)
            QTest.qWait(20)
        self.wait(lambda: not c.motion.active)
        self.assertLess(c.scale, zoom)
        self.assertLess(c.center().y(), center.y())
        self.assertLess((c.framing()[0] - framing[0]).manhattanLength(), 1e-6)
        self.assertAlmostEqual(c.framing()[1], framing[1])
        e.tabs["Scale"].click()
        self.wait(lambda: not c.motion.active)
        self.assertAlmostEqual(c.scale, zoom)
        QTest.keyClick(c, Qt.Key_Z)
        self.assertTrue(c.motion.active)
        self.w.header.logo.click()
        self.assertFalse(c.motion.active)
        self.assertTrue(self.w.header.logo.isChecked())
        self.assertFalse(self.w.has_unexported_changes())

    def test_settings_console_and_volume(self):
        w, e = self.w, self.e
        w.devices.finished.emit([], "")

        def open_console():
            dialog = self.app.activeModalWidget()
            dialog.console.click()
            dialog.reject()

        QTimer.singleShot(20, open_console)
        w.settings_button.click()
        self.assertTrue(w.log_dialog.isVisible())
        self.assertFalse(w.log_dialog.isModal())
        self.assertIsNone(self.app.activeModalWidget())
        w.runner.log.emit("Still connected")
        self.assertIn("Still connected", w.logs.toPlainText())
        w.log_dialog.close()
        QTest.mouseClick(e.volume, Qt.LeftButton, pos=QPoint(e.volume.width() // 2, 1))
        self.assertAlmostEqual(e.volume.value(), 50, delta=2)
        e.volume.setValue(42)
        icon = e.mute.icon().cacheKey()
        self.assertTrue(icon)
        self.assertEqual(e.mute.text(), "")
        e.mute.click()
        self.assertEqual(e.volume.value(), 0)
        self.assertNotEqual(e.mute.icon().cacheKey(), icon)
        self.assertEqual(e.mute.accessibleName(), "Unmute preview")
        e.mute.click()
        self.assertEqual(e.volume.value(), 42)
        self.assertEqual(e.mute.icon().cacheKey(), icon)

    def test_reset_icons_survive_layout_and_language_changes(self):
        w, e, s = self.w, self.e, self.w.settings
        w.devices.finished.emit([], "")
        w.set_language("mt")
        w.resize(1640, 960)
        self.app.processEvents()
        dialog = Preferences(w, w.devices, w.shortcuts_path, e.bindings)
        resets = w.findChildren(QPushButton, "reset")
        self.assertEqual(len(resets), 7)
        for reset in resets:
            self.assertFalse(reset.text())
            self.assertFalse(reset.icon().isNull())
            self.assertTrue(reset.toolTip())
            self.assertEqual(reset.toolTip(), reset.accessibleName())
        self.assertEqual(dialog.refresh.text(), w.lang("Refresh"))
        self.assertEqual(dialog.power_user.text(), w.lang("Power user mode"))
        e.seek(15)
        e.mark(True)
        e.clear_marks.click()
        self.assertFalse(e.cuts.ranges)
        s.speed.setText("2")
        s.advanced.click()
        next(b for b in resets if b.toolTip() == w.lang("Reset advanced options")).click()
        self.assertEqual(s.speed.text(), "1")

    def test_small_window_keeps_controls_accessible(self):
        w, e, s = self.w, self.e, self.w.settings
        w.resize(800, 600)
        e.tabs["Crop"].click()
        self.assertTrue(e.canvas.rect().contains(e.crop_strip.geometry()))
        e.tabs["Export"].click()
        s.advanced.click()
        QTest.qWait(20)
        self.assertEqual(w.export_panel.scroll.horizontalScrollBar().maximum(), 0)
        self.assertGreater(w.export_panel.scroll.verticalScrollBar().maximum(), 0)
        viewport = w.export_panel.scroll.viewport()
        self.assertTrue(viewport.rect().contains(s.speed.mapTo(viewport, s.speed.rect().center())))
        e.tool("Scale")
        width = e.scale_fields[0]
        width.setFocus()
        width.selectAll()
        QTest.keyClicks(width, "160/2")
        self.assertTrue(e.canvas.rect().contains(e.scale_strip.geometry()))
        self.assertTrue(e.scale_result.isVisible())
        e.tabs["Timeline"].click()
        self.assertEqual(e.timeline.width(), e.width())
        e.seek(15)
        e.mark(True)
        self.app.processEvents()
        self.assertLessEqual(e.trim_bar.minimumSizeHint().width(), e.trim_bar.width())
        self.assertTrue(e.inspector.isVisible())
        self.assertFalse(e.boundaries[0].geometry().intersects(e.boundaries[1].geometry()))
        self.assertEqual(e.mode.currentText(), "Keep")
        e.mode.setCurrentIndex(1)
        # Qt can enforce a wider minimum than 800 with large or fallback fonts.
        w.resize(w.width() + 400, 750)
        self.app.processEvents()
        self.assertEqual(e.mode.currentText(), "Remove marked")
        self.assertLessEqual(e.trim_bar.minimumSizeHint().width(), e.trim_bar.width())
        self.assertTrue(e.cuts.remove)
        self.assertEqual(e.mark_in.text(), "Set In")
        self.assertEqual(e.mark_out.text(), "Set Out")
        self.assertIn("I  /  Q", e.mark_in.toolTip())
        self.assertIn("O  /  W", e.mark_out.toolTip())

    def test_compression_background_commits_and_advanced_disclosure(self):
        self.e.tabs["Export"].click()
        s = self.w.settings
        c, panel = self.e.canvas, self.w.export_panel
        self.wait(lambda: not c.motion.active)
        self.assertLess(c.crop_rect().right(), panel.x())
        self.assertLess(panel.geometry().bottom(), self.e.tracks.y())
        bounds = panel.pos(), panel.width(), c.crop_rect()
        self.assertFalse(s.codec.isVisible())
        self.assertTrue(s.advanced.isVisible())
        self.assertEqual(s.advanced.arrowType(), Qt.RightArrow)
        QTest.mouseClick(s.advanced, Qt.LeftButton)
        self.app.processEvents()
        self.assertEqual((panel.pos(), panel.width(), c.crop_rect()), bounds)
        self.assertTrue(s.codec.isVisible())
        self.assertEqual(s.advanced.arrowType(), Qt.DownArrow)
        self.e.resize_output(80, 120)
        for field, formula, result in [(s.target, "1+2", "3"), (s.audio_kbps, "32*4", "128"),
                                       (s.fps, "100/4", "25"), (s.speed, "1+1", "2")]:
            field.setFocus()
            field.selectAll()
            QTest.keyClicks(field, formula)
            QTest.mouseClick(s, Qt.LeftButton, pos=QPoint(5, 5))
            self.assertEqual(field.text(), result)
            self.assertFalse(field.hasFocus())
        s.codec.setCurrentIndex(1)
        QTest.mouseClick(s.advanced, Qt.LeftButton)
        self.assertFalse(s.speed.isVisible())
        job = self.w.validate()
        self.assertEqual((job.size, job.speed, job.codec), ((80, 120), 2, "libx265"))
        s.fps.setFocus()
        s.fps.selectAll()
        QTest.keyClicks(s.fps, "160/0")
        QTest.mouseClick(s.bitrate, Qt.LeftButton)
        self.assertEqual(s.fps.text(), "160/0")
        self.assertIsNone(self.w.validate())

    def test_auto_size_follows_edits_until_size_is_entered(self):
        w, e, s = self.w, self.e, self.w.settings
        self.assertTrue(s.auto_target.isChecked())
        original_size, original_rate = float(s.target.text()), s.bitrate.text()
        e.resize_output(80, 60)
        self.wait(lambda: s.bitrate.text() != original_rate)
        self.assertLess(float(s.target.text()), original_size)
        self.assertIn("KB", w.header.outputinfo.text())
        self.assertNotIn("KB", w.status.text())
        e.tabs["Export"].click()
        s.target.setFocus()
        s.target.selectAll()
        QTest.keyClicks(s.target, "1/2")
        QTest.keyClick(s.target, Qt.Key_Return)
        self.assertFalse(s.auto_target.isChecked())
        fixed = w.validate()
        self.assertEqual(fixed.target_mb, .5)
        e.resize_output(40, 30)
        self.assertEqual(w.validate().video_bps, fixed.video_bps)
        self.assertEqual(s.target.text(), "0.5")
        self.assertFalse(s.auto_target.isChecked())
        s.auto_target.click()
        self.wait(lambda: float(s.target.text()) < original_size)
        self.assertTrue(s.auto_target.isChecked())
        s.target.setText("0.3")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Discard):
            w.open_file(self.silent)
        self.wait(lambda: w.task is None)
        self.assertTrue(s.auto_target.isChecked())
        self.assertEqual(s.audio_size.text(), "—")

    def test_decimal_units_from_source_to_export(self):
        w, s = self.w, self.w.settings
        self.assertEqual(display_size(.5), "500.0 KB")
        self.assertEqual(display_size(1), "1.00 MB")
        self.assertEqual(self.e.source.size_mb, self.source.stat().st_size / 1_000_000)
        self.assertIn(f"{self.source.stat().st_size / 1000:.1f} KB", w.header.fileinfo.text())
        s.audio_kbps.setText("128")
        s.target.setText("0.1")
        job = w.validate()
        self.assertIn("100.0 KB", w.header.outputinfo.text())
        self.assertEqual(s.audio_size.text(), "64.0 KB")
        path = self.folder / "decimal.mp4"
        w.render(path, command(job, self.source), job.duration)
        self.wait(lambda: not w.task)
        self.assertEqual(w.output_path, path, w.logs.toPlainText())
        self.assertIn(f"{path.stat().st_size / 1000:.1f} KB", w.status.text())

    def test_tiny_auto_export_keeps_audio_separate(self):
        s = self.w.settings
        self.e.resize_output(5, 5)
        tiny = self.w.validate()
        self.assertEqual(tiny.size, (4, 4))
        self.assertIn("KB", s.audio_size.text())
        s.audio.setChecked(False)
        silent = self.w.validate()
        self.assertLess(silent.target_mb, tiny.target_mb)
        self.assertEqual(silent.video_bps, tiny.video_bps)
        self.assertGreater(float(s.target.text()), 0)
        self.assertLess(float(s.target.text()), .01)
        path = self.folder / "tiny.mp4"
        self.w.render(path, command(silent, self.source), silent.duration)
        self.wait(lambda: not self.w.task)
        self.assertEqual(self.w.output_path, path, self.w.logs.toPlainText())
        video, = probe(path)
        self.assertEqual((video["width"], video["height"]), silent.size)
        self.assertLess(path.stat().st_size, self.source.stat().st_size)

    def test_shortcut_file_validation_cancel_and_external_edits(self):
        w = self.w
        w.devices.finished.emit([], "")
        dialog = Preferences(w, w.devices, w.shortcuts_path, w.editor.bindings)
        dialog.show()
        self.assertIsNone(dialog.findChild(QPlainTextEdit))
        with patch.object(QDesktopServices, "openUrl", return_value=False):
            dialog.open_file.click()
        self.assertIn("Could not open", dialog.warning.text())
        self.assertEqual(w.shortcuts_path.read_text(), DEFAULT_TEXT)
        w.shortcuts_path.write_text("mark_in = O")
        dialog.accept()
        self.assertTrue(dialog.isVisible())
        self.assertIn("mark_out", dialog.warning.text())
        self.assertEqual(w.shortcuts_path.read_text(), "mark_in = O")
        w.shortcuts_path.write_text("mark_in = L")
        dialog.reload()
        self.assertFalse(dialog.warning.isVisible())
        dialog.restore_defaults()
        w.shortcuts_path.write_text("mark_in = K")
        dialog.accept()
        self.assertIn("changed on disk", dialog.warning.text())
        dialog.reject()
        self.assertEqual(w.shortcuts_path.read_text(), "mark_in = K")
        self.assertEqual(w.editor.bindings.label("mark_in"), "I  /  Q")
        other = Preferences(w, w.devices, w.shortcuts_path, w.editor.bindings)
        w.shortcuts_path.write_text("mark_in = M")
        other.accept()
        self.assertEqual(other.bindings.label("mark_in"), "M")

    def test_mark_in_and_out_while_scrubbing(self):
        e, t = self.e, self.e.timeline
        for y, start, end in [(12, Qt.Key_I, Qt.Key_O), (50, Qt.Key_K, Qt.Key_L)]:
            if y == 50:
                self.w.apply_bindings(Bindings("mark_in = K\nmark_out = L"))
            e.reset_trim()
            QTest.mousePress(t, Qt.LeftButton, pos=QPoint(round(t.x(5)), y))
            QTest.mouseMove(t, QPoint(round(t.x(25)), y))
            QTest.keyClick(t, start)
            self.assertEqual(e.cuts.kept(), [(25, 100)])
            QTest.mouseMove(t, QPoint(round(t.x(60)), y))
            QTest.keyClick(t, end)
            self.assertEqual(e.cuts.kept(), [(25, 60)])
            QTest.mouseRelease(t, Qt.LeftButton, pos=QPoint(round(t.x(80)), y))
            self.assertEqual(t.playhead, 80)
            self.assertEqual(e.cuts.kept(), [(25, 60)])
        # Moving a segment must never reassign its boundaries via a shortcut.
        center = QPoint(round(t.x(40)), 50)
        QTest.mousePress(t, Qt.LeftButton, pos=center)
        QTest.keyClick(t, Qt.Key_K)
        QTest.mouseRelease(t, Qt.LeftButton, pos=center)
        self.assertEqual(e.cuts.kept(), [(25, 60)])

    def test_shortcuts_during_playhead_drag(self):
        e, t = self.e, self.e.timeline
        for y in (12, 50, t.audio_top + 8):
            with self.subTest(y=y):
                e.reset_trim()
                e.seek(25)
                e.mark(True)
                e.seek(75)
                e.mark(False)
                QTest.mousePress(t, Qt.LeftButton, pos=QPoint(round(t.x(5)), y))
                point = QPoint(round(t.x(40)), y)
                QTest.mouseMove(t, point)
                self.assertTrue(t.scrubbing)
                self.assertEqual(e.cuts.selected, 0)
                QTest.keyClick(t, Qt.Key_S)
                self.assertEqual(e.cuts.ranges, [Segment(25, 40), Segment(40, 75)])
                QTest.keyClick(t, Qt.Key_Delete)
                self.assertEqual(e.cuts.ranges, [Segment(25, 40)])
                QTest.keyClick(t, Qt.Key_Comma)
                self.assertEqual(t.playhead, 39)
                QTest.keyClick(t, Qt.Key_Right)
                self.assertEqual(t.playhead, 64)
                QTest.keyClick(t, Qt.Key_Equal)
                self.assertEqual(t.zoom, 2)
                QTest.keyClick(t, Qt.Key_Backslash)
                self.assertEqual(t.zoom, 1)
                QTest.keyClick(t, Qt.Key_R)
                self.assertEqual(e.canvas.tool, "Scale")
                QTest.keyClick(e.canvas, Qt.Key_Escape)
                self.assertFalse(e.canvas.selected)
                QTest.mouseRelease(t, Qt.LeftButton, pos=point)
                self.assertIsNone(t.drag)
                self.assertEqual(t.playhead, 25)  # Beyond the last cut, Scale starts at the first kept frame.
                e.tabs["Timeline"].click()

        # A remapped command should also work, and releasing the pointer
        # should not undo playback started with Space during the drag.
        self.w.apply_bindings(Bindings("delete = K"))
        t.select_audio(())
        point = QPoint(round(t.x(30)), 12)
        QTest.mousePress(t, Qt.LeftButton, pos=point)
        QTest.keyClick(t, Qt.Key_K)
        self.assertFalse(e.cuts.ranges)
        QTest.keyClick(t, Qt.Key_Space)
        QTest.mouseRelease(t, Qt.LeftButton, pos=point)
        self.wait(lambda: t.playhead > 30)
        e.player.pause()

    def test_custom_pan_and_direction_shortcuts(self):
        w, e = self.w, self.e
        w.apply_bindings(Bindings("play = Ctrl+P\nright = L\nfast_right = Shift+L"))
        e.timeline.setFocus()
        QTest.keyClick(e.timeline, Qt.Key_L)
        self.assertEqual(e.timeline.playhead, 25)
        e.model.crop = Crop(10, 10, 80, 60)
        e.tool("Crop")
        QTest.keyClick(e.canvas, Qt.Key_L, Qt.ShiftModifier)
        self.assertEqual(e.model.crop.x, 20)
        self.assertEqual(e.timeline.playhead, 25)
        with patch.object(e, "play") as play:
            QTest.keyPress(e.canvas, Qt.Key_P, Qt.ControlModifier)
            self.assertTrue(e.canvas.space)
            e.canvas.panned = True
            QTest.keyRelease(e.canvas, Qt.Key_P)
            self.assertFalse(e.canvas.space)
            play.assert_not_called()
            QTest.keyClick(e.canvas, Qt.Key_P, Qt.ControlModifier)
            play.assert_called_once()

    def test_failed_gpu_shows_diagnostics_and_can_be_replaced_by_cpu(self):
        w = self.w
        failed = Device("slot-1", "GPU 1", "vaapi", "/dev/dri/renderD135",
                        failures=("H.264 — Permission denied",))
        w.devices.choose(failed.identity)
        w.devices.finished.emit([failed], "")
        self.assertNotIn(failed.identity, w.devices.available)
        self.assertFalse(w.export_button.isEnabled())
        w.shortcuts_path.write_text("invalid shortcut")
        dialog = Preferences(w, w.devices, w.shortcuts_path, w.editor.bindings)
        self.assertIn("CPU", dialog.hint.text())
        results = []

        def read_report():
            report = self.app.activeModalWidget()
            results.append(report.findChild(QPlainTextEdit).toPlainText())
            report.accept()

        QTimer.singleShot(10, read_report)
        dialog.details.click()
        self.assertIn("GPU 1", results[0])
        self.assertIn("Permission denied", results[0])
        dialog.device.setCurrentIndex(0)
        dialog.accept()
        self.assertFalse(w.devices.selected)
        self.assertTrue(w.export_button.isEnabled())
        self.assertEqual(w.shortcuts_path.read_text(), "invalid shortcut")

    def test_render_device_selection_and_codec_guard(self):
        w = self.w
        card = Device("slot-1", "GPU 1", "vaapi", "/dev/dri/renderD135", ("libx264", "libx265"))
        w.devices.finished.emit([card], "")
        dialog = Preferences(w, w.devices, w.shortcuts_path, w.editor.bindings)
        self.assertEqual(dialog.device.currentData(), "")
        self.assertEqual(dialog.device.currentText(), "CPU")
        self.assertEqual(dialog.hint.text(), "H.264, H.265, AV1")
        dialog.device.setCurrentIndex(1)
        self.assertEqual(dialog.hint.text(), "H.264, H.265")
        self.assertIn("H.265", dialog.hint.text())
        self.assertNotIn("AV1", dialog.hint.text())
        dialog.accept()
        config = QSettings(str(self.config / "settings.ini"), QSettings.IniFormat)
        self.assertEqual(RenderDevices(config).selected, card.identity)
        self.assertEqual(w.devices.current, card)
        self.assertFalse(w.settings.preset.isEnabled())
        self.assertFalse(w.settings.tune.isEnabled())
        path = self.folder / "gpu.mp4"
        with patch.object(w.runner, "render") as render:
            self.dialog(path)
            args = render.call_args.args[2]
            self.assertIn("h264_vaapi", args)
            self.assertIn(card.selector, args)
            self.assertNotIn("-preset", args)
            self.assertIn("format=nv12,hwupload", args[args.index("-vf") + 1])
            w.busy(None)
        w.settings.codec.setCurrentIndex(2)
        self.assertIsNone(w.validate())
        self.assertIn("AV1", w.status.text())
        self.assertFalse(w.export_button.isEnabled())
        w.devices.finished.emit([], "")
        self.assertIn("unavailable", w.status.text())
        w.devices.choose("")
        self.assertTrue(w.export_button.isEnabled())
        self.assertTrue(w.settings.preset.isEnabled())
        self.assertFalse(w.settings.tune.isEnabled())
        w.settings.codec.setCurrentIndex(0)
        self.assertTrue(w.settings.tune.isEnabled())

    def test_identical_gpu_names_remain_distinguishable(self):
        cards = [Device(str(i), "Same GPU", "amf", str(i), ("libx264",), details=f"Adapter {i}")
                 for i in range(2)]
        w = self.w
        w.devices.finished.emit(cards, "")
        dialog = Preferences(w, w.devices, w.shortcuts_path, w.editor.bindings)
        self.assertEqual(dialog.device.itemText(1), "Same GPU (Adapter 0)")
        self.assertEqual(dialog.device.itemText(2), "Same GPU (Adapter 1)")
        dialog.device.setCurrentIndex(2)
        dialog.accept()
        self.assertEqual(w.devices.current, cards[1])

    def three_tracks(self):
        # A different default in the input must not override the first-track rule.
        path = self.folder / (self._testMethodName + ".mp4")
        tracks = [("Game", 330, .04), ("Chat", 550, .2), ("Mic", 880, .7)]
        args = [ffmpeg(), "-v", "error", "-i", self.silent]
        for _, frequency, amplitude in tracks:
            args += ["-f", "lavfi", "-i", f"aevalsrc={amplitude}*sin(2*PI*{frequency}*t):d=4:s=48000"]
        args += ["-map", "0:v", "-c:v", "copy", "-c:a", "aac", "-b:a", "96k"]
        for i, (name, _, _) in enumerate(tracks):
            args += ["-map", f"{i+1}:a", f"-metadata:s:a:{i}", f"handler_name={name}",
                     f"-disposition:a:{i}", "default" if i == 1 else "0"]
        subprocess.run([*args, path], check=True)
        return path, tracks

    def test_play_checked_tracks_on_original_and_proxy(self):
        path, tracks = self.three_tracks()
        w, e, t = self.w, self.e, self.e.timeline
        # Capture decoded audio from each Qt player without opening a sound device.
        fmt = QAudioFormat()
        fmt.setSampleFormat(QAudioFormat.Int16)
        fmt.setSampleRate(48000)
        fmt.setChannelCount(1)
        samples = {}

        def capture(player):
            if player.audioBufferOutput():
                return
            output = QAudioBufferOutput(fmt, player)
            samples[player] = array("h")
            output.audioBufferReceived.connect(
                lambda buf: samples[player].frombytes(bytes(buf.constData())) if buf.isValid() else None)
            player.setAudioBufferOutput(output)

        def check_sound(player, index):
            # Ignore the first 100 ms, including buffers queued before a live switch.
            self.wait(lambda: len(samples.get(player, ())) >= 14400)
            chunk = samples[player][-9600:]
            crossings = sum(a < 0 <= b for a, b in zip(chunk, chunk[1:]))
            self.assertAlmostEqual(crossings * 5, tracks[index][1], delta=12)

        with patch.object(e.audio, "attach_output", capture):
            capture(e.player)
            w.open_file(path)
            self.wait(lambda: not w.task and not e.loading)
            self.assertEqual(e.player.activeAudioTrack(), 0)
            t.audio_rows[2].click()
            e.play()
            check_sound(e.player, 0)
            check_sound(e.audio.extra[2], 2)
            self.assertEqual(e.audio.extra[2].activeVideoTrack(), -1)
            self.assertLess(abs(e.audio.extra[2].position() - e.player.position()), 100)
            t.audio_rows[0].click()
            self.assertFalse(e.audio.extra)
            self.assertEqual(e.player.activeAudioTrack(), 2)
            samples[e.player] = array("h")
            check_sound(e.player, 2)
            t.audio_rows[2].click()
            self.assertEqual(e.player.activeAudioTrack(), -1)
            self.assertTrue(e.player.isPlaying())
            e.tabs["Export"].click()
            self.assertFalse(w.settings.audio_panel.body.isVisible())
            self.assertTrue(w.settings.audio.isVisible())
            self.assertFalse(w.settings.audio_size.isVisible())
            self.assertFalse(w.settings.audio_kbps.isVisible())
            t.select_audio((1, 2))
            self.assertTrue(w.settings.audio_kbps.isVisible())
            e.seek(25)
            self.assertFalse(e.audio.extra[2].isPlaying())
            e.proxy.click()
            self.wait(lambda: not w.task and not e.loading)
            self.assertEqual(len(e.player.audioTracks()), 3)
            self.assertEqual(e.player.activeAudioTrack(), 1)
            samples[e.player] = array("h")
            e.play()
            check_sound(e.player, 1)
            check_sound(e.audio.extra[2], 2)
            self.assertGreater(e.audio.extra[2].position(), 1000)
            w.settings.audio.click()
            self.assertFalse(e.audio.extra)
            self.assertEqual(e.player.activeAudioTrack(), -1)
            self.assertFalse(e.audio.timer.isActive())
            e.player.pause()

    def test_multitrack_waveforms_and_exports(self):
        path, tracks = self.three_tracks()
        w, t, s = self.w, self.e.timeline, self.w.settings
        w.open_file(path)
        self.wait(lambda: w.task is None and all(row.finished for row in t.audio_rows))
        self.assertEqual([row.track.title for row in t.visible_rows], ["Game", "Chat", "Mic"])
        self.assertEqual(t.selected_audio, (0,))
        self.assertEqual(s.audio.text(), "Include audio (1/3)")
        for row, (_, _, amplitude) in zip(t.audio_rows, tracks):
            self.assertAlmostEqual(max(row.waveform.levels[0][500:1000]), 255 * amplitude**.5, delta=12)

        def verify_export(name, expected, duration):
            output = self.folder / name
            job = w.validate()
            w.render(output, command(job, path), job.duration)
            self.wait(lambda: not w.task)
            self.assertEqual(w.output_path, output, w.logs.toPlainText())
            video, *audio = probe(output)
            self.assertAlmostEqual(float(video["duration"]), duration, delta=.06)
            self.assertEqual(len(audio), len(expected))
            for i, index in enumerate(expected):
                title, frequency, _ = tracks[index]
                self.assertEqual(audio[i]["tags"]["handler_name"], title)
                self.assertEqual(audio[i]["disposition"]["default"], int(i == 0))
                self.assertAlmostEqual(float(audio[i]["duration"]), duration, delta=.06)
                # Check the tone itself, including after the concat and tempo filters.
                samples = subprocess.check_output([ffmpeg(), "-v", "error", "-i", output, "-map", f"0:a:{i}",
                                                   "-ac", "1", "-ar", "8000", "-f", "u8", "-"])[800:6400]
                crossings = sum(a < 128 <= b for a, b in zip(samples, samples[1:]))
                self.assertAlmostEqual(crossings * 8000 / len(samples), frequency, delta=10)

        first = w.validate()
        verify_export("default.mp4", [0], 4)
        QTest.mouseClick(t.audio_rows[2], Qt.LeftButton)
        self.assertEqual(t.selected_audio, (0, 2))
        self.assertEqual(s.audio.text(), "Include audio (2/3)")
        pair = w.validate()
        self.assertEqual(pair.audio_bps, 2 * first.audio_bps)
        self.assertEqual(pair.video_bps, first.video_bps)
        self.assertGreater(pair.target_mb, first.target_mb)
        s.audio.click()
        self.assertEqual(t.selected_audio, ())
        self.assertFalse(s.audio_kbps.isEnabled())
        s.audio.click()
        self.assertEqual(t.selected_audio, (0, 2))
        verify_export("nonconsecutive.mp4", [0, 2], 4)

        t.audio_rows[0].setFocus()
        QTest.keyClick(t.audio_rows[0], Qt.Key_Space)
        QTest.mouseClick(t.audio_rows[1], Qt.LeftButton)
        self.assertEqual(t.selected_audio, (1, 2))
        for frame, mark in [(0, True), (25, False), (50, True), (75, False)]:
            self.e.seek(frame)
            self.e.mark(mark)
        s.speed.setText("2")
        verify_export("cuts.mp4", [1, 2], 1)
        t.audio_rows[1].click()
        t.audio_rows[2].click()
        self.assertFalse(s.audio.isChecked())
        verify_export("no tracks.mp4", [], 1)
        s.reset_audio()
        self.assertEqual(t.selected_audio, (0,))

    def test_short_second_track_stays_aligned(self):
        path = self.folder / "late track.mkv"
        subprocess.run([ffmpeg(), "-v", "error", "-i", self.source, "-itsoffset", "1",
                        "-f", "lavfi", "-i", "sine=f=800:d=1", "-map", "0:v", "-map", "0:a", "-map", "1:a",
                        "-c", "copy", path], check=True)
        w = self.w
        w.open_file(path)
        self.wait(lambda: w.task is None and not self.e.loading)
        self.e.timeline.audio_rows[1].click()
        # If playback passes the end of the shorter track, seeking back
        # into the tone must start it again along with the video.
        def capture(player):
            if not player.audioBufferOutput():
                player.setAudioBufferOutput(QAudioBufferOutput(player))

        with patch.object(self.e.audio, "attach_output", capture):
            self.e.seek(42)
            self.e.play()
            extra = self.e.audio.extra[1]
            self.wait(lambda: extra.mediaStatus() == QMediaPlayer.EndOfMedia)
            self.e.seek(30)
            self.e.play()
            self.wait(lambda: extra.isPlaying() and 1200 <= extra.position() < 2000)
            self.e.player.pause()
        w.settings.speed.setText("2")

        def render_second_track(name):
            output = self.folder / name
            job = w.validate()
            w.render(output, command(job, path), job.duration)
            self.wait(lambda: not w.task)
            self.assertEqual(w.output_path, output, w.logs.toPlainText())
            audio = probe(output)[2]
            self.assertAlmostEqual(float(audio["start_time"]), 0, delta=.01)
            self.assertAlmostEqual(float(audio["duration"]), job.duration, delta=.06)
            return subprocess.check_output([ffmpeg(), "-v", "error", "-i", output, "-map", "0:a:1",
                                            "-ar", "8000", "-f", "u8", "-"])

        # At double speed the tone should sit between 0.5 and 1 second.
        samples = render_second_track("late fast.mp4")
        self.assertLess(max(samples[:3200]), 132)
        self.assertGreater(max(samples[4800:7200]), 138)
        self.assertLess(max(samples[8800:]), 132)
        self.e.seek(75)
        self.e.mark(True)
        self.assertLess(max(render_second_track("past end.mp4")), 132)

    def test_waveform_alignment_and_scrubbing_inside_segment(self):
        # A one-second tone starts at 1 s. The two channels would cancel in mono.
        path = self.folder / "delayed stereo.mkv"
        tone = "0.8*sin(2*PI*440*t)"
        subprocess.run([ffmpeg(), "-v", "error", "-i", self.silent, "-itsoffset", "1",
                        "-f", "lavfi", "-i", f"aevalsrc={tone}|-{tone}:d=1:s=48000",
                        "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "pcm_s16le", path], check=True)
        e, t = self.e, self.e.timeline
        self.w.open_file(path)
        self.wait(lambda: self.w.task is None and not e.loading)
        self.assertIsNotNone(t.audio_rows[0].waveform)
        self.wait(lambda: t.audio_rows[0].waveform.state() == QProcess.NotRunning)
        self.assertFalse(any(t.audio_rows[0].waveform.levels[0][:1000]))
        self.assertGreater(min(t.audio_rows[0].waveform.levels[0][1000:1999]), 200)
        center = t.audio_top + t.audio_height // 2
        for zoom, seconds in [(1, 0), (2, .25), (5, .7)]:
            t.zoom_to(zoom, 0, seconds)
            self.wait(lambda: not t.motion.active)
            image = t.grab().toImage()
            ratio = image.devicePixelRatio()

            def color(frame):
                return image.pixelColor(round(t.x(frame) * ratio), round((center - 7) * ratio)).name()

            self.assertEqual(color(20), "#213b39")
            self.assertEqual(color(30), "#73d4b8")
        t.zoom_to(1)
        self.wait(lambda: not t.motion.active)
        e.seek(25)
        e.mark(True)
        e.seek(50)
        e.mark(False)
        t.grab()
        cache = t.audio_rows[0].cache
        QTest.mousePress(t, Qt.LeftButton, pos=QPoint(round(t.x(34)), center))
        QTest.mouseMove(t, QPoint(round(t.x(42)), center))
        QTest.mouseRelease(t, Qt.LeftButton, pos=QPoint(round(t.x(42)), center))
        self.assertEqual(t.playhead, 42)
        self.assertEqual(e.cuts.kept(), [(25, 50)])
        self.assertEqual(t.hit(t.nav().center()), ("nav", None))
        e.toggle_mute()
        self.w.settings.audio.setChecked(False)
        t.grab()
        self.assertIs(t.audio_rows[0].cache, cache)

    def test_frame_stepping_and_final_scrub_position(self):
        e = self.e
        for index in (1, 25, 26, 24, 99):
            e.seek(index)
            self.wait(lambda: round(e.canvas.frame.startTime() * 25 / 1e6) == index)
        for index in range(10, 60):
            e.seek(index, False)
        self.assertTrue(e.seek_timer.isActive())
        e.seek(62, True)
        self.assertFalse(e.seek_timer.isActive())
        self.wait(lambda: round(e.canvas.frame.startTime() * 25 / 1e6) == 62)

    def test_selection_follows_playhead_and_new_shortcuts(self):
        e, t = self.e, self.e.timeline
        t.setFocus()
        for frame, key in [(5, Qt.Key_Q), (30, Qt.Key_W), (50, Qt.Key_I), (90, Qt.Key_O)]:
            e.seek(frame)
            QTest.keyClick(t, key)
        self.assertEqual(e.cuts.kept(), [(5, 30), (50, 90)])
        e.seek(15)
        self.assertEqual(e.label.text(), "Segment 1")
        QTest.keyClick(t, Qt.Key_S)
        self.assertEqual(e.cuts.selected, 1)
        e.step(-1)
        self.assertEqual(e.cuts.selected, 0)
        e.step(1)
        self.assertEqual(e.cuts.selected, 1)
        e.seek(35)
        self.assertIsNone(e.cuts.selected)
        self.assertFalse(e.inspector.isVisible())
        QTest.mouseClick(t, Qt.LeftButton, pos=QPoint(round(t.x(75)), 12))
        self.assertEqual(e.cuts.selected, 2)
        self.assertEqual(e.label.text(), "Segment 3")
        self.assertEqual(e.boundaries[0].text(), "00:02.000")
        QTest.keyClick(t, Qt.Key_R)
        self.assertEqual(e.canvas.tool, "Scale")
        t.select_audio(())
        e.seek(48)
        e.play()
        self.wait(lambda: e.cuts.selected == 2)
        e.player.pause()

    def test_shortcuts_segment_drag_and_crop(self):
        e, t = self.e, self.e.timeline
        t.setFocus()
        for frame, key in [(25, Qt.Key_I), (50, Qt.Key_O), (75, Qt.Key_I)]:
            e.seek(frame)
            QTest.keyClick(t, key)
        self.assertEqual(e.cuts.kept(), [(25, 50), (75, 100)])
        start = QPoint(round(t.x(37)), 50)
        end = QPoint(round(t.x(47)), 50)
        QTest.mousePress(t, Qt.LeftButton, pos=start)
        QTest.mouseMove(t, end)
        QTest.mouseRelease(t, Qt.LeftButton, pos=end)
        self.assertEqual(e.cuts.ranges[0], Segment(35, 60))
        self.assertEqual(t.playhead, 75)
        e.boundaries[0].setText("1.25")
        e.boundaries[0].editingFinished.emit()
        self.assertEqual(e.cuts.ranges[0].start, 31)
        e.seek(40)
        QTest.keyClick(t, Qt.Key_S)
        QTest.keyClick(t, Qt.Key_Delete)
        self.assertEqual(e.cuts.kept(), [(31, 40), (75, 100)])
        QTest.keyClick(t, Qt.Key_Equal)
        self.wait(lambda: not t.motion.active)
        self.assertEqual(t.zoom, 2)
        e.tabs["Crop"].click()
        e.crop_fields[2].setFocus()
        QTest.keyClick(e.crop_fields[2], Qt.Key_I)
        self.assertEqual(e.cuts.kept(), [(31, 40), (75, 100)])
        e.crop_fields[2].setText("160/2")
        QTest.keyClick(e.crop_fields[2], Qt.Key_Return)
        self.assertEqual(e.model.crop.w, 80)
        self.assertEqual(self.w.validate().size[0], 80)
        e.tool("Scale")
        before = e.canvas.crop_rect()
        origin = before.bottomRight().toPoint()
        dest = origin + QPoint(40, 25)
        QTest.mousePress(e.canvas, Qt.LeftButton, pos=origin)
        QTest.mouseMove(e.canvas, dest)
        QTest.mouseRelease(e.canvas, Qt.LeftButton, pos=dest)
        self.assertGreater(e.model.size[0], 80)
        self.assertEqual(e.canvas.crop_rect().topLeft(), before.topLeft())
        e.scale_fields[0].setText("40")
        e.scale_fields[0].editingFinished.emit()
        self.assertEqual(e.model.size[0], 40)

    def dialog(self, path=None):
        opened = []
        def select():
            dialog = self.app.activeModalWidget()
            opened.append(isinstance(dialog, QFileDialog) and not self.w.runner.busy)
            if path:
                name = dialog.findChild(QLineEdit, "fileNameEdit")
                name.selectAll()
                QTest.keyClicks(name, path.name)
                dialog.accept()
            else:
                dialog.reject()
        QTimer.singleShot(100, select)
        self.w.export()
        self.assertEqual(opened, [True])

    def test_save_chooser_and_real_export(self):
        self.dialog()
        self.assertIsNone(self.w.task)
        e = self.e
        for frame, mark in [(0, True), (25, False), (50, True), (75, False)]:
            e.seek(frame)
            e.mark(mark)
        e.model.crop = Crop(11, 13, 96, 80)
        e.resize_output(96, 64)
        self.w.settings.speed.setText("2")
        self.w.settings.target.setText(".12")
        e.toggle_mute()
        path = self.folder / "edited file.mp4"
        self.dialog(path)
        self.wait(lambda: not self.w.task)
        # Windows file dialogs can expand an 8.3 temporary directory name.
        self.assertIsNotNone(self.w.output_path, self.w.logs.toPlainText())
        self.assertTrue(path.samefile(self.w.output_path), self.w.logs.toPlainText())
        video, audio = probe(path)
        self.assertEqual((video["codec_name"], video["width"], video["height"]), ("h264", 96, 64))
        self.assertEqual(video["sample_aspect_ratio"], "1:1")
        self.assertAlmostEqual(float(video["duration"]), 1, delta=.06)
        self.assertEqual(audio["codec_name"], "aac")
        self.assertAlmostEqual(float(audio["duration"]), 1, delta=.06)
        self.assertTrue(self.w.reveal.isVisible())
        # Compare decoded pixels with an independent select-based reference.
        def decode(file, filters):
            return subprocess.check_output([ffmpeg(), "-v", "error", "-i", file, "-an",
                                            *filters, "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
        expected = decode(self.source, ["-vf", "select='lt(t,1)+between(t,2,2.999)',"
                                       "setpts=N/(50*TB),crop=96:80:11:13:exact=1,scale=96:64,fps=25"])
        actual = decode(path, [])
        self.assertEqual(len(expected), len(actual))
        self.assertLess(sum(abs(x - y) for x, y in zip(expected, actual)) / len(actual), 12)
        with patch.object(QMessageBox, "question") as confirm:
            self.w.header.logo.click()
            confirm.assert_not_called()
        self.assertTrue(self.w.drop_zone.isVisible())
        self.assertFalse(self.w.reveal.isVisible())
        self.assertTrue(path.is_file())

    def test_cancel_failure_and_source_protection(self):
        job = self.w.validate()
        args = command(job, self.source)
        self.w.render(self.source, args, job.duration)
        self.assertIn("original", self.w.status.text())
        path = self.folder / "existing.mp4"
        path.write_bytes(b"existing data")
        for options in [args, ["-invalid-option"]]:
            self.w.render(path, options, job.duration)
            if options is args:
                self.w.cancel.click()
            self.wait(lambda: not self.w.task)
            self.assertEqual(path.read_bytes(), b"existing data")
            self.assertFalse(list(self.folder.glob(".render-*")))

    def test_proxy_and_silent_playback(self):
        waveform = self.e.timeline.audio_rows[0].waveform
        self.assertIsNotNone(waveform)
        height = self.e.timeline.height()
        self.e.seek(25)
        self.e.mark(True)
        self.e.proxy.click()
        self.assertTrue(self.w.notification.isVisible())
        self.wait(lambda: self.w.task is None)
        self.assertFalse(self.w.notification.isVisible())
        self.wait(lambda: not self.e.loading)
        self.assertEqual(self.e.cuts.kept(), [(25, 100)])
        self.assertEqual(self.w.path, self.source)
        proxy = self.w.preview_path
        self.assertTrue(proxy.samefile(self.e.player.source().toLocalFile()))
        self.assertIs(self.e.timeline.audio_rows[0].waveform, waveform)
        self.e.proxy.click()
        self.wait(lambda: not self.e.loading)
        self.assertTrue(self.source.samefile(self.e.player.source().toLocalFile()))
        self.assertEqual(self.e.timeline.playhead, 25)
        self.assertFalse(self.w.notification.isVisible())
        self.e.proxy.click()
        self.wait(lambda: not self.e.loading)
        self.assertTrue(proxy.samefile(self.e.player.source().toLocalFile()))
        self.assertFalse(self.w.notification.isVisible())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Discard):
            self.w.open_file(self.silent)
        self.wait(lambda: self.w.task is None and not self.e.loading)
        self.assertFalse(proxy.exists())
        self.assertFalse(self.w.settings.audio.isEnabled())
        self.assertFalse(self.e.timeline.audio_rows)
        self.assertEqual(self.e.timeline.selected_audio, ())
        self.assertLess(self.e.timeline.height(), height)
        self.assertFalse(self.e.cuts.ranges)
        self.e.seek(25)
        self.e.mark(True)
        self.e.seek(35)
        self.e.mark(False)
        self.e.seek(0)
        self.e.kept_only.setChecked(True)
        self.e.play()
        self.wait(lambda: self.e.timeline.playhead >= 26)
        self.wait(lambda: not self.e.player.isPlaying())
        self.assertLess(self.e.timeline.playhead, 40)

    def test_other_codecs_without_audio(self):
        self.w.settings.audio.setChecked(False)
        for i, codec in [(1, "hevc"), (2, "av1")]:
            self.w.settings.codec.setCurrentIndex(i)
            self.w.settings.preset.setCurrentIndex(self.w.settings.preset.count() - 1 if i == 2 else 0)
            self.e.seek(10)
            self.e.mark(True)
            self.e.seek(20)
            self.e.mark(False)
            job = self.w.validate()
            path = self.folder / f"{codec}.mp4"
            self.w.render(path, command(job, self.source), job.duration)
            self.wait(lambda: not self.w.task)
            self.assertEqual(self.w.output_path, path, self.w.logs.toPlainText())
            video, = probe(path)
            self.assertEqual(video["codec_name"], codec)
            self.assertEqual(int(video["nb_frames"]), 10)
