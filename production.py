"""Produce a narrated 10–30 second video from independently generated clips.

Completed source assets are committed through ``on_asset`` immediately, while
the final timeline is returned for the caller's atomic project commit. A failed
or cancelled run can therefore reuse finished assets without replacing the
user's existing timeline or final result.
"""
from __future__ import annotations

import copy
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
import uuid

import core
import wangp_bridge


CACHE_VERSION = 1
FPS = 16
MAX_ASSETS = 200
MAX_LOG_BYTES = 20 * 1024 * 1024


def _cancel(event):
    if event.is_set():
        raise InterruptedError("Produksi dihentikan. Aset yang sudah selesai tetap tersimpan untuk percobaan berikutnya.")


def _prompt(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 6000 or "\x00" in value:
        raise ValueError("Isi prompt visual yang valid, maksimal 6.000 karakter.")
    value = " ".join(value.split())
    if value.startswith("#"):
        raise ValueError("Prompt visual jangan diawali # karena WanGP menganggapnya sebagai komentar.")
    return value


def _request(project):
    if not isinstance(project, dict) or project.get("mode") != "ai":
        raise ValueError("Produksi otomatis memerlukan proyek AI.")
    if not re.fullmatch(r"[a-f0-9]{12}", str(project.get("id", ""))):
        raise ValueError("ID proyek tidak valid.")
    settings = wangp_bridge.validate_options(project.get("generation_settings"))
    if settings["frames"] == 17:
        raise ValueError("Pilih klip 49 atau 81 frame untuk produksi 10–30 detik. Klip 17 frame dipakai untuk uji tunggal.")
    target = project.get("target_duration_seconds", 10)
    if type(target) is not int or not 10 <= target <= 30:
        raise ValueError("Target durasi produksi harus berupa bilangan bulat antara 10 dan 30 detik.")
    prompts = project.get("scene_prompts", [])
    if not isinstance(prompts, list) or len(prompts) > 10:
        raise ValueError("Daftar adegan maksimal 10 prompt.")
    prompts = [_prompt(value) for value in prompts] if prompts else [_prompt(project.get("prompt", ""))]
    voice = project.get("voiceover", {"enabled": False, "voice_id": ""})
    if not isinstance(voice, dict) or type(voice.get("enabled", False)) is not bool:
        raise ValueError("Pengaturan voiceover tidak valid.")
    voice_id = voice.get("voice_id", "")
    if not isinstance(voice_id, str) or len(voice_id) > 1000 or "\x00" in voice_id:
        raise ValueError("Pilihan suara tidak valid.")
    text = project.get("narration_text", "")
    if not isinstance(text, str) or len(text) > 1200 or "\x00" in text:
        raise ValueError("Naskah narasi maksimal 1.200 karakter.")
    text = text.strip()
    if voice.get("enabled") and not text:
        raise ValueError("Isi naskah narasi sebelum mengaktifkan voiceover. Prompt visual tidak dipakai sebagai naskah secara otomatis.")
    if (not isinstance(project.get("assets"), list) or len(project["assets"]) > MAX_ASSETS or
            any(not isinstance(asset, dict) for asset in project["assets"])):
        raise ValueError("Daftar aset proyek tidak valid atau melebihi 200 aset.")
    if project.get("aspect") not in {"16:9", "9:16"}:
        raise ValueError("Format video harus 16:9 atau 9:16.")
    return {"settings": settings, "target": target, "prompts": prompts,
            "voice_enabled": voice.get("enabled", False), "voice_id": voice_id, "text": text}


def plan_clips(target_seconds, clip_frames, prompts, voiceover_duration=0):
    """Allocate exact frame counts, never extending a source clip by looping."""
    if type(target_seconds) is not int or not 10 <= target_seconds <= 30:
        raise ValueError("Target durasi harus antara 10 dan 30 detik.")
    if clip_frames not in (49, 81) or type(clip_frames) is not int:
        raise ValueError("Produksi memerlukan klip 49 atau 81 frame.")
    if not isinstance(prompts, list) or not 1 <= len(prompts) <= 10:
        raise ValueError("Produksi memerlukan 1 sampai 10 prompt adegan.")
    if isinstance(voiceover_duration, bool) or not isinstance(voiceover_duration, (int, float)) or not math.isfinite(voiceover_duration) or not 0 <= voiceover_duration <= 30:
        raise ValueError("Narasi melebihi 30 detik atau durasinya tidak valid. Pendekkan naskah sebelum menghasilkan klip.")
    target_frames = math.ceil(max(target_seconds, voiceover_duration) * FPS)
    if target_frames > 30 * FPS:
        raise ValueError("Narasi melebihi batas produksi 30 detik. Pendekkan naskah.")
    count = max(math.ceil(target_frames / clip_frames), len(prompts))
    if count > 10:
        raise ValueError("Produksi ini membutuhkan lebih dari 10 klip.")
    each, remainder = divmod(target_frames, count)
    clips = []
    for index in range(count):
        frames = each + (1 if index < remainder else 0)
        if not 8 <= frames <= clip_frames:
            raise ValueError("Pembagian durasi klip tidak valid.")
        clips.append({"index": index, "prompt": prompts[index % len(prompts)],
                      "frames_used": frames, "duration": frames / FPS})
    return {"target_frames": target_frames, "duration_seconds": target_frames / FPS, "clips": clips}


def _key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def narration_cache_key(text, voice_id):
    return _key({"version": CACHE_VERSION, "kind": "narration", "text": text.strip(),
                 "voice_id": voice_id, "engine_version": 1})


def visual_cache_key(prompt, settings, clip_index, preset_hash=None):
    options = wangp_bridge.validate_options(settings)
    preset_hash = preset_hash or hashlib.sha256(wangp_bridge.PRESET_PATH.read_bytes()).hexdigest()
    return _key({"version": CACHE_VERSION, "kind": "visual", "preset_hash": preset_hash,
                 "prompt": _prompt(prompt), **options, "clip_index": clip_index})


def _hash(path, event):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            _cancel(event)
            digest.update(block)
    return digest.hexdigest()


def _atomic_json(path, value):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _asset_path(root, asset):
    value = asset.get("relative_path")
    if not isinstance(value, str) or "\\" in value or "\x00" in value:
        raise ValueError("Lokasi aset tidak valid.")
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts or len(relative.parts) != 2 or relative.parts[0] != "assets":
        raise ValueError("Aset harus berada di folder assets proyek.")
    path = root / relative
    if path.is_symlink() or not path.resolve().is_relative_to((root / "assets").resolve()) or not path.is_file():
        raise ValueError("Berkas aset tidak ditemukan atau lokasinya tidak valid.")
    return path


def _video_info(path, frames):
    probe = core.probe_media(path)
    streams = [s for s in probe["streams"] if s.get("codec_type") == "video"]
    if len(streams) != 1 or streams[0].get("codec_name") != "h264":
        raise ValueError("Klip hasil harus berisi satu stream video H.264.")
    stream = streams[0]
    try:
        actual_fps = float(Fraction(str(stream.get("avg_frame_rate", "0/1"))))
        actual_frames = int(stream.get("nb_frames", ""))
    except (TypeError, ValueError, ZeroDivisionError) as exc:
        raise ValueError("Jumlah frame atau kecepatan klip tidak dapat diperiksa.") from exc
    if (stream.get("width"), stream.get("height")) != (832, 480) or abs(actual_fps - FPS) > 0.001 or actual_frames != frames:
        raise ValueError("Ukuran, kecepatan, atau jumlah frame klip berbeda dari pengaturan produksi.")
    if not math.isfinite(probe["duration"]) or abs(probe["duration"] - frames / FPS) > 0.5 / FPS + 0.001:
        raise ValueError("Durasi klip berbeda dari pengaturan produksi.")
    return {"width": 832, "height": 480, "fps": FPS, "frames": actual_frames,
            "duration_seconds": probe["duration"], "size_bytes": probe["size_bytes"]}


def _cues(value, duration):
    if not isinstance(value, list) or not value or len(value) > 100:
        raise ValueError("Waktu subtitle narasi tidak tersedia atau tidak valid.")
    result = []
    previous_end = 0.0
    for cue in value:
        if not isinstance(cue, dict):
            raise ValueError("Waktu subtitle narasi tidak valid.")
        start, end, text = cue.get("start"), cue.get("end"), cue.get("text")
        if (isinstance(start, bool) or isinstance(end, bool) or
                not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or
                not math.isfinite(start) or not math.isfinite(end) or
                start < previous_end - 0.002 or start < 0 or start >= duration or end <= start or end > duration + 0.03 or
                not isinstance(text, str) or not text.strip() or len(text) > 400 or "\x00" in text):
            raise ValueError("Waktu atau teks subtitle narasi tidak valid.")
        result.append({"start": float(start), "end": min(float(end), duration), "text": text.strip()})
        previous_end = float(end)
    return result


def _audio_info(path, cues):
    probe = core.probe_media(path)
    audio = [stream for stream in probe["streams"] if stream.get("codec_type") == "audio"]
    if (len(audio) != 1 or not audio[0].get("codec_name", "").startswith("pcm_") or
            "wav" not in probe["format"].get("format_name", "").split(",") or
            not probe["has_audio"] or probe["has_video"] or not math.isfinite(probe["duration"]) or probe["duration"] <= 0):
        raise ValueError("Hasil narasi tidak berisi audio yang dapat dibaca.")
    if probe["duration"] > 30:
        raise ValueError("Narasi melebihi 30 detik. Pendekkan naskah sebelum menghasilkan klip.")
    return {"duration_seconds": probe["duration"], "size_bytes": probe["size_bytes"],
            "cues": _cues(cues, probe["duration"])}


def _find_cached(root, assets, key, kind, selected, event):
    for asset in reversed(assets):
        if asset.get("production_key") != key or asset.get("kind") != kind:
            continue
        if asset.get("source") != ("wangp" if kind == "video" else "windows_voice"):
            continue
        try:
            path = _asset_path(root, asset)
            if path.stat().st_size != asset.get("size_bytes") or _hash(path, event) != asset.get("sha256"):
                continue
            info = _video_info(path, selected["frames"]) if kind == "video" else _audio_info(path, asset.get("cues"))
            return asset, info
        except (OSError, ValueError, core.RenderError):
            continue
    return None, None


def _owned_output(source, work_dir):
    source = Path(source)
    if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(work_dir.resolve()):
        raise ValueError("Hasil generasi berada di luar folder pekerjaan.")
    return source


def _import_asset(root, source, work_dir, asset, composition, on_asset, event):
    if len(composition["assets"]) >= MAX_ASSETS:
        raise ValueError("Batas 200 aset tercapai. Buat proyek baru sebelum menghasilkan klip tambahan.")
    source = _owned_output(source, work_dir)
    _cancel(event)
    asset["id"] = uuid.uuid4().hex[:12]
    suffix = ".mp4" if asset["kind"] == "video" else ".wav"
    target = root / "assets" / (asset["id"] + suffix)
    if target.exists():
        raise RuntimeError("Nama aset bertabrakan. Coba jalankan kembali.")
    asset.update(relative_path="assets/" + target.name, size_bytes=source.stat().st_size,
                 sha256=_hash(source, event))
    moved = False
    try:
        _cancel(event)
        os.replace(source, target)
        moved = True
        _cancel(event)
        # The caller must return only after the new asset is durably saved.
        on_asset(copy.deepcopy(asset))
    except BaseException:
        if moved:
            target.unlink(missing_ok=True)
        raise
    composition["assets"].append(asset)
    return asset


def produce_video(project_dir, project, config, job_id, progress, cancel_event, on_asset):
    """Generate/resume sources, synthesize optional narration, and render MP4."""
    request = _request(project)
    if not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{12}", job_id):
        raise ValueError("ID proses tidak valid.")
    root = Path(project_dir).resolve()
    if not root.is_dir():
        raise ValueError("Folder proyek tidak ditemukan.")
    for folder in (root / "assets", root / "generation"):
        if folder.is_symlink() or not folder.resolve().is_relative_to(root):
            raise ValueError("Folder proyek tidak boleh mengarah ke luar lokasi proyek.")
        folder.mkdir(exist_ok=True)
    work = root / "generation" / job_id
    work.mkdir(parents=True, exist_ok=False)
    log_path = work / "generation.log"
    composition = copy.deepcopy(project)
    started = time.monotonic()
    counts = {"generation_count": 0, "cache_hits": 0, "voiceover_cache_hit": False}
    written = 0
    truncated = False
    _cancel(cancel_event)
    with log_path.open("x", encoding="utf-8") as log:
        def report(stage, message):
            nonlocal written, truncated
            line = f"[{str(stage)[:100]}] {str(message)[:3000]}\n"
            if written < MAX_LOG_BYTES:
                log.write(line)
                log.flush()
                written += len(line.encode("utf-8"))
            elif not truncated:
                log.write("[Studio] Log produksi dibatasi 20 MB.\n")
                log.flush()
                truncated = True
            progress(str(stage), str(message))

        try:
            report("persiapan", "Menyiapkan produksi. Klip yang sudah selesai akan dipakai kembali bila pengaturannya cocok.")
            _atomic_json(work / "settings.json", {"project_id": project["id"], **request})
            preset_hash = hashlib.sha256(wangp_bridge.PRESET_PATH.read_bytes()).hexdigest()
            audio_asset = None
            narration_duration = 0.0
            narration_cues = []
            if request["voice_enabled"]:
                import voiceover
                status = voiceover.inspect_voice(config)
                if not status.get("ready"):
                    raise RuntimeError(status.get("detail") or "Suara bahasa Indonesia belum siap.")
                voices = status.get("voices", [])
                selected_voice = request["voice_id"] or status.get("default_voice_id") or (voices[0].get("id") if voices else "")
                if not selected_voice or not any(v.get("id") == selected_voice for v in voices):
                    raise ValueError("Suara yang dipilih tidak ditemukan. Perbarui daftar suara dan pilih lagi.")
                audio_key = narration_cache_key(request["text"], selected_voice)
                audio_asset, audio_info = _find_cached(root, composition["assets"], audio_key, "audio", request["settings"], cancel_event)
                if audio_asset is not None:
                    counts["voiceover_cache_hit"] = True
                    report("narasi", "Memakai narasi yang sudah selesai dengan naskah dan suara yang sama.")
                else:
                    if len(composition["assets"]) >= MAX_ASSETS:
                        raise ValueError("Batas 200 aset tercapai. Buat proyek baru.")
                    _cancel(cancel_event)
                    report("narasi", "Membuat narasi terlebih dahulu untuk mengukur durasinya.")
                    voice_dir = work / "voiceover"
                    voice_result = voiceover.run_voiceover(config, request["text"], voice_dir, report,
                                                         cancel_event, voice_id=selected_voice)
                    if voice_result.get("voice_id") != selected_voice:
                        raise ValueError("Mesin narasi memakai suara yang berbeda dari pilihan. Produksi dihentikan.")
                    audio_path = _owned_output(voice_result["output_path"], voice_dir)
                    audio_info = _audio_info(audio_path, voice_result.get("cues"))
                    audio_asset = _import_asset(root, voice_result["output_path"], voice_dir, {
                        "kind": "audio", "source": "windows_voice", "file_name": "Narasi_" + job_id + ".wav",
                        "production_key": audio_key, "voice_id": selected_voice,
                        "voice_name": voice_result.get("voice_name", selected_voice),
                        "engine": voice_result.get("engine", "windows_voice"), **audio_info,
                    }, composition, on_asset, cancel_event)
                narration_duration, narration_cues = audio_info["duration_seconds"], audio_info["cues"]
            plan = plan_clips(request["target"], request["settings"]["frames"], request["prompts"], narration_duration)
            _atomic_json(work / "settings.json", {"project_id": project["id"], **request, "plan": plan,
                                                   "voiceover_duration": narration_duration})
            count = len(plan["clips"])
            report("rencana", f"Video {plan['duration_seconds']:.2f} detik disusun dari {count} klip. Setiap klip dipotong sesuai durasi, tanpa pengulangan gerakan.")
            shots = []
            for clip in plan["clips"]:
                _cancel(cancel_event)
                index = clip["index"]
                visual_key = visual_cache_key(clip["prompt"], request["settings"], index, preset_hash)
                asset, metadata = _find_cached(root, composition["assets"], visual_key, "video", request["settings"], cancel_event)
                if asset is not None:
                    counts["cache_hits"] += 1
                    report("klip", f"Klip {index + 1}/{count}: memakai hasil yang sudah tersimpan.")
                else:
                    if len(composition["assets"]) >= MAX_ASSETS:
                        raise ValueError("Batas 200 aset tercapai. Buat proyek baru.")
                    report("klip", f"Membuat klip {index + 1}/{count}.")
                    clip_dir = work / f"clip_{index + 1:02d}"
                    def clip_progress(stage, message, current=index + 1):
                        report(stage, f"Klip {current}/{count}: {message}")
                    generated = wangp_bridge.run_generation(config, clip["prompt"], clip_dir, clip_progress,
                                                            cancel_event, options=request["settings"])
                    video_path = _owned_output(generated["output_path"], clip_dir)
                    metadata = _video_info(video_path, request["settings"]["frames"])
                    asset = _import_asset(root, generated["output_path"], clip_dir, {
                        "kind": "video", "source": "wangp", "file_name": f"Klip_{index + 1:02d}_{job_id}.mp4",
                        "production_key": visual_key, "generation_job_id": job_id,
                        "production_clip_index": index, "prompt": clip["prompt"],
                        "preset": generated.get("preset", wangp_bridge.preset_info(request["settings"])), **metadata,
                    }, composition, on_asset, cancel_event)
                    counts["generation_count"] += 1
                if clip["duration"] > metadata["duration_seconds"] + 0.001:
                    raise ValueError("Durasi susunan melebihi klip sumber. Produksi dihentikan agar klip tidak diulang.")
                shots.append({"id": f"shot_{index + 1:02d}", "duration": clip["duration"],
                              "asset_id": asset["id"], "caption": ""})
            _cancel(cancel_event)
            composition.update(shots=shots, duration_seconds=plan["duration_seconds"], fps=FPS, aspect="16:9",
                               render_short_edge=480, audio_asset_id=audio_asset["id"] if audio_asset else None,
                               narration_cues=narration_cues,
                               narration_cues_asset_id=audio_asset["id"] if audio_asset else None,
                               generation_connected=True, stage="production")
            output = root / "output" / ("video_" + job_id + ".mp4")
            report("ekspor", "Menggabungkan klip, narasi, dan subtitle menjadi MP4.")
            rendered = core.render_project(root, composition, output,
                                            lambda percent, stage, message: report(stage, message), cancel_event)
            _cancel(cancel_event)
            result = {**rendered, "project": composition, "native_generation": False,
                      "output_url": f"/api/projects/{project['id']}/output/{output.name}",
                      "subtitles_url": f"/api/projects/{project['id']}/output/{output.with_suffix('.srt').name}",
                      "voiceover_duration": narration_duration, "clip_count": count, **counts,
                      "production_log_path": str(log_path), "settings_path": str(work / "settings.json"),
                      "production_elapsed_seconds": round(time.monotonic() - started, 2)}
            report("selesai", "Video selesai. Aset sumber dan hasil MP4 tersimpan.")
            return result
        except BaseException as exc:
            log.write("\nERROR " + str(exc) + "\n")
            log.flush()
            raise
