#!/usr/bin/env python3
"""Studio Video Lokal: local WanGP generation and FFmpeg project assembly."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_ROOT = Path(__file__).resolve().parent
VERSION = "0.3.0"
DATA_ROOT = APP_ROOT / "data"
PROJECTS_ROOT = DATA_ROOT / "projects"
STORE_LOCK = threading.RLock()
JOBS_LOCK = threading.RLock()
JOBS: dict = {}
CANCEL_EVENTS: dict = {}
JOB_THREADS: dict = {}
SESSION_TOKEN = secrets.token_urlsafe(32)
ID_RE = re.compile(r"^[a-f0-9]{12}$")
MEDIA_TYPES = {
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
    ".mp4": "video", ".mov": "video", ".mkv": "video", ".webm": "video",
    ".wav": "audio", ".mp3": "audio", ".m4a": "audio", ".aac": "audio",
    ".flac": "audio", ".ogg": "audio",
}
MAX_UPLOAD = 512 * 1024 * 1024
MAX_JSON = 1024 * 1024
HEALTH_CACHE = None
AI_DURATION = 17 / 16


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def json_write(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def load_config():
    path = APP_ROOT / "config.json"
    if not path.is_file():
        return {}
    if path.stat().st_size > 65536:
        raise ValueError("config.json terlalu besar.")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("config.json harus berupa objek JSON.")
    return data


def project_dir(project_id):
    if not isinstance(project_id, str) or not ID_RE.fullmatch(project_id):
        raise ValueError("ID proyek tidak valid.")
    path = PROJECTS_ROOT / project_id
    if not path.is_dir():
        raise FileNotFoundError("Proyek tidak ditemukan.")
    return path


def read_project(project_id):
    path = project_dir(project_id) / "project.json"
    return json.loads(path.read_text(encoding="utf-8"))


def save_project(project):
    project["updated_at"] = now()
    json_write(project_dir(project["id"]) / "project.json", project)
    return project


def finite_number(value, lo, hi, label):
    if isinstance(value, bool):
        raise ValueError(label + " harus berupa angka.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(label + " harus berupa angka.")
    if not math.isfinite(number) or not lo <= number <= hi:
        raise ValueError(f"{label} harus antara {lo:g} dan {hi:g}.")
    return number


def text_field(value, limit, label):
    if not isinstance(value, str):
        raise ValueError(label + " harus berupa teks.")
    if len(value) > limit:
        raise ValueError(f"{label} terlalu panjang (maksimal {limit} karakter).")
    if "\x00" in value:
        raise ValueError(label + " berisi karakter yang tidak valid.")
    return value.strip()


def voice_settings(value):
    if value is None:
        return {"enabled": False, "voice_id": ""}
    if not isinstance(value, dict) or set(value) - {"enabled", "voice_id"}:
        raise ValueError("Pengaturan voiceover tidak valid.")
    enabled = value.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("Pilihan voiceover harus aktif atau nonaktif.")
    return {"enabled": enabled, "voice_id": text_field(value.get("voice_id", ""), 1000, "Suara")}


def target_duration(value):
    duration = finite_number(value, 10, 30, "Target video lengkap")
    if not duration.is_integer():
        raise ValueError("Target video lengkap harus berupa detik bulat antara 10 dan 30.")
    return int(duration)


def scene_prompts(value):
    if not isinstance(value, list) or len(value) > 10:
        raise ValueError("Prompt per adegan harus berupa daftar dengan maksimal 10 adegan.")
    result = [text_field(item, 1500, "Prompt adegan") for item in value]
    if any(not item for item in result):
        raise ValueError("Prompt adegan tidak boleh kosong.")
    return result


def create_project(body):
    from wangp_bridge import validate_options
    project_id = uuid.uuid4().hex[:12]
    title = text_field(body.get("title", "Proyek baru"), 120, "Judul") or "Proyek baru"
    prompt = text_field(body.get("prompt", ""), 6000, "Prompt")
    mode = body.get("mode", "assembly")
    if mode not in {"ai", "assembly"}:
        raise ValueError("Mode proyek harus ai atau assembly.")
    aspect = "16:9" if mode == "ai" else body.get("aspect", "16:9")
    if aspect not in {"16:9", "9:16"}:
        raise ValueError("Pilih rasio 16:9 atau 9:16.")
    options = validate_options(body.get("generation_settings"))
    duration = options["frames"] / 16 if mode == "ai" else finite_number(body.get("duration_seconds", 12), 3, 30, "Durasi")
    durations = [duration] if mode == "ai" else [round(duration / 3, 3)] * 2
    if mode != "ai":
        durations.append(round(duration - sum(durations), 3))
    project = {
        "schema_version": 1, "id": project_id, "title": title, "prompt": prompt, "mode": mode,
        "created_at": now(), "updated_at": now(), "aspect": aspect,
        "duration_seconds": duration, "fps": 16 if mode == "ai" else 24,
        "render_short_edge": 480 if mode == "ai" else 540,
        "generation_settings": options,
        "target_duration_seconds": target_duration(body.get("target_duration_seconds", 10)),
        "scene_prompts": scene_prompts(body.get("scene_prompts", [])),
        "voiceover": voice_settings(body.get("voiceover")),
        "narration_text": text_field(body.get("narration_text", ""), 1200, "Naskah narasi"),
        "audio_asset_id": None, "assets": [], "last_voiceover": None,
        "shots": [
            {"id": f"shot_{i+1:02d}", "duration": durations[i],
             "caption": title if mode != "ai" and i == 0 else "", "asset_id": None}
            for i in range(len(durations))
        ],
        "stage": "generation" if mode == "ai" else "assembly",
        "generation_connected": False, "last_render": None,
    }
    path = PROJECTS_ROOT / project_id
    path.mkdir(parents=True, exist_ok=False)
    (path / "assets").mkdir()
    json_write(path / "project.json", project)
    return project


def update_project(project, body):
    from wangp_bridge import validate_options
    changed = copy.deepcopy(project)
    for key, limit, label in [("title", 120, "Judul"), ("prompt", 6000, "Prompt"),
                               ("narration_text", 1200, "Naskah narasi")]:
        if key in body:
            changed[key] = text_field(body[key], limit, label)
    if not changed["title"]:
        raise ValueError("Judul tidak boleh kosong.")
    if "generation_settings" in body:
        changed["generation_settings"] = validate_options(body["generation_settings"])
    if "target_duration_seconds" in body:
        changed["target_duration_seconds"] = target_duration(body["target_duration_seconds"])
    if "scene_prompts" in body:
        changed["scene_prompts"] = scene_prompts(body["scene_prompts"])
    if "voiceover" in body:
        changed["voiceover"] = voice_settings(body["voiceover"])
    if "aspect" in body:
        if body["aspect"] not in {"16:9", "9:16"}:
            raise ValueError("Rasio tidak valid.")
        changed["aspect"] = body["aspect"]
    assets = {a["id"]: a for a in changed["assets"]}
    if "shots" in body:
        rows = body["shots"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= 12:
            raise ValueError("Proyek membutuhkan 1 sampai 12 shot.")
        shots = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                raise ValueError("Data shot tidak valid.")
            asset_id = row.get("asset_id") or None
            if asset_id and (asset_id not in assets or assets[asset_id]["kind"] not in {"image", "video"}):
                raise ValueError(f"Aset visual shot {index+1} tidak valid.")
            shots.append({
                "id": f"shot_{index+1:02d}",
                "duration": finite_number(row.get("duration", 4), 0.5, 30, "Durasi shot"),
                "caption": text_field(row.get("caption", ""), 400, "Subtitle"),
                "asset_id": asset_id,
            })
        total = round(sum(s["duration"] for s in shots), 6)
        finite_number(total, 0.5, 30, "Total durasi")
        changed["shots"] = shots
        changed["duration_seconds"] = total
    elif "duration_seconds" in body:
        count = len(changed["shots"])
        total = finite_number(body["duration_seconds"], count * 0.5, 30, "Durasi")
        for row in changed["shots"]:
            row["duration"] = round(total / count, 3)
        changed["shots"][-1]["duration"] += total - sum(s["duration"] for s in changed["shots"])
        changed["duration_seconds"] = total
    if "audio_asset_id" in body:
        audio_id = body["audio_asset_id"] or None
        if audio_id and (audio_id not in assets or assets[audio_id]["kind"] != "audio"):
            raise ValueError("Track audio tidak valid.")
        changed["audio_asset_id"] = audio_id
        if audio_id != changed.get("narration_cues_asset_id"):
            changed.pop("narration_cues", None)
            changed.pop("narration_cues_asset_id", None)
            if audio_id and assets[audio_id].get("cues"):
                changed["narration_cues"] = copy.deepcopy(assets[audio_id]["cues"])
                changed["narration_cues_asset_id"] = audio_id
    return save_project(changed)


def public_job(job):
    return copy.deepcopy(job)


def ensure_editable(project_id):
    with JOBS_LOCK:
        if any(j["project_id"] == project_id and j["state"] in {"queued", "running"} for j in JOBS.values()):
            raise RuntimeError("Proyek sedang diproses. Tunggu selesai atau hentikan proses sebelum mengubahnya.")


def render_worker(job_id, snapshot):
    import core
    event = CANCEL_EVENTS[job_id]
    pid = snapshot["id"]
    output = project_dir(pid) / "output" / ("video_" + job_id + ".mp4")
    output.parent.mkdir(exist_ok=True)

    def progress(percent, stage, message):
        with JOBS_LOCK:
            job = JOBS[job_id]
            job.update(progress=max(0, min(99, int(percent))), stage=str(stage), message=str(message))
            if not job["log"] or job["log"][-1] != str(message):
                job["log"] = (job["log"] + [str(message)])[-40:]

    try:
        with JOBS_LOCK:
            JOBS[job_id].update(state="running", stage="persiapan", message="Memeriksa aset dan alat render.")
        result = core.render_project(project_dir(pid), snapshot, output, progress, event)
        if event.is_set():
            raise InterruptedError("Render dihentikan.")
        if not output.is_file():
            raise RuntimeError("Render selesai tanpa file MP4. Periksa log proyek.")
        output_url = f"/api/projects/{pid}/output/{output.name}"
        subtitle_url = f"/api/projects/{pid}/output/{output.with_suffix('.srt').name}"
        with STORE_LOCK, JOBS_LOCK:
            if event.is_set():
                raise InterruptedError("Render dihentikan.")
            current = read_project(pid)
            current["last_render"] = {"job_id": job_id, "output_url": output_url, "created_at": now(),
                                      "subtitles_url": subtitle_url,
                                      "duration_seconds": result["duration_seconds"],
                                      "aspect": snapshot["aspect"], "native_generation": False,
                                      "width": result["width"], "height": result["height"], "fps": result["fps"],
                                      "has_audio": result.get("has_audio", False)}
            save_project(current)
            JOBS[job_id].update(state="done", progress=100, stage="selesai",
                               message="Video selesai. Putar hasilnya sebelum memakai untuk pekerjaan berikutnya.",
                               output_url=output_url, result=result, warnings=result.get("warnings", []) if isinstance(result, dict) else [],
                               subtitles_url=subtitle_url,
                               finished_at=now())
    except Exception as exc:
        cancelled = event.is_set() or isinstance(exc, InterruptedError)
        with JOBS_LOCK:
            JOBS[job_id].update(state="cancelled" if cancelled else "error",
                               stage="dihentikan" if cancelled else "gagal",
                               message="Render dihentikan." if cancelled else str(exc),
                               error=None if cancelled else str(exc), finished_at=now())
        if not cancelled:
            print(f"Render {job_id} gagal: {exc}", file=sys.stderr)


def start_job(project):
    import core
    core.validate_project(project)
    with JOBS_LOCK:
        if any(j["state"] in {"queued", "running"} for j in JOBS.values()):
            raise RuntimeError("Ada proses yang masih berjalan. Studio menjalankan satu generasi atau ekspor pada satu waktu.")
        job_id = uuid.uuid4().hex[:12]
        job = {"id": job_id, "project_id": project["id"], "type": "render", "state": "queued", "progress": 0,
               "stage": "antrean", "message": "Menyiapkan render.", "output_url": None,
               "error": None, "log": [], "warnings": [], "created_at": now(), "cancel_requested": False,
               "log_url": f"/api/projects/{project['id']}/output/video_{job_id}.log?download=1"}
        JOBS[job_id] = job
        CANCEL_EVENTS[job_id] = threading.Event()
        thread = threading.Thread(target=render_worker, args=(job_id, copy.deepcopy(project)), daemon=True)
        JOB_THREADS[job_id] = thread
        thread.start()
        return public_job(job)


def generation_worker(job_id, snapshot, config):
    """Commit a native generated clip only after WanGP and ffprobe succeed."""
    import wangp_bridge
    from production import visual_cache_key
    event = CANCEL_EVENTS[job_id]
    pid = snapshot["id"]
    root = project_dir(pid)
    work_dir = root / "generation" / job_id
    output = root / "output" / ("video_" + job_id + ".mp4")
    asset_path = None
    committed = False

    def progress(stage, message):
        line = str(message).strip()[:2000]
        with JOBS_LOCK:
            job = JOBS[job_id]
            job.update(progress=None, stage=str(stage), message=line)
            if line and (not job["log"] or job["log"][-1] != line):
                job["log"] = (job["log"] + [line])[-40:]

    try:
        with JOBS_LOCK:
            JOBS[job_id].update(state="running", stage="persiapan", message="Memeriksa preset dan WanGP lokal.")
        result = wangp_bridge.run_generation(config, snapshot["prompt"], work_dir, progress, event,
                                            snapshot.get("generation_settings"))
        if event.is_set():
            raise InterruptedError("Generasi dihentikan.")
        result["duration_seconds"] = finite_number(result.get("duration_seconds"), 0.5, 30, "Durasi hasil WanGP")
        generated = Path(result["output_path"]).resolve()
        if not generated.is_file() or not generated.is_relative_to(work_dir.resolve()):
            raise RuntimeError("Hasil WanGP tidak berada di folder proses ini.")
        output.parent.mkdir(exist_ok=True)
        os.replace(generated, output)
        aid = uuid.uuid4().hex[:12]
        asset_path = root / "assets" / (aid + ".mp4")
        try:
            os.link(output, asset_path)
        except OSError:
            shutil.copy2(output, asset_path)
        output_url = f"/api/projects/{pid}/output/{output.name}"
        info = {
            "job_id": job_id, "output_url": output_url, "created_at": now(),
            "subtitles_url": None, "duration_seconds": result["duration_seconds"],
            "aspect": "16:9", "width": result["width"], "height": result["height"],
            "fps": result["fps"], "native_generation": True, "has_audio": result.get("has_audio", False),
        }
        warnings = []
        with STORE_LOCK, JOBS_LOCK:
            if event.is_set():
                raise InterruptedError("Generasi dihentikan.")
            current = read_project(pid)
            if len(current["assets"]) >= 200:
                raise RuntimeError("Batas 200 aset tercapai. Buat proyek AI baru.")
            previous_assets = {a["id"]: a for a in current["assets"]}
            asset = {
                "id": aid, "kind": "video", "file_name": "WanGP_" + job_id + ".mp4",
                "relative_path": "assets/" + asset_path.name, "size_bytes": asset_path.stat().st_size,
                "source": "wangp", "generation_job_id": job_id,
                "duration_seconds": result["duration_seconds"], "width": result["width"],
                "height": result["height"], "fps": result["fps"],
                "frames": result.get("frames"), "prompt": snapshot["prompt"], "production_clip_index": 0,
                "production_key": visual_cache_key(snapshot["prompt"], snapshot.get("generation_settings"), 0),
                "sha256": hashlib.sha256(asset_path.read_bytes()).hexdigest(),
            }
            current["assets"].append(asset)
            shots = current["shots"]
            # Only fill the AI slot. Never replace a manually chosen visual or a multi-shot edit.
            auto_assign = len(shots) == 1 and (
                not shots[0]["asset_id"] or previous_assets.get(shots[0]["asset_id"], {}).get("source") == "wangp")
            if auto_assign:
                shots[0]["asset_id"] = aid
                shots[0]["duration"] = result["duration_seconds"]
                current["duration_seconds"] = result["duration_seconds"]
            else:
                warnings.append("Klip AI ditambahkan ke aset. Susunan visual yang kamu pilih tetap tersimpan; pilih klip baru bila ingin memakainya dalam susunan.")
            current["generation_connected"] = True
            current["last_generation"] = {
                **info, "asset_id": aid, "prompt": snapshot["prompt"],
                "preset": result.get("preset", {}),
                "log_url": f"/api/projects/{pid}/generation/{job_id}/log?download=1",
                "settings_url": f"/api/projects/{pid}/generation/{job_id}/settings?download=1",
            }
            current["last_render"] = info
            result.update(info, output_path=str(output), asset_id=aid, project=current,
                          warnings=warnings, size_bytes=output.stat().st_size)
            save_project(current)
            committed = True
            JOBS[job_id].update(state="done", progress=100, stage="selesai",
                               message="Klip AI selesai dan tersimpan sebagai aset. MP4 asli siap diputar atau diunduh.",
                               output_url=output_url, subtitles_url=None, result=result,
                               warnings=warnings, finished_at=now())
    except Exception as exc:
        if not committed:
            if asset_path is not None:
                asset_path.unlink(missing_ok=True)
            output.unlink(missing_ok=True)
        cancelled = event.is_set() or isinstance(exc, InterruptedError)
        message = "Generasi dihentikan. Hasil proyek sebelumnya tetap tersimpan." if cancelled else str(exc)
        # Keep a readable report even when validation failed before the bridge opened its log.
        try:
            work_dir.mkdir(parents=True, exist_ok=True)
            with (work_dir / "generation.log").open("a", encoding="utf-8") as log:
                log.write("\nStudio: " + message + "\n")
        except OSError:
            pass
        with JOBS_LOCK:
            JOBS[job_id].update(state="cancelled" if cancelled else "error", progress=None,
                               stage="dihentikan" if cancelled else "gagal", message=message,
                               error=None if cancelled else str(exc), finished_at=now())
        if not cancelled:
            print(f"Generasi {job_id} gagal: {exc}", file=sys.stderr)


def start_generation(project):
    import core
    import wangp_bridge
    wangp_bridge.validate_options(project.get("generation_settings"))
    if project.get("mode") != "ai":
        raise ValueError("Buat proyek dengan mode Video AI untuk menjalankan WanGP.")
    if not text_field(project.get("prompt", ""), 6000, "Prompt"):
        raise ValueError("Isi prompt adegan sebelum melakukan generasi.")
    if len(project.get("assets", [])) >= 200:
        raise ValueError("Batas 200 aset tercapai. Buat proyek AI baru.")
    config = load_config()
    with JOBS_LOCK:
        if any(j["state"] in {"queued", "running"} for j in JOBS.values()):
            raise RuntimeError("Ada proses yang masih berjalan. Studio menjalankan satu generasi atau ekspor pada satu waktu.")
        if not core.find_tools().get("ffprobe"):
            raise RuntimeError("ffprobe belum ditemukan. Diperlukan untuk memeriksa hasil WanGP.")
        readiness = wangp_bridge.inspect_wangp(config)
        if not readiness["ready"]:
            raise RuntimeError(readiness["detail"])
        job_id = uuid.uuid4().hex[:12]
        pid = project["id"]
        job = {
            "id": job_id, "project_id": pid, "type": "generation", "state": "queued", "progress": None,
            "stage": "antrean", "message": "Menyiapkan generasi WanGP lokal.", "output_url": None,
            "error": None, "log": [], "warnings": [], "created_at": now(), "cancel_requested": False,
            "log_url": f"/api/projects/{pid}/generation/{job_id}/log?download=1",
            "settings_url": f"/api/projects/{pid}/generation/{job_id}/settings?download=1",
        }
        JOBS[job_id] = job
        CANCEL_EVENTS[job_id] = threading.Event()
        thread = threading.Thread(target=generation_worker, args=(job_id, copy.deepcopy(project), config), daemon=True)
        JOB_THREADS[job_id] = thread
        thread.start()
        return public_job(job)


def _job_message(job_id, stage, message):
    line = str(message).strip()[:2000]
    with JOBS_LOCK:
        job = JOBS[job_id]
        job.update(progress=None, stage=str(stage), message=line)
        if line and (not job["log"] or job["log"][-1] != line):
            job["log"] = (job["log"] + [line])[-40:]


def _start_extra_job(project, kind, worker, config):
    with JOBS_LOCK:
        if any(j["state"] in {"queued", "running"} for j in JOBS.values()):
            raise RuntimeError("Ada proses yang masih berjalan. Tunggu selesai atau hentikan proses sebelumnya.")
        job_id, pid = uuid.uuid4().hex[:12], project["id"]
        log_kind = "voiceover" if kind == "voiceover" else "generation"
        job = {
            "id": job_id, "project_id": pid, "type": kind, "state": "queued", "progress": None,
            "stage": "antrean", "message": "Menyiapkan proses lokal.", "output_url": None,
            "error": None, "log": [], "warnings": [], "created_at": now(), "cancel_requested": False,
            "log_url": f"/api/projects/{pid}/{log_kind}/{job_id}/log?download=1",
        }
        JOBS[job_id] = job
        CANCEL_EVENTS[job_id] = threading.Event()
        thread = threading.Thread(target=worker, args=(job_id, copy.deepcopy(project), config), daemon=True)
        JOB_THREADS[job_id] = thread
        thread.start()
        return public_job(job)


def _voice_readiness(project, config):
    import voiceover
    if not text_field(project.get("narration_text", ""), 1200, "Naskah narasi"):
        raise ValueError("Isi naskah narasi bahasa Indonesia terlebih dahulu.")
    settings = voice_settings(project.get("voiceover"))
    status = voiceover.inspect_voice(config)
    if not status.get("ready"):
        raise RuntimeError(status["detail"])
    if settings["voice_id"] and not any(v["id"] == settings["voice_id"] for v in status.get("voices", [])):
        raise ValueError("Suara yang dipilih sudah tidak tersedia. Periksa ulang perangkat dan pilih suara bahasa Indonesia.")
    return status


def start_voiceover(project):
    if len(project["assets"]) >= 200:
        raise ValueError("Batas 200 aset tercapai. Buat proyek baru.")
    config = load_config()
    _voice_readiness(project, config)
    return _start_extra_job(project, "voiceover", voiceover_worker, config)


def voiceover_worker(job_id, snapshot, config):
    import voiceover
    from production import narration_cache_key
    pid, event = snapshot["id"], CANCEL_EVENTS[job_id]
    root = project_dir(pid)
    work_dir = root / "voiceover" / job_id
    asset_path = None
    committed = False
    try:
        with JOBS_LOCK:
            JOBS[job_id].update(state="running")
        result = voiceover.run_voiceover(config, snapshot["narration_text"], work_dir,
                                         lambda stage, message: _job_message(job_id, stage, message),
                                         event, voice_id=voice_settings(snapshot.get("voiceover"))["voice_id"])
        source = Path(result["output_path"]).resolve()
        if not source.is_file() or not source.is_relative_to(work_dir.resolve()):
            raise RuntimeError("Hasil suara tidak berada di folder proses ini.")
        aid = uuid.uuid4().hex[:12]
        asset_path = root / "assets" / (aid + ".wav")
        os.replace(source, asset_path)
        asset = {"id": aid, "kind": "audio", "source": "windows_voice",
                 "file_name": "Narasi_" + job_id + ".wav", "relative_path": "assets/" + asset_path.name,
                 "size_bytes": asset_path.stat().st_size, "duration_seconds": result["duration_seconds"],
                 "cues": result["cues"], "voice_id": result["voice_id"], "voice_name": result["voice_name"],
                 "text": snapshot["narration_text"], "sha256": hashlib.sha256(asset_path.read_bytes()).hexdigest(),
                 "production_key": narration_cache_key(snapshot["narration_text"], result["voice_id"])}
        info = {"job_id": job_id, "asset_id": aid, "audio_url": f"/api/projects/{pid}/assets/{aid}",
                "duration_seconds": result["duration_seconds"], "voice_id": result["voice_id"],
                "voice_name": result["voice_name"], "text": snapshot["narration_text"],
                "cues": result["cues"], "created_at": now(), "engine": "windows", "offline": True}
        with STORE_LOCK, JOBS_LOCK:
            if event.is_set():
                raise InterruptedError("Pembuatan suara dihentikan.")
            current = read_project(pid)
            current["assets"].append(asset)
            current["audio_asset_id"] = aid
            current["narration_cues"] = copy.deepcopy(result["cues"])
            current["narration_cues_asset_id"] = aid
            current["last_voiceover"] = info
            save_project(current)
            committed = True
            result.update(info, output_path=str(asset_path), project=current)
            JOBS[job_id].update(state="done", progress=100, stage="selesai", result=result,
                               message="Voiceover bahasa Indonesia siap didengarkan dan dipakai sebagai track audio.",
                               audio_url=info["audio_url"], finished_at=now())
    except Exception as exc:
        if asset_path is not None and not committed:
            asset_path.unlink(missing_ok=True)
        _extra_job_failed(job_id, pid, event, exc, work_dir / "voiceover.log")


def start_production(project):
    import core
    import wangp_bridge
    if project.get("mode") != "ai":
        raise ValueError("Buat proyek AI untuk membuat video lengkap melalui WanGP.")
    options = wangp_bridge.validate_options(project.get("generation_settings"))
    if options["frames"] == 17:
        raise ValueError("Untuk video lengkap, pilih klip sekitar 3 atau 5 detik. Klip 1 detik dipakai untuk uji sambungan.")
    target_duration(project.get("target_duration_seconds", 10))
    scenes = scene_prompts(project.get("scene_prompts", []))
    if not scenes and not text_field(project.get("prompt", ""), 6000, "Prompt"):
        raise ValueError("Isi prompt utama atau prompt per adegan terlebih dahulu.")
    assets = {a["id"]: a for a in project["assets"]}
    if any(shot.get("asset_id") and assets.get(shot["asset_id"], {}).get("source") != "wangp" for shot in project["shots"]):
        raise ValueError("Proyek ini memiliki visual yang kamu pilih secara manual. Gunakan Ekspor susunan, atau buat proyek AI baru untuk video lengkap.")
    audio_id = project.get("audio_asset_id")
    if audio_id and assets.get(audio_id, {}).get("source") != "windows_voice":
        raise ValueError("Proyek ini memakai track audio manual. Gunakan Ekspor susunan, atau buat proyek AI baru untuk produksi otomatis.")
    if len(assets) >= 200:
        raise ValueError("Batas 200 aset tercapai. Buat proyek baru.")
    tools = core.find_tools()
    if not all(tools.get(name) for name in ("ffmpeg", "ffprobe")):
        raise RuntimeError("FFmpeg dan ffprobe diperlukan untuk video lengkap.")
    config = load_config()
    if voice_settings(project.get("voiceover"))["enabled"]:
        _voice_readiness(project, config)
    status = wangp_bridge.inspect_wangp(config)
    if not status["ready"]:
        raise RuntimeError(status["detail"])
    return _start_extra_job(project, "production", production_worker, config)


def production_worker(job_id, snapshot, config):
    import production
    pid, event = snapshot["id"], CANCEL_EVENTS[job_id]
    root = project_dir(pid)

    def on_asset(asset):
        if not ID_RE.fullmatch(asset.get("id", "")):
            raise RuntimeError("ID aset hasil tidak valid.")
        path = (root / asset["relative_path"]).resolve()
        if not path.is_relative_to((root / "assets").resolve()) or not path.is_file():
            raise RuntimeError("Hasil proses tidak berada di folder aset.")
        with STORE_LOCK, JOBS_LOCK:
            if event.is_set():
                raise InterruptedError("Pembuatan video dihentikan.")
            current = read_project(pid)
            if not any(a["id"] == asset["id"] for a in current["assets"]):
                if len(current["assets"]) >= 200:
                    raise RuntimeError("Batas 200 aset tercapai. Klip sebelumnya tetap tersimpan.")
                current["assets"].append(copy.deepcopy(asset))
                save_project(current)

    try:
        with JOBS_LOCK:
            JOBS[job_id].update(state="running")
        result = production.produce_video(root, snapshot, config, job_id,
                                          lambda stage, message: _job_message(job_id, stage, message),
                                          event, on_asset)
        composition = result["project"]
        output = root / "output" / ("video_" + job_id + ".mp4")
        if not output.is_file():
            raise RuntimeError("Produksi selesai tanpa MP4 yang dapat dibaca.")
        output_url = f"/api/projects/{pid}/output/{output.name}"
        subtitles_url = f"/api/projects/{pid}/output/{output.with_suffix('.srt').name}"
        info = {"job_id": job_id, "output_url": output_url, "subtitles_url": subtitles_url,
                "created_at": now(), "duration_seconds": result["duration_seconds"],
                "aspect": composition["aspect"], "width": result["width"], "height": result["height"],
                "fps": result["fps"], "native_generation": False, "production": True,
                "has_audio": result.get("has_audio", False)}
        with STORE_LOCK, JOBS_LOCK:
            if event.is_set():
                raise InterruptedError("Pembuatan video dihentikan.")
            current = read_project(pid)
            composition["assets"] = current["assets"]
            composition["last_render"] = info
            composition["generation_connected"] = True
            audio = next((a for a in composition["assets"] if a["id"] == composition.get("audio_asset_id")), None)
            if audio and audio.get("source") == "windows_voice":
                composition["last_voiceover"] = {
                    "job_id": job_id, "asset_id": audio["id"], "audio_url": f"/api/projects/{pid}/assets/{audio['id']}",
                    "duration_seconds": audio["duration_seconds"], "voice_id": audio.get("voice_id", ""),
                    "voice_name": audio.get("voice_name", "Suara Windows"), "text": snapshot["narration_text"],
                    "cues": audio.get("cues", []), "created_at": now(), "engine": "windows", "offline": True,
                }
            save_project(composition)
            result.update(info, project=composition)
            JOBS[job_id].update(state="done", progress=100, stage="selesai", result=result,
                               output_url=output_url, subtitles_url=subtitles_url,
                               warnings=result.get("warnings", []), finished_at=now(),
                               message="Video lengkap selesai. Putar untuk meninjau visual, narasi, dan subtitle.")
    except Exception as exc:
        _extra_job_failed(job_id, pid, event, exc, root / "generation" / job_id / "generation.log")


def _extra_job_failed(job_id, pid, event, exc, log_path):
    cancelled = event.is_set() or isinstance(exc, InterruptedError)
    message = ("Proses dihentikan. Aset yang sudah selesai dan hasil sebelumnya tetap tersimpan."
               if cancelled else str(exc))
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write("\nStudio: " + message + "\n")
    except OSError:
        pass
    with STORE_LOCK, JOBS_LOCK:
        current = read_project(pid)
        JOBS[job_id].update(state="cancelled" if cancelled else "error", progress=None,
                           stage="dihentikan" if cancelled else "gagal", message=message,
                           error=None if cancelled else str(exc), result={"project": current}, finished_at=now())
    if not cancelled:
        print(f"Proses {job_id} gagal: {exc}", file=sys.stderr)


def diagnostics_report():
    from diagnostics import collect_diagnostics
    result = collect_diagnostics(load_config())
    result.update(studio_version=VERSION, stage="3 - WanGP, voiceover Windows lokal, dan video lengkap")
    return result


def health(refresh=False):
    global HEALTH_CACHE
    if refresh or HEALTH_CACHE is None or time.monotonic() - HEALTH_CACHE[0] > 20:
        import core
        import wangp_bridge
        import voiceover
        tools = core.find_tools()
        required = [
            {"name": "Python", "ok": sys.version_info >= (3, 10), "detail": sys.version.split()[0]},
            {"name": "FFmpeg", "ok": bool(tools.get("ffmpeg")), "detail": str(tools.get("ffmpeg") or "Belum ditemukan. Lihat panduan MULAI_DI_SINI.md.")},
            {"name": "ffprobe", "ok": bool(tools.get("ffprobe")), "detail": str(tools.get("ffprobe") or "Belum ditemukan. Diperlukan untuk memeriksa media.")},
        ]
        try:
            wangp = wangp_bridge.inspect_wangp(load_config())
        except (ValueError, OSError) as exc:
            wangp = {"ready": False, "installed": False, "web_ui_running": False, "detail": str(exc)}
        try:
            voice = voiceover.inspect_voice(load_config())
        except (ValueError, RuntimeError, OSError) as exc:
            voice = {"ready": False, "engine": "windows", "offline": True, "voices": [], "detail": str(exc)}
        HEALTH_CACHE = (time.monotonic(), {
            "ok": all(item["ok"] for item in required), "version": VERSION, "checks": required,
            "capabilities": {"ffmpeg": bool(tools.get("ffmpeg")), "ffprobe": bool(tools.get("ffprobe")),
                             "wan_connected": wangp["ready"], "tts_connected": voice["ready"]},
            "wangp": wangp, "voice": voice,
        })
    return HEALTH_CACHE[1]


class Handler(BaseHTTPRequestHandler):
    server_version = "StudioVideoLokal/0.3"
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        if args and str(args[0]).startswith(("GET /api/jobs", "GET /api/health")):
            return
        print("%s %s" % (self.log_date_time_string(), format % args))

    def send_json(self, payload, status=200, attachment=None):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.end_headers()
        self.wfile.write(data)

    def check_origin(self, mutation=False):
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:
            raise PermissionError("Host tidak diizinkan. Buka alamat lokal Studio.")
        origin = self.headers.get("Origin")
        if origin and origin not in {"http://" + h for h in hosts}:
            raise PermissionError("Permintaan harus berasal dari halaman Studio lokal.")
        if mutation and not secrets.compare_digest(self.headers.get("X-Studio-Token", ""), SESSION_TOKEN):
            raise PermissionError("Sesi berubah. Muat ulang halaman Studio.")

    def body_json(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Ukuran permintaan tidak valid.")
        if size < 0 or size > MAX_JSON:
            raise ValueError("Permintaan terlalu besar.")
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ValueError("Permintaan terputus.")
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("Data JSON tidak valid.")
        if not isinstance(body, dict):
            raise ValueError("Permintaan harus berupa objek JSON.")
        return body

    def serve_file(self, path, content_type=None, download=False):
        if not path.is_file():
            raise FileNotFoundError("File tidak ditemukan.")
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        range_header = self.headers.get("Range")
        if range_header and size:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not match or not any(match.groups()):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            first, last = match.groups()
            if first:
                start = int(first)
                end = min(int(last), size - 1) if last else size - 1
            else:
                start = max(0, size - int(last))
            if start >= size or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(max(0, end - start + 1)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        if path.suffix == ".html":
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'")
        self.end_headers()
        try:
            with path.open("rb") as stream:
                stream.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = stream.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def handle_request(self, method):
        try:
            self.check_origin(mutation=method != "GET")
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            parts = path.strip("/").split("/")
            query = urllib.parse.parse_qs(parsed.query)
            if method == "GET" and path in {"/", "/index.html", "/app.js", "/style.css"}:
                name = "index.html" if path == "/" else path[1:]
                self.serve_file(APP_ROOT / "web" / name)
                return
            if method == "GET" and path == "/favicon.ico":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/api/session" and method == "GET":
                self.send_json({"token": SESSION_TOKEN})
                return
            if path == "/api/health" and method == "GET":
                self.send_json(health(refresh=query.get("refresh") == ["1"]))
                return
            if path == "/api/diagnostics" and method == "GET":
                report = diagnostics_report()
                json_write(APP_ROOT / "CEK_LAPTOP.json", report)
                self.send_json(report, attachment="CEK_LAPTOP.json")
                return
            if path == "/api/projects":
                with STORE_LOCK:
                    if method == "GET":
                        projects = []
                        for item in PROJECTS_ROOT.glob("*/project.json"):
                            try:
                                data = json.loads(item.read_text(encoding="utf-8"))
                                if ID_RE.fullmatch(data.get("id", "")):
                                    projects.append(data)
                            except (OSError, ValueError, TypeError):
                                continue
                        projects.sort(key=lambda p: p.get("updated_at", ""), reverse=True)
                        self.send_json({"projects": projects})
                        return
                    if method == "POST":
                        self.send_json({"project": create_project(self.body_json())}, 201)
                        return
            if path == "/api/demo" and method == "POST":
                self.body_json()
                from demo import create_demo
                with STORE_LOCK:
                    project = create_project({"title": "Contoh alur ekspor lokal", "aspect": "16:9", "duration_seconds": 9,
                                              "prompt": "Proyek contoh untuk menguji aset, subtitle, audio uji, dan ekspor. Bukan hasil generasi WanGP."})
                    project = create_demo(project_dir(project["id"]), project)
                    save_project(project)
                self.send_json({"project": project}, 201)
                return
            if len(parts) >= 3 and parts[:2] == ["api", "projects"]:
                pid = parts[2]
                with STORE_LOCK:
                    project = read_project(pid)
                if len(parts) == 3 and method == "GET":
                    self.send_json({"project": project})
                    return
                if len(parts) == 3 and method == "PUT":
                    body = self.body_json()
                    with STORE_LOCK:
                        ensure_editable(pid)
                        self.send_json({"project": update_project(read_project(pid), body)})
                    return
                if len(parts) == 4 and parts[3] == "render" and method == "POST":
                    self.body_json()
                    with STORE_LOCK:
                        self.send_json({"job": start_job(read_project(pid))}, 202)
                    return
                if len(parts) == 4 and parts[3] == "generate" and method == "POST":
                    body = self.body_json()
                    if body:
                        raise ValueError("Generasi memakai prompt proyek dan preset bawaan. Simpan prompt proyek terlebih dahulu.")
                    with STORE_LOCK:
                        self.send_json({"job": start_generation(read_project(pid))}, 202)
                    return
                if len(parts) == 4 and parts[3] in {"voiceover", "produce"} and method == "POST":
                    if self.body_json():
                        raise ValueError("Simpan pengaturan proyek terlebih dahulu; proses memakai pengaturan proyek yang tersimpan.")
                    with STORE_LOCK:
                        starter = start_voiceover if parts[3] == "voiceover" else start_production
                        self.send_json({"job": starter(read_project(pid))}, 202)
                    return
                if len(parts) == 4 and parts[3] == "assets" and method == "POST":
                    self.upload_asset(pid, query)
                    return
                if len(parts) == 5 and parts[3] == "assets" and method == "GET":
                    asset = next((a for a in project["assets"] if a["id"] == parts[4]), None)
                    if not asset:
                        raise FileNotFoundError("Aset tidak ditemukan.")
                    asset_path = (project_dir(pid) / asset["relative_path"]).resolve()
                    if not asset_path.is_relative_to((project_dir(pid) / "assets").resolve()):
                        raise PermissionError("Lokasi aset tidak valid.")
                    self.serve_file(asset_path, download=query.get("download") == ["1"])
                    return
                if len(parts) == 5 and parts[3] == "output" and method == "GET":
                    name = parts[4]
                    if not re.fullmatch(r"video_[a-f0-9]{12}\.(mp4|srt|manifest\.json|log)", name):
                        raise ValueError("Nama hasil tidak valid.")
                    self.serve_file(project_dir(pid) / "output" / name, download=query.get("download") == ["1"])
                    return
                if len(parts) == 6 and parts[3] == "generation" and method == "GET":
                    if not ID_RE.fullmatch(parts[4]) or parts[5] not in {"log", "settings"}:
                        raise ValueError("Berkas proses tidak valid.")
                    name = "generation.log" if parts[5] == "log" else "settings.json"
                    kind = "text/plain; charset=utf-8" if parts[5] == "log" else "application/json; charset=utf-8"
                    self.serve_file(project_dir(pid) / "generation" / parts[4] / name,
                                    content_type=kind, download=query.get("download") == ["1"])
                    return
                if len(parts) == 6 and parts[3] == "voiceover" and method == "GET":
                    if not ID_RE.fullmatch(parts[4]) or parts[5] not in {"log", "cues"}:
                        raise ValueError("Berkas narasi tidak valid.")
                    name = "voiceover.log" if parts[5] == "log" else "cues.json"
                    kind = "text/plain; charset=utf-8" if parts[5] == "log" else "application/json; charset=utf-8"
                    self.serve_file(project_dir(pid) / "voiceover" / parts[4] / name,
                                    content_type=kind, download=query.get("download") == ["1"])
                    return
            if len(parts) >= 3 and parts[:2] == ["api", "jobs"]:
                with JOBS_LOCK:
                    job = JOBS.get(parts[2])
                    if not job:
                        raise FileNotFoundError("Proses tidak ditemukan. Proyek tetap tersimpan.")
                    if len(parts) == 3 and method == "GET":
                        self.send_json({"job": public_job(job)})
                        return
                    if len(parts) == 4 and parts[3] == "cancel" and method == "POST":
                        self.body_json()
                        if job["state"] in {"running", "queued"}:
                            CANCEL_EVENTS[job["id"]].set()
                            job["message"] = "Menghentikan proses dengan aman..."
                            job["cancel_requested"] = True
                        self.send_json({"job": public_job(job)})
                        return
            raise FileNotFoundError("Halaman tidak ditemukan.")
        except PermissionError as exc:
            self.close_connection = True
            self.send_json({"error": str(exc)}, 403)
        except FileNotFoundError as exc:
            self.close_connection = True
            self.send_json({"error": str(exc)}, 404)
        except (ValueError, TypeError, KeyError) as exc:
            self.close_connection = True
            self.send_json({"error": str(exc)}, 400)
        except RuntimeError as exc:
            self.close_connection = True
            self.send_json({"error": str(exc)}, 409)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            self.close_connection = True
            self.send_json({"error": "Terjadi kesalahan. Lihat terminal Studio untuk rincian."}, 500)

    def upload_asset(self, pid, query):
        name = query.get("name", [""])[0]
        if not name or len(name) > 240:
            raise ValueError("Nama file tidak valid.")
        name = name.replace("\\", "/").split("/")[-1]
        suffix = Path(name).suffix.lower()
        kind = MEDIA_TYPES.get(suffix)
        if not kind:
            raise ValueError("Gunakan PNG/JPG/WEBP, MP4/MOV/MKV/WEBM, atau WAV/MP3/M4A/AAC/FLAC/OGG.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Ukuran file tidak valid.")
        if not 0 < size <= MAX_UPLOAD:
            raise ValueError("Ukuran file harus lebih dari 0 dan maksimal 512 MB.")
        ensure_editable(pid)
        aid = uuid.uuid4().hex[:12]
        target = project_dir(pid) / "assets" / (aid + suffix)
        temp = target.with_suffix(target.suffix + ".upload")
        persisted = False
        try:
            with temp.open("wb") as dest:
                remaining = size
                while remaining:
                    chunk = self.rfile.read(min(256 * 1024, remaining))
                    if not chunk:
                        raise ValueError("Unggahan terputus. Coba lagi.")
                    dest.write(chunk)
                    remaining -= len(chunk)
            with STORE_LOCK:
                ensure_editable(pid)
                os.replace(temp, target)
                project = read_project(pid)
                asset = {"id": aid, "kind": kind, "file_name": name,
                         "relative_path": "assets/" + target.name, "size_bytes": size}
                project["assets"].append(asset)
                if kind == "audio" and not project["audio_asset_id"]:
                    project["audio_asset_id"] = aid
                elif kind in {"image", "video"}:
                    free_shot = next((s for s in project["shots"] if not s["asset_id"]), None)
                    if free_shot:
                        free_shot["asset_id"] = aid
                save_project(project)
                persisted = True
            self.send_json({"project": project, "asset": asset}, 201)
        except Exception:
            if not persisted:
                target.unlink(missing_ok=True)
            raise
        finally:
            temp.unlink(missing_ok=True)

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def do_PUT(self):
        self.handle_request("PUT")


def main():
    global DATA_ROOT, PROJECTS_ROOT
    parser = argparse.ArgumentParser(description="Studio Video Lokal - tahap 3")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--check", action="store_true", help="Simpan laporan CEK_LAPTOP.json")
    parser.add_argument("--demo", action="store_true", help="Buat dan render contoh melalui CLI")
    parser.add_argument("--data-dir", type=Path, help="Folder data terpisah, misalnya untuk pengujian")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        print("Studio membutuhkan Python 3.10 atau lebih baru.", file=sys.stderr)
        return 1
    if args.data_dir:
        DATA_ROOT = args.data_dir.resolve()
        PROJECTS_ROOT = DATA_ROOT / "projects"
    PROJECTS_ROOT.mkdir(parents=True, exist_ok=True)
    if args.check:
        report = diagnostics_report()
        output = APP_ROOT / "CEK_LAPTOP.json"
        json_write(output, report)
        for item in report.get("checks", []):
            print(("[OK] " if item.get("ok") else "[CEK] ") + item["name"] + ": " + item["detail"])
        print("\nLaporan tersimpan: " + str(output))
        return 0
    if args.demo:
        import core
        from demo import create_demo
        p = create_project({"title": "Contoh alur ekspor lokal", "duration_seconds": 9})
        p = create_demo(project_dir(p["id"]), p)
        save_project(p)
        out = project_dir(p["id"]) / "output" / ("video_" + uuid.uuid4().hex[:12] + ".mp4")
        out.parent.mkdir(exist_ok=True)
        result = core.render_project(project_dir(p["id"]), p, out,
                                     lambda n, s, m: print(f"{n:3d}% {s}: {m}", flush=True),
                                     threading.Event())
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print(str(out))
        return 0
    server = None
    for port in range(args.port, min(args.port + 10, 65536)):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except PermissionError as exc:
            print("Lingkungan ini tidak mengizinkan server lokal: " + str(exc), file=sys.stderr)
            return 1
        except OSError:
            continue
    if server is None:
        print("Port lokal sedang dipakai. Jalankan dengan --port 8877.", file=sys.stderr)
        return 1
    server.daemon_threads = True
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"\nStudio Video Lokal {VERSION}\nBuka: {url}\nData proyek: {PROJECTS_ROOT}\n")
    print("Biarkan terminal ini terbuka. Ctrl+C untuk menutup Studio.\n")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\nMenutup Studio...")
    finally:
        for event in CANCEL_EVENTS.values():
            event.set()
        for worker in JOB_THREADS.values():
            worker.join(timeout=20)
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

