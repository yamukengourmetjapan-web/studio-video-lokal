"""Production orchestration with real FFmpeg media and stand-in AI/speech calls."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock
import wave

import core
import production
import voiceover
import wangp_bridge


def write_audio(path, duration):
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 16000
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * round(duration * rate))


class ProductionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tools = core.find_tools()
        if not tools.get("ffmpeg") or not tools.get("ffprobe"):
            raise unittest.SkipTest("Production tests require FFmpeg and ffprobe")
        cls.shared = tempfile.TemporaryDirectory(prefix="studio_production_fixtures_")
        cls.fixture = Path(cls.shared.name) / "clip.mp4"
        subprocess.run([tools["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "color=c=teal:s=832x480:r=16",
                        "-frames:v", "49", "-an", "-c:v", "libx264", "-threads", "1",
                        "-pix_fmt", "yuv420p", str(cls.fixture)], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)

    @classmethod
    def tearDownClass(cls):
        cls.shared.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="studio_production_test_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "assets").mkdir()
        self.project = {
            "schema_version": 1, "id": "112233aabbcc", "title": "Produksi lokal",
            "mode": "ai", "prompt": "A mining truck drives forward.", "aspect": "16:9",
            "generation_settings": {"frames": 49, "steps": 20}, "target_duration_seconds": 10,
            "scene_prompts": [], "voiceover": {"enabled": False, "voice_id": ""},
            "narration_text": "Jalan tambang. Jaga keselamatan.", "assets": [],
            "shots": [{"id": "shot_01", "asset_id": None, "duration": 49 / 16, "caption": ""}],
            "duration_seconds": 49 / 16, "fps": 16, "render_short_edge": 480,
            "audio_asset_id": None, "last_render": {"job_id": "old_result"},
        }
        self.messages = []
        self.generated = []
        self.spoken = []
        self.voice_duration = 11.2
        self.event = threading.Event()
        self.job_number = 0
        self.fake_status = {"ready": True, "engine": "windows", "offline": True,
                            "voices": [{"id": "id-voice", "name": "Suara Indonesia", "language": "id-ID"}]}
        for target, value in (("inspect_voice", self.fake_status),):
            patcher = mock.patch.object(voiceover, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(voiceover, "run_voiceover", side_effect=self.fake_voice)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(wangp_bridge, "run_generation", side_effect=self.fake_video)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_video(self, config, prompt, work_dir, progress, cancel_event, options=None):
        self.generated.append({"prompt": prompt, "options": copy.deepcopy(options)})
        work_dir.mkdir(parents=True)
        output = work_dir / "native.mp4"
        shutil.copyfile(self.fixture, output)
        progress("generasi", "Fixture clip saved")
        return {"output_path": str(output), "preset": wangp_bridge.preset_info(options)}

    def fake_voice(self, config, text, work_dir, progress, cancel_event, voice_id=""):
        self.spoken.append((text, voice_id))
        output = work_dir / "narration.wav"
        write_audio(output, self.voice_duration)
        cues = [{"start": 0, "end": 4, "text": "Jalan tambang."},
                {"start": 5, "end": self.voice_duration, "text": "Jaga keselamatan."}]
        return {"output_path": str(output), "duration_seconds": self.voice_duration,
                "voice_id": voice_id, "voice_name": "Suara Indonesia", "engine": "windows", "cues": cues}

    def save_asset(self, asset):
        self.project["assets"].append(copy.deepcopy(asset))

    def run_production(self, on_asset=None):
        self.job_number += 1
        return production.produce_video(self.root, copy.deepcopy(self.project), {},
                                        f"{self.job_number:012x}", lambda *args: self.messages.append(args),
                                        self.event, on_asset or self.save_asset)

    def test_plan_allocates_exact_frames_without_stretching(self):
        for target, clip_frames, prompt_count, voice_duration in (
                (10, 49, 1, 0), (30, 49, 1, 0), (10, 81, 10, 0), (10, 49, 2, 12.01)):
            with self.subTest(target=target, frames=clip_frames, prompts=prompt_count):
                prompts = [f"Scene {i}" for i in range(prompt_count)]
                result = production.plan_clips(target, clip_frames, prompts, voice_duration)
                self.assertEqual(sum(c["frames_used"] for c in result["clips"]), result["target_frames"])
                self.assertEqual(sum(c["duration"] for c in result["clips"]), result["duration_seconds"])
                self.assertGreaterEqual(result["duration_seconds"], max(target, voice_duration))
                self.assertLessEqual(result["duration_seconds"], 30)
                self.assertTrue(all(8 <= c["frames_used"] <= clip_frames for c in result["clips"]))
                self.assertGreaterEqual(len(result["clips"]), prompt_count)
                self.assertEqual([c["prompt"] for c in result["clips"]],
                                 [prompts[i % prompt_count] for i in range(len(result["clips"]))])
        with self.assertRaises(ValueError):
            production.plan_clips(10, 17, ["Scene"])
        with self.assertRaises(ValueError):
            production.plan_clips(10, 49, ["Scene"], 30.01)

    def test_audio_first_real_assembly_subtitles_and_complete_cache_reuse(self):
        self.project["voiceover"]["enabled"] = True
        self.project["scene_prompts"] = ["First view of the truck.", "Second view of the road."]
        before_shots = copy.deepcopy(self.project["shots"])
        result = self.run_production()
        composition = result["project"]
        self.assertEqual(result["generation_count"], 4)
        self.assertEqual(result["cache_hits"], 0)
        self.assertTrue(result["has_audio"])
        self.assertTrue(result["subtitles_burned"])
        self.assertEqual(result["duration_seconds"], 11.25)
        self.assertEqual((result["width"], result["height"], result["fps"]), (854, 480, 16))
        self.assertEqual(len(self.project["assets"]), 5)
        self.assertEqual(self.project["assets"][0]["source"], "windows_voice")
        self.assertEqual(self.spoken, [(self.project["narration_text"], "id-voice")])
        self.assertEqual(composition["narration_cues_asset_id"], composition["audio_asset_id"])
        self.assertEqual(len({s["asset_id"] for s in composition["shots"]}), 4)
        visuals = [a for a in composition["assets"] if a["kind"] == "video"]
        self.assertEqual(len({a["production_key"] for a in visuals}), 4)
        self.assertTrue(all(s["duration"] <= 49 / 16 for s in composition["shots"]))
        self.assertEqual(self.project["shots"], before_shots, "Only root may commit the returned final timeline")
        self.assertEqual(self.project["last_render"], {"job_id": "old_result"})
        srt = Path(result["subtitle_path"]).read_text()
        self.assertIn("00:00:00,000 --> 00:00:04,000", srt)
        self.assertIn("00:00:05,000 --> 00:00:11,200", srt)
        self.assertIn("Jaga keselamatan.", srt)
        probed = core.probe_media(result["output_path"])
        self.assertTrue(probed["has_audio"])
        self.assertAlmostEqual(probed["duration"], 11.25, places=2)
        second = self.run_production()
        self.assertEqual(second["generation_count"], 0)
        self.assertEqual(second["cache_hits"], 4)
        self.assertTrue(second["voiceover_cache_hit"])
        self.assertEqual(len(self.generated), 4)
        self.assertEqual(len(self.spoken), 1)
        self.assertEqual(len(self.project["assets"]), 5)

    def test_long_narration_fails_before_any_gpu_work(self):
        self.project["voiceover"]["enabled"] = True
        self.voice_duration = 31
        with self.assertRaisesRegex(ValueError, "30 detik"):
            self.run_production()
        self.assertEqual(len(self.spoken), 1)
        self.assertFalse(self.generated)
        self.assertFalse(self.project["assets"])
        self.assertFalse(list((self.root / "assets").iterdir()))
        self.assertIn("30 detik", (self.root / "generation" / "000000000001" / "generation.log").read_text())

    def test_cancel_keeps_finished_asset_and_retry_resumes_next_clip(self):
        def commit_then_cancel(asset):
            self.save_asset(asset)
            self.event.set()
        with self.assertRaises(InterruptedError):
            self.run_production(commit_then_cancel)
        self.assertEqual(len(self.generated), 1)
        self.assertEqual(len(self.project["assets"]), 1)
        saved = copy.deepcopy(self.project["assets"][0])
        self.assertTrue((self.root / saved["relative_path"]).is_file())
        self.event.clear()
        result = self.run_production()
        self.assertEqual(result["generation_count"], 3)
        self.assertEqual(result["cache_hits"], 1)
        self.assertEqual(result["project"]["shots"][0]["asset_id"], saved["id"])
        self.assertEqual(len(self.generated), 4)
        self.assertEqual(len(self.project["assets"]), 4)
        self.assertEqual(self.project["last_render"], {"job_id": "old_result"})

    def test_changed_cached_file_is_regenerated_instead_of_reused(self):
        self.run_production()
        old_asset = copy.deepcopy(self.project["assets"][0])
        path = self.root / old_asset["relative_path"]
        with path.open("ab") as stream:
            stream.write(b"changed")
        second = self.run_production()
        self.assertEqual(second["generation_count"], 1)
        self.assertEqual(second["cache_hits"], 3)
        self.assertNotEqual(second["project"]["shots"][0]["asset_id"], old_asset["id"])
        self.assertTrue(path.is_file(), "Old assets are preserved; a failed cache check never deletes them")
        self.assertEqual(len(self.project["assets"]), 5)

    def test_failed_asset_commit_removes_only_new_uncommitted_file(self):
        def reject(asset):
            raise OSError("fixture save failure")
        with self.assertRaisesRegex(OSError, "save failure"):
            self.run_production(reject)
        self.assertEqual(len(self.generated), 1)
        self.assertFalse(self.project["assets"])
        self.assertFalse(list((self.root / "assets").iterdir()))
        self.assertEqual(self.project["last_render"], {"job_id": "old_result"})


if __name__ == "__main__":
    unittest.main()
