"""Find usable video encoders with a small, isolated FFmpeg encode per codec."""
from dataclasses import dataclass, replace
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Event

from PySide6.QtCore import QCoreApplication, QObject, QSettings, QThreadPool, Signal, Slot

from .encoder import ffmpeg

CODECS = {"libx264": "H.264", "libx265": "H.265", "libaom-av1": "AV1"}
PREFIX = {"libx264": "h264", "libx265": "hevc", "libaom-av1": "av1"}


def _driver_environment():
    # PyInstaller puts Qt's libva ahead of the host's driver stack. FFmpeg
    # finds its own codecs via RPATH. Keep the change local to child processes.
    if sys.platform == "linux" and getattr(sys, "frozen", False):
        return {"LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH_ORIG", "")}
    return {}


@dataclass(frozen=True)
class Device:
    # Save the hardware identity separately from potentially volatile device indices.
    identity: str
    label: str
    backend: str
    selector: str
    codecs: tuple[str, ...] = ()
    failures: tuple[str, ...] = ()
    details: str = ""

    @property
    def description(self):
        return f"{self.label} ({self.details})" if self.details else self.label

    @property
    def input_options(self):
        if self.backend == "vaapi":
            return ["-vaapi_device", self.selector]
        if self.backend == "amf":
            return ["-init_hw_device", f"d3d11va=gpu:{self.selector}", "-filter_hw_device", "gpu"]
        if self.backend == "qsv":
            return ["-init_hw_device", f"qsv=gpu:hw,child_device={self.selector},child_device_type=d3d11va",
                    "-filter_hw_device", "gpu"]
        return []

    @property
    def upload(self):
        if self.backend in ("vaapi", "amf"):
            return ",format=nv12,hwupload"
        if self.backend == "qsv":
            return ",format=nv12,hwupload=extra_hw_frames=64"
        return ",format=nv12"

    def encoder_options(self, codec):
        result = ["-c:v", f"{PREFIX[codec]}_{self.backend}"]
        if self.backend == "nvenc" and self.selector:
            # The child process sees only the selected CUDA UUID.
            result += ["-gpu", "0"]
        if self.backend == "videotoolbox":
            result += ["-allow_sw", "0"]
        return result

    @property
    def environment(self):
        env = _driver_environment()
        if self.backend == "nvenc" and self.selector:
            env["CUDA_VISIBLE_DEVICES"] = self.selector
        return env


def _run(args, env=None):
    if env is None:
        env = {**os.environ, **_driver_environment()}
    return subprocess.run(args, timeout=6, stdin=subprocess.DEVNULL, capture_output=True,
                          env=env, encoding="utf-8", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _read(path):
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return ""


def _linux_devices():
    # Match the PCI revision too. Several different AMD models share a device ID.
    amd_names = {}
    for line in _read(Path("/usr/share/libdrm/amdgpu.ids")).splitlines():
        fields = [s.strip() for s in line.split(",", 2)]
        if len(fields) == 3:
            amd_names[fields[0].lower(), fields[1].lower().zfill(2)] = fields[2]
    for node in sorted(Path("/dev/dri").glob("renderD*")):
        device = Path("/sys/class/drm") / node.name / "device"
        slot = device.resolve().name if device.exists() else node.name
        vendor = _read(device / "vendor")
        model = _read(device / "device").removeprefix("0x")
        revision = _read(device / "revision").removeprefix("0x")
        label = amd_names.get((model, revision)) if vendor == "0x1002" else None
        if not label and shutil.which("lspci") and device.exists():
            try:
                line = _run(["lspci", "-s", slot]).stdout
                names = re.findall(r"\[([^]]+)\]", line)
                if names:
                    label = names[-1]
            except (OSError, subprocess.TimeoutExpired):
                pass
        label = label or {"0x1002": "AMD", "0x8086": "Intel"}.get(vendor, "GPU")
        yield Device(f"vaapi:{slot}:{vendor}:{model}", label, "vaapi", str(node), details=f"VA-API, {node.name}")


def _windows_devices(program, stopped):
    # FFmpeg can silently use the default D3D11 device for an out-of-range
    # index. Check which adapter DXGI actually reported before testing codecs.
    backends = {"1002": ("amf", "AMD AMF"), "8086": ("qsv", "Intel Quick Sync")}
    previous_timeout = False
    for index in range(32):
        if stopped and stopped.is_set():
            return
        try:
            result = _run([program, "-hide_banner", "-nostdin", "-v", "verbose",
                           "-init_hw_device", f"d3d11va=gpu:{index}",
                           "-f", "lavfi", "-i", "color=s=16x16", "-frames:v", "1", "-f", "null", "-"])
        except subprocess.TimeoutExpired:
            if previous_timeout:
                return
            previous_timeout = True
            continue
        previous_timeout = False
        adapter = re.search(r"Using device ([0-9a-f]{4}):[0-9a-f]{4} \(([^\n]+)\)", result.stderr, re.I)
        if not adapter:
            # A build without adapter descriptions can still test the default.
            if not index:
                for backend, name in backends.values():
                    yield Device(f"{backend}:0", name, backend, "0", details="Default adapter")
            return
        vendor, label = adapter.groups()
        if vendor.lower() in backends:
            backend, name = backends[vendor.lower()]
            yield Device(f"{backend}:{index}", label, backend, str(index), details=f"{name}, Adapter {index}")


def _nvidia_devices():
    program = shutil.which("nvidia-smi")
    if program:
        try:
            info = _run([program, "--query-gpu=uuid,name", "--format=csv,noheader"])
        except (OSError, subprocess.TimeoutExpired):
            return
        if info.returncode:
            return
        for line in info.stdout.splitlines():
            uuid, _, name = line.partition(",")
            uuid, name = uuid.strip(), name.strip()
            if uuid.startswith("GPU-") and name:
                yield Device(uuid, name, "nvenc", uuid, details=f"NVENC, {uuid[4:12]}")


def candidates(program=None, stopped=None, selected=""):
    if sys.platform == "darwin":
        yield Device("videotoolbox", "Apple VideoToolbox", "videotoolbox", "")
        return
    if sys.platform.startswith("linux"):
        yield from _linux_devices()
    elif sys.platform == "win32":
        yield from _windows_devices(program or ffmpeg(), stopped)
    if stopped and stopped.is_set():
        return
    # NVENC can work without the optional management utility. Let FFmpeg
    # select a visible adapter, still requiring a real encode for every codec.
    nvidia = list(_nvidia_devices())
    yield from nvidia
    if not nvidia or selected == "nvenc:auto":
        yield Device("nvenc:auto", "NVIDIA NVENC", "nvenc", "", details="Automatic")


def probe_device(program, device, stopped=None):
    supported = []
    failures = []
    for codec in CODECS:
        if stopped and stopped.is_set():
            break
        args = [program, "-v", "error", "-nostdin", "-abort_on", "empty_output_stream", *device.input_options,
                "-f", "lavfi", "-i", "color=size=640x360:rate=30", "-frames:v", "2",
                "-vf", "setsar=1" + device.upload, *device.encoder_options(codec),
                "-b:v", "1000000", "-f", "null", "-"]
        try:
            result = _run(args, {**os.environ, **device.environment})
            if result.returncode == 0:
                supported.append(codec)
            else:
                reason = (result.stderr or "").strip().splitlines()
                error = reason[0][:300] if reason else f"FFmpeg exited with code {result.returncode}."
                failures.append(f"{CODECS[codec]}\n{error}")
        except subprocess.TimeoutExpired:
            failures.append(f"{CODECS[codec]}\nTest timed out.")
    return replace(device, codecs=tuple(supported), failures=tuple(failures))


class RenderDevices(QObject):
    changed = Signal()
    finished = Signal(list, str)

    def __init__(self, config_dir):
        super().__init__()
        self.config = QSettings(str(config_dir / "settings.ini"), QSettings.IniFormat)
        self.selected = self.config.value("render/device", "", str)
        self.available = {}
        self.tested = []
        self.scanning = False
        self.scanned = False
        self.error = ""
        self.finished.connect(self._receive)
        self.stopped = Event()
        QCoreApplication.instance().aboutToQuit.connect(self.stopped.set)

    @property
    def current(self):
        return self.available.get(self.selected)

    def choose(self, identity):
        if identity != self.selected:
            self.config.setValue("render/device", identity)
            self.config.sync()
            if self.config.status() != QSettings.NoError:
                raise OSError("Could not save the render device in settings.ini.")
            self.selected = identity
            self.changed.emit()

    def refresh(self):
        if not self.scanning:
            self.scanning = True
            self.changed.emit()
            QThreadPool.globalInstance().start(self._scan)

    @Slot(list, str)
    def _receive(self, devices, message):
        self.scanning = False
        self.scanned = True
        self.tested = devices
        self.available = {device.identity: device for device in devices if device.codecs}
        self.error = message
        self.changed.emit()

    def _scan(self):
        devices = []
        message = ""
        try:
            program = ffmpeg()
            for candidate in candidates(program, self.stopped, self.selected):
                if self.stopped.is_set():
                    return
                devices.append(probe_device(program, candidate, self.stopped))
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            message = str(exc)
        if not self.stopped.is_set():
            self.finished.emit(devices, message)
