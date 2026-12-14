"""HTTP -> subprocess fixture -> real MP4 -> saved project; no GPU/model used."""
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
from test_wangp_bridge import FAKE_CLI


class GenerationHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tools = core.find_tools()
        if not tools.get("ffmpeg") or not tools.get("ffprobe"):
            raise unittest.SkipTest("Requires FFmpeg and ffprobe")
        cls.temp = tempfile.TemporaryDirectory(prefix="studio_generation_http_")
        cls.root = Path(cls.temp.name)
        cls.fixture = cls.root / "fixture.mp4"
        subprocess.run([tools["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "color=c=teal:s=832x480:r=16", "-frames:v", "17",
                        "-an", "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", str(cls.fixture)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        cls.original = cls.fixture.read_bytes()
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
            worker.join(timeout=8)
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(timeout=3)
        studio.PROJECTS_ROOT = cls.previous_root
        studio.HEALTH_CACHE = None
        cls.temp.cleanup()

    def setUp(self):
        self.install = Path(tempfile.mkdtemp(prefix="WanGP fixture ", dir=self.root))
        (self.install / "wgp.py").write_text(FAKE_CLI, encoding="utf-8")
        (self.install / "mode.txt").write_text("success", encoding="utf-8")
        shutil.copyfile(self.fixture, self.install / "fixture.mp4")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.wan_port = sock.getsockname()[1]
        config = {"wangp_dir": str(self.install), "wangp_python": sys.executable, "wangp_port": self.wan_port}
        patcher = mock.patch.object(studio, "load_config", return_value=config)
        patcher.start()
        self.addCleanup(patcher.stop)
        studio.HEALTH_CACHE = None

    def request(self, method, path, payload=None, authorized=True, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = {"Connection": "close"}
        if authorized:
            hdrs["X-Studio-Token"] = studio.SESSION_TOKEN
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        hdrs.update(headers or {})
        connection.request(method, path, body=payload, headers=hdrs)
        response = connection.getresponse()
        status, response_headers, body = response.status, dict(response.getheaders()), response.read()
        connection.close()
        if "application/json" in response_headers.get("Content-Type", ""):
            body = json.loads(body)
        return status, response_headers, body

    def create(self, mode="ai", prompt="A yellow truck drives forward.\n\nA small dust cloud follows."):
        status, _, result = self.request("POST", "/api/projects", {"mode": mode, "title": "Uji AI lokal", "prompt": prompt})
        self.assertEqual(status, 201, result)
        return result["project"]

    def start(self, pid):
        status, _, result = self.request("POST", f"/api/projects/{pid}/generate", {})
        self.assertEqual(status, 202, result)
        self.assertEqual(result["job"]["type"], "generation")
        self.assertIsNone(result["job"]["progress"])
        return result["job"]["id"]

    def wait_job(self, job_id):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status, _, result = self.request("GET", f"/api/jobs/{job_id}")
            self.assertEqual(status, 200)
            job = result["job"]
            if job["state"] in {"done", "error", "cancelled"}:
                return job
            time.sleep(0.05)
        self.fail("Job did not finish: " + repr(job))

    def generate(self, pid):
        job = self.wait_job(self.start(pid))
        self.assertEqual(job["state"], "done", job)
        return job

    def test_native_mp4_prompt_settings_persist_and_optional_assembly(self):
        p = self.create()
        pid = p["id"]
        self.assertEqual(p["duration_seconds"], 17 / 16)
        self.assertEqual(len(p["shots"]), 1)
        self.assertEqual(p["shots"][0]["caption"], "")
        self.assertEqual(self.request("POST", f"/api/projects/{pid}/generate", {}, authorized=False)[0], 403)
        self.assertEqual(self.request("POST", f"/api/projects/{pid}/generate", {"steps": 90})[0], 400)
        job = self.generate(pid)
        self.assertTrue(job["result"]["native_generation"])
        self.assertIsNone(job["subtitles_url"])
        status, _, native = self.request("GET", job["output_url"])
        self.assertEqual(status, 200)
        self.assertEqual(native, self.original, "Native output must not be re-encoded or stretched")
        status, _, p = self.request("GET", f"/api/projects/{pid}")
        p = p["project"]
        self.assertEqual(p, job["result"]["project"])
        self.assertEqual(len(p["assets"]), 1)
        aid = p["assets"][0]["id"]
        self.assertEqual(p["shots"][0]["asset_id"], aid)
        self.assertAlmostEqual(p["duration_seconds"], 17 / 16, places=3)
        self.assertEqual(self.request("GET", f"/api/projects/{pid}/assets/{aid}")[2], self.original)
        status, _, settings = self.request("GET", job["settings_url"])
        self.assertEqual(status, 200)
        self.assertEqual(settings["prompt"], "A yellow truck drives forward. A small dust cloud follows.")
        self.assertEqual(settings["model_type"], "t2v_1.3B")
        self.assertIn(b"EXIT 0", self.request("GET", job["log_url"])[2])
        self.assertEqual(self.request("GET", f"/api/projects/{pid}/generation/{job['id']}/wgp.py")[0], 400)
        status, headers, partial = self.request("GET", job["output_url"], headers={"Range": "bytes=0-63"})
        self.assertEqual((status, partial), (206, self.original[:64]))
        p["shots"][0]["caption"] = "Uji subtitle lokal"
        self.assertEqual(self.request("PUT", f"/api/projects/{pid}", {"shots": p["shots"]})[0], 200)
        status, _, assembly = self.request("POST", f"/api/projects/{pid}/render", {})
        self.assertEqual(status, 202, assembly)
        assembly = self.wait_job(assembly["job"]["id"])
        self.assertEqual(assembly["state"], "done", assembly)
        self.assertEqual((assembly["result"]["width"], assembly["result"]["height"], assembly["result"]["fps"]), (854, 480, 16))
        self.assertAlmostEqual(assembly["result"]["duration_seconds"], 17 / 16, places=3)
        self.assertIn(b"Uji subtitle lokal", self.request("GET", assembly["subtitles_url"])[2])
        self.assertEqual(self.request("GET", job["output_url"])[2], self.original)

    def test_manual_selection_and_prior_assets_survive_regeneration(self):
        pid = self.create()["id"]
        first = self.generate(pid)
        p = first["result"]["project"]
        status, _, uploaded = self.request("POST", f"/api/projects/{pid}/assets?name=manual.mp4", self.original,
                                          headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 201)
        selected = uploaded["asset"]["id"]
        p["shots"][0].update(asset_id=selected, duration=2, caption="Pilihan manual")
        self.assertEqual(self.request("PUT", f"/api/projects/{pid}", {"shots": p["shots"]})[0], 200)
        second = self.generate(pid)
        current = second["result"]["project"]
        self.assertEqual(current["shots"], p["shots"])
        self.assertEqual(current["duration_seconds"], 2)
        self.assertEqual(len(current["assets"]), 3)
        self.assertTrue(second["warnings"])
        self.assertEqual(self.request("GET", first["output_url"])[2], self.original)
        for asset in current["assets"]:
            self.assertEqual(self.request("GET", f"/api/projects/{pid}/assets/{asset['id']}")[2], self.original)

    def test_subprocess_failure_preserves_previous_project_and_log(self):
        pid = self.create()["id"]
        successful = self.generate(pid)
        before = copy.deepcopy(successful["result"]["project"])
        (self.install / "mode.txt").write_text("error")
        failed = self.wait_job(self.start(pid))
        self.assertEqual(failed["state"], "error")
        self.assertIsNone(failed["output_url"])
        self.assertIn("missing local model", failed["error"])
        current = self.request("GET", f"/api/projects/{pid}")[2]["project"]
        self.assertEqual(current, before)
        self.assertIn(b"offline mode prevented download", self.request("GET", failed["log_url"])[2])
        self.assertEqual(self.request("GET", successful["output_url"])[2], self.original)

    def test_running_generation_locks_edits_and_cancel_does_not_import(self):
        pid = self.create()["id"]
        other = self.create()["id"]
        (self.install / "mode.txt").write_text("cancel")
        job_id = self.start(pid)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.request("GET", f"/api/jobs/{job_id}")[2]["job"]
            if "child started" in job["log"]:
                break
            time.sleep(0.05)
        self.assertIn("child started", job["log"])
        self.assertEqual(self.request("PUT", f"/api/projects/{pid}", {"prompt": "changed"})[0], 409)
        self.assertEqual(self.request("POST", f"/api/projects/{other}/generate", {})[0], 409)
        status, _, cancelled = self.request("POST", f"/api/jobs/{job_id}/cancel", {})
        self.assertEqual(status, 200)
        self.assertTrue(cancelled["job"]["cancel_requested"])
        job = self.wait_job(job_id)
        self.assertEqual(job["state"], "cancelled", job)
        current = self.request("GET", f"/api/projects/{pid}")[2]["project"]
        self.assertFalse(current["assets"])
        self.assertIsNone(current["last_render"])
        self.assertFalse(list((studio.project_dir(pid) / "assets").glob("*.mp4")))

    def test_fresh_health_detects_busy_port_and_incompatible_requests(self):
        healthy = self.request("GET", "/api/health?refresh=1")[2]
        self.assertTrue(healthy["capabilities"]["wan_connected"])
        self.assertFalse(healthy["capabilities"]["tts_connected"])
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", self.wan_port))
            listener.listen(8)
            busy = self.request("GET", "/api/health?refresh=1")[2]
            self.assertTrue(busy["wangp"]["web_ui_running"])
            self.assertFalse(busy["capabilities"]["wan_connected"])
            pid = self.create()["id"]
            status, _, result = self.request("POST", f"/api/projects/{pid}/generate", {})
            self.assertEqual(status, 409)
            self.assertIn("Ctrl+C", result["error"])
            self.assertGreater(listener.fileno(), -1)
        self.assertTrue(self.request("GET", "/api/health?refresh=1")[2]["wangp"]["ready"])
        empty = self.create(prompt="")["id"]
        self.assertEqual(self.request("POST", f"/api/projects/{empty}/generate", {})[0], 400)
        manual = self.create(mode="assembly")["id"]
        self.assertEqual(self.request("POST", f"/api/projects/{manual}/generate", {})[0], 400)


if __name__ == "__main__":
    unittest.main()
