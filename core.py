"""Local, sequential video assembly. Python stdlib + FFmpeg/ffprobe only.

This module does not generate footage or speech. It assembles explicitly selected
assets and an optional narration track, preserving all original uploaded files.
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import os
from pathlib import Path, PureWindowsPath
import queue
import re
import shutil
import subprocess
import tempfile
import textwrap
import threading
import time
import uuid


class RenderCancelled(RuntimeError):
    pass


class RenderError(RuntimeError):
    pass


def _popen_options():
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}


def find_tools() -> dict:
    """Use explicit configuration, bundled tools, PATH, or existing imageio."""
    base = Path(__file__).resolve().parent
    suffix = ".exe" if os.name == "nt" else ""
    found = {}
    for name in ("ffmpeg", "ffprobe"):
        candidates = [os.environ.get("STUDIO_" + name.upper()),
                      str(base / "tools" / (name + suffix)),
                      str(base / "tools" / "bin" / (name + suffix)),
                      shutil.which(name)]
        found[name] = next((str(Path(p).resolve()) for p in candidates if p and Path(p).is_file()), None)
    if not found["ffmpeg"]:
        try:
            import imageio_ffmpeg
            candidate = imageio_ffmpeg.get_ffmpeg_exe()
            if Path(candidate).is_file():
                found["ffmpeg"] = str(Path(candidate).resolve())
        except (ImportError, RuntimeError, OSError):
            pass
    if found["ffmpeg"] and not found["ffprobe"]:
        candidate = Path(found["ffmpeg"]).parent / ("ffprobe" + suffix)
        if candidate.is_file():
            found["ffprobe"] = str(candidate)
    return found


def probe_media(path, tools=None) -> dict:
    tools = tools or find_tools()
    if not tools.get("ffprobe"):
        raise RenderError("ffprobe belum ditemukan. Letakkan ffmpeg dan ffprobe dalam folder tools atau PATH.")
    media = Path(path)
    if not media.is_file():
        raise RenderError("Berkas media tidak ditemukan: " + media.name)
    try:
        proc = subprocess.run(
            [tools["ffprobe"], "-v", "error", "-protocol_whitelist", "file,pipe", "-show_streams",
             "-show_format", "-of", "json", str(media.resolve())],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, **_popen_options())
    except subprocess.TimeoutExpired as exc:
        raise RenderError("Pemeriksaan media melewati 30 detik: " + media.name) from exc
    except OSError as exc:
        raise RenderError("ffprobe tidak dapat dijalankan: " + str(exc)) from exc
    if proc.returncode:
        raise RenderError("Media tidak dapat dibaca: " + media.name + ". " + proc.stderr[-700:])
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RenderError("Hasil ffprobe tidak valid.") from exc
    streams = data.get("streams", [])
    duration = 0.0
    for value in [data.get("format", {}).get("duration")] + [s.get("duration") for s in streams]:
        try:
            candidate = float(value)
            if math.isfinite(candidate):
                duration = max(duration, candidate)
        except (TypeError, ValueError):
            pass
    return {"duration": duration, "streams": streams, "format": data.get("format", {}),
            "has_video": any(s.get("codec_type") == "video" for s in streams),
            "has_audio": any(s.get("codec_type") == "audio" for s in streams),
            "size_bytes": media.stat().st_size}


def _number(value, name, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(name + " harus berupa angka yang valid.")
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} harus antara {minimum} dan {maximum}.")
    return float(value)


def _relative_asset(path):
    if not isinstance(path, str) or not path or "\\" in path or "\x00" in path:
        raise ValueError("Path aset tidak valid.")
    p = Path(path)
    if p.is_absolute() or PureWindowsPath(path).drive or ".." in p.parts or p.parts[0] != "assets":
        raise ValueError("Aset harus berada di folder assets proyek.")
    return p


def validate_project(project) -> None:
    if not isinstance(project, dict) or project.get("schema_version") != 1:
        raise ValueError("Format proyek tidak didukung (schema_version harus 1).")
    if project.get("aspect") not in ("16:9", "9:16"):
        raise ValueError("Rasio video harus 16:9 atau 9:16.")
    fps = project.get("fps", 24)
    if type(fps) is not int or fps not in (12, 16, 24, 25, 30):
        raise ValueError("FPS harus 12, 16, 24, 25, atau 30.")
    short_edge = project.get("render_short_edge", 540)
    if type(short_edge) is not int or short_edge not in (360, 480, 540, 720):
        raise ValueError("Ukuran render harus 360, 480, 540, atau 720.")
    duration = _number(project.get("duration_seconds"), "Durasi proyek", 0.1, 120)
    assets = project.get("assets", [])
    if not isinstance(assets, list) or len(assets) > 200:
        raise ValueError("Daftar aset tidak valid (maksimum 200).")
    by_id = {}
    for asset in assets:
        if not isinstance(asset, dict):
            raise ValueError("Format aset tidak valid.")
        ident = asset.get("id")
        if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", ident) or ident in by_id:
            raise ValueError("ID aset tidak valid atau duplikat.")
        if asset.get("kind") not in ("image", "video", "audio"):
            raise ValueError("Jenis aset tidak didukung.")
        _relative_asset(asset.get("relative_path"))
        by_id[ident] = asset
    shots = project.get("shots")
    if not isinstance(shots, list) or not 1 <= len(shots) <= 30:
        raise ValueError("Proyek harus berisi 1 sampai 30 shot.")
    total = 0.0
    shot_ids = set()
    for index, shot in enumerate(shots, 1):
        if not isinstance(shot, dict):
            raise ValueError("Format shot tidak valid.")
        ident = shot.get("id")
        if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", ident) or ident in shot_ids:
            raise ValueError("ID shot tidak valid atau duplikat.")
        shot_ids.add(ident)
        total += _number(shot.get("duration"), f"Durasi shot {index}", 0.1, 120)
        caption = shot.get("caption", "")
        if not isinstance(caption, str) or len(caption) > 500:
            raise ValueError(f"Teks shot {index} harus berupa teks maksimum 500 karakter.")
        asset_id = shot.get("asset_id")
        if not asset_id or asset_id not in by_id:
            raise ValueError(f"Shot {index} belum memiliki gambar/video. Pilih aset sebelum ekspor.")
        if by_id[asset_id]["kind"] not in ("image", "video"):
            raise ValueError(f"Aset shot {index} harus berupa gambar atau video.")
    if abs(total - duration) > 0.11:
        raise ValueError(f"Total durasi shot ({total:.2f} detik) berbeda dengan durasi proyek ({duration:.2f} detik).")
    audio_id = project.get("audio_asset_id")
    if audio_id and (audio_id not in by_id or by_id[audio_id]["kind"] not in ("audio", "video")):
        raise ValueError("Track audio yang dipilih tidak valid.")
    cues = project.get("narration_cues", [])
    if not isinstance(cues, list) or len(cues) > 100:
        raise ValueError("Daftar subtitle narasi tidak valid.")
    previous_end = 0.0
    for cue in cues:
        if not isinstance(cue, dict):
            raise ValueError("Subtitle narasi tidak valid.")
        start = _number(cue.get("start"), "Awal subtitle narasi", 0, 300)
        end = _number(cue.get("end"), "Akhir subtitle narasi", 0, 300)
        if end <= start or start < previous_end - 0.001:
            raise ValueError("Urutan waktu subtitle narasi tidak valid.")
        if not isinstance(cue.get("text"), str) or not 1 <= len(cue["text"]) <= 400:
            raise ValueError("Teks subtitle narasi tidak valid.")
        previous_end = end


def _inside(root, path):
    path = Path(path).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("Path keluar dari folder proyek.") from exc
    return path


def _check_cancel(event):
    if event.is_set():
        raise RenderCancelled("Proses dibatalkan. Hasil shot yang selesai tetap tersimpan.")


def _sha256(path, event):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            _check_cancel(event)
            digest.update(block)
    return digest.hexdigest()


def _atomic_json(path, value):
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=4)


def _run_ffmpeg(command, cwd, duration, on_progress, event, logfile):
    _check_cancel(event)
    logfile.write("\nCOMMAND " + json.dumps(command, ensure_ascii=False) + "\n")
    logfile.flush()
    try:
        proc = subprocess.Popen(command, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", bufsize=1, **_popen_options())
    except OSError as exc:
        raise RenderError("FFmpeg gagal dijalankan: " + str(exc)) from exc
    messages = queue.Queue()

    def reader():
        try:
            for line in proc.stdout:
                messages.put(line)
        finally:
            messages.put(None)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    tail = []
    deadline = time.monotonic() + max(180, duration * 90)
    ended = False
    try:
        while not ended:
            _check_cancel(event)
            if time.monotonic() > deadline:
                raise RenderError("FFmpeg melewati batas waktu. Kurangi resolusi/durasi dan coba lagi.")
            try:
                line = messages.get(timeout=0.15)
            except queue.Empty:
                if proc.poll() is not None and not thread.is_alive():
                    break
                continue
            if line is None:
                ended = True
                continue
            logfile.write(line)
            logfile.flush()
            tail.append(line.strip())
            tail = tail[-30:]
            if line.startswith("out_time_us="):
                try:
                    on_progress(min(1.0, max(0.0, int(line.split("=", 1)[1]) / 1_000_000 / duration)))
                except (ValueError, ZeroDivisionError):
                    pass
        code = proc.wait(timeout=10)
        _check_cancel(event)
        if code:
            raise RenderError("FFmpeg gagal (" + str(code) + "). " + "\n".join(tail[-12:]))
        on_progress(1.0)
    finally:
        _stop(proc)
        if proc.stdout:
            proc.stdout.close()
        thread.join(timeout=1)


def _srt_time(seconds):
    millis = round(seconds * 1000)
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    seconds, millis = divmod(millis, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"


def _make_srt(shots, durations, aspect):
    rows = []
    start = 0.0
    index = 0
    for shot, duration in zip(shots, durations):
        caption = "\n".join(" ".join(line.split()) for line in shot.get("caption", "").splitlines() if line.strip())
        if caption:
            index += 1
            # Keep subtitle input plain text, not injected ASS/HTML instructions.
            caption = html.escape(caption.replace("\\", "＼").replace("{", "(").replace("}", ")"))
            lines = [wrapped for line in caption.splitlines()
                     for wrapped in textwrap.wrap(line, width=35 if aspect == "9:16" else 65)]
            rows.append(f"{index}\n{_srt_time(start)} --> {_srt_time(start + duration)}\n" + "\n".join(lines) + "\n")
        start += duration
    return "\n".join(rows)


def _make_narration_srt(cues, total, aspect):
    """Keep measured phrase timings; do not infer word-level alignment."""
    rows = []
    for cue in cues:
        start, end = max(0.0, cue["start"]), min(total, cue["end"])
        if end <= start:
            continue
        text = " ".join(cue["text"].split())
        text = html.escape(text.replace("\\", "＼").replace("{", "(").replace("}", ")"))
        lines = textwrap.wrap(text, width=35 if aspect == "9:16" else 65)
        rows.append(f"{len(rows) + 1}\n{_srt_time(start)} --> {_srt_time(end)}\n" + "\n".join(lines) + "\n")
    return "\n".join(rows)


def render_project(project_dir: Path, project: dict, output_path: Path,
                   progress, cancel_event: threading.Event) -> dict:
    """Assemble selected local media, optional narration, burned captions and SRT.

    Output is only replaced after successful encoding and validation. Images are
    held still with fit/pad, videos loop to their shot duration. Source-clip audio
    is not included; the selected audio_asset_id is the sole soundtrack.
    """
    validate_project(project)
    _check_cancel(cancel_event)
    root = Path(project_dir).resolve()
    output = _inside(root, output_path)
    if output.suffix.lower() != ".mp4":
        raise ValueError("Keluaran harus berupa berkas .mp4 dalam folder proyek.")
    output.parent.mkdir(parents=True, exist_ok=True)
    tools = find_tools()
    if not tools.get("ffmpeg") or not tools.get("ffprobe"):
        raise RenderError("FFmpeg/ffprobe belum lengkap. Jalankan CEK_LAPTOP dan pasang keduanya sebelum ekspor.")
    by_id = {a["id"]: a for a in project["assets"]}
    used_ids = {s["asset_id"] for s in project["shots"]}
    if project.get("audio_asset_id"):
        used_ids.add(project["audio_asset_id"])
    paths, probes, hashes = {}, {}, {}
    warnings = []
    progress(1, "memeriksa", "Memeriksa berkas dan kebutuhan render.")
    for ident in sorted(used_ids):
        _check_cancel(cancel_event)
        path = _inside(root / "assets", root / _relative_asset(by_id[ident]["relative_path"]))
        if not path.is_file():
            raise RenderError("Aset tidak ditemukan: " + str(by_id[ident].get("file_name", path.name)))
        if path == output:
            raise ValueError("Keluaran tidak boleh menimpa aset sumber.")
        paths[ident] = path
        probes[ident] = probe_media(path, tools)
        hashes[ident] = _sha256(path, cancel_event)
    for shot in project["shots"]:
        ident = shot["asset_id"]
        if not probes[ident]["has_video"]:
            raise RenderError("Aset visual tidak memiliki gambar/video: " + paths[ident].name)
    if any(probes[s["asset_id"]]["has_audio"] for s in project["shots"]):
        warnings.append("Audio asli klip tidak disertakan. Pilih track audio/narasi untuk soundtrack keluaran.")
    fps = project.get("fps", 24)
    frame_counts = [max(1, round(s["duration"] * fps)) for s in project["shots"]]
    durations = [count / fps for count in frame_counts]
    total = sum(durations)
    audio_id = project.get("audio_asset_id")
    if audio_id:
        if not probes[audio_id]["has_audio"]:
            raise RenderError("Track yang dipilih tidak mengandung audio.")
        audio_duration = probes[audio_id]["duration"]
        if not audio_duration:
            raise RenderError("Durasi audio tidak dapat dibaca. Gunakan WAV, MP3, atau M4A yang valid.")
        if audio_duration > total + 0.2:
            raise RenderError(f"Audio berdurasi {audio_duration:.2f} detik, lebih panjang dari video {total:.2f} detik. "
                              "Perpanjang durasi shot agar narasi tidak terpotong.")
    short = project.get("render_short_edge", 540)
    long = 2 * round(short * 16 / 9 / 2)
    width, height = (short, long) if project["aspect"] == "9:16" else (long, short)
    timed_narration = (bool(project.get("narration_cues")) and audio_id is not None
                       and project.get("narration_cues_asset_id") == audio_id
                       and not any(shot.get("caption", "").strip() for shot in project["shots"]))
    srt_content = (_make_narration_srt(project["narration_cues"], total, project["aspect"])
                   if timed_narration else _make_srt(project["shots"], durations, project["aspect"]))
    if srt_content:
        check = subprocess.run([tools["ffmpeg"], "-hide_banner", "-filters"], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=20, **_popen_options())
        if not re.search(r"\bsubtitles\s", check.stdout):
            raise RenderError("Build FFmpeg ini belum memiliki filter subtitles/libass. "
                              "Gunakan build lengkap agar subtitle benar-benar terlihat pada MP4.")
    cache = root / ".render_cache"
    cache.mkdir(exist_ok=True)
    logfile_path = output.with_suffix(".log")
    temporary_output = output.with_name(output.stem + ".part-" + uuid.uuid4().hex + ".mp4")
    start_time = time.monotonic()
    cached_shots = 0
    ffmpeg_base = [tools["ffmpeg"], "-hide_banner", "-loglevel", "warning", "-nostdin", "-y",
                   "-progress", "pipe:1", "-nostats"]
    encoder = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-threads", "2", "-pix_fmt", "yuv420p"]
    try:
        with tempfile.TemporaryDirectory(prefix="render_", dir=cache) as work_name, logfile_path.open("w", encoding="utf-8") as logfile:
            work = Path(work_name)
            (work / "captions.srt").write_text(srt_content, encoding="utf-8")
            clips = []
            elapsed = 0.0
            for index, (shot, duration, frames) in enumerate(zip(project["shots"], durations, frame_counts), 1):
                _check_cancel(cancel_event)
                ident = shot["asset_id"]
                signature = {"version": 1, "source": hashes[ident], "kind": by_id[ident]["kind"],
                             "frames": frames, "fps": fps, "width": width, "height": height, "fit": "pad"}
                key = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
                cached = cache / (key + ".mp4")
                marker = cache / (key + ".json")
                valid_cache = False
                if cached.is_file() and marker.is_file():
                    try:
                        metadata = json.loads(marker.read_text(encoding="utf-8"))
                        valid_cache = (metadata.get("signature") == signature
                                       and metadata.get("size_bytes") == cached.stat().st_size
                                       and metadata.get("output_sha256") == _sha256(cached, cancel_event))
                    except (OSError, ValueError):
                        pass
                begin, span = 5 + 65 * elapsed / total, 65 * duration / total
                stage = f"shot_{index}"
                if valid_cache:
                    cached_shots += 1
                    progress(round(begin + span), stage, f"Memakai hasil shot {index} yang sudah selesai.")
                else:
                    part = work / f"shot_{index}.mp4"
                    input_args = (["-loop", "1", "-framerate", str(fps)] if by_id[ident]["kind"] == "image"
                                  else ["-stream_loop", "-1"])
                    filters = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                               f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps={fps}")
                    command = ffmpeg_base + ["-threads", "2", "-protocol_whitelist", "file,pipe"] + input_args + [
                        "-i", str(paths[ident]), "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", filters,
                        "-frames:v", str(frames), "-r", str(fps)] + encoder + [str(part)]
                    progress(round(begin), stage, f"Menyusun shot {index}/{len(project['shots'])}.")
                    _run_ffmpeg(command, work, duration,
                                lambda fraction, b=begin, s=span, n=index: progress(round(b + s * fraction), f"shot_{n}", f"Menyusun shot {n}."),
                                cancel_event, logfile)
                    info = probe_media(part, tools)
                    if not info["has_video"] or abs(info["duration"] - duration) > 0.15:
                        raise RenderError("Durasi hasil shot tidak sesuai. Lihat log render.")
                    os.replace(part, cached)
                    _atomic_json(marker, {"signature": signature, "size_bytes": cached.stat().st_size,
                                          "output_sha256": _sha256(cached, cancel_event)})
                clips.append(cached)
                elapsed += duration
            # Only generated hexadecimal basenames enter concat syntax. Relative
            # references avoid drive-letter and apostrophe escaping on Windows.
            (work / "concat.txt").write_text("".join(f"file '../{p.name}'\n" for p in clips), encoding="utf-8")
            command = ffmpeg_base + ["-threads", "2", "-protocol_whitelist", "file,pipe", "-f", "concat", "-safe", "0", "-i", "concat.txt"]
            if audio_id:
                command += ["-protocol_whitelist", "file,pipe", "-i", str(paths[audio_id])]
            command += ["-map", "0:v:0"]
            if audio_id:
                command += ["-map", "1:a:0", "-af", f"apad,atrim=end={total:.9f}", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]
            else:
                command += ["-an"]
            if srt_content:
                # cwd owns an ASCII filename; no untrusted string or Windows
                # absolute path is interpolated into the filter expression.
                font_size = 15 if project["aspect"] == "9:16" else 20
                command += ["-vf", "subtitles=filename=captions.srt:force_style='FontName=Arial,FontSize="
                            + str(font_size) + ",Outline=1.8,Shadow=0,MarginV=20,Alignment=2'"]
            command += ["-r", str(fps), "-t", f"{total:.9f}"] + encoder + ["-movflags", "+faststart", str(temporary_output)]
            progress(70, "ekspor", "Menggabungkan gambar, subtitle, dan track audio.")
            _run_ffmpeg(command, work, total,
                        lambda fraction: progress(round(70 + fraction * 28), "ekspor", "Mengekspor MP4."),
                        cancel_event, logfile)
            _check_cancel(cancel_event)
            result_probe = probe_media(temporary_output, tools)
            if not result_probe["has_video"] or abs(result_probe["duration"] - total) > 0.25:
                raise RenderError("Pemeriksaan hasil MP4 tidak lolos: gambar atau durasi tidak sesuai.")
            if audio_id and not result_probe["has_audio"]:
                raise RenderError("Pemeriksaan hasil MP4 tidak lolos: track audio hilang.")
            subtitle_path = output.with_suffix(".srt")
            manifest_path = output.with_suffix(".manifest.json")
            result = {"output_path": str(output), "subtitle_path": str(subtitle_path),
                      "manifest_path": str(manifest_path), "log_path": str(logfile_path),
                      "duration_seconds": total, "width": width, "height": height, "fps": fps,
                      "size_bytes": temporary_output.stat().st_size, "has_audio": result_probe["has_audio"],
                      "subtitles_burned": bool(srt_content), "cached_shots": cached_shots,
                      "subtitle_timing": "measured_phrases" if timed_narration else "shots",
                      "warnings": warnings, "elapsed_seconds": round(time.monotonic() - start_time, 2)}
            # Keep the old final video intact until the new video has passed checks.
            os.replace(temporary_output, output)
            subtitle_path.write_text(srt_content, encoding="utf-8")
            _atomic_json(manifest_path, {"project": project, "result": result, "source_sha256": hashes,
                                         "notes": "Local assembly; no WanGP generation or speech synthesis in this stage."})
            progress(100, "selesai", "MP4 berhasil dibuat dan diperiksa.")
            return result
    finally:
        temporary_output.unlink(missing_ok=True)
