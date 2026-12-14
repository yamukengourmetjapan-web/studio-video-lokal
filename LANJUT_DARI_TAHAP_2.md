# Membawa proyek Tahap 2 ke Tahap 3

Versi 0.3.0 • 19 November 2026

Lakukan penyalinan **sebelum membuka Studio Tahap 3 pertama kali**. Ini opsional jika kamu ingin mulai dari proyek baru, tetapi diperlukan agar proyek lama tampil di paket baru.

1. Hentikan terminal **Studio lama**, **Studio baru** jika sudah dibuka, dan **WanGP** dengan **Ctrl+C**.
2. Ekstrak ZIP Tahap 3 ke folder terpisah. Jangan menimpa folder aplikasi Tahap 2.
3. Cari folder Tahap 2 yang berisi `studio.py`, misalnya:

   `D:\StudioVideo\Studio_Video_Lokal_Tahap_2\Studio_Video_Lokal`

4. **Salin**, jangan pindahkan, seluruh folder **data** dari sana.
5. Tempel folder tersebut ke **Studio_Video_Lokal** di paket Tahap 3, sejajar dengan `studio.py`.
6. Jika kamu pernah memakai konfigurasi khusus, bandingkan `config.json` lama dengan `config.example.json` baru. Bawa lokasi tool yang benar; tidak perlu menyalin kode atau environment lama.
7. Buka **MULAI_STUDIO.bat** di folder Tahap 3. Pastikan proyek lama muncul sebelum melanjutkan.

Folder `data` mencakup proyek, aset, hasil, dan cache. Simpan salinan aslinya di folder lama sampai paket baru berhasil dipakai. **Jika folder data di Tahap 3 sudah berisi proyek, jangan menimpa atau menggabungkannya secara asal.** Biarkan kedua aplikasi tetap utuh dan lanjutkan uji di proyek baru terlebih dahulu.

Proyek AI lama yang belum menyimpan pilihan baru memakai fallback **17 frame/10 langkah**. Untuk **Buat video lengkap**, ubah panjang klip menjadi sekitar **3 atau 5 detik**, pilih langkah generasi, lalu isi target 10–30 detik. Proyek baru dari antarmuka mulai dari 49 frame/20 langkah.

Voiceover belum otomatis ada di proyek lama. Uji suara melalui petunjuk **MULAI_DI_SINI.md**, lalu aktifkan narasi bila diperlukan. Visual atau audio yang telah kamu susun manual tetap dikerjakan lewat **Ekspor susunan**; buat proyek AI baru untuk produksi otomatis jika muncul pesan pelindungan susunan.

`LANJUT_DARI_TAHAP_1.md` dipertahankan sebagai petunjuk historis perpindahan Tahap 1 ke Tahap 2, bukan petunjuk pemasangan paket terbaru.
