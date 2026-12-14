"""Original procedural test assets. No AI model, remote service, or paid assets."""
import math
import struct
import uuid
import wave
import zlib


def write_png(path, index, width=640, height=360):
    palettes = [(8, 23, 38, 25, 183, 171), (20, 15, 38, 139, 104, 230), (25, 26, 18, 216, 172, 78)]
    r0, g0, b0, r1, g1, b1 = palettes[index % 3]
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            cx, cy = width * (0.67 - index * 0.15), height * 0.46
            radius = math.hypot((x - cx) / width, (y - cy) / width)
            glow = max(0.0, 1.0 - radius / 0.7) ** 3
            ring = 0.22 if abs(radius - 0.20) < 0.0025 else 0.0
            grid = 0.035 if x % 48 == 0 or y % 48 == 0 else 0.0
            amount = min(1, 0.10 + glow * 0.75 + ring + grid)
            raw.extend((int(r0 + (r1-r0)*amount), int(g0+(g1-g0)*amount), int(b0+(b1-b0)*amount)))
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag+data) & 0xffffffff)
    blob = b"\x89PNG\r\n\x1a\n"
    blob += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    blob += chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    path.write_bytes(blob)


def create_demo(project_dir, project):
    captions = ["DEMO ALUR LOKAL\nAset tersimpan dalam proyek",
                "Subtitle mengikuti durasi shot\nAudio ini hanya nada uji",
                "Ekspor MP4 selesai\nGenerasi WanGP belum tersambung"]
    for i, shot in enumerate(project["shots"]):
        aid = uuid.uuid4().hex[:12]
        file = project_dir / "assets" / (aid + ".png")
        write_png(file, i)
        project["assets"].append({"id": aid, "kind": "image", "file_name": f"Contoh visual {i+1}.png",
                                 "relative_path": "assets/" + file.name, "size_bytes": file.stat().st_size})
        shot["asset_id"] = aid
        shot["caption"] = captions[i % len(captions)]
    aid = uuid.uuid4().hex[:12]
    file = project_dir / "assets" / (aid + ".wav")
    rate = 16000
    duration = sum(s["duration"] for s in project["shots"])
    with wave.open(str(file), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        samples = bytearray()
        for n in range(int(duration * rate)):
            t = n / rate
            within = t % 3
            envelope = max(0.0, 1.0 - within / 0.25) ** 2 if within < 0.25 else 0.0
            sample = int(0.045 * envelope * math.sin(2 * math.pi * 440 * t) * 32767)
            samples.extend(struct.pack("<h", sample))
        audio.writeframes(samples)
    project["assets"].append({"id": aid, "kind": "audio",
                             "file_name": "Audio uji - bukan voiceover.wav",
                             "relative_path": "assets/" + file.name, "size_bytes": file.stat().st_size})
    project["audio_asset_id"] = aid
    project["is_demo"] = True
    project["prompt"] = "Demo teknis perakitan aset, subtitle, audio uji, dan ekspor MP4. Bukan contoh hasil generasi WanGP."
    return project

