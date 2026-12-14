"""Read-only readiness checks for Studio Video Lokal (Python standard library)."""
from __future__ import annotations

import csv
import ctypes
import datetime as _dt
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from typing import Any


ROOT = Path(__file__).resolve().parent


def _run(argv: list[str], timeout: int = 12) -> tuple[int, str]:
    options: dict[str, Any] = {}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        completed = subprocess.run(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=False, **options,
        )
        return completed.returncode, completed.stdout[:12000]
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)


def _path_if_file(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = Path(value.strip().strip('"')).expanduser()
    try:
        return str(candidate.resolve()) if candidate.is_file() else None
    except (OSError, ValueError):
        return None


def _media_tools() -> dict[str, str | None]:
    # Use the same resolution as the renderer; it does not install anything.
    try:
        from core import find_tools
        found = find_tools()
        return {name: found.get(name) for name in ("ffmpeg", "ffprobe")}
    except (ImportError, OSError, RuntimeError, ValueError):
        found: dict[str, str | None] = {}
        for name in ("ffmpeg", "ffprobe"):
            filename = name + (".exe" if os.name == "nt" else "")
            found[name] = (
                _path_if_file(os.environ.get("STUDIO_" + name.upper()))
                or _path_if_file(str(ROOT / "tools" / filename))
                or shutil.which(name)
            )
        return found


def _tool_record(path: str | None, flag: str) -> dict[str, Any]:
    result: dict[str, Any] = {"found": bool(path), "path": path, "version": None, "usable": False}
    if path:
        code, output = _run([path, flag])
        result["usable"] = code == 0
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        result["version"] = lines[0][:300] if lines and code == 0 else None
        if code != 0:
            result["error"] = (lines[0] if lines else "Program tidak dapat dijalankan")[:400]
    return result


def _memory_gb() -> float | None:
    try:
        if os.name == "nt":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            state = MEMORYSTATUSEX()
            state.dwLength = ctypes.sizeof(state)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
                return round(state.ullTotalPhys / (1024 ** 3), 2)
        if hasattr(os, "sysconf"):
            size = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
            return round(size / (1024 ** 3), 2)
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _gpu() -> dict[str, Any]:
    result: dict[str, Any] = {"available": False, "name": None, "memory_total_mb": None, "driver": None}
    command = shutil.which("nvidia-smi")
    if not command and os.name == "nt":
        candidates = [
            Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe",
        ]
        command = next((str(p) for p in candidates if p.is_file()), None)
    if not command:
        result["detail"] = "nvidia-smi tidak ditemukan; tahap susun video tetap dapat memakai CPU."
        return result
    code, output = _run([
        command, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"
    ])
    if code != 0:
        result["detail"] = "Driver NVIDIA belum dapat dibaca."
        return result
    devices = []
    for row in csv.reader(output.splitlines()):
        if len(row) < 3:
            continue
        try:
            memory = int(float(row[1].strip()))
        except ValueError:
            memory = None
        devices.append({"name": row[0].strip(), "memory_total_mb": memory, "driver": row[2].strip()})
    if devices:
        result.update(devices[0])
        result["available"] = True
        result["devices"] = devices
    else:
        result["detail"] = "Tidak ada perangkat NVIDIA yang berhasil dibaca."
    return result


def _blender_path(config: dict[str, Any]) -> str | None:
    explicit = _path_if_file(config.get("blender_path"))
    if explicit:
        return explicit
    found = shutil.which("blender")
    if found:
        return found
    if os.name == "nt":
        # Only direct version folders under the standard installation directory.
        base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Blender Foundation"
        try:
            candidates = sorted(base.glob("Blender */blender.exe"), reverse=True)
            return next((str(p) for p in candidates if p.is_file()), None)
        except OSError:
            pass
    return None


def _wangp(config: dict[str, Any]) -> dict[str, Any]:
    """Inspect the same paths and CLI interface used by the generation worker."""
    try:
        from wangp_bridge import inspect_wangp
        result = inspect_wangp(config)
        # Keep the earlier report keys for users comparing both stages.
        result.update({
            "configured": bool(config.get("wangp_dir")),
            "path": result.get("folder"),
            "python_path": result.get("python"),
            "found": bool(result.get("installed")),
            "connected": bool(result.get("ready")),
            "check_scope": "Berkas, interpreter, opsi CLI, dan port lokal; model tidak dimuat.",
        })
        return result
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        return {
            "configured": bool(config.get("wangp_dir")), "path": None,
            "found": False, "installed": False, "connected": False, "ready": False,
            "web_ui_running": False,
            "detail": "Sambungan WanGP belum dapat diperiksa: " + str(exc)[:300],
        }


def _voice(config: dict[str, Any]) -> dict[str, Any]:
    """List installed Indonesian Windows voices; never synthesize or download."""
    try:
        from voiceover import inspect_voice
        return inspect_voice(config)
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        return {
            "ready": False, "engine": "windows", "offline": True,
            "voices": [], "voice_missing": True,
            "detail": "Suara Windows bahasa Indonesia belum dapat diperiksa: " + str(exc)[:300]
                + ". Buka BUKA_PENGATURAN_SUARA.bat untuk memeriksa suara yang terpasang.",
        }


def collect_diagnostics(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return local readiness metadata without installing or loading AI models."""
    config = config if isinstance(config, dict) else {}
    resolved = _media_tools()
    media = {name: _tool_record(resolved.get(name), "-version") for name in ("ffmpeg", "ffprobe")}
    media["blender"] = _tool_record(_blender_path(config), "--version")
    gpu = _gpu()
    wangp = _wangp(config)
    voice = _voice(config)
    memory = _memory_gb()
    checks = [{
        "name": "Python 3.10 atau lebih baru", "ok": sys.version_info >= (3, 10),
        "detail": platform.python_version(), "required": True,
    }]
    for name in ("ffmpeg", "ffprobe"):
        tool = media[name]
        detail = tool["version"] or tool.get("error") or "Belum ditemukan di PATH atau folder tools."
        checks.append({"name": name, "ok": tool["usable"], "detail": detail, "required": True})
    checks.extend([
        {"name": "Blender (opsional)", "ok": media["blender"]["usable"],
         "detail": media["blender"]["version"] or "Belum ditemukan; susun aset tidak memerlukan Blender.", "required": False},
        {"name": "GPU NVIDIA (untuk generasi WanGP)", "ok": gpu["available"],
         "detail": (f"{gpu['name']} - {gpu['memory_total_mb']} MB VRAM" if gpu["available"] else gpu.get("detail", "Belum terdeteksi")), "required": False},
        {"name": "WanGP — generasi klip lokal", "ok": wangp["ready"],
         "detail": wangp["detail"], "required": False, "for_stage2": True},
        {"name": "Suara Windows Indonesia (opsional)", "ok": voice["ready"],
         "detail": voice["detail"], "required": False, "for_voiceover": True},
    ])
    notes = [
        "Laporan berasal dari komputer yang menjalankan paket ini; bukan hasil benchmark generasi video.",
        "Tahap 3 menghubungkan WanGP, narasi Windows, dan perakitan video. Pemeriksaan ini tidak memuat model atau menguji CUDA.",
        "Generasi memakai interpreter WanGP sendiri; versi Python Studio boleh berbeda.",
        "Narasi memakai suara Windows id-ID yang sudah terpasang; tanpa suara tersebut, video lengkap tetap dapat dibuat tanpa narasi.",
        "Jika suara belum ada, buka BUKA_PENGATURAN_SUARA.bat dan tambahkan Bahasa Indonesia (Andika). Unduhan awal melalui Windows memerlukan internet; pembacaan naskah berjalan lokal.",
        "Status siap memeriksa prasyarat. Uji suara dan generasi pertama tetap diperlukan; kualitas suara dan klip tidak dinilai oleh laporan ini.",
        "Path program dicantumkan untuk membantu pemasangan. Variabel lingkungan dan API key tidak disalin.",
    ]
    if memory is not None and memory < 12:
        notes.append("RAM terbatas: mulai dengan klip pendek dan satu proses render pada satu waktu.")
    if resolved.get("ffmpeg") and not resolved.get("ffprobe"):
        notes.append("FFmpeg saja belum cukup: letakkan ffprobe dari paket yang sama pada folder tools atau PATH.")
    base_ready = all(check["ok"] for check in checks if check["required"])
    complete_ready = base_ready and bool(wangp["ready"])
    voice_ready = base_ready and bool(voice["ready"])
    return {
        "studio_version": "0.3.0",
        "checked_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "platform": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
        "python": {"version": platform.python_version(), "executable": sys.executable},
        "memory_gb": memory, "gpu": gpu, "tools": media, "wangp": wangp, "voice": voice,
        "checks": checks, "notes": notes,
        "ready_for_stage1": base_ready,
        "ready_for_stage2": complete_ready,
        "ready_for_stage3": complete_ready,
        "ready_for_voiceover": voice_ready,
        "ready_for_complete_video": complete_ready,
        "ready_for_complete_video_with_voice": complete_ready and voice_ready,
        "tts_connected": bool(voice["ready"]),
    }


if __name__ == "__main__":
    print(json.dumps(collect_diagnostics(), indent=2, ensure_ascii=False))
