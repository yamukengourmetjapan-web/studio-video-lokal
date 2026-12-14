"""Real localhost HTTP + FFmpeg integration, using temporary project data."""
import copy
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

import studio


class HTTPIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="studio_http_")
        cls.previous_root = studio.PROJECTS_ROOT
        studio.PROJECTS_ROOT = Path(cls.temp.name) / "projects"
        studio.PROJECTS_ROOT.mkdir()
        cls.server = studio.ThreadingHTTPServer(("127.0.0.1", 0), studio.Handler)
        cls.port = cls.server.server_address[1]
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        for event in studio.CANCEL_EVENTS.values():
            event.set()
        for worker in studio.JOB_THREADS.values():
            worker.join(timeout=5)
        cls.server.shutdown()
        cls.server.server_close()
        cls.worker.join(timeout=3)
        studio.PROJECTS_ROOT = cls.previous_root
        cls.temp.cleanup()

    def request(self, method, path, payload=None, authorized=True, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = {"Connection": "close"}
        if authorized:
            hdrs["X-Studio-Token"] = studio.SESSION_TOKEN
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if headers:
            hdrs.update(headers)
        connection.request(method, path, body=payload, headers=hdrs)
        response = connection.getresponse()
        status, response_headers, body = response.status, dict(response.getheaders()), response.read()
        connection.close()
        if "application/json" in response_headers.get("Content-Type", ""):
            body = json.loads(body)
        return status, response_headers, body

    def test_project_upload_render_reopen_and_range(self):
        status, _, session = self.request("GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertTrue(session["token"])
        self.assertEqual(self.request("POST", "/api/projects", {}, authorized=False)[0], 403)
        self.assertEqual(self.request("POST", "/api/projects", {}, headers={"Origin": "https://example.invalid"})[0], 403)
        status, _, data = self.request("POST", "/api/projects", {
            "title": "Uji nyata melalui HTTP", "prompt": "Uji aset dan subtitle.",
            "duration_seconds": 3, "aspect": "9:16"})
        self.assertEqual(status, 201)
        project = data["project"]
        pid = project["id"]
        self.assertEqual(self.request("POST", f"/api/projects/{pid}/render", {})[0], 400)
        from demo import write_png
        source = Path(self.temp.name) / "original.png"
        write_png(source, 0, 160, 90)
        original = source.read_bytes()
        status, _, uploaded = self.request("POST", f"/api/projects/{pid}/assets?name=visual%20uji.png",
                                          original, headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 201)
        aid = uploaded["asset"]["id"]
        project = uploaded["project"]
        for index, shot in enumerate(project["shots"]):
            shot["asset_id"] = aid
            shot["caption"] = f"Uji shot {index+1}"
        status, _, data = self.request("PUT", f"/api/projects/{pid}", {"shots": project["shots"], "aspect": "9:16"})
        self.assertEqual(status, 200)
        self.assertEqual(data["project"]["duration_seconds"], 3)
        status, _, started = self.request("POST", f"/api/projects/{pid}/render", {})
        self.assertEqual(status, 202)
        job_id = started["job"]["id"]
        deadline = time.monotonic() + 60
        job = None
        while time.monotonic() < deadline:
            status, _, response = self.request("GET", f"/api/jobs/{job_id}")
            self.assertEqual(status, 200)
            job = response["job"]
            if job["state"] in {"done", "error", "cancelled"}:
                break
            time.sleep(0.1)
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["progress"], 100)
        status, headers, video = self.request("GET", job["output_url"])
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "video/mp4")
        self.assertGreater(len(video), 1000)
        status, headers, part = self.request("GET", job["output_url"], headers={"Range": "bytes=0-63"})
        self.assertEqual(status, 206)
        self.assertEqual(part, video[:64])
        status, _, srt = self.request("GET", job["subtitles_url"])
        self.assertEqual(status, 200)
        self.assertIn(b"Uji shot 1", srt)
        status, _, reopened = self.request("GET", f"/api/projects/{pid}")
        self.assertEqual(status, 200)
        self.assertEqual(reopened["project"]["last_render"]["output_url"], job["output_url"])
        self.assertEqual(self.request("GET", f"/api/projects/{pid}/assets/{aid}")[2], original)
        self.assertEqual(self.request("GET", "/api/projects/../../config.json")[0], 400)
        self.assertEqual(self.request("GET", f"/api/projects/{pid}/output/../../studio.py")[0], 404)
        self.assertTrue((studio.PROJECTS_ROOT / pid / "project.json").is_file())
        self.assertEqual(job["result"]["width"], 540)
        self.assertEqual(job["result"]["height"], 960)


if __name__ == "__main__":
    unittest.main()

