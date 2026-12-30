"""Velopack updates for the Windows installation and Linux AppImage."""
import os
from pathlib import Path
import sys

from PySide6.QtCore import QLockFile, QObject, QProcess, QStandardPaths, QTimer, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMessageBox

from . import PACKAGE_ID


REPOSITORY = "https://github.com/Joedotmt/Video-Stager"
UPDATE_READY = 10
CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000


def _cache():
    # The worker has no QApplication, so use the same explicit name in both processes.
    return Path(QStandardPaths.writableLocation(QStandardPaths.GenericCacheLocation)) / PACKAGE_ID


def _manager():
    import velopack

    source = velopack.GithubSource(REPOSITORY, prerelease=False)
    if sys.platform == "linux":
        # The mounted AppImage is read-only. Keep packages private to this user
        # instead of using the SDK's shared /var/tmp/velopack directory.
        image = Path(os.environ["APPIMAGE"])
        if not image.is_file():
            raise FileNotFoundError(image)
        binary = Path(sys.executable).parent
        locator = velopack.VelopackLocatorConfig(
            image, binary / "UpdateNix", _cache() / "packages", binary / "sq.version", binary, True)
        return velopack.UpdateManager(source, locator=locator)
    return velopack.UpdateManager(source)


def installed_manager():
    manager = _manager()
    if manager.get_app_id() != PACKAGE_ID or (sys.platform == "win32" and manager.get_is_portable()):
        raise RuntimeError("Unexpected Video Stager installation.")
    return manager


def download_update():
    """Run network and package work in a separate process, away from the editor."""
    try:
        manager = installed_manager()
        update = manager.check_for_updates()
        if update is None:
            return 0
        target = update.TargetFullRelease
        if update.IsDowngrade or target.PackageId != PACKAGE_ID or not target.SHA256:
            return 1
        manager.download_updates(update)
        pending = manager.get_update_pending_restart()
        if (pending is None or pending.PackageId != PACKAGE_ID or pending.Version != target.Version
                or pending.FileName != target.FileName):
            return 1
        return UPDATE_READY
    except Exception:
        return 1


def installed_updater(window):
    try:
        manager = installed_manager()
        cache = _cache()
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        QApplication.setApplicationVersion(manager.get_current_version())
    except Exception as exc:
        # A damaged installation must not prevent editing videos.
        window.logs.appendPlainText(f"Updates unavailable: {exc}")
        return None
    return UpdateController(window, manager, cache)


class UpdateController(QObject):
    def __init__(self, window, manager, cache):
        super().__init__(window)
        self.window = window
        self.lang = window.lang
        self.manager = manager
        self.pending = None
        self.restart_requested = False
        self.manual = False
        self.instance_path = cache / f"editor-{os.getpid()}.lock"
        self.instance = QLockFile(str(self.instance_path))
        self.instance.setStaleLockTime(0)
        self.instance.tryLock(0)

        self.action = QAction(self.lang("Check for Updates…"), self)
        self.action.triggered.connect(lambda: self.check(manual=True))
        window.header.update_button.clicked.connect(self.offer_restart)
        self.worker = QProcess(self)
        self.worker.finished.connect(self._finished)
        self.worker.errorOccurred.connect(self._process_error)
        self.timeout = QTimer(self, singleShot=True)
        self.timeout.timeout.connect(self.worker.kill)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)
        self.timer.start(CHECK_INTERVAL_MS)
        self.startup = QTimer(self, singleShot=True)
        self.startup.timeout.connect(self.check)
        self.startup.start(2000)

    def retranslate(self):
        if self.pending is not None:
            label = self.lang("Update to {version} and Restart…", version=self.pending.Version)
            self.window.header.update_button.setToolTip(label)
        else:
            label = self.lang("Check for Updates…" if self.action.isEnabled() else "Checking for Updates…")
        self.action.setText(label)

    def check(self, manual=False):
        self.startup.stop()
        if self.pending is not None:
            if manual:
                self.offer_restart()
            return
        if self.worker.state() != QProcess.NotRunning:
            return
        self.manual = manual
        self.action.setEnabled(False)
        self.retranslate()
        self.timeout.start(30 * 60 * 1000)
        self.worker.start(sys.executable, ["--download-update"])

    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self._finished(1, QProcess.CrashExit)

    def _finished(self, code, status):
        self.timeout.stop()
        self.action.setEnabled(True)
        self.retranslate()
        if status == QProcess.NormalExit and code == UPDATE_READY:
            try:
                asset = self.manager.get_update_pending_restart()
            except Exception:
                asset = None
            if asset is not None and asset.PackageId == PACKAGE_ID:
                self.pending = asset
                self.retranslate()
                self.window.header.update_button.show()
                if self.manual:
                    self.offer_restart()
                return
        if self.manual:
            if status == QProcess.NormalExit and code == 0:
                message = self.lang("Video Stager {version} is up to date.", version=QApplication.applicationVersion())
            else:
                message = self.lang("Could not check or download updates from GitHub. Try again later.")
            QMessageBox.information(self.window, self.lang("Video Stager Updates"), message)

    def _can_restart(self):
        window = self.window
        image = os.environ.get("APPIMAGE") if sys.platform == "linux" else None
        if window.task or window.runner.busy or window.closing:
            message = "Finish processing the video before restarting."
        elif window.has_unexported_changes():
            message = "Export your changes before restarting. Going Home keeps your edits open."
        elif self._another_instance():
            message = "Close other copies of Video Stager before updating."
        elif image and (not Path(image).is_file() or not os.access(Path(image).parent, os.W_OK)):
            message = "Move the AppImage to a writable folder and reopen it before updating."
        else:
            return True
        QMessageBox.information(window, self.lang("Update Ready"), self.lang(message))
        return False

    def _another_instance(self):
        if not self.instance.isLocked():
            return True
        for path in self.instance_path.parent.glob("editor-*.lock"):
            if path != self.instance_path:
                lock = QLockFile(str(path))
                lock.setStaleLockTime(0)
                if not lock.tryLock(0):
                    return True
                lock.unlock()
        return False

    def offer_restart(self):
        if self.pending is None or self.restart_requested or not self._can_restart():
            return
        box = QMessageBox(self.window)
        box.setWindowTitle(self.lang("Update Ready"))
        box.setTextFormat(Qt.PlainText)
        box.setText(self.lang("Restart Video Stager to install version {version}?", version=self.pending.Version))
        if self.pending.NotesMarkdown:
            box.setDetailedText(self.pending.NotesMarkdown)
        restart = box.addButton(self.lang("Update and Restart"), QMessageBox.AcceptRole)
        box.setDefaultButton(box.addButton(self.lang("Later"), QMessageBox.RejectRole))
        box.exec()
        if box.clickedButton() is restart:
            self.restart_requested = True
            try:
                self.window.close()
            finally:
                self.restart_requested = False

    def prepare_exit(self):
        if self.restart_requested:
            if not self._can_restart():
                return False
            # The replacement app starts independently of this PyInstaller process.
            os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
            try:
                self.manager.wait_exit_then_apply_updates(self.pending, silent=True, restart=True)
            except Exception as exc:
                QMessageBox.warning(self.window, self.lang("Update Failed"),
                                    self.lang("Could not start the updater.") + f"\n\n{exc}")
                return False
            finally:
                os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
        self.manual = False
        self.startup.stop()
        self.timer.stop()
        self.timeout.stop()
        if self.worker.state() != QProcess.NotRunning:
            self.worker.kill()
            self.worker.waitForFinished(2000)
        self.instance.unlock()
        return True
