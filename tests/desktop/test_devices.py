"""Portable GPU discovery checks. Driver and FFmpeg responses are simulated."""
import os
from subprocess import CompletedProcess, TimeoutExpired
import sys
from threading import Event
import unittest
from unittest.mock import patch

from video_compressor.devices import Device, candidates, probe_device


class DeviceDiscovery(unittest.TestCase):
    def test_windows_uses_actual_dxgi_indices_and_skips_default_fallback(self):
        adapters = ["10de:2206 (NVIDIA GeForce)", "8086:1234 (Intel(R) Graphics)",
                    "1002:7550 (AMD Radeon RX 9070 XT)"]

        def discover(args):
            index = int(args[args.index("-init_hw_device") + 1].split(":")[-1])
            log = f"[AVHWDeviceContext @ 123] Selecting d3d11va adapter {index}\n"
            if index < len(adapters):
                log += f"[AVHWDeviceContext @ 123] Using device {adapters[index]}.\n"
            # FFmpeg can still exit successfully when DXGI has no adapter at this index.
            return CompletedProcess(args, 0, stderr=log)

        with (patch.object(sys, "platform", "win32"), patch("shutil.which", return_value=None),
              patch("video_compressor.devices._run", side_effect=discover) as run):
            intel, amd, automatic = candidates("ffmpeg.exe")
        self.assertEqual(run.call_count, 4)
        self.assertEqual(intel.identity, "qsv:1")
        self.assertIn("Intel(R) Graphics", intel.label)
        self.assertIn("qsv=gpu:hw,child_device=1,child_device_type=d3d11va", intel.input_options)
        self.assertEqual(amd.identity, "amf:2")
        self.assertIn("AMD Radeon RX 9070 XT", amd.label)
        self.assertIn("d3d11va=gpu:2", amd.input_options)
        self.assertEqual(automatic.backend, "nvenc")

    def test_nvidia_uuid_and_model_survive_whitespace_and_commas(self):
        info = CompletedProcess([], 0, stdout=" GPU-1234, NVIDIA GPU, test edition \r\nGPU-5678, Tesla\n")
        with (patch.object(sys, "platform", "linux"), patch("video_compressor.devices._linux_devices", return_value=[]),
              patch("shutil.which", return_value="/usr/bin/nvidia-smi"),
              patch("video_compressor.devices._run", return_value=info)):
            first, second = candidates("ffmpeg")
        self.assertEqual(first.identity, "GPU-1234")
        self.assertIn("NVIDIA GPU, test edition", first.label)
        self.assertEqual(second.environment["CUDA_VISIBLE_DEVICES"], "GPU-5678")

    def test_nvidia_management_tool_optional_for_hardware_encoding(self):
        for result in (TimeoutExpired("nvidia-smi", 6), OSError("permission denied"),
                       CompletedProcess([], 1), CompletedProcess([], 0, stdout="No devices found")):
            with (self.subTest(result=result), patch.object(sys, "platform", "linux"),
                  patch("video_compressor.devices._linux_devices", return_value=[]),
                  patch("shutil.which", return_value="/usr/bin/nvidia-smi"),
                  patch("video_compressor.devices._run", side_effect=[result])):
                automatic, = candidates("ffmpeg")
            self.assertEqual(automatic.backend, "nvenc")
            self.assertNotIn("CUDA_VISIBLE_DEVICES", automatic.environment)
            self.assertNotIn("-gpu", automatic.encoder_options("libx264"))
            self.assertIn("h264_nvenc", automatic.encoder_options("libx264"))

    def test_frozen_driver_tools_see_host_libraries(self):
        with (patch.object(sys, "platform", "linux"), patch.object(sys, "frozen", True, create=True),
              patch.dict(os.environ, LD_LIBRARY_PATH="/app", LD_LIBRARY_PATH_ORIG="/host"),
              patch("video_compressor.devices._linux_devices", return_value=[]),
              patch("shutil.which", return_value="/usr/bin/nvidia-smi"),
              patch("subprocess.run", return_value=CompletedProcess([], 1)) as run):
            list(candidates("ffmpeg"))
        self.assertEqual(run.call_args.kwargs["env"]["LD_LIBRARY_PATH"], "/host")

    def test_macos_videotoolbox_forbids_software_fallback(self):
        with patch.object(sys, "platform", "darwin"):
            apple, = candidates("ffmpeg")
        self.assertEqual(apple.encoder_options("libx265"), ["-c:v", "hevc_videotoolbox", "-allow_sw", "0"])
        self.assertEqual(apple.upload, ",format=nv12")

    def test_failed_or_slow_codec_does_not_hide_working_codec(self):
        card = Device("slot", "GPU", "vaapi", "/dev/dri/renderD128")
        results = [TimeoutExpired("ffmpeg", 6), CompletedProcess([], 0),
                   CompletedProcess([], 1, stderr="No AV1 support\nConversion failed!")]
        with patch("video_compressor.devices._run", side_effect=results) as run:
            device = probe_device("ffmpeg", card)
        self.assertEqual(device.codecs, ("libx265",))
        self.assertIn("timed out", device.failures[0])
        self.assertIn("No AV1 support", device.failures[1])
        self.assertIn("empty_output_stream", run.call_args.args[0])

    def test_cancellation_prevents_further_processes(self):
        stop = Event()
        stop.set()
        with (patch.object(sys, "platform", "win32"), patch("video_compressor.devices._run") as run):
            self.assertFalse(list(candidates("ffmpeg", stop)))
            run.assert_not_called()
