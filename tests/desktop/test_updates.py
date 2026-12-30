"""Offline update checks and restart safeguards, without an installed application."""
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QLockFile, QProcess
from PySide6.QtWidgets import QApplication, QMessageBox, QToolButton

from video_compressor import encoder, updates
from video_compressor.preferences import Preferences
from video_compressor.window import Window


def fake_manager():
    asset = SimpleNamespace(PackageId=updates.PACKAGE_ID, Version="3.1.1", SHA256="a" * 64,
                            FileName="video-stager-3.1.1-full.nupkg", NotesMarkdown="")
    manager = Mock()
    manager.get_app_id.return_value = updates.PACKAGE_ID
    manager.get_is_portable.return_value = False
    manager.get_current_version.return_value = "3.1.0"
    manager.check_for_updates.return_value = SimpleNamespace(TargetFullRelease=asset, IsDowngrade=False)
    manager.get_update_pending_restart.return_value = asset
    return manager


class DownloadTests(unittest.TestCase):
    def test_launcher_runs_hooks_only_in_the_installed_main_process(self):
        launcher = Path(__file__).resolve().parents[2] / "packaging" / "launcher.py"
        sdk = Mock()

        def launch(*args):
            with patch.object(sys, "argv", [str(launcher), *args]), self.assertRaises(SystemExit) as result:
                runpy.run_path(str(launcher), run_name="__main__")
            return result.exception.code

        with (tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, velopack=sdk),
              patch.object(sys, "frozen", True, create=True), patch.object(sys, "platform", "win32"),
              patch.object(sys, "executable", str(Path(tmp) / "VideoStager.exe")),
              patch("video_compressor.__main__.main", return_value=0) as main):
            self.assertEqual(launch(), 0)
            main.assert_called_once_with(packaged=False)
            sdk.App.assert_not_called()
            Path(tmp, "sq.version").touch()
            with patch.object(updates, "download_update", return_value=updates.UPDATE_READY):
                self.assertEqual(launch("--download-update"), updates.UPDATE_READY)
            sdk.App.assert_not_called()
            self.assertEqual(launch(), 0)
            sdk.App.return_value.set_auto_apply_on_startup.assert_called_once_with(False)
            sdk.App.return_value.set_auto_apply_on_startup.return_value.run.assert_called_once_with()
            main.assert_called_with(packaged=True)

    def test_only_stage_a_matching_upgrade(self):
        manager = fake_manager()
        with patch.object(updates, "_manager", return_value=manager):
            self.assertEqual(updates.download_update(), updates.UPDATE_READY)
            manager.download_updates.assert_called_once_with(manager.check_for_updates.return_value)
            manager.wait_exit_then_apply_updates.assert_not_called()
            manager.get_update_pending_restart.return_value = SimpleNamespace(
                PackageId=updates.PACKAGE_ID, Version="3.1.0")
            self.assertEqual(updates.download_update(), 1)
            manager.get_update_pending_restart.return_value = None
            self.assertEqual(updates.download_update(), 1)
            manager.check_for_updates.return_value = None
            self.assertEqual(updates.download_update(), 0)
            manager.check_for_updates.side_effect = OSError("offline")
            self.assertEqual(updates.download_update(), 1)

    def test_invalid_feeds_are_rejected_before_download(self):
        manager = fake_manager()
        update = manager.check_for_updates.return_value
        with patch.object(updates, "_manager", return_value=manager):
            for obj, attr, value in [(update, "IsDowngrade", True),
                                     (update.TargetFullRelease, "PackageId", "Other.App"),
                                     (update.TargetFullRelease, "SHA256", "")]:
                with self.subTest(attr=attr), patch.object(obj, attr, value):
                    self.assertEqual(updates.download_update(), 1)
        manager.download_updates.assert_not_called()

    def test_appimage_uses_user_cache_and_accepts_portable_mode(self):
        sdk = Mock()
        sdk.UpdateManager.return_value = fake_manager()
        sdk.UpdateManager.return_value.get_is_portable.return_value = True
        binary = Path(sys.executable).parent
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "Video Stager.AppImage"
            image.touch()
            with (patch.dict(os.environ, APPIMAGE=str(image)), patch.dict(sys.modules, velopack=sdk),
                  patch.object(sys, "platform", "linux"), patch.object(updates, "_cache", return_value=Path(tmp))):
                self.assertIs(updates.installed_manager(), sdk.UpdateManager.return_value)
                sdk.GithubSource.assert_called_once_with(updates.REPOSITORY, prerelease=False)
                sdk.VelopackLocatorConfig.assert_called_once_with(
                    image, binary / "UpdateNix", Path(tmp) / "packages", binary / "sq.version", binary, True)

    def test_bundled_tools_resolve_against_current_mount(self):
        with patch.dict(os.environ), patch.object(sys, "frozen", True, create=True):
            for name in ("FFMPEG", "FFPROBE"):
                os.environ.pop(name, None)
            for mount in ["original", "restarted"]:
                root = Path.cwd() / mount / "_internal"
                with patch.object(encoder, "__file__", str(root / "video_compressor" / "encoder.py")):
                    for command, name in [(encoder.ffmpeg, "ffmpeg"), (encoder.ffprobe, "ffprobe")]:
                        self.assertEqual(Path(command()).parent, root / "tools" / "bin")
                        self.assertEqual(Path(command()).stem, name)


class UpdateUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.window = Window(self.directory)
        self.manager = fake_manager()
        with (patch.object(updates, "_manager", return_value=self.manager),
              patch.object(updates, "_cache", return_value=self.directory)):
            self.controller = self.window.updates = updates.installed_updater(self.window)
        self.controller.startup.stop()
        self.addCleanup(self.window.close)

    def test_automatic_check_is_silent_and_manual_check_reports_results(self):
        c = self.controller
        w = self.window
        w.devices.finished.emit([], "")
        dialog = Preferences(w, w.devices, w.shortcuts_path, w.editor.bindings)
        check = next(b for b in dialog.findChildren(QToolButton) if b.defaultAction() is c.action)
        with patch.object(c.worker, "start") as start, patch.object(QMessageBox, "information") as notify:
            c.check()
            start.assert_called_once_with(sys.executable, ["--download-update"])
            self.assertFalse(c.action.isEnabled())
            c._finished(1, QProcess.NormalExit)
            notify.assert_not_called()
            check.click()
            c._finished(0, QProcess.NormalExit)
            self.assertIn("3.1.0 is up to date", notify.call_args.args[-1])
            c.action.trigger()
            c._process_error(QProcess.FailedToStart)
            self.assertIn("Could not", notify.call_args.args[-1])
            self.assertTrue(c.action.isEnabled())

    def test_do_not_interrupt_work_or_other_instances(self):
        c = self.controller
        c._finished(updates.UPDATE_READY, QProcess.NormalExit)
        self.assertIn("3.1.1", c.action.text())
        self.assertFalse(self.window.header.update_button.isHidden())
        with patch.object(QMessageBox, "information") as notify:
            with patch.object(self.window, "task", "Exporting"):
                self.window.header.update_button.click()
                self.assertIn("processing", notify.call_args.args[-1])
            with patch.object(self.window, "has_unexported_changes", return_value=True):
                c.action.trigger()
                self.assertIn("Export", notify.call_args.args[-1])
            lock = QLockFile(str(self.directory / "editor-other.lock"))
            self.assertTrue(lock.tryLock(0))
            try:
                c.offer_restart()
                self.assertIn("other copies", notify.call_args.args[-1])
            finally:
                lock.unlock()
        self.assertTrue(self.window.close())
        self.manager.wait_exit_then_apply_updates.assert_not_called()

    def test_only_apply_after_confirmation_and_allow_retry(self):
        choices = iter(["Later", "Update and Restart", "Update and Restart"])

        def choose(box):
            choice = next(choices)
            next(b for b in box.buttons() if b.text() == choice).click()

        c = self.controller
        self.window.show()
        c._finished(updates.UPDATE_READY, QProcess.NormalExit)
        apply = self.manager.wait_exit_then_apply_updates
        with patch.object(QMessageBox, "exec", choose), patch.object(QMessageBox, "warning") as warn:
            c.offer_restart()
            apply.assert_not_called()
            apply.side_effect = OSError("failed")
            c.offer_restart()
            warn.assert_called_once()
            self.assertTrue(self.window.isVisible())
            self.assertFalse(c.restart_requested)
            apply.reset_mock(side_effect=True)
            c.offer_restart()
            apply.assert_called_once_with(c.pending, silent=True, restart=True)
            self.assertFalse(self.window.isVisible())
