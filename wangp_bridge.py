"""Run an existing local WanGP installation using its documented headless CLI.

The supplied preset is the user's successful export. No dependency installation,
model download, source update, web service, or speech synthesis is performed here.
The full native output is verified before the caller imports it into a project.
"""
from __future__ import annotations

import ast
from collections import deque
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import queue
import re
import signal
import socket
import subprocess
import threading
import time

import core


APP_ROOT = Path(__file__).resolve().parent
PRESET_PATH = APP_ROOT / "presets" / "wan21_1_3b_tested.json"
DEFAULT_WANGP_DIR = r"D:\Open-Generative-AI\WanGP"
REQUIRED_FLAGS = frozenset({"--process", "--output-dir", "--dry-run", "--offline",
                            "--profile", "--attention"})
PROCESS_TIMEOUT_SECONDS = 7200
DRY_RUN_TIMEOUT_SECONDS = 900
MAX_LOG_BYTES = 20 * 1024 * 1024
ALLOWED_FRAMES = (17, 49, 81)
ALLOWED_STEPS = (10, 20, 30)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


class GenerationError(RuntimeError):
    def __init__(self, message, *, log_path=None, settings_path=None):
        super().__init__(message)
        self.log_path = str(log_path) if log_path else None
        self.settings_path = str(settings_path) if settings_path else None


class GenerationCancelled(InterruptedError):
    def __init__(self, message="Generasi dibatalkan. Aset sebelumnya tetap tersimpan.",
                 *, log_path=None, settings_path=None):
        super().__init__(message)
        self.log_path = str(log_path) if log_path else None
        self.settings_path = str(settings_path) if settings_path else None


def _preset():
    try:
        if PRESET_PATH.stat().st_size > 64 * 1024:
            raise ValueError("ukuran preset tidak sesuai")
        value = json.loads(PRESET_PATH.read_text(encoding="utf-8-sig"))
        expected = {"model_type": "t2v_1.3B", "resolution": "832x480",
                    "video_length": 17, "num_inference_steps": 10,
                    "repeat_generation": 1, "image_mode": 0}
        if not isinstance(value, dict) or any(value.get(k) != v for k, v in expected.items()):
            raise ValueError("model, resolusi, frame, atau langkah berbeda dari preset yang telah diuji")
        # This bridge deliberately accepts no LoRA, media reference, enhancer or
        # arbitrary overrides from the web request or from an edited preset.
        for key in ("activated_loras", "overrides", "prompt_enhancer", "image_prompt_type",
                    "video_prompt_type", "audio_prompt_type", "config", "output_filename"):
            if value.get(key):
                raise ValueError("preset berisi opsi tambahan yang belum didukung: " + key)
        return value
    except (OSError, ValueError, TypeError) as exc:
        raise GenerationError("Preset WanGP tidak dapat dibaca: " + str(exc)) from exc


def validate_options(options=None):
    """Accept the small set of supported clip controls; never arbitrary settings."""
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise ValueError("Pengaturan generasi harus berupa objek dengan frames dan steps.")
    if set(options) - {"frames", "steps"}:
        raise ValueError("Pengaturan generasi hanya mendukung frames dan steps.")
    frames, steps = options.get("frames", 17), options.get("steps", 10)
    if type(frames) is not int or frames not in ALLOWED_FRAMES:
        raise ValueError("Pilih jumlah frame 17, 49, atau 81.")
    if type(steps) is not int or steps not in ALLOWED_STEPS:
        raise ValueError("Pilih jumlah langkah 10, 20, atau 30.")
    return {"frames": frames, "steps": steps}


def preset_info(options=None):
    """Display values for a selected clip; model and resolution stay unchanged."""
    selected = validate_options(options)
    return {"model": "Wan2.1 Text2video 1.3B", "model_type": "t2v_1.3B",
            "width": 832, "height": 480, **selected,
            "fps": 16, "duration_seconds": selected["frames"] / 16,
            "profile": 5, "attention": "sdpa", "offline": True}


def _path_value(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 4096 or "\x00" in value:
        raise GenerationError(label + " harus berupa path lokal yang valid.")
    return Path(value.strip()).expanduser()


def _paths(config):
    if not isinstance(config, dict):
        raise GenerationError("Konfigurasi Studio tidak valid.")
    folder = _path_value(config.get("wangp_dir") or DEFAULT_WANGP_DIR, "Folder WanGP")
    interpreter = config.get("wangp_python") or str(folder / ".venv" / "Scripts" / "python.exe")
    python = _path_value(interpreter, "Python WanGP")
    port = config.get("wangp_port", 7860)
    if type(port) is not int or not 1 <= port <= 65535:
        raise GenerationError("wangp_port harus berupa angka antara 1 dan 65535.")
    return folder, python, port


def _declared_flags(folder):
    """Inspect local declarations without importing or executing WanGP."""
    flags = set()
    inspected = []
    errors = []
    for source in (folder / "shared" / "cli_args.py", folder / "wgp.py"):
        if not source.is_file():
            continue
        try:
            if source.stat().st_size > 16 * 1024 * 1024:
                raise ValueError("berkas sumber terlalu besar")
            tree = ast.parse(source.read_text(encoding="utf-8-sig"), filename=str(source))
            inspected.append(str(source.relative_to(folder)))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = node.func.id if isinstance(node.func, ast.Name) else (
                    node.func.attr if isinstance(node.func, ast.Attribute) else "")
                if name not in ("add", "add_argument"):
                    continue
                flags.update(arg.value for arg in node.args
                             if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                             and arg.value.startswith("--"))
        except (OSError, UnicodeError, SyntaxError, ValueError) as exc:
            errors.append(source.name + ": " + str(exc)[:300])
    return flags, inspected, errors


def _port_open(port):
    # A listening process may hold the user's only GPU. Do not attach to, kill,
    # or assume the identity of an existing server.
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def inspect_wangp(config):
    result = {"ready": False, "installed": False, "detail": "WanGP belum diperiksa.",
              "folder": "", "python": "", "preset": preset_info(),
              "web_ui_running": False, "port": 7860, "missing_flags": [],
              "inspected_sources": [], "runtime_verified": False}
    try:
        _preset()
        folder, python, port = _paths(config)
        result.update(folder=str(folder), python=str(python), port=port)
        if not folder.is_dir() or not (folder / "wgp.py").is_file():
            raise GenerationError("Folder WanGP belum ditemukan. Atur wangp_dir di config.json ke folder yang berisi wgp.py.")
        if not python.is_file():
            raise GenerationError("Python lingkungan WanGP belum ditemukan. Atur wangp_python di config.json ke .venv\\Scripts\\python.exe milik WanGP.")
        folder, python = folder.resolve(), python.resolve()
        result.update(folder=str(folder), python=str(python))
        flags, sources, errors = _declared_flags(folder)
        missing = sorted(REQUIRED_FLAGS - flags)
        result.update(missing_flags=missing, inspected_sources=sources)
        if missing:
            detail = "CLI WanGP ini belum terverifikasi mendukung: " + ", ".join(missing) + "."
            if errors:
                detail += " Pemeriksaan sumber: " + "; ".join(errors)
            raise GenerationError(detail + " Kirim log ke pembuat Studio; jangan memperbarui instalasi yang sudah bekerja hanya untuk melewati pemeriksaan ini.")
        result["installed"] = True
        result["web_ui_running"] = _port_open(port)
        if result["web_ui_running"]:
            raise GenerationError(f"Port WanGP {port} masih aktif. Hentikan WanGP melalui Ctrl+C di terminalnya, lalu klik Periksa lagi. Menutup tab browser saja belum menghentikan prosesnya.")
        if not core.find_tools().get("ffprobe"):
            raise GenerationError("ffprobe belum ditemukan; diperlukan untuk memeriksa video hasil WanGP.")
        result.update(ready=True, detail="Folder dan CLI WanGP ditemukan. Pilihan klip 17, 49, atau 81 frame tersedia; hasil generasi akan diperiksa sebelum dimasukkan ke proyek.")
    except (GenerationError, OSError) as exc:
        result["detail"] = str(exc)
    return result


def _normalize_prompt(prompt):
    if not isinstance(prompt, str) or "\x00" in prompt or not prompt.strip():
        raise GenerationError("Isi prompt video terlebih dahulu.")
    if len(prompt) > 6000:
        raise GenerationError("Prompt maksimum 6.000 karakter.")
    # WanGP interprets blank-separated paragraphs as different jobs. A Studio
    # project generates exactly one clip, so normalize every line to one prompt.
    prompt = " ".join(prompt.split())
    if prompt.startswith("#"):
        raise GenerationError("Prompt jangan diawali #; WanGP akan menganggapnya sebagai komentar.")
    return prompt


def _cancel(event):
    if event.is_set():
        raise GenerationCancelled()


def _stop_process(proc):
    if os.name == "nt":
        # This PID was created by this function. Never kill other Python/WanGP
        # processes by executable name, port or substring.
        if proc.poll() is None:
            taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            try:
                subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _clean_line(line):
    return "".join(char for char in _ANSI.sub("", line).strip()
                   if char == "\t" or ord(char) >= 32)[:2000]


def _run_process(command, folder, env, deadline, event, progress, stage, logfile):
    _cancel(event)
    logfile.write("\nCOMMAND " + json.dumps(command, ensure_ascii=False) + "\n")
    logfile.flush()
    options = ({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0) |
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)} if os.name == "nt"
               else {"start_new_session": True})
    try:
        proc = subprocess.Popen(command, cwd=str(folder), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", bufsize=1, **options)
    except OSError as exc:
        raise GenerationError("Python WanGP tidak dapat dijalankan: " + str(exc)) from exc
    lines = queue.Queue(maxsize=500)
    stop_reader = threading.Event()

    def read_output():
        try:
            while not stop_reader.is_set():
                line = proc.stdout.readline(8192)
                if not line:
                    break
                while not stop_reader.is_set():
                    try:
                        lines.put(line, timeout=0.2)
                        break
                    except queue.Full:
                        continue
        finally:
            while not stop_reader.is_set():
                try:
                    lines.put(None, timeout=0.2)
                    break
                except queue.Full:
                    continue

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    tail = deque(maxlen=12)
    log_bytes = 0
    log_truncated = False
    eof = False
    exited_at = None
    try:
        while not (eof and proc.poll() is not None):
            _cancel(event)
            if time.monotonic() > deadline:
                raise GenerationError("WanGP melewati batas waktu proses. Lihat log untuk tahap terakhir; batas waktu ini bukan perkiraan durasi render.")
            try:
                line = lines.get(timeout=0.15)
            except queue.Empty:
                line = ""
            if line is None:
                eof = True
            elif line:
                if log_bytes < MAX_LOG_BYTES:
                    logfile.write(line)
                    logfile.flush()
                    log_bytes += len(line.encode("utf-8", errors="replace"))
                elif not log_truncated:
                    logfile.write("\n[Studio: log dibatasi 20 MB; keluaran berikut tetap dipantau.]\n")
                    logfile.flush()
                    log_truncated = True
                clean = _clean_line(line)
                if clean:
                    tail.append(clean)
                    progress(stage, clean)
            if proc.poll() is not None:
                exited_at = exited_at or time.monotonic()
                if not eof and time.monotonic() - exited_at > 5:
                    raise GenerationError("Proses utama WanGP berhenti tetapi aliran log belum ditutup. Proses anak milik pekerjaan ini dihentikan.")
        code = proc.wait()
        logfile.write(f"\nEXIT {code}\n")
        logfile.flush()
        _cancel(event)
        if code == 130:
            raise GenerationCancelled()
        if code != 0:
            summary = " | ".join(tail)[-1600:]
            raise GenerationError(f"WanGP gagal pada tahap {stage} (kode {code}). " + summary)
    except BaseException:
        _stop_process(proc)
        raise
    finally:
        stop_reader.set()
        reader.join(timeout=1)
        # A finished child has closed the pipe. Avoid a blocking close while a
        # Windows descendant still owns a duplicated handle after cancellation.
        if not reader.is_alive() and proc.stdout:
            proc.stdout.close()


def _output_videos(output_dir):
    videos = []
    count = 0
    root = output_dir.resolve()
    for parent, folders, files in os.walk(output_dir, followlinks=False):
        for name in folders + files:
            count += 1
            if count > 2000:
                raise GenerationError("Folder hasil WanGP berisi terlalu banyak berkas untuk satu pekerjaan.")
            item = Path(parent) / name
            if item.is_symlink():
                raise GenerationError("Folder hasil WanGP berisi tautan berkas; hasil tidak diimpor.")
            try:
                item.resolve().relative_to(root)
            except ValueError as exc:
                raise GenerationError("Path hasil WanGP keluar dari folder pekerjaan.") from exc
            if name in files and item.suffix.lower() == ".mp4":
                videos.append(item.resolve())
    return videos


def _video_metadata(path):
    probe = core.probe_media(path)
    streams = [s for s in probe["streams"] if s.get("codec_type") == "video"]
    if not streams or not probe["has_video"] or probe["size_bytes"] <= 0 or probe["duration"] <= 0:
        raise GenerationError("WanGP selesai tetapi berkas hasil belum berisi video yang dapat dibaca.")
    stream = streams[0]
    width, height = stream.get("width", 0), stream.get("height", 0)
    if not isinstance(width, int) or not isinstance(height, int) or width < 1 or height < 1:
        raise GenerationError("Ukuran video hasil WanGP tidak valid.")
    fps = 0.0
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            rate = float(Fraction(str(stream.get(key, "0/1"))))
            if math.isfinite(rate) and rate > 0:
                fps = rate
                break
        except (ValueError, ZeroDivisionError):
            pass
    if fps <= 0 or probe["duration"] * fps < 0.9:
        raise GenerationError("Video hasil WanGP tidak memiliki frame yang valid.")
    frames = None
    try:
        frames = int(stream.get("nb_frames", ""))
        if frames < 1:
            raise GenerationError("Video hasil WanGP tidak memiliki frame yang valid.")
    except (TypeError, ValueError):
        pass
    return {"duration_seconds": probe["duration"], "width": width, "height": height,
            "fps": fps, "frames": frames, "size_bytes": probe["size_bytes"],
            "has_audio": probe["has_audio"]}


def _validate_output(metadata, selected):
    """Do not import a stale, shortened or reconfigured clip as a successful job."""
    expected = preset_info(selected)
    if (metadata["width"], metadata["height"]) != (expected["width"], expected["height"]):
        raise GenerationError(
            f"Ukuran hasil WanGP {metadata['width']}×{metadata['height']} berbeda dari 832×480 yang diminta. Hasil tidak diimpor.")
    if abs(metadata["fps"] - expected["fps"]) > 0.001:
        raise GenerationError(
            f"Kecepatan hasil WanGP {metadata['fps']:g} fps berbeda dari 16 fps yang diminta. Hasil tidak diimpor.")
    if metadata["frames"] is None:
        raise GenerationError("Jumlah frame MP4 hasil WanGP tidak dapat diverifikasi. Hasil tidak diimpor.")
    if metadata["frames"] != expected["frames"]:
        raise GenerationError(
            f"WanGP menghasilkan {metadata['frames']} frame, sedangkan yang diminta {expected['frames']} frame. Hasil tidak diimpor.")
    if not math.isfinite(metadata["duration_seconds"]) or abs(metadata["duration_seconds"] - expected["duration_seconds"]) > 0.5 / 16 + 0.001:
        raise GenerationError(
            f"Durasi hasil WanGP berbeda dari klip {expected['duration_seconds']:.4f} detik yang diminta. Hasil tidak diimpor.")


def run_generation(config, prompt, work_dir, progress, cancel_event, options=None):
    """Generate exactly one native clip in a NEW, caller-owned job directory.

    ``progress(stage, message)`` reports real process text, never a fabricated
    percentage. This function never modifies a Studio project or existing asset.
    Cancellation only targets a process tree launched by this invocation.
    """
    selected = validate_options(options)
    prompt = _normalize_prompt(prompt)
    _cancel(cancel_event)
    work_dir = Path(work_dir)
    if work_dir.is_symlink():
        raise GenerationError("Folder pekerjaan tidak boleh berupa tautan.")
    work_dir = work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    if any(work_dir.iterdir()):
        raise GenerationError("Folder pekerjaan harus kosong agar hasil lama tidak tertimpa.")
    log_path = work_dir / "generation.log"
    settings_path = work_dir / "settings.json"
    output_dir = work_dir / "output"
    output_dir.mkdir()
    started = time.monotonic()
    with log_path.open("x", encoding="utf-8") as logfile:
        try:
            progress("persiapan", "Memeriksa instalasi WanGP dan preset yang telah diuji.")
            status = inspect_wangp(config)
            logfile.write("PREFLIGHT " + json.dumps(status, ensure_ascii=False) + "\n")
            logfile.flush()
            if not status["ready"]:
                raise GenerationError(status["detail"])
            folder, python = Path(status["folder"]), Path(status["python"])
            settings = _preset()
            settings["prompt"] = prompt
            settings["video_length"] = selected["frames"]
            settings["num_inference_steps"] = selected["steps"]
            settings["repeat_generation"] = 1
            # Empty output_filename keeps WanGP's tested default naming. The
            # mandatory --output-dir still scopes all output to this job.
            with settings_path.open("x", encoding="utf-8") as handle:
                json.dump(settings, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            env = os.environ.copy()
            env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
                       HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                       HF_DATASETS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                       GRADIO_ANALYTICS_ENABLED="False")
            command = [str(python), "-u", str(folder / "wgp.py"),
                       "--process", str(settings_path), "--output-dir", str(output_dir),
                       "--offline", "--profile", "5", "--attention", "sdpa"]
            deadline = started + PROCESS_TIMEOUT_SECONDS
            progress("validasi", "WanGP memeriksa pengaturan terlebih dahulu (dry-run).")
            _run_process(command + ["--dry-run"], folder, env,
                         min(deadline, time.monotonic() + DRY_RUN_TIMEOUT_SECONDS),
                         cancel_event, progress, "validasi", logfile)
            if _output_videos(output_dir):
                raise GenerationError("WanGP membuat MP4 saat dry-run; generasi dihentikan agar tidak menghasilkan pekerjaan ganda.")
            _cancel(cancel_event)
            if _port_open(status["port"]):
                raise GenerationError("WanGP web dibuka saat pemeriksaan berlangsung. Hentikan proses web melalui Ctrl+C sebelum mencoba lagi.")
            progress("generasi", f"WanGP sedang memuat model atau menghasilkan {selected['frames']} frame dengan {selected['steps']} langkah. Log asli muncul di bawah.")
            _run_process(command, folder, env, deadline, cancel_event, progress, "generasi", logfile)
            _cancel(cancel_event)
            progress("pemeriksaan", "Memeriksa MP4 asli hasil WanGP.")
            videos = _output_videos(output_dir)
            if len(videos) != 1:
                raise GenerationError(f"WanGP menghasilkan {len(videos)} MP4; Studio mengharapkan tepat satu video. Lihat folder dan log pekerjaan.")
            metadata = _video_metadata(videos[0])
            _validate_output(metadata, selected)
            _cancel(cancel_event)
            result = {"output_path": str(videos[0]), "log_path": str(log_path),
                      "settings_path": str(settings_path), "preset": preset_info(selected),
                      "elapsed_seconds": round(time.monotonic() - started, 2), **metadata}
            logfile.write("\nRESULT " + json.dumps(result, ensure_ascii=False) + "\n")
            logfile.flush()
            return result
        except (GenerationError, GenerationCancelled) as exc:
            exc.log_path = str(log_path)
            exc.settings_path = str(settings_path) if settings_path.exists() else None
            logfile.write("\nERROR " + str(exc) + "\n")
            logfile.flush()
            raise
        except (OSError, ValueError, core.RenderError) as exc:
            logfile.write("\nERROR " + str(exc) + "\n")
            logfile.flush()
            raise GenerationError("Generasi WanGP gagal: " + str(exc), log_path=log_path,
                                  settings_path=settings_path if settings_path.exists() else None) from exc
