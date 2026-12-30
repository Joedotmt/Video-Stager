"""Entry point for the standalone distributions."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def self_test(packaged):
    """Check Qt, video playback support and the bundled tools without a display."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    from video_compressor.encoder import bundled_tool
    from video_compressor.localization import CATALOG
    from video_compressor.window import Window

    app = QApplication([])
    if "mt" not in CATALOG:
        return 5
    if packaged:
        # Check the on-disk manifest and updater without contacting GitHub.
        from video_compressor.updates import installed_manager

        if not installed_manager().get_current_version():
            return 4
    with tempfile.TemporaryDirectory() as directory:
        window = Window(Path(directory))
        window.show()
        app.processEvents()
        if not window.editor.player.isAvailable():
            return 1
        window.close()
        clip = str(Path(directory) / "test clip.mp4")
        for args in (
            [bundled_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64",
             "-frames:v", "3", "-c:v", "libx264", clip],
            [bundled_tool("ffprobe"), "-v", "error", "-show_entries", "stream=codec_name", clip],
        ):
            result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            if result.returncode:
                if sys.stderr:
                    sys.stderr.write(result.stderr.decode(errors="replace"))
                return 2
        return 0 if b"h264" in result.stdout else 3


if __name__ == "__main__":
    packaged = getattr(sys, "frozen", False) and (
        (sys.platform == "win32" and Path(sys.executable).with_name("sq.version").is_file())
        or (sys.platform == "linux" and bool(os.environ.get("APPIMAGE")))
    )
    if sys.argv[1:] == ["--download-update"]:
        from video_compressor.updates import download_update

        sys.exit(download_update() if packaged else 1)
    if packaged and sys.argv[1:] != ["--self-test"]:
        # Run the installer hooks before Qt. Applying updates always requires consent.
        import velopack

        velopack.App().set_auto_apply_on_startup(False).run()

    if sys.argv[1:] == ["--self-test"]:
        sys.exit(self_test(packaged))
    from video_compressor.__main__ import main
    sys.exit(main(packaged=packaged))
