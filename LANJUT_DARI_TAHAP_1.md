# Membawa proyek Tahap 1 ke Tahap 2

Langkah ini opsional. Untuk menguji sambungan WanGP, kamu boleh langsung membuat proyek baru di Tahap 2.

## Sebelum membuka Studio baru

1. Hentikan terminal Studio lama dan baru dengan **Ctrl+C**.
2. Cari folder aplikasi Tahap 1 yang berisi `studio.py`. Lokasi yang pernah kamu pakai:

   `D:\StudioVideo\Studio_Video_Lokal_Tahap_1_v0.1.0\Studio_Video_Lokal`

3. **Salin**, jangan pindahkan, seluruh folder **data** dari sana.
4. Tempel ke folder **Studio_Video_Lokal** dalam paket Tahap 2, sejajar dengan `studio.py`.
5. Buka **MULAI_STUDIO.bat** dari folder Tahap 2. Proyek lama akan muncul di daftar sebagai proyek perakitan aset.

Lakukan penyalinan ini hanya jika folder `data` di aplikasi baru belum ada atau masih kosong. Jika aplikasi baru sudah berisi proyek, jangan menimpa atau menggabungkan folder secara asal. Biarkan kedua folder tetap utuh; proyek baru tidak wajib digabung untuk melanjutkan uji.

**Jangan salin semua file kode lama ke paket baru.** File yang dibawa hanya folder data proyek. Konfigurasi bawaan Tahap 2 sudah mengarah ke instalasi WanGP yang ditemukan. Jika kamu pernah mengubah lokasi tool, bandingkan `config.json` lama dengan `config.example.json` baru dan gunakan lokasi yang benar.

Cache dapat menambah ukuran salinan, tetapi mempertahankan seluruh folder data adalah cara paling mudah untuk membawa aset dan hasilnya. Paket baru tidak menghapus proyek di lokasi lama.
