"""Use one frozen application for both Linux formats."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def system_libraries(directory, names):
    # Keep PySide's symlinks to its own Qt and codec libraries. Use the
    # desktop/runtime's glib, graphics drivers, audio stack and libc dependencies.
    # XCB helpers such as libxcb-cursor are often missing on Wayland desktops.
    if Path(directory).name == "_internal":
        return [name for name in names if name.startswith("lib") and ".so" in name
                and not name.startswith(("libpython", "libxcb-", "libxkbcommon-x11."))
                and not (Path(directory) / name).is_symlink()]
    return []


def stage(prefix, frozen, app_id, brand):
    executable = prefix / "bin" / "video-stager"
    desktop = prefix / "share" / "applications" / f"{app_id}.desktop"
    icons = prefix / "share" / "icons" / "hicolor"
    logo = icons / "256x256" / "apps" / f"{app_id}.png"
    for path in (executable, desktop, logo):
        path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(frozen, prefix / "lib" / frozen.name, symlinks=True, ignore=system_libraries)
    executable.symlink_to(f"../lib/{frozen.name}/{frozen.name}")
    shutil.copyfile(Path(__file__).with_name("video-stager.desktop"), desktop)
    svg = brand / "video-stager.svg"
    if svg.is_file():
        scalable = icons / "scalable" / "apps" / f"{app_id}.svg"
        scalable.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(svg, scalable)
        shutil.copyfile(brand / "png" / "video-stager-256.png", logo)
    else:
        # AppImage needs an icon even for a build without the proprietary artwork.
        from PySide6.QtWidgets import QApplication, QStyle
        app = QApplication(["packaging", "-platform", "offscreen"])
        icon = app.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay)
        if not icon.pixmap(256, 256).save(str(logo)):
            raise RuntimeError("Cannot save the fallback icon")
    subprocess.run([executable, "--self-test"], check=True)
    return executable, desktop, logo


def package(frozen, work, output, app_id, brand):
    staging = Path(tempfile.mkdtemp(dir=work))
    appdir = staging / "AppDir"
    prefix = appdir / "usr"
    executable, desktop, logo = stage(prefix, frozen, app_id, brand)
    for name, target in (("AppRun", executable), (desktop.name, desktop), (logo.name, logo)):
        (appdir / name).symlink_to(target.relative_to(appdir))

    tool = [os.environ.get("APPIMAGETOOL", "appimagetool"), "--no-appstream"]
    if runtime := os.environ.get("APPIMAGE_RUNTIME"):
        tool += ["--runtime-file", runtime]
    subprocess.run([*tool, appdir, output / "Video-Stager-x86_64.AppImage"],
                   env={**os.environ, "ARCH": "x86_64"}, check=True)

    build = staging / "flatpak"
    build.mkdir()
    prefix.rename(build / "files")
    # Qt Network links to Kerberos, which the Freedesktop runtime omits.
    for library in (frozen / "_internal").glob("lib*.so.*"):
        if library.name.startswith(("libgssapi_krb5.", "libkrb5.", "libk5crypto.", "libkrb5support.",
                                    "libkeyutils.", "libcrypto.so.4")):
            shutil.copy2(library, build / "files" / "lib" / frozen.name / "_internal")
    (build / "metadata").write_text(
        f"[Application]\nname={app_id}\n"
        "runtime=org.freedesktop.Platform/x86_64/25.08\n"
        "sdk=org.freedesktop.Sdk/x86_64/25.08\ncommand=video-stager\n"
    )
    subprocess.run(["flatpak", "build-finish", "--share=ipc", "--socket=wayland",
                    "--socket=fallback-x11", "--socket=pulseaudio", "--device=dri",
                    "--filesystem=xdg-videos", "--filesystem=xdg-download", build], check=True)
    subprocess.run(["flatpak", "build", "--runtime", "--readonly", build,
                    "/app/bin/video-stager", "--self-test"], check=True)
    repo = staging / "repo"
    subprocess.run(["flatpak", "build-export", repo, build, "stable"], check=True)
    subprocess.run(["flatpak", "build-bundle", "--runtime-repo=https://flathub.org/repo/flathub.flatpakrepo",
                    repo, output / f"{app_id}.flatpak", app_id, "stable"], check=True)
