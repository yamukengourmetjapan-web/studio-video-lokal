"""Real HTTP/FFmpeg + executable WanGP/PowerShell stand-ins, no Windows/GPU."""
import copy
import http.client
import json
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
import studio
import voiceover
from test_voiceover import FAKE_PS
from test_wangp_bridge import FAKE_CLI


class Stage3HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tools = core.find_tools()
        if not all(tools.get(name) for name in ("ffmpeg", "ffprobe")):
            raise unittest.SkipTest("FFmpeg and ffprobe required")
        cls.temp = tempfile.TemporaryDirectory(prefix="studio_stage3_http_")
        cls.root = Path(cls.temp.name)
        cls.fixture = cls.root / "49frames.mp4"
        subprocess.run([tools["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "color=c=teal:s=832x480:r=16", "-frames:v", "49",
                        "-an", "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", str(cls.fixture)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        cls.previous_root = studio.PROJECTS_ROOT
        studio.PROJECTS_ROOT = cls.root / "projects"
        studio.PROJECTS_ROOT.mkdir()
        cls.server = studio.ThreadingHTTPServer(("127.0.0.1", 0), studio.Handler)
        cls.port = cls.server.server_address[1]
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls):
        for event in studio.CANCEL_EVENTS.values():
            event.set()
        for worker in studio.JOB_THREADS.values():
            worker.join(timeout=10)
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(timeout=3)
        studio.PROJECTS_ROOT = cls.previous_root
        studio.HEALTH_CACHE = None
        cls.temp.cleanup()

    def setUp(self):
        self.install = Path(tempfile.mkdtemp(prefix="WanGP fixture ", dir=self.root))
        code = FAKE_CLI.replace('if mode == "error":',
                                'if mode == "error" or (mode == "error_after_first" and out.parent.name == "clip_02"):')
        (self.install / "wgp.py").write_text(code, encoding="utf-8")
        (self.install / "mode.txt").write_text("success")
        shutil.copyfile(self.fixture, self.install / "fixture.mp4")
        self.voice_dir = Path(tempfile.mkdtemp(prefix="Voice fixture ", dir=self.root))
        self.voice_script = self.voice_dir / "fake_powershell.py"
        self.voice_script.write_text(FAKE_PS, encoding="utf-8")
        (self.voice_dir / "mode.txt").write_text("success")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.wan_port = sock.getsockname()[1]
        config = {"wangp_dir": str(self.install), "wangp_python": sys.executable, "wangp_port": self.wan_port}
        patches = [mock.patch.object(studio, "load_config", return_value=config),
                   mock.patch.object(voiceover, "_platform_supported", return_value=True),
                   mock.patch.object(voiceover, "_command", side_effect=lambda config, request, response: [
                       sys.executable, str(self.voice_script), "-RequestPath", str(request), "-ResponsePath", str(response)])]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        studio.HEALTH_CACHE = None

    def request(self, method, path, payload=None, authorized=True, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=40)
        hdrs = {"Connection": "close"}
        if authorized:
            hdrs["X-Studio-Token"] = studio.SESSION_TOKEN
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        hdrs.update(headers or {})
        conn.request(method, path, body=payload, headers=hdrs)
        response = conn.getresponse()
        status, response_headers, data = response.status, dict(response.getheaders()), response.read()
        conn.close()
        if "application/json" in response_headers.get("Content-Type", ""):
            data = json.loads(data)
        return status, response_headers, data

    def create(self, **changes):
        body = {"title": "Uji Tahap 3", "mode": "ai", "prompt": "A yellow truck drives along a mining road.",
                "generation_settings": {"frames": 49, "steps": 20}, "target_duration_seconds": 10,
                "scene_prompts": [], "voiceover": {"enabled": True, "voice_id": ""},
                "narration_text": "Jalan angkut tertata. Truk melaju perlahan."}
        body.update(changes)
        status, _, result = self.request("POST", "/api/projects", body)
        self.assertEqual(status, 201, result)
        return result["project"]

    def start(self, pid, action):
        status, _, result = self.request("POST", f"/api/projects/{pid}/{action}", {})
        self.assertEqual(status, 202, result)
        self.assertIsNone(result["job"]["progress"])
        return result["job"]["id"]

    def wait_job(self, job_id):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            status, _, result = self.request("GET", f"/api/jobs/{job_id}")
            self.assertEqual(status, 200)
            if result["job"]["state"] in {"done", "error", "cancelled"}:
                return result["job"]
            time.sleep(0.05)
        self.fail("Job did not finish: " + repr(result))

    def run_job(self, pid, action):
        result = self.wait_job(self.start(pid, action))
        self.assertEqual(result["state"], "done", result)
        return result

    def calls(self, path):
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_complete_video_measured_captions_cache_and_manual_caption_override(self):
        p = self.create(prompt="", scene_prompts=["Wide view of a mining road.", "A yellow truck moves slowly."])
        pid = p["id"]
        status, _, health = self.request("GET", "/api/health?refresh=1")
        self.assertEqual(status, 200)
        self.assertTrue(health["capabilities"]["tts_connected"])
        self.assertTrue(health["voice"]["offline"])
        self.assertEqual(self.request("POST", f"/api/projects/{pid}/produce", {}, authorized=False)[0], 403)
        first = self.run_job(pid, "produce")
        result, p = first["result"], first["result"]["project"]
        self.assertEqual((result["width"], result["height"], result["fps"], result["duration_seconds"]), (854, 480, 16, 10))
        self.assertTrue(result["has_audio"])
        self.assertEqual(result["subtitle_timing"], "measured_phrases")
        self.assertEqual((result["generation_count"], result["clip_count"]), (4, 4))
        self.assertTrue(p["last_render"]["production"])
        self.assertTrue(p["last_render"]["has_audio"])
        self.assertEqual(len(p["assets"]), 5)
        self.assertEqual(len({s["asset_id"] for s in p["shots"]}), 4)
        self.assertEqual([s["duration"] for s in p["shots"]], [2.5] * 4)
        self.assertTrue(all(a["duration_seconds"] == 49 / 16 for a in p["assets"] if a["kind"] == "video"))
        self.assertEqual(p["narration_cues_asset_id"], p["audio_asset_id"])
        srt = self.request("GET", first["subtitles_url"])[2]
        self.assertIn(b"00:00:00,000 --> 00:00:00,500", srt)
        self.assertIn(b"00:00:00,650 --> 00:00:01,650", srt)
        self.assertIn(b"Jalan angkut tertata.", srt)
        self.assertEqual(self.request("GET", p["last_voiceover"]["audio_url"] + "?download=1")[1]["Content-Disposition"].split(";")[0], "attachment")
        original_calls = len(self.calls(self.install / "calls.jsonl"))
        original_voices = len([c for c in self.calls(self.voice_dir / "calls.jsonl") if c["mode"] == "synthesize"])
        second = self.run_job(pid, "produce")
        self.assertEqual(second["result"]["cache_hits"], 4)
        self.assertEqual(second["result"]["generation_count"], 0)
        self.assertTrue(second["result"]["voiceover_cache_hit"])
        self.assertEqual(len(self.calls(self.install / "calls.jsonl")), original_calls)
        self.assertEqual(len([c for c in self.calls(self.voice_dir / "calls.jsonl") if c["mode"] == "synthesize"]), original_voices)
        p = second["result"]["project"]
        p["shots"][0]["caption"] = "Judul manual"
        self.assertEqual(self.request("PUT", f"/api/projects/{pid}", {"shots": p["shots"]})[0], 200)
        status, _, job = self.request("POST", f"/api/projects/{pid}/render", {})
        self.assertEqual(status, 202)
        rendered = self.wait_job(job["job"]["id"])
        self.assertEqual(rendered["state"], "done", rendered)
        self.assertEqual(rendered["result"]["subtitle_timing"], "shots")
        manual_srt = self.request("GET", rendered["subtitles_url"])[2]
        self.assertIn(b"Judul manual", manual_srt)
        self.assertNotIn(b"Jalan angkut tertata.", manual_srt)
        status, _, cleared = self.request("PUT", f"/api/projects/{pid}", {"audio_asset_id": None})
        self.assertEqual(status, 200)
        self.assertNotIn("narration_cues", cleared["project"])

    def test_voice_only_works_while_wangp_open_and_preserves_native_video(self):
        p = self.create()
        pid = p["id"]
        native = self.run_job(pid, "generate")
        before = copy.deepcopy(native["result"]["project"]["last_render"])
        self.assertEqual(before["duration_seconds"], 49 / 16)
        with socket.socket() as server:
            server.bind(("127.0.0.1", self.wan_port))
            server.listen(8)
            speech = self.run_job(pid, "voiceover")
            self.assertGreater(server.fileno(), -1)
        self.assertIsNone(speech["output_url"])
        self.assertEqual(speech["result"]["project"]["last_render"], before)
        self.assertEqual(speech["result"]["project"]["last_voiceover"]["text"], p["narration_text"])
        status, _, wav = self.request("GET", speech["audio_url"])
        self.assertEqual(status, 200)
        self.assertEqual(wav[:4], b"RIFF")
        self.assertIn(b"RESULT", self.request("GET", speech["log_url"])[2])
        self.assertEqual(self.request("GET", native["output_url"])[2], self.fixture.read_bytes())
        complete = self.run_job(pid, "produce")
        self.assertTrue(complete["result"]["voiceover_cache_hit"], "Previously reviewed voiceover should be reused")
        self.assertEqual(complete["result"]["cache_hits"], 1, "The matching tested clip should become the first production clip")
        self.assertEqual(complete["result"]["generation_count"], 3)

    def test_failed_second_clip_keeps_first_and_retry_resumes(self):
        p = self.create()
        pid = p["id"]
        (self.install / "mode.txt").write_text("error_after_first")
        failed = self.wait_job(self.start(pid, "produce"))
        self.assertEqual(failed["state"], "error", failed)
        partial = self.request("GET", f"/api/projects/{pid}")[2]["project"]
        self.assertEqual(partial, failed["result"]["project"])
        self.assertIsNone(partial["last_render"])
        self.assertEqual(partial["shots"], p["shots"])
        self.assertEqual(len(partial["assets"]), 2)
        saved_clip = next(a for a in partial["assets"] if a["kind"] == "video")
        self.assertIn(b"missing local model", self.request("GET", failed["log_url"])[2])
        (self.install / "mode.txt").write_text("success")
        complete = self.run_job(pid, "produce")
        self.assertEqual((complete["result"]["cache_hits"], complete["result"]["generation_count"]), (1, 3))
        self.assertTrue(complete["result"]["voiceover_cache_hit"])
        self.assertEqual(complete["result"]["project"]["shots"][0]["asset_id"], saved_clip["id"])
        self.assertEqual(len(complete["result"]["project"]["assets"]), 5)

    def test_cancel_voice_locks_other_jobs_and_preserves_project(self):
        p = self.create(mode="assembly")
        pid = p["id"]
        (self.voice_dir / "mode.txt").write_text("cancel")
        job_id = self.start(pid, "voiceover")
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            job = self.request("GET", f"/api/jobs/{job_id}")[2]["job"]
            if "child started" in job["log"]:
                break
            time.sleep(0.05)
        self.assertIn("child started", job["log"])
        self.assertEqual(self.request("PUT", f"/api/projects/{pid}", {"title": "changed"})[0], 409)
        other = self.create()["id"]
        self.assertEqual(self.request("POST", f"/api/projects/{other}/generate", {})[0], 409)
        self.assertEqual(self.request("POST", f"/api/jobs/{job_id}/cancel", {})[0], 200)
        job = self.wait_job(job_id)
        self.assertEqual(job["state"], "cancelled", job)
        self.assertEqual(job["result"]["project"], p)
        self.assertFalse(list((studio.project_dir(pid) / "assets").iterdir()))

    def test_invalid_options_missing_voice_and_manual_timeline_fail_before_generation(self):
        p = self.create()
        pid = p["id"]
        bad = [{"generation_settings": {"frames": 33}}, {"generation_settings": {"steps": True}},
               {"generation_settings": {"frames": 49, "unknown": "x"}}, {"target_duration_seconds": 10.5},
               {"voiceover": {"enabled": "yes"}}, {"scene_prompts": [""]}, {"narration_text": "x" * 1201}]
        for payload in bad:
            self.assertEqual(self.request("PUT", f"/api/projects/{pid}", payload)[0], 400, payload)
        self.assertEqual(self.request("GET", f"/api/projects/{pid}")[2]["project"], p)
        (self.voice_dir / "mode.txt").write_text("missing")
        status, _, failure = self.request("POST", f"/api/projects/{pid}/produce", {})
        self.assertEqual(status, 409)
        self.assertIn("Andika", failure["error"])
        self.assertFalse(self.calls(self.install / "calls.jsonl"))
        (self.voice_dir / "mode.txt").write_text("success")
        status, _, uploaded = self.request("POST", f"/api/projects/{pid}/assets?name=chosen.mp4", self.fixture.read_bytes(),
                                          headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 201)
        status, _, rejected = self.request("POST", f"/api/projects/{pid}/produce", {})
        self.assertEqual(status, 400)
        self.assertIn("manual", rejected["error"])
        self.assertFalse(self.calls(self.install / "calls.jsonl"))


if __name__ == "__main__":
    unittest.main()
