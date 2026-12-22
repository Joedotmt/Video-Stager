"""Freeze the desktop app with a matching shared GPL build of FFmpeg."""
import argparse
from importlib.metadata import distribution
from pathlib import Path
import platform
import re
import shutil
import sys
import sysconfig
import tempfile

import PyInstaller.__main__


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from video_compressor import APP_ID, BRAND

OUTPUT = ROOT / "build" / "releases"
WINDOWS = sys.platform == "win32"


def freeze(ffmpeg, work):
    name = "Video-Stager-windows-x64" if WINDOWS else "VideoStager"
    dist = OUTPUT if WINDOWS else work / "dist"
    python_license = Path(sys.base_prefix if WINDOWS else sysconfig.get_path("stdlib")) / "LICENSE.txt"
    options = [
        "--name", name, "--windowed", "--noconfirm", "--noupx",
        "--paths", str(ROOT), "--specpath", str(work), "--workpath", str(work / "work"),
        "--distpath", str(dist), "--exclude-module", "imageio_ffmpeg",
        "--add-data", f"{ROOT / 'LICENSE'}:licenses",
        "--add-data", f"{ROOT / 'THIRD_PARTY.md'}:licenses",
        "--add-data", f"{ffmpeg / 'LICENSE.txt'}:licenses/ffmpeg",
    ]
    if (BRAND / "video-stager.svg").is_file():
        options += ["--add-data", f"{BRAND / 'video-stager.svg'}:brand",
                    "--add-data", f"{ROOT / 'LOGO-LICENSE.md'}:licenses"]
    if python_license.exists():
        options += ["--add-data", f"{python_license}:licenses/python"]
    for file in distribution("pyinstaller").files:
        if file.name == "COPYING.txt":
            options += ["--add-data", f"{file.locate()}:licenses/pyinstaller"]
    if WINDOWS:
        icon = BRAND / "video-stager.ico"
        options += ["--onefile", "--icon", str(icon) if icon.is_file() else "NONE"]
        # PyInstaller resolves the adjacent FFmpeg DLLs and puts them at the root.
        for program in ("ffmpeg.exe", "ffprobe.exe"):
            options += ["--add-binary", f"{ffmpeg / 'bin' / program}:."]
    else:
        options.append("--onedir")
    PyInstaller.__main__.run([*options, str(ROOT / "packaging" / "launcher.py")])
    if not WINDOWS:
        # Keep the CLI libraries separate from Qt Multimedia's FFmpeg ABI.
        tools = dist / name / "_internal" / "tools"
        (tools / "bin").mkdir(parents=True)
        (tools / "lib").mkdir()
        for program in ("ffmpeg", "ffprobe"):
            shutil.copy2(ffmpeg / "bin" / program, tools / "bin")
        for library in (ffmpeg / "lib").iterdir():
            if re.fullmatch(r"lib.*\.so\.\d+", library.name):
                shutil.copy2(library, tools / "lib")
        return dist / name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ffmpeg", type=Path, help="Extracted FFmpeg shared build directory")
    parser.add_argument("--work", type=Path, help="Keep intermediate files in this directory")
    args = parser.parse_args()
    if sys.platform not in ("win32", "linux") or platform.machine().lower() not in ("x86_64", "amd64"):
        parser.error("Use a Windows or Linux x64 build host")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        work = args.work.resolve() if args.work else Path(temp)
        work.mkdir(parents=True, exist_ok=True)
        frozen = freeze(args.ffmpeg.resolve(), work)
        if not WINDOWS:
            from linux.packages import package
            package(frozen, work, OUTPUT, APP_ID, BRAND)


if __name__ == "__main__":
    main()
