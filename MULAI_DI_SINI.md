# Studio Video Lokal — Tahap 3

Versi 0.3.0 • 19 November 2026

**Paket ini menyambungkan WanGP, narasi bahasa Indonesia, subtitle, dan ekspor video 10–30 detik.** Visual memakai instalasi WanGP yang sudah ada. Narasi memakai suara Windows yang terpasang; tidak ada API berbayar, API key, atau model GPU tambahan untuk suara.

Kamu mengisi **prompt visual dan naskah narasi secara terpisah**. Studio belum menulis naskah atau merencanakan cerita dari brief bebas dengan LLM. Kamu boleh meminta bantuan asisten untuk menulis keduanya, lalu menempelkannya ke Studio. Pembuatan media berikutnya berjalan lokal.

## 1. Pindah ke paket baru

1. Hentikan terminal **Studio lama** dan **WanGP** dengan **Ctrl+C**. Menutup tab browser saja tidak menghentikan proses.
2. Ekstrak seluruh ZIP ke folder baru, misalnya `D:\StudioVideo\Studio_Video_Lokal_Tahap_3\`. Buka folder **Studio_Video_Lokal** di dalamnya; jangan menjalankan dari jendela ZIP.
3. Untuk membawa proyek lama, **salin folder data sebelum membuka Studio baru pertama kali**. Ikuti **LANJUT_DARI_TAHAP_2.md**. Folder lama tetap disimpan.
4. Klik dua kali **MULAI_STUDIO.bat**. Biarkan terminal terbuka dan pastikan halaman bertuliskan **Tahap 3**.

Alamat biasanya [http://127.0.0.1:8765](http://127.0.0.1:8765). Jika port sibuk, gunakan alamat yang tercetak di terminal. Jangan membuka antarmuka WanGP bersamaan saat Studio membuat klip; Studio menjalankan proses WanGP sendiri.

Lokasi bawaan tetap `D:\Open-Generative-AI\WanGP`, dengan Python di `.venv\Scripts\python.exe`. Tidak perlu memasang ulang WanGP, PyTorch, atau model yang sudah berhasil. Jika lokasi berbeda, salin `config.example.json` menjadi `config.json`, sesuaikan path, lalu buka ulang Studio.

## 2. Uji suara dahulu

1. Klik **Buat proyek**, pilih **AI**, lalu isi nama dan prompt visual. Contoh prompt ada di bagian berikutnya.
2. Pada **Narasi bahasa Indonesia**, lihat pilihan **Suara**. Pilih suara bahasa Indonesia yang tersedia, atau biarkan **Otomatis** memilih suara id-ID pertama.
3. Jika belum ada, jalankan **BUKA_PENGATURAN_SUARA.bat** dari folder aplikasi. Di pengaturan Windows, buka bagian pengelolaan suara, pilih **Tambahkan suara → Bahasa Indonesia (Andika)**. Unduh sampai selesai, kemudian perbarui **Kesiapan perangkat** di Studio. Nama menu dapat mengikuti bahasa Windowsmu.
4. Tempel naskah singkat berikut, lalu klik **Buat voiceover**:

```text
Jalan angkut yang terawat membantu kelancaran operasi tambang. Pemeriksaan rutin menjaga kondisi jalan tetap terkendali.
```

5. Putar audio pada panel narasi. Hasil WAV masuk ke aset dan dipilih sebagai track audio; **Unduh narasi WAV** juga tersedia.

Internet diperlukan saat Windows mengunduh paket suara pertama kali. Sesudah terpasang, pembacaan naskah berjalan offline. Studio hanya memakai suara **id-ID**; bila belum tersedia, proses berhenti dengan petunjuk pemasangan, tanpa mengganti ke suara Inggris. Andika adalah **suara Windows biasa**, bukan suara Neural atau voice cloning. Dengarkan pengucapannya sebelum produksi lengkap.

Naskah maksimal 1.200 karakter. Batas ini bukan perkiraan durasi: video lengkap memerlukan hasil narasi **maksimal 30 detik**. Jika terlalu panjang, pendekkan naskah dan buat ulang.

## 3. Uji satu klip lebih panjang

Contoh prompt visual satu adegan:

```text
A realistic yellow mining haul truck slowly drives from left to right along a dry dirt road in an open-pit mine. A small cloud of dust rises behind its rear wheels. Static side-view camera, natural daylight, realistic proportions, smooth continuous movement, a single uninterrupted shot.
```

Proyek AI baru memakai **3,06 detik (49 frame), 20 langkah**, 832 × 480, 16 fps. Klik **Buat klip uji**, tunggu selesai, lalu putar hasil. Pilihan **5,06 detik (81 frame)** dan **30 langkah** tersedia, tetapi memerlukan proses lebih berat.

**Yang telah terbukti di laptopmu baru 17 frame dan 10 langkah.** MP4 `video_6525bc179ca5.mp4` berdurasi 1,0625 detik; metadata mencatat generasi 123 detik. Pengaturan 49/81 frame dan 20/30 langkah pada paket ini belum diuji dengan GPU Windowsmu. Waktu uji lama bukan janji kecepatan klip lebih panjang. Jika percobaan baru gagal karena memori atau terlalu lama, pilihan **1,06 detik + 10 langkah** tetap tersedia untuk pemeriksaan sambungan. Proyek lama tanpa pengaturan baru juga memakai fallback 17 frame/10 langkah.

Klip uji asli tidak menyertakan narasi. Narasi dan subtitle digabung pada tahap berikutnya.

Jika prompt adegan pertama dan pengaturannya tetap sama, klip uji yang sudah selesai dapat dipakai sebagai klip pertama video lengkap. Narasi yang sudah kamu dengarkan juga dipakai kembali bila naskah dan pilihannya masih cocok.

## 4. Buat video lengkap

1. Pilih panjang klip sekitar **3 atau 5 detik**. Klip 1 detik hanya untuk uji tunggal.
2. Mulai dari **Target video lengkap: 10 detik**; rentang yang tersedia 10–30 detik.
3. Aktifkan **Sertakan narasi saat membuat video lengkap** jika ingin memakai naskah tadi.
4. Opsional: buka **Atur prompt per adegan**, lalu isi satu paragraf per adegan, dipisahkan satu baris kosong. Maksimal 10 adegan. Jika kosong, setiap klip memakai prompt utama. Jika diperlukan lebih banyak klip, daftar prompt dipakai kembali berurutan.
5. Klik **Buat video lengkap**. Setelah selesai, putar MP4, periksa narasi dan subtitle, lalu unduh hasilnya.

Studio membuat atau memakai ulang narasi yang masih cocok **lebih dahulu**, mengukur durasinya, lalu menghasilkan klip satu per satu. Narasi di atas 30 detik ditolak **sebelum generasi GPU**. Jika narasi lebih panjang daripada target, durasi video mengikuti narasi sampai batas 30 detik.

Jumlah awal klip kira-kira target dibagi durasi klip, dibulatkan ke atas: target 10 detik dengan klip 3,06 detik memerlukan 4 klip. Narasi yang lebih panjang atau daftar adegan yang lebih banyak dapat menambah jumlahnya. Setiap klip dibuat secara independen dengan seed acak. Kesamaan truk, tokoh, atau tampilan antarklip belum dijamin.

**Video lengkap tidak mengulang gerakan klip pendek hanya untuk mengisi target.** Studio membuat klip yang diperlukan dan memotongnya sesuai susunan. Klip yang selesai disimpan sebagai checkpoint; saat proses dilanjutkan dengan pengaturan yang cocok, hasil itu diperiksa dan dapat dipakai kembali. Tombol **Hentikan** membatalkan proses milik Studio; hasil yang sudah tersimpan tetap tersedia.

Subtitle narasi memakai durasi audio **per frasa yang benar-benar dibuat**, bukan perkiraan kata. Naskah dibagi menjadi bagian pendek dengan jeda sekitar 150 milidetik. Ini membantu sinkronisasi, tetapi dapat membuat intonasi kurang mengalir. Subtitle belum memiliki penyelarasan per kata atau efek karaoke.

## 5. Jika ingin menyunting susunan sendiri

Gunakan **Ekspor susunan** untuk visual, durasi shot, teks, atau audio yang kamu pilih manual. **Klip yang lebih pendek daripada durasi shot dapat diulang pada jalur editor ini.** Memperpanjang shot tidak menghasilkan gerakan AI baru. Audio asli klip tidak otomatis menjadi soundtrack; pilih track audio terpisah.

**Buat video lengkap** menolak proyek yang sedang memakai visual atau audio manual agar susunan tersebut tidak tertimpa. Lanjutkan lewat **Ekspor susunan**, atau buat proyek AI baru. Teks shot yang diisi manual menjadi pengganti subtitle narasi pada ekspor susunan.

## Jika ada kendala

- **Suara belum tersedia:** pasang suara Bahasa Indonesia melalui pengaturan Windows, lalu periksa ulang. Narasi boleh dinonaktifkan untuk membuat video tanpa suara.
- **Port WanGP masih aktif:** hentikan terminal WanGP dengan Ctrl+C. Port bawaan yang diperiksa 7860; sesuaikan `wangp_port` jika instalasimu berbeda.
- **Folder/interpreter atau opsi CLI tidak cocok:** periksa `config.json` dan log. Jangan langsung memasang ulang environment yang sudah berhasil.
- **FFmpeg/ffprobe belum ditemukan:** buka terminal baru dengan PATH yang benar, atau gunakan folder `tools/` sesuai petunjuk di dalamnya.
- **Produksi gagal:** simpan pesan dan log proses. Coba lagi setelah penyebabnya diperbaiki; checkpoint yang masih cocok dapat mengurangi pengulangan kerja.

Proyek, aset, audio, hasil, dan log disimpan di `data/projects/`. Paket ini tidak mengunduh model WanGP atau memasang paket Python secara otomatis. Fitur suara dan alur produksi baru telah diperiksa melalui pengujian pengembangan, tetapi **suara WinRT asli serta klip lebih panjang masih perlu uji pertama di laptopmu**. Rincian bukti dan batas pengujian ada di **HASIL_UJI.md**.

Referensi resmi: [WanGP CLI](https://github.com/deepbeepmeep/WanGP/blob/main/docs/CLI.md) dan [bahasa serta suara Windows](https://support.microsoft.com/id-id/accessibility/windows/narrator/appendix-a-supported-languages-and-voices).
