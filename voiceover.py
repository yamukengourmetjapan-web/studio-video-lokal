"""Offline Indonesian narration using installed Windows WinRT voices.

No packages, models, services or language packs are downloaded by this module.
Captions follow measured phrase audio, not estimated word timestamps. Splitting
phrases can change prosody compared with reading a paragraph in one request.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import tempfile
import threading
import time
import wave

import core


ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "windows_voice.ps1"
MAX_TEXT = 1200
CHUNK_CHARS = 96
GAP_SECONDS = 0.15
LIST_TIMEOUT = 12
SYNTHESIS_TIMEOUT = 120
MAX_AUDIO_SECONDS = 300
MAX_RESPONSE_BYTES = 256 * 1024
MAX_LOG_BYTES = 2 * 1024 * 1024
INSTALL_MESSAGE = (
    "Suara bahasa Indonesia belum terpasang. Buka BUKA_PENGATURAN_SUARA.bat, "
    "pilih Tambahkan suara > Bahasa Indonesia (Andika), lalu periksa lagi. "
    "Unduhan suara dilakukan melalui pengaturan Windows, bukan oleh Studio."
)


class VoiceoverError(RuntimeError):
    def __init__(self, message, *, log_path=None):
        super().__init__(message)
        self.log_path = str(log_path) if log_path else None


class VoiceoverCancelled(InterruptedError):
    def __init__(self, message="Pembuatan narasi dihentikan.", *, log_path=None):
        super().__init__(message)
        self.log_path = str(log_path) if log_path else None


def _platform_supported():
    return os.name == "nt"


def _command(config, request, response):
    """Fixed executable/script; narrative text is never part of shell code."""
    if not _platform_supported():
        raise VoiceoverError("Suara Windows lokal hanya tersedia pada Windows. Unggah rekaman audio untuk memakai komputer ini.")
    system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    executable = system / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not executable.is_file() or not SCRIPT.is_file():
        raise VoiceoverError("Windows PowerShell atau windows_voice.ps1 belum ditemukan. Ekstrak seluruh paket Studio.")
    return [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
            "-RequestPath", str(request), "-ResponsePath", str(response)]


def _cancel(event):
    if event.is_set():
        raise VoiceoverCancelled()


def _stop_process(proc):
    """Stop only the process tree that this call created."""
    if os.name == "nt":
        if proc.poll() is None:
            taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            try:
                subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=5,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.TimeoutExpired):
                pass
            if proc.poll() is None:
                proc.kill()
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


def _run(command, deadline, event, progress, logfile):
    _cancel(event)
    options = ({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0) |
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)} if os.name == "nt"
               else {"start_new_session": True})
    env = os.environ.copy()
    env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    try:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace", env=env, bufsize=1, **options)
    except OSError as exc:
        raise VoiceoverError("Mesin suara Windows tidak dapat dibuka: " + str(exc)) from exc
    messages = queue.Queue(maxsize=100)
    stopped = threading.Event()

    def reader():
        try:
            while not stopped.is_set():
                line = proc.stdout.readline(4096)
                if not line:
                    break
                while not stopped.is_set():
                    try:
                        messages.put(line, timeout=0.1)
                        break
                    except queue.Full:
                        continue
        finally:
            while not stopped.is_set():
                try:
                    messages.put(None, timeout=0.1)
                    break
                except queue.Full:
                    continue

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    eof = False
    size = 0
    tail = []
    exited = None
    try:
        while not (eof and proc.poll() is not None):
            _cancel(event)
            if time.monotonic() > deadline:
                raise VoiceoverError("Mesin suara melewati batas waktu. Periksa suara Indonesia di pengaturan Windows.")
            try:
                line = messages.get(timeout=0.1)
            except queue.Empty:
                line = ""
            if line is None:
                eof = True
            elif line:
                if size < MAX_LOG_BYTES:
                    logfile.write(line)
                    logfile.flush()
                    size += len(line.encode("utf-8", errors="replace"))
                clean = "".join(c for c in line.strip() if c == "\t" or ord(c) >= 32)[:1000]
                if clean:
                    tail = (tail + [clean])[-8:]
                    progress("narasi", clean)
            if proc.poll() is not None:
                exited = exited or time.monotonic()
                if not eof and time.monotonic() - exited > 2:
                    raise VoiceoverError("Mesin suara berhenti tetapi aliran proses belum selesai.")
        _cancel(event)
        code = proc.wait()
        logfile.write(f"\nEXIT {code}\n")
        logfile.flush()
        if code:
            raise VoiceoverError("Mesin suara gagal (kode " + str(code) + "). " + " | ".join(tail)[-1400:])
    except BaseException:
        _stop_process(proc)
        raise
    finally:
        stopped.set()
        thread.join(timeout=0.5)
        if not thread.is_alive() and proc.stdout:
            proc.stdout.close()


def _read_response(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_RESPONSE_BYTES:
        raise VoiceoverError("Respons mesin suara tidak ditemukan atau tidak valid.")
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeError) as exc:
        raise VoiceoverError("Respons mesin suara tidak dapat dibaca.") from exc
    if not isinstance(value, dict):
        raise VoiceoverError("Format respons mesin suara tidak valid.")
    if value.get("ok") is not True:
        raise VoiceoverError(str(value.get("error") or "Mesin suara melaporkan kegagalan.")[:1600])
    return value


def _voice_list(value):
    raw = value.get("voices", [])
    if not isinstance(raw, list) or len(raw) > 100:
        raise VoiceoverError("Daftar suara Windows tidak valid.")
    result = []
    seen = set()
    for voice in raw:
        if not isinstance(voice, dict):
            continue
        ident, name, language = voice.get("id"), voice.get("name"), voice.get("language")
        if not isinstance(language, str) or language.lower() != "id-id":
            continue
        if (not isinstance(ident, str) or not ident or len(ident) > 4096 or "\x00" in ident
                or not isinstance(name, str) or not name or len(name) > 256 or ident in seen):
            continue
        result.append({"id": ident, "name": name, "language": "id-ID"})
        seen.add(ident)
    return result


def inspect_voice(config=None):
    result = {"ready": False, "engine": "windows", "offline": True, "voices": [],
              "voice_missing": False, "detail": "Memeriksa suara Windows lokal."}
    if not _platform_supported():
        result["detail"] = "Suara Windows lokal tersedia pada Windows. Di komputer ini kamu dapat mengunggah rekaman narasi."
        return result
    try:
        with tempfile.TemporaryDirectory(prefix="studio_voice_check_") as temp:
            root = Path(temp)
            request, response = root / "request.json", root / "response.json"
            request.write_text(json.dumps({"mode": "list"}), encoding="utf-8")
            with (root / "check.log").open("w", encoding="utf-8") as log:
                _run(_command(config or {}, request, response), time.monotonic() + LIST_TIMEOUT,
                     threading.Event(), lambda *args: None, log)
            voices = _voice_list(_read_response(response))
            result.update(voices=voices, ready=bool(voices), voice_missing=not voices,
                          detail=("Suara Indonesia lokal tersedia: " + voices[0]["name"] +
                                  ". Narasi diproses di laptop tanpa layanan online.") if voices else INSTALL_MESSAGE)
    except (OSError, ValueError, VoiceoverError) as exc:
        result["detail"] = "Suara Windows belum dapat diperiksa. " + str(exc)
    return result


def split_narration(text):
    """Preserve normalized words/punctuation; phrase timings are measured later."""
    if not isinstance(text, str) or "\x00" in text or not text.strip():
        raise VoiceoverError("Isi naskah narasi terlebih dahulu.")
    if len(text) > MAX_TEXT:
        raise VoiceoverError("Naskah narasi maksimal 1.200 karakter.")
    normalized = " ".join(text.split())
    chunks = []
    for sentence in re.split(r"(?<=[.!?;:])\s+", normalized):
        current = ""
        for word in sentence.split():
            if len(word) > CHUNK_CHARS:
                raise VoiceoverError("Ada satu kata atau tautan terlalu panjang untuk narasi; tulis dalam kata-kata yang dapat diucapkan.")
            proposed = (current + " " + word).strip()
            if current and len(proposed) > CHUNK_CHARS:
                chunks.append(current)
                current = word
            else:
                current = proposed
        if current:
            chunks.append(current)
    if not chunks or len(chunks) > 50:
        raise VoiceoverError("Naskah memiliki terlalu banyak potongan pendek. Gabungkan menjadi kalimat yang lebih utuh.")
    return chunks


def _merge_chunks(root, texts, response, target, event):
    returned = response.get("chunks")
    if not isinstance(returned, list) or len(returned) != len(texts):
        raise VoiceoverError("Jumlah potongan suara berbeda dari naskah.")
    parameters = None
    offset_frames = 0
    cues = []
    with wave.open(str(target), "wb") as output:
        for index, text in enumerate(texts):
            _cancel(event)
            expected = f"{index:03d}.wav"
            if not isinstance(returned[index], dict) or returned[index].get("file") != expected:
                raise VoiceoverError("Nama potongan suara tidak sesuai pekerjaan ini.")
            path = root / "chunks" / expected
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                raise VoiceoverError("Potongan suara hilang atau berada di luar folder pekerjaan.")
            if path.stat().st_size > 50 * 1024 * 1024:
                raise VoiceoverError("Potongan suara terlalu besar.")
            try:
                with wave.open(str(path), "rb") as source:
                    params = (source.getnchannels(), source.getsampwidth(), source.getframerate())
                    count = source.getnframes()
                    if (source.getcomptype() != "NONE" or params[0] not in (1, 2)
                            or params[1] not in (1, 2, 3, 4) or not 8000 <= params[2] <= 96000
                            or count <= 0):
                        raise VoiceoverError("Format WAV dari Windows tidak didukung atau kosong.")
                    if parameters is None:
                        parameters = params
                        output.setnchannels(params[0])
                        output.setsampwidth(params[1])
                        output.setframerate(params[2])
                    if params != parameters:
                        raise VoiceoverError("Format potongan narasi tidak konsisten; gabungan dibatalkan.")
                    if (offset_frames + count) / params[2] > MAX_AUDIO_SECONDS:
                        raise VoiceoverError("Narasi melebihi batas lima menit. Ringkas naskah untuk video pendek.")
                    start = offset_frames / params[2]
                    remaining = count
                    while remaining:
                        _cancel(event)
                        frames = source.readframes(min(16384, remaining))
                        actual = len(frames) // (params[0] * params[1])
                        if actual <= 0 or actual > remaining:
                            raise VoiceoverError("Potongan WAV terputus sebelum seluruh audio terbaca.")
                        output.writeframesraw(frames)
                        remaining -= actual
                    offset_frames += count
                    cues.append({"start": start, "end": offset_frames / params[2], "text": text})
                    if index != len(texts) - 1:
                        gap_frames = round(GAP_SECONDS * params[2])
                        # Eight-bit PCM silence is unsigned midpoint; others are signed zero.
                        silence = b"\x80" if params[1] == 1 else b"\x00" * params[1]
                        output.writeframesraw(silence * params[0] * gap_frames)
                        offset_frames += gap_frames
            except (wave.Error, EOFError) as exc:
                raise VoiceoverError("WAV dari mesin suara tidak dapat digabungkan: " + str(exc)) from exc
    return cues, offset_frames / parameters[2]


def run_voiceover(config, text, work_dir, progress, cancel_event, voice_id=""):
    texts = split_narration(text)
    if not isinstance(voice_id, str) or len(voice_id) > 4096 or "\x00" in voice_id:
        raise VoiceoverError("Pilihan suara tidak valid.")
    _cancel(cancel_event)
    root = Path(work_dir)
    if root.is_symlink():
        raise VoiceoverError("Folder proses narasi tidak boleh berupa tautan.")
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise VoiceoverError("Folder proses narasi harus kosong agar hasil lama tidak tertimpa.")
    log_path = root / "voiceover.log"
    request, response = root / "request.json", root / "response.json"
    output, temporary = root / "narration.wav", root / "narration.partial.wav"
    (root / "chunks").mkdir()
    start_time = time.monotonic()
    with log_path.open("x", encoding="utf-8") as log:
        try:
            if not core.find_tools().get("ffprobe"):
                raise VoiceoverError("ffprobe diperlukan untuk memeriksa hasil suara.")
            request.write_text(json.dumps({"mode": "synthesize", "voice_id": voice_id,
                                           "chunks": texts}, ensure_ascii=False, indent=2), encoding="utf-8")
            progress("narasi", f"Membuat narasi Indonesia secara lokal ({len(texts)} potongan).")
            _run(_command(config or {}, request, response), start_time + SYNTHESIS_TIMEOUT,
                 cancel_event, progress, log)
            data = _read_response(response)
            voice = data.get("voice")
            selected = _voice_list({"voices": [voice]})
            if not selected or (voice_id and selected[0]["id"] != voice_id):
                raise VoiceoverError("Mesin suara tidak memakai suara Indonesia yang dipilih; hasil tidak disimpan.")
            progress("narasi", "Menggabungkan suara dan menghitung waktu subtitle dari durasi audio sebenarnya.")
            cues, duration = _merge_chunks(root, texts, data, temporary, cancel_event)
            probe = core.probe_media(temporary)
            if (not probe["has_audio"] or probe["has_video"] or not math.isfinite(probe["duration"])
                    or probe["duration"] <= 0 or abs(probe["duration"] - duration) > 0.03):
                raise VoiceoverError("Audio hasil narasi gagal diverifikasi.")
            _cancel(cancel_event)
            (root / "cues.json").write_text(json.dumps(cues, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temporary, output)
            result = {"output_path": str(output), "log_path": str(log_path),
                      "duration_seconds": duration, "voice_id": selected[0]["id"],
                      "voice_name": selected[0]["name"], "engine": "windows", "offline": True,
                      "cues": cues, "cue_timing": "measured_phrases", "gap_seconds": GAP_SECONDS,
                      "elapsed_seconds": round(time.monotonic() - start_time, 3)}
            log.write("\nRESULT " + json.dumps({k: v for k, v in result.items() if k != "cues"}, ensure_ascii=False) + "\n")
            log.flush()
            return result
        except (VoiceoverError, VoiceoverCancelled) as exc:
            temporary.unlink(missing_ok=True)
            exc.log_path = str(log_path)
            log.write("\nERROR " + str(exc) + "\n")
            log.flush()
            raise
        except (OSError, ValueError, wave.Error, core.RenderError) as exc:
            temporary.unlink(missing_ok=True)
            log.write("\nERROR " + str(exc) + "\n")
            log.flush()
            raise VoiceoverError("Pembuatan narasi gagal: " + str(exc), log_path=log_path) from exc
