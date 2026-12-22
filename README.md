# <img src="brand/video-stager.svg" width="36" alt=""> Video Stager

A local desktop editor for cropping, trimming, scaling and compressing video. The desktop app uses Python, PySide6 (Qt Widgets and Qt Multimedia), FFprobe and native FFmpeg. Yes it is a glorified ffmpeg wrapper.

I made this for ME ME ME!!! do not judge

<img width="2560" height="1409" alt="image" src="https://github.com/user-attachments/assets/7886132c-40d1-4734-a8be-9ee070a080cf" />

## Desktop downloads and updates

Choose the x64 download for your system on [GitHub Releases](https://github.com/Joedotmt/Video-Stager/releases).

- **Windows** — run `Joedotmt.VideoStager-win-Setup.exe` once and use the new shortcut.
- **Linux** — save `Joedotmt.VideoStager.AppImage` in a writable directory such as
  `~/Applications`, run `chmod +x ~/Applications/Joedotmt.VideoStager.AppImage`,
  then launch it. Linux releases use AppImage only.

Users of the earlier standalone EXE, AppImage or Flatpak need to switch once.
Velopack checks for updates on startup and every 24 hours. Use **☰ → Check
for Updates** to check manually. A ready update appears in the header.
Finish exports, save or discard pending edits, and close other copies before
choosing **Update and Restart**. Normal exits leave your version unchanged.

## Desktop releases

Use **Actions → Desktop release** and enter a higher numeric version such as
`3.1.0`. Leave **Publish** off to download test artifacts. To publish both
platforms, enable **Publish** or push a tag such as `v3.1.0`. Both packages and
their local update feeds must pass verification before the workflow publishes
one GitHub release. The website has a separate Pages workflow.

### Build locally

Use Python 3.12 in a virtual environment on the target x64 OS and install the
.NET 8 SDK. On Linux, install squashfs-tools for `mksquashfs`.
Download the matching `win64-gpl-shared` or `linux64-gpl-shared`
[FFmpeg n9.1 build](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-11-30-12-45)
at revision `b19b76de55` and extract it. Pass the directory containing `bin`
and `LICENSE.txt` to the build script. Put the .NET tools directory on PATH.

```sh
python -m pip install -r requirements.txt pyinstaller==6.22.3 velopack==1.2.161
dotnet tool install --global vpk --version 1.2.161
python packaging/build.py /path/to/ffmpeg --version 3.1.0
python packaging/check_release.py build/releases
```

The local check opens the packaged editor offscreen, encodes and probes a
short clip, and stages an update from disk. It does not publish anything.

## License

The Video Stager code is licensed under the [GNU GPL v3](LICENSE).
Joe Grech Esposito reserves all rights to the [logo and app icons](brand/).
Under the [separate logo license](LOGO-LICENSE.md), copies with completely
unchanged code may keep the original branding. If you change the code, use
your own logos and icons unless Joe Grech Esposito gives prior written permission.
