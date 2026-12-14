"""Executable bridge-fixture tests. Native WinRT is not run on Linux."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave

import core
import voiceover


FAKE_PS = r'''
import argparse
import json
from pathlib import Path
import struct
import subprocess
import sys
import time
import wave

p=argparse.ArgumentParser()
p.add_argument('-RequestPath', required=True)
p.add_argument('-ResponsePath', required=True)
a=p.parse_args()
root=Path(__file__).resolve().parent
request=json.loads(Path(a.RequestPath).read_text(encoding='utf-8'))
response=Path(a.ResponsePath)
job=Path(a.RequestPath).parent
mode=(root/'mode.txt').read_text().strip()
with (root/'calls.jsonl').open('a',encoding='utf-8') as f:
    f.write(json.dumps(request,ensure_ascii=False)+'\n')
id_voice={'id':'voice-andika-id-ID','name':'Microsoft Andika','language':'id-ID'}
en_voice={'id':'voice-english','name':'Microsoft David','language':'en-US'}
if request['mode']=='list':
    if mode=='list_error':
        print('TEST WinRT unavailable',flush=True)
        sys.exit(1)
    voices=[en_voice] if mode=='missing' else [en_voice,id_voice]
    response.write_text(json.dumps({'ok':True,'voices':voices}),encoding='utf-8')
    sys.exit(0)
if mode=='missing' or (request.get('voice_id') and request['voice_id']!=id_voice['id']):
    print('Suara Indonesia yang dipilih tidak ditemukan.',flush=True)
    sys.exit(1)
if mode=='error':
    print('TEST speech service error',flush=True)
    sys.exit(1)
if mode in ('cancel','timeout'):
    marker=root/'child_finished.txt'
    child='import time; from pathlib import Path; time.sleep(1); Path('+repr(str(marker))+').write_text("unexpected")'
    subprocess.Popen([sys.executable,'-c',child])
    print('child started',flush=True)
    time.sleep(60)
results=[]
for i,text in enumerate(request['chunks']):
    name=f'{i:03d}.wav'
    target=job/'chunks'/name
    target.parent.mkdir(exist_ok=True)
    if mode=='corrupt':
        target.write_bytes(b'not a wave file')
    elif mode=='symlink':
        target.symlink_to(root/'outside.wav')
    else:
        rate=16000 if mode=='mismatch' and i==1 else 22050
        with wave.open(str(target),'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            count=11025*(i+1)
            w.writeframes(struct.pack('<h',1000 if i%2 else -1000)*count)
    print('Membaca potongan '+str(i+1),flush=True)
    results.append({'file':'../outside.wav' if mode=='escape' else name})
selected=en_voice if mode=='english' else id_voice
response.write_text(json.dumps({'ok':True,'voice':selected,'chunks':results}),encoding='utf-8')
print('Narasi Windows selesai.',flush=True)
'''


class VoiceoverTests(unittest.TestCase):
    def setUp(self):
        if not core.find_tools().get("ffprobe"):
            self.skipTest("ffprobe required for real WAV verification")
        self.temp = tempfile.TemporaryDirectory(prefix="voice fixture with spaces ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.script = self.root / "fake_powershell.py"
        self.script.write_text(FAKE_PS, encoding="utf-8")
        (self.root / "mode.txt").write_text("success")
        patcher = mock.patch.object(voiceover, "_command", side_effect=lambda config, request, response: [
            sys.executable, str(self.script), "-RequestPath", str(request), "-ResponsePath", str(response)])
        patcher.start()
        self.addCleanup(patcher.stop)
        supported = mock.patch.object(voiceover, "_platform_supported", return_value=True)
        supported.start()
        self.addCleanup(supported.stop)
        self.messages = []

    def mode(self, value):
        (self.root / "mode.txt").write_text(value)

    def generate(self, text="Jalan tambang aman. Truk melaju perlahan.", event=None, progress=None, voice_id=""):
        return voiceover.run_voiceover({}, text, self.root / "job", progress or (lambda *args: self.messages.append(args)),
                                       event or threading.Event(), voice_id=voice_id)

    def test_inspect_lists_only_indonesian_and_missing_is_actionable(self):
        ready = voiceover.inspect_voice()
        self.assertTrue(ready["ready"], ready)
        self.assertTrue(ready["offline"])
        self.assertEqual(ready["voices"], [{"id": "voice-andika-id-ID", "name": "Microsoft Andika", "language": "id-ID"}])
        self.mode("missing")
        missing = voiceover.inspect_voice()
        self.assertFalse(missing["ready"])
        self.assertTrue(missing["voice_missing"])
        self.assertFalse(missing["voices"])
        self.assertIn("BUKA_PENGATURAN_SUARA.bat", missing["detail"])

    def test_non_windows_readiness_is_honest_and_does_not_launch(self):
        with mock.patch.object(voiceover, "_platform_supported", return_value=False), \
                mock.patch.object(voiceover, "_command") as launcher:
            status = voiceover.inspect_voice()
        self.assertFalse(status["ready"])
        self.assertIn("Windows", status["detail"])
        launcher.assert_not_called()

    def test_real_pcm_cues_are_measured_and_narration_is_preserved(self):
        text = "Jalan tambang aman.\n\nTruk melaju perlahan."
        result = self.generate(text)
        output = Path(result["output_path"])
        self.assertTrue(output.is_file())
        self.assertTrue(result["offline"])
        self.assertEqual(result["voice_id"], "voice-andika-id-ID")
        self.assertEqual(result["engine"], "windows")
        self.assertEqual([c["text"] for c in result["cues"]], ["Jalan tambang aman.", "Truk melaju perlahan."])
        self.assertEqual(result["cues"][0]["start"], 0)
        self.assertEqual(result["cues"][0]["end"], .5)
        gap_frames = round(.15 * 22050)
        self.assertEqual(result["cues"][1]["start"], (11025 + gap_frames) / 22050)
        self.assertEqual(result["cues"][1]["end"], (11025 + 22050 + gap_frames) / 22050)
        with wave.open(str(output), "rb") as wav:
            self.assertEqual(wav.getnframes(), 11025 + 22050 + gap_frames)
            pcm = wav.readframes(wav.getnframes())
        self.assertEqual(pcm[11025 * 2:(11025 + gap_frames) * 2], b"\x00" * gap_frames * 2)
        self.assertAlmostEqual(core.probe_media(output)["duration"], result["duration_seconds"], places=5)
        self.assertEqual(json.loads((self.root / "job" / "cues.json").read_text()), result["cues"])
        self.assertIn("RESULT", Path(result["log_path"]).read_text())
        self.assertTrue(self.messages)

    def test_plain_text_unicode_and_shell_characters_are_data_only(self):
        text = 'Jalan “tambang” aman & terjaga; $(Write-Output rahasia) bukan perintah.'
        result = self.generate(text)
        sent = json.loads((self.root / "job" / "request.json").read_text())
        self.assertEqual(" ".join(sent["chunks"]), text)
        self.assertEqual(" ".join(c["text"] for c in result["cues"]), text)
        self.assertTrue(Path(result["output_path"]).exists())

    def test_split_preserves_words_and_punctuation_without_guessing_timing(self):
        text = ("Kendaraan melaju perlahan di jalan tambang sambil menjaga jarak aman antar unit. " * 8).strip()
        parts = voiceover.split_narration(text)
        self.assertEqual(" ".join(parts), text)
        self.assertTrue(all(len(p) <= 96 for p in parts))
        self.assertGreater(len(parts), 1)

    def test_bad_text_and_occupied_directory_do_not_start_process(self):
        for text in ("", None, "a\x00b", "x" * 1201, "x" * 97):
            with self.subTest(text=repr(text)[:30]):
                with self.assertRaises(voiceover.VoiceoverError):
                    self.generate(text)
        self.assertFalse((self.root / "calls.jsonl").exists())
        job = self.root / "job"
        job.mkdir()
        marker = job / "previous.wav"
        marker.write_bytes(b"keep")
        with self.assertRaisesRegex(voiceover.VoiceoverError, "kosong"):
            self.generate()
        self.assertEqual(marker.read_bytes(), b"keep")
        self.assertFalse((self.root / "calls.jsonl").exists())

    def test_error_logs_and_requested_voice_mismatch_do_not_publish(self):
        self.mode("error")
        with self.assertRaises(voiceover.VoiceoverError) as failed:
            self.generate()
        self.assertIn("speech service error", Path(failed.exception.log_path).read_text())
        self.assertFalse((self.root / "job" / "narration.wav").exists())
        import shutil
        shutil.rmtree(self.root / "job")
        self.mode("success")
        with self.assertRaisesRegex(voiceover.VoiceoverError, "tidak ditemukan"):
            self.generate(voice_id="voice-english")
        self.assertFalse((self.root / "job" / "narration.wav").exists())

    def test_english_audio_is_never_accepted_as_indonesian(self):
        self.mode("english")
        with self.assertRaisesRegex(voiceover.VoiceoverError, "suara Indonesia"):
            self.generate()
        self.assertFalse((self.root / "job" / "narration.wav").exists())

    def test_bad_chunk_formats_paths_and_symlinks_are_rejected(self):
        import shutil
        modes = ["corrupt", "mismatch", "escape"]
        if os.name != "nt":
            modes.append("symlink")
            (self.root / "outside.wav").write_bytes(b"keep")
        for value in modes:
            with self.subTest(mode=value):
                self.mode(value)
                with self.assertRaises(voiceover.VoiceoverError):
                    self.generate()
                self.assertFalse((self.root / "job" / "narration.wav").exists())
                self.assertFalse((self.root / "job" / "narration.partial.wav").exists())
                shutil.rmtree(self.root / "job")

    def test_cancel_stops_owned_child_and_keeps_log_only(self):
        self.mode("cancel")
        event = threading.Event()
        def progress(stage, message):
            if message == "child started":
                event.set()
        with self.assertRaises(voiceover.VoiceoverCancelled) as cancelled:
            self.generate(event=event, progress=progress)
        self.assertTrue(Path(cancelled.exception.log_path).is_file())
        self.assertFalse((self.root / "job" / "narration.wav").exists())
        time.sleep(1.2)
        self.assertFalse((self.root / "child_finished.txt").exists())

    def test_timeout_does_not_publish_partial_audio(self):
        self.mode("timeout")
        with mock.patch.object(voiceover, "SYNTHESIS_TIMEOUT", 0.5):
            with self.assertRaisesRegex(voiceover.VoiceoverError, "batas waktu"):
                self.generate()
        self.assertFalse((self.root / "job" / "narration.wav").exists())


if __name__ == "__main__":
    unittest.main()
