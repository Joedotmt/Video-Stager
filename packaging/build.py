"""Freeze Video Stager and build a Velopack installer or AppImage on the target OS."""
import argparse
from importlib.metadata import distribution
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile

import PyInstaller.__main__


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from video_compressor import BRAND, PACKAGE_ID

OUTPUT = ROOT / "build" / "releases"
WINDOWS = sys.platform == "win32"
NAME = "VideoStager"


def freeze(ffmpeg, work):
    dist = work / "dist"
    python_license = Path(sys.base_prefix if WINDOWS else sysconfig.get_path("stdlib")) / "LICENSE.txt"
    options = [
        "--name", NAME, "--onedir", "--windowed", "--noconfirm", "--noupx",
        "--paths", str(ROOT), "--specpath", str(work), "--workpath", str(work / "work"),
        "--distpath", str(dist), "--exclude-module", "imageio_ffmpeg",
        "--add-data", f"{ROOT / 'LICENSE'}:licenses",
        "--add-data", f"{ROOT / 'THIRD_PARTY.md'}:licenses",
        "--add-data", f"{ROOT / 'video_compressor' / 'locales.csv'}:video_compressor",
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
        options += ["--icon", str(icon) if icon.is_file() else "NONE"]
    PyInstaller.__main__.run([*options, str(ROOT / "packaging" / "launcher.py")])

    # Keep the CLI libraries separate from Qt Multimedia's FFmpeg ABI.
    tools = dist / NAME / "_internal" / "tools"
    (tools / "bin").mkdir(parents=True)
    for program in ("ffmpeg", "ffprobe"):
        shutil.copy2(ffmpeg / "bin" / (program + (".exe" if WINDOWS else "")), tools / "bin")
    if WINDOWS:
        for dll in (ffmpeg / "bin").glob("*.dll"):
            shutil.copy2(dll, tools / "bin")
    else:
        (tools / "lib").mkdir()
        for library in (ffmpeg / "lib").iterdir():
            if re.fullmatch(r"lib.*\.so\.\d+", library.name):
                shutil.copy2(library, tools / "lib")
    return dist / NAME


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ffmpeg", type=Path, help="Extracted FFmpeg shared build directory")
    parser.add_argument("--version", required=True, help="Stable version, e.g. 3.1.0")
    parser.add_argument("--work", type=Path, help="Keep intermediate files in this directory")
    args = parser.parse_args()
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", args.version):
        parser.error("Use a version such as 3.1.0 without a v prefix")
    if sys.platform not in ("win32", "linux") or platform.machine().lower() not in ("x86_64", "amd64"):
        parser.error("Use a Windows or Linux x64 build host")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        work = args.work.resolve() if args.work else Path(temp)
        work.mkdir(parents=True, exist_ok=True)
        frozen = freeze(args.ffmpeg.resolve(), work)
        icon = BRAND / ("video-stager.ico" if WINDOWS else "png/video-stager-256.png")
        command = [
            "vpk", "pack", "--skip-updates", "--packId", PACKAGE_ID,
            "--packVersion", args.version, "--packTitle", "Video Stager", "--packAuthors", "Joemt",
            "--packDir", frozen, "--mainExe", NAME + (".exe" if WINDOWS else ""),
            "--runtime", "win-x64" if WINDOWS else "linux-x64", "--outputDir", OUTPUT,
        ]
        if icon.is_file():
            command += ["--icon", icon]
        command += ["--noPortable"] if WINDOWS else ["--categories", "AudioVideo;Video"]
        subprocess.run(command, check=True)


if __name__ == "__main__":
    main()
