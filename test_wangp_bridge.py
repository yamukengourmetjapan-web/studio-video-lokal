"""Executable CLI-fixture tests, not a claim that WanGP/GPU ran on Windows."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import core
import wangp_bridge as bridge


FAKE_CLI = r'''
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

p = argparse.ArgumentParser()
p.add_argument("--process", required=True)
p.add_argument("--output-dir", required=True)
p.add_argument("--dry-run", action="store_true")
p.add_argument("--offline", action="store_true")
p.add_argument("--profile", required=True)
p.add_argument("--attention", required=True)
a = p.parse_args()
root = Path.cwd()
settings = json.loads(Path(a.process).read_text(encoding="utf-8"))
assert a.offline and a.profile == "5" and a.attention == "sdpa"
assert os.environ.get("HF_HUB_OFFLINE") == "1"
assert os.environ.get("TRANSFORMERS_OFFLINE") == "1"
assert settings["model_type"] == "t2v_1.3B"
assert settings["video_length"] in (17, 49, 81) and settings["num_inference_steps"] in (10, 20, 30)
assert settings["repeat_generation"] == 1 and "\n" not in settings["prompt"]
assert not settings["prompt_enhancer"] and not settings["activated_loras"]
with (root / "calls.jsonl").open("a", encoding="utf-8") as f:
    f.write(json.dumps({"dry_run": a.dry_run, "settings": settings,
                        "offline": a.offline, "cwd": str(root)}) + "\n")
mode = (root / "mode.txt").read_text().strip()
out = Path(a.output_dir)
out.mkdir(parents=True, exist_ok=True)
if a.dry_run:
    print("Dry-run validation accepted", flush=True)
    if mode == "dry_error":
        print("TEST: dry-run configuration error", flush=True)
        sys.exit(1)
    if mode == "dry_output":
        shutil.copyfile(root / "fixture.mp4", out / "unexpected.mp4")
    sys.exit(0)
print("Starting fixture generation", flush=True)
if mode == "error":
    print("TEST: missing local model; offline mode prevented download", flush=True)
    sys.exit(1)
if mode in ("cancel", "timeout"):
    marker = root / "child_should_not_finish.txt"
    child_code = "import time; from pathlib import Path; time.sleep(2.5); Path(" + repr(str(marker)) + ").write_text('wrong')"
    subprocess.Popen([sys.executable, "-c", child_code])
    print("child started", flush=True)
    time.sleep(60)
if mode == "symlink":
    (out / "escaped.mp4").symlink_to(root / "fixture.mp4")
elif mode == "none":
    print("No output fixture", flush=True)
else:
    shutil.copyfile(root / "fixture.mp4", out / "generated.mp4")
    if mode == "two":
        shutil.copyfile(root / "fixture.mp4", out / "extra.mp4")
print("Fixture video saved", flush=True)
'''


class WanGPBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tools = core.find_tools()
        if not tools.get("ffmpeg") or not tools.get("ffprobe"):
            raise unittest.SkipTest("Fixture video verification requires FFmpeg and ffprobe")
        cls.shared = tempfile.TemporaryDirectory(prefix="studio_wangp_fixture_")
        cls.tools = tools
        cls.fixtures = {}
        for frames in (17, 49, 81):
            fixture = Path(cls.shared.name) / f"fixture_{frames}.mp4"
            subprocess.run([tools["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", "color=c=teal:s=832x480:r=16",
                            "-frames:v", str(frames), "-an", "-c:v", "libx264", "-threads", "1",
                            "-pix_fmt", "yuv420p", str(fixture)], check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            cls.fixtures[frames] = fixture
        cls.fixture = cls.fixtures[17]

    @classmethod
    def tearDownClass(cls):
        cls.shared.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="studio_wangp_test_")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.install = self.base / "WanGP with spaces"
        self.install.mkdir()
        (self.install / "wgp.py").write_text(FAKE_CLI, encoding="utf-8")
        (self.install / "mode.txt").write_text("success", encoding="utf-8")
        shutil.copyfile(self.fixture, self.install / "fixture.mp4")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.config = {"wangp_dir": str(self.install), "wangp_python": sys.executable,
                       "wangp_port": port}
        self.messages = []

    def run_fixture(self, *, event=None, progress=None, mode="success", options=None):
        (self.install / "mode.txt").write_text(mode, encoding="utf-8")
        return bridge.run_generation(self.config, "A truck rolls forward.\n\nA small dust cloud.",
                                     self.base / "job", progress or (lambda *args: self.messages.append(args)),
                                     event or threading.Event(), options=options)

    def calls(self):
        path = self.install / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_dry_run_then_one_native_video_with_offline_settings(self):
        status = bridge.inspect_wangp(self.config)
        self.assertTrue(status["ready"], status)
        self.assertFalse(status["runtime_verified"])
        result = self.run_fixture()
        self.assertEqual((result["width"], result["height"], result["frames"]), (832, 480, 17))
        self.assertAlmostEqual(result["duration_seconds"], 17 / 16, places=3)
        self.assertEqual(result["fps"], 16)
        self.assertFalse(result["has_audio"])
        calls = self.calls()
        self.assertEqual([c["dry_run"] for c in calls], [True, False])
        settings = json.loads(Path(result["settings_path"]).read_text())
        original = json.loads(bridge.PRESET_PATH.read_text())
        original["prompt"] = "A truck rolls forward. A small dust cloud."
        self.assertEqual(settings, original)
        self.assertEqual(settings["settings_version"], 2.83)
        self.assertTrue(Path(result["output_path"]).is_relative_to(self.base / "job" / "output"))
        log = Path(result["log_path"]).read_text()
        self.assertIn("Dry-run validation accepted", log)
        self.assertIn("Fixture video saved", log)
        self.assertIn("--offline", log)
        self.assertEqual(self.messages[0][0], "persiapan")

    def test_unsupported_cli_is_read_only_and_never_started(self):
        script = (self.install / "wgp.py").read_text().replace('p.add_argument("--offline", action="store_true")', '')
        (self.install / "wgp.py").write_text(script)
        status = bridge.inspect_wangp(self.config)
        self.assertFalse(status["ready"])
        self.assertIn("--offline", status["missing_flags"])
        with self.assertRaises(bridge.GenerationError):
            self.run_fixture()
        self.assertFalse(self.calls())

    def test_longer_clips_pass_selected_settings_and_preserve_source_preset(self):
        source_before = bridge.PRESET_PATH.read_bytes()
        for frames, steps in ((49, 20), (81, 30)):
            with self.subTest(frames=frames, steps=steps):
                shutil.copyfile(self.fixtures[frames], self.install / "fixture.mp4")
                selected = {"frames": frames, "steps": steps}
                result = self.run_fixture(options=selected)
                self.assertEqual(result["frames"], frames)
                self.assertEqual(result["fps"], 16)
                self.assertAlmostEqual(result["duration_seconds"], frames / 16, places=3)
                self.assertEqual(Path(result["output_path"]).read_bytes(), self.fixtures[frames].read_bytes())
                self.assertEqual(result["preset"]["frames"], frames)
                self.assertEqual(result["preset"]["steps"], steps)
                self.assertEqual(result["preset"]["duration_seconds"], frames / 16)
                settings = json.loads(Path(result["settings_path"]).read_text())
                expected = json.loads(source_before)
                expected.update(prompt="A truck rolls forward. A small dust cloud.",
                                video_length=frames, num_inference_steps=steps)
                self.assertEqual(settings, expected)
                self.assertEqual([c["dry_run"] for c in self.calls()], [True, False])
                self.assertEqual(bridge.PRESET_PATH.read_bytes(), source_before)
                self.assertEqual(selected, {"frames": frames, "steps": steps})
                shutil.rmtree(self.base / "job")
                (self.install / "calls.jsonl").unlink()

    def test_invalid_options_do_not_create_job_or_launch_process(self):
        invalid = [[], 49, "49", {"seed": 4}, {"frames": True}, {"steps": False},
                   {"frames": 49.0}, {"steps": "20"}, {"frames": 33}, {"steps": 15},
                   {"frames": None}, {"steps": None}]
        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.run_fixture(options=value)
                self.assertFalse((self.base / "job").exists())
                self.assertFalse(self.calls())

    def test_short_result_for_longer_request_is_rejected_and_logged(self):
        with self.assertRaisesRegex(bridge.GenerationError, "17 frame.*49 frame") as raised:
            self.run_fixture(options={"frames": 49, "steps": 20})
        self.assertIn("17 frame", Path(raised.exception.log_path).read_text())
        self.assertTrue(Path(raised.exception.settings_path).is_file())
        self.assertEqual(len(self.calls()), 2)

    def test_reconfigured_dimensions_or_fps_are_rejected(self):
        for resolution, fps, expected in (("640x360", 16, "Ukuran hasil"), ("832x480", 24, "Kecepatan hasil")):
            with self.subTest(resolution=resolution, fps=fps):
                subprocess.run([self.tools["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
                                "-f", "lavfi", "-i", f"color=c=teal:s={resolution}:r={fps}",
                                "-frames:v", "17", "-an", "-c:v", "libx264", "-threads", "1",
                                "-pix_fmt", "yuv420p", str(self.install / "fixture.mp4")], check=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                with self.assertRaisesRegex(bridge.GenerationError, expected):
                    self.run_fixture()
                shutil.rmtree(self.base / "job")

    def test_active_web_port_blocks_second_model_without_killing_server(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", self.config["wangp_port"]))
            server.listen(8)
            status = bridge.inspect_wangp(self.config)
            self.assertTrue(status["installed"])
            self.assertTrue(status["web_ui_running"])
            self.assertFalse(status["ready"])
            with self.assertRaisesRegex(bridge.GenerationError, "Ctrl\\+C"):
                self.run_fixture()
            self.assertGreater(server.fileno(), -1)
        self.assertFalse(self.calls())

    def test_dry_run_failure_does_not_start_generation_and_keeps_log(self):
        with self.assertRaises(bridge.GenerationError) as raised:
            self.run_fixture(mode="dry_error")
        self.assertEqual([c["dry_run"] for c in self.calls()], [True])
        self.assertIn("dry-run configuration error", Path(raised.exception.log_path).read_text())
        self.assertTrue(Path(raised.exception.settings_path).is_file())

    def test_dry_run_that_produces_video_is_not_run_again(self):
        with self.assertRaisesRegex(bridge.GenerationError, "dry-run"):
            self.run_fixture(mode="dry_output")
        self.assertEqual([c["dry_run"] for c in self.calls()], [True])

    def test_generation_failure_is_not_success_and_keeps_diagnostic(self):
        with self.assertRaises(bridge.GenerationError) as raised:
            self.run_fixture(mode="error")
        self.assertIn("missing local model", str(raised.exception))
        self.assertIn("EXIT 1", Path(raised.exception.log_path).read_text())

    def test_ambiguous_or_absent_output_is_rejected(self):
        for mode, count in (("none", 0), ("two", 2)):
            with self.subTest(mode=mode):
                with self.assertRaisesRegex(bridge.GenerationError, f"{count} MP4"):
                    self.run_fixture(mode=mode)
                shutil.rmtree(self.base / "job")

    @unittest.skipIf(os.name == "nt", "Symlink permission varies on Windows; traversal policy is platform independent")
    def test_symlink_output_is_rejected(self):
        with self.assertRaisesRegex(bridge.GenerationError, "tautan"):
            self.run_fixture(mode="symlink")

    def test_cancel_stops_only_started_process_tree(self):
        event = threading.Event()
        def progress(stage, message):
            if message == "child started":
                event.set()
        start = time.monotonic()
        with self.assertRaises(bridge.GenerationCancelled) as raised:
            self.run_fixture(mode="cancel", event=event, progress=progress)
        self.assertLess(time.monotonic() - start, 10)
        self.assertTrue(Path(raised.exception.log_path).exists())
        time.sleep(2.7)
        self.assertFalse((self.install / "child_should_not_finish.txt").exists())

    def test_timeout_stops_generation_and_keeps_log(self):
        with mock.patch.object(bridge, "PROCESS_TIMEOUT_SECONDS", 0.8):
            with self.assertRaisesRegex(bridge.GenerationError, "batas waktu"):
                self.run_fixture(mode="timeout")
        self.assertTrue((self.base / "job" / "generation.log").exists())

    def test_existing_job_directory_and_comment_prompt_are_rejected(self):
        job = self.base / "job"
        job.mkdir()
        marker = job / "keep.txt"
        marker.write_text("keep")
        with self.assertRaisesRegex(bridge.GenerationError, "kosong"):
            self.run_fixture()
        self.assertEqual(marker.read_text(), "keep")
        with self.assertRaisesRegex(bridge.GenerationError, "komentar"):
            bridge.run_generation(self.config, "# ignored by WanGP", self.base / "newjob",
                                  lambda *args: None, threading.Event())
        self.assertFalse(self.calls())


if __name__ == "__main__":
    unittest.main()
