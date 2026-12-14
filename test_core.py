"""Small integration checks using real FFmpeg, synthetic media, no downloads."""
import copy
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import threading
import unittest
import wave
import zlib

import core


def write_png(path, color=(30, 80, 145), width=160, height=90):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    rows = b"".join(b"\x00" + bytes(color) * width for _ in range(height))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def write_wav(path, seconds):
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\x00\x00" * round(seconds * 16000))


class CoreIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = core.find_tools()
        if not all(cls.tools.values()):
            raise unittest.SkipTest("FFmpeg and ffprobe required")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="studio test '")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "assets").mkdir()
        write_png(self.root / "assets" / "image.png")
        write_wav(self.root / "assets" / "audio.wav", 1.2)
        self.project = {
            "schema_version": 1, "id": "test", "title": "Uji", "prompt": "Uji lokal", "aspect": "16:9",
            "duration_seconds": 2.0, "fps": 24, "render_short_edge": 360,
            "shots": [{"id": "shot_01", "duration": 1.0, "caption": "SUBTITLE TERLIHAT", "asset_id": "img"},
                      {"id": "shot_02", "duration": 1.0, "caption": "Bahasa Indonesia 123", "asset_id": "img"}],
            "assets": [{"id": "img", "kind": "image", "file_name": "image.png", "relative_path": "assets/image.png"},
                       {"id": "audio", "kind": "audio", "file_name": "audio.wav", "relative_path": "assets/audio.wav"}],
            "audio_asset_id": "audio"
        }

    def test_real_render_audio_subtitles_and_cache(self):
        progress = []
        result = core.render_project(self.root, self.project, self.root / "output.mp4",
                                     lambda p, s, m: progress.append(p), threading.Event())
        media = core.probe_media(result["output_path"])
        self.assertTrue(media["has_audio"] and media["has_video"])
        self.assertAlmostEqual(media["duration"], 2, delta=.15)
        self.assertTrue(result["subtitles_burned"])
        self.assertEqual(progress[-1], 100)
        self.assertEqual(progress, sorted(progress))
        self.assertIn("Bahasa Indonesia", Path(result["subtitle_path"]).read_text())
        # On a dark solid image, bright pixels in the lower half demonstrate that
        # captions were really burned into the frames, not merely saved as SRT.
        frame = subprocess.run([self.tools["ffmpeg"], "-v", "error", "-i", result["output_path"],
                                "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                               capture_output=True, check=True).stdout
        lower = frame[len(frame) // 2:]
        self.assertGreater(sum(1 for i in range(0, len(lower) - 2, 3)
                               if min(lower[i:i+3]) > 200), 30)
        second = core.render_project(self.root, self.project, self.root / "output.mp4",
                                     lambda *args: None, threading.Event())
        self.assertEqual(second["cached_shots"], 2)
        self.assertTrue(Path(second["manifest_path"]).is_file())
        self.assertEqual(json.loads(Path(second["manifest_path"]).read_text())["project"]["id"], "test")

    def test_reject_missing_visual_traversal_and_long_audio(self):
        invalid = copy.deepcopy(self.project)
        invalid["shots"][0]["asset_id"] = None
        with self.assertRaisesRegex(ValueError, "belum memiliki"):
            core.validate_project(invalid)
        invalid = copy.deepcopy(self.project)
        invalid["assets"][0]["relative_path"] = "assets/../../outside.png"
        with self.assertRaisesRegex(ValueError, "folder assets"):
            core.validate_project(invalid)
        write_wav(self.root / "assets" / "audio.wav", 3)
        with self.assertRaisesRegex(core.RenderError, "lebih panjang"):
            core.render_project(self.root, self.project, self.root / "output.mp4",
                                lambda *args: None, threading.Event())
        self.assertFalse((self.root / "output.mp4").exists())

    def test_cancel_preserves_existing_output(self):
        self.project["duration_seconds"] = 12
        self.project["shots"][0]["duration"] = 6
        self.project["shots"][1]["duration"] = 6
        output = self.root / "output.mp4"
        output.write_bytes(b"previous-result")
        event = threading.Event()
        def cancel_when_encoding(percent, stage, message):
            if stage == "shot_1":
                event.set()
        with self.assertRaises(core.RenderCancelled):
            core.render_project(self.root, self.project, output, cancel_when_encoding, event)
        self.assertEqual(output.read_bytes(), b"previous-result")
        self.assertEqual(list(self.root.glob("*.part-*.mp4")), [])

    def test_video_loop_portrait_and_explicit_source_audio_warning(self):
        source = self.root / "assets" / "short_clip.mp4"
        subprocess.run([self.tools["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000",
                        "-t", "0.75", "-c:v", "libx264", "-threads", "2", "-c:a", "aac", str(source)],
                       check=True, capture_output=True)
        self.project["assets"].append({"id": "vid", "kind": "video", "file_name": source.name,
                                       "relative_path": "assets/" + source.name})
        self.project["shots"][0]["asset_id"] = "vid"
        self.project["aspect"] = "9:16"
        self.project["audio_asset_id"] = None
        result = core.render_project(self.root, self.project, self.root / "portrait.mp4",
                                     lambda *args: None, threading.Event())
        self.assertEqual((result["width"], result["height"]), (360, 640))
        self.assertFalse(core.probe_media(result["output_path"])["has_audio"])
        self.assertTrue(any("Audio asli" in w for w in result["warnings"]))
        self.assertAlmostEqual(result["duration_seconds"], 2.0, delta=.1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
