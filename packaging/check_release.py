"""Smoke-test the packaged editor and stage an update from the local feed."""
import argparse
import filecmp
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
from zipfile import ZipFile

import velopack

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from video_compressor import updates


def check_runtime(internal, windows):
    if not windows:
        # A development machine may supply all of these even when a user's
        # desktop cannot. Keep the platform GL, Wayland and driver stack native.
        x11 = ("libxkbcommon-x11.so.0", "libxcb-cursor.so.0", "libxcb-icccm.so.4",
               "libxcb-image.so.0", "libxcb-keysyms.so.1", "libxcb-render-util.so.0",
               "libxcb-shape.so.0", "libxcb-util.so.1", "libxcb-xkb.so.1")
        missing = [name for name in x11 if not (internal / name).is_file()]
        assert not missing, f"Missing X11 libraries in AppImage: {missing}"

    # CI machines need no physical GPUs to catch a release build that dropped
    # a backend. The editor still tests real encodes on each user's hardware.
    program = internal / "tools/bin" / ("ffmpeg.exe" if windows else "ffmpeg")
    output = subprocess.check_output([program, "-hide_banner", "-encoders"], timeout=30, text=True)
    encoders = {fields[1] for line in output.splitlines() if len(fields := line.split()) >= 2}
    backends = ("nvenc", "amf", "qsv") if windows else ("nvenc", "vaapi")
    expected = {f"{codec}_{backend}" for backend in backends for codec in ("h264", "hevc", "av1")}
    expected.update(("libx264", "libx265", "libaom-av1", "aac"))
    assert expected <= encoders, f"Missing FFmpeg encoders: {sorted(expected - encoders)}"


def verify(feed, root):
    windows = sys.platform == "win32"
    channel = "win" if windows else "linux"
    assets = json.loads((feed / f"assets.{channel}.json").read_text(encoding="utf-8-sig"))
    files = {item["Type"]: feed / item["RelativeFileName"] for item in assets}
    with ZipFile(files["Full"]) as package:
        package.extractall(root)

    env = dict(os.environ, HOME=str(root), XDG_CACHE_HOME=str(root), XDG_CONFIG_HOME=str(root),
               QT_QPA_PLATFORM="offscreen")
    for key in ("FFMPEG", "FFPROBE"):
        env.pop(key, None)
    if windows:
        assert files["Installer"].is_file()
        install = root
        current = root / "current"
        (root / "lib/app").rename(current)
        updater = shutil.copy2(current / "Squirrel.exe", root / "Update.exe")
        command = current / "VideoStager.exe"
    else:
        install = root / "lib/app" / f"{updates.PACKAGE_ID}.AppImage"
        assert filecmp.cmp(install, files["Portable"], shallow=False)
        install.chmod(0o755)
        # CI runners can exercise AppRun without mounting an image through FUSE.
        subprocess.run([install, "--appimage-extract"], cwd=root, stdout=subprocess.DEVNULL,
                       check=True, timeout=120)
        appdir = root / "squashfs-root"
        env.update(APPIMAGE=str(install), APPDIR=str(appdir))
        current = appdir / "usr/bin"
        updater = current / "UpdateNix"
        command = appdir / "AppRun"
    subprocess.run([command, "--self-test"], env=env, cwd=root, check=True, timeout=120)

    internal = current / "_internal"
    check_runtime(internal, windows)
    for name in ("LICENSE", "THIRD_PARTY.md"):
        assert (internal / "licenses" / name).read_bytes() == (ROOT / name).read_bytes()
    logo = Path("brand/video-stager.svg")
    if (ROOT / logo).is_file():
        assert (internal / logo).read_bytes() == (ROOT / logo).read_bytes()
        assert (internal / "licenses/LOGO-LICENSE.md").read_bytes() == (ROOT / "LOGO-LICENSE.md").read_bytes()

    # Simulate a previous install so the very first release can be tested too.
    packages = root / "packages"
    packages.mkdir(exist_ok=True)
    manifest = current / "sq.version"
    xml = manifest.read_bytes()
    start = xml.index(b"<version>") + len(b"<version>")
    end = xml.index(b"</version>", start)
    version = xml[start:end].decode()
    manifest.write_bytes(xml[:start] + b"0.0.0-test" + xml[end:])
    locator = velopack.VelopackLocatorConfig(install, updater, packages, manifest, current, not windows)
    manager = velopack.UpdateManager(str(feed), locator=locator)
    with patch.object(updates, "_manager", return_value=manager):
        result = updates.download_update()
    assert result == updates.UPDATE_READY, "Could not stage the local update"
    assert manager.get_update_pending_restart().Version == version
    print(f"Verified Video Stager {version} ({channel}) and its local update feed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feed", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        verify(args.feed.resolve(), Path(temp))
