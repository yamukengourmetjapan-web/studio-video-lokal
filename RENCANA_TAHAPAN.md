# Rencana pembangunan Studio Video Lokal

Diperbarui 19 November 2026 • Versi 0.3.0

Tujuannya video pendek dengan visual, narasi, dan subtitle yang dapat dibuat serta ditinjau di laptop RAM 8 GB/VRAM 4 GB. Status fitur dibedakan dari hasil uji perangkat sebenarnya.

## Tahap 1 — Proyek dan ekspor: dibuktikan

Project JSON, upload aset, editor shot, subtitle, audio, MP4, progres, pembatalan, dan cache tersedia. Pengguna telah membuka Studio serta mengekspor contoh 9 detik. Contoh itu memakai gambar prosedural dan nada uji, sehingga bukan bukti kualitas video AI atau suara narator.

## Tahap 2 — Sambungan WanGP: dibuktikan pada preset pendek

Prompt dikirim ke CLI WanGP lokal, melalui pemeriksaan preset/dry-run, kemudian MP4 masuk ke proyek. Hasil `video_6525bc179ca5.mp4` telah diperiksa: 832 × 480, 16 fps, 17 frame, 1,0625 detik, tanpa audio. Metadata mencatat WanGP 19.292, Wan2.1 Text2video 1.3B, 10 langkah, dan 123 detik generasi.

## Tahap 3 — Narasi dan video lengkap: diimplementasikan dalam paket ini

- Suara Windows bahasa Indonesia yang terpasang, termasuk Andika, dibaca melalui WinRT tanpa model GPU tambahan.
- Narasi menjadi WAV yang dapat diputar, diunduh, dan dipakai sebagai aset.
- Subtitle memakai waktu audio terukur per frasa, dengan jeda sekitar 150 milidetik; belum per kata.
- Pilihan klip 49/81 frame dan langkah 20/30 tersedia. Proyek AI baru mulai dari 49 frame/20 langkah; fallback proyek lama 17/10 tetap ada.
- Produksi target 10–30 detik membuat narasi lebih dahulu, memeriksa durasinya, membuat beberapa klip secara berurutan, lalu menggabungkannya tanpa mengulang gerakan untuk mengisi durasi.
- Checkpoint klip/narasi yang masih cocok dapat dipakai kembali. Visual dan audio manual dilindungi dari produksi otomatis yang menimpa susunan.

**Verifikasi berikutnya di laptop:** dengarkan satu narasi Indonesia, jalankan satu klip 49 frame/20 langkah, lalu satu produksi 10 detik. Kode telah diuji dengan proses pengganti dan media nyata di lingkungan pengembangan; itu belum membuktikan suara WinRT asli, konsumsi VRAM, atau kualitas klip lebih panjang di Windows.

## Pengembangan berikutnya

1. **Kualitas narasi dan visual:** nilai pengucapan, jeda antarfrasa, waktu proses, serta penggunaan memori dari hasil laptop. Perbaiki kualitas berdasarkan contoh yang benar-benar terdengar dan terlihat.
2. **Konsistensi beberapa adegan:** uji referensi visual, kelanjutan klip, atau kontrol adegan yang cocok dengan perangkat. Saat ini klip dibuat independen; identitas objek belum dijamin.
3. **Perencanaan dari brief:** pilih mesin perencana dan batas sumber dayanya secara jelas. Saat ini pengguna mengisi naskah serta prompt adegan sendiri; tidak ada LLM penulis naskah atau perencana cerita otomatis di dalam Studio.
4. **Penyuntingan lebih lanjut:** penyelarasan subtitle per kata, transisi, dan efek dapat ditambahkan setelah alur dasar terbukti. Blender, lip-sync, voice cloning, dan model efek berat belum menjadi bagian otomatis paket ini.

Narasi dan render lokal tidak membutuhkan API key atau LLM saat dijalankan. Paket ini tidak mengubah kuota maupun pengaturan akun ChatGPT/Codex.
