# Hasil uji — Studio Video Lokal 0.3.0

Tanggal: 19 November 2026.

## Bukti dari laptop pengguna

- Windows, Python 3.12.10 untuk Studio, FFmpeg dan ffprobe 9.0.2, NVIDIA GeForce RTX 3050 Ti Laptop dengan VRAM 4 GB.
- Tahap 1 membuka halaman lokal dan menyelesaikan ekspor contoh 9 detik.
- Hasil Tahap 2 `video_6525bc179ca5.mp4` telah diperiksa: **832 × 480, 16 fps, 17 frame, 1,0625 detik, tanpa audio**. Semua 17 frame dapat didekode.
- Metadata hasil mencatat **WanGP 19.292, Wan2.1 Text2video 1.3B, 10 langkah, waktu generasi 123 detik**. Ini satu pengamatan, bukan janji kecepatan berikutnya.

Angka 1 menit 32 detik pada screenshot WanGP terdahulu adalah percobaan lain. Acuan hasil Tahap 2 yang diperiksa di atas adalah 123 detik.

## Verifikasi pengembangan Tahap 3

**47 uji otomatis lulus** pada lingkungan Linux pengembangan. Satu eksekusi gabungan selesai dalam **31,792 detik** dengan perintah:

```text
python3 -m unittest -v test_core test_api test_generation_api test_wangp_bridge test_voiceover test_production test_stage3_api
```

Angka waktu tersebut adalah waktu suite perangkat lunak, bukan waktu menghasilkan video AI. Pada Windows dengan Python di PATH, perintah dapat memakai `python` sebagai pengganti `python3`. Uji memakai FFmpeg/ffprobe nyata dan proses pengganti; tidak memerlukan model WanGP.

| Bagian | Jumlah | Cakupan utama |
| --- | ---: | --- |
| Inti perakitan FFmpeg | 4 | Media, audio, subtitle, cache, pembatalan, validasi path, looping pada editor, dan portrait. |
| HTTP perakitan | 1 | Sesi, upload, penyimpanan, render, polling, unduhan, SRT, dan HTTP Range. |
| HTTP generasi Tahap 2 | 5 | Proyek AI sampai MP4, pemulihan data, ekspor susunan, pelestarian aset, kegagalan, dan penguncian pekerjaan. |
| Penghubung WanGP | 15 | Pilihan frame/langkah, dry-run, CLI, port, keluaran, validasi media/path, kegagalan, timeout, dan pembatalan. |
| Penghubung suara Windows | 11 | Protokol proses suara, id-ID saja, pemecahan naskah, PCM, cue terukur, Unicode, validasi, kegagalan, timeout, dan pembatalan. |
| Produksi beberapa klip | 6 | Pembagian durasi, beberapa prompt, narasi, checkpoint/cache, kegagalan, dan kelanjutan produksi. |
| HTTP Tahap 3 | 5 | Voiceover, produksi lengkap, media unduhan, pemulihan checkpoint, pelindungan susunan manual, dan validasi. |

Pengujian Tahap 3 menjalankan **proses CLI dan PowerShell pengganti**, kemudian memakai WAV/MP4 serta FFmpeg nyata. Satu alur menghasilkan MP4 10 detik dengan audio dan cue narasi; klip 49 frame dari proses pengganti diperiksa tetap utuh pada jalur unduhan asli. Pengujian cache memastikan empat klip dan suara dapat dipakai kembali tanpa generasi tambahan. Ketika klip kedua sengaja gagal, klip pertama tetap tersimpan; percobaan ulang memakai satu checkpoint dan membuat tiga klip yang masih diperlukan.

Pengujian juga memeriksa pembatalan suara, satu pekerjaan aktif pada satu waktu, pembuatan suara saat port WanGP masih terbuka, hasil video lama yang tetap tersimpan, penolakan pengaturan dan susunan manual yang tidak cocok, teks shot yang mengganti subtitle narasi, serta penghapusan cue lama ketika track audio diganti. Narasi yang dibuat lewat **Buat voiceover** memiliki kunci cache yang sama dengan produksi lengkap agar audio yang sudah ditinjau dapat dipakai kembali.

Setelah penggunaan kembali klip uji ditambahkan, **7 uji terkait cache dan produksi dijalankan ulang dan lulus dalam 8,753 detik**. Uji tersebut memastikan klip uji dengan prompt/preset yang cocok menjadi klip pertama produksi, sehingga contoh 10 detik cukup membuat tiga klip tambahan. Angka ini pengulangan sebagian dari 47 kasus, bukan tujuh kasus baru.

Sebelas uji modul suara memeriksa penggabungan PCM dan jeda dengan jumlah sampel sebenarnya, menolak balasan suara Inggris, dan menjaga karakter Unicode/shell tetap sebagai data. Ini **bukan uji suara WinRT asli**. Proses pengganti juga tidak menghasilkan visual AI baru; pengujian media memeriksa alur berkas, kontainer, durasi, audio, dan subtitle.

JavaScript lulus `node --check web/app.js`. Pemeriksaan struktur menemukan **105 ID HTML unik** dan seluruh **92 referensi ID literal JavaScript** tersedia. Ini pemeriksaan kode/struktur, bukan pengujian klik atau tampilan browser. Tidak ada klaim uji browser interaktif baru yang berhasil untuk rilis ini.

## Batas bukti saat ini

- Tidak tersedia akses ke GPU Windows pengguna dari lingkungan pengembangan ini.
- Tidak ada model WanGP, TTS GPU, atau layanan TTS online yang dipasang/diunduh untuk pengujian ini.
- Windows PowerShell/WinRT asli belum dapat dijalankan di lingkungan Linux. Script diperiksa dan protokolnya diuji dengan proses pengganti; kualitas suara, suara id-ID yang benar-benar terpasang, dan interop native perlu dibuktikan di laptop.
- Klip **49/81 frame** dan pilihan **20/30 langkah** tersedia dalam kode, tetapi belum diuji pada RTX 3050 Ti 4 GB pengguna. Keberhasilan 17 frame/10 langkah tidak menjamin preset lebih panjang.
- Pemeriksaan kesiapan hanya membaca alat, berkas, suara terpasang, dan status lokal. Ia tidak memuat model, menguji CUDA, atau menilai kualitas hasil.
- Narasi menggunakan suara Windows biasa, bukan suara Neural/kloning. Subtitle diukur per frasa, dengan jeda sekitar 150 milidetik; belum per kata.
- Produksi beberapa klip tidak menjamin konsistensi identitas objek atau gerakan antarklip.

## Uji pertama yang masih diperlukan di laptop

1. Buka Tahap 3 dan periksa suara bahasa Indonesia; pasang paket suara Windows jika belum ada.
2. Buat narasi pendek melalui **Buat voiceover**, lalu dengarkan WAV sampai selesai.
3. Jalankan **Buat klip uji** dengan 49 frame/20 langkah. Periksa visual dan waktu proses.
4. Jalankan **Buat video lengkap** dengan target awal 10 detik dan narasi yang telah didengar. Periksa apakah seluruh kalimat terdengar, subtitle mengikuti frasa, dan hasil MP4 dapat diputar serta diunduh.

Jika ada kegagalan, kirim pesan dan log proses. Hasil pengembangan tidak dipakai untuk mengklaim empat langkah Windows tersebut sudah lulus.
