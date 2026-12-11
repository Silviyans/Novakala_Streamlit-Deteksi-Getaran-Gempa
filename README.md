# Novakala M1 – Dashboard Streamlit

Dashboard untuk alat pendeteksi getaran Novakala M1 (ESP32 + GY-521).

> ⚠️ Ini alat **eksperimental**, bukan sistem peringatan dini gempa resmi. Info resmi: **BMKG** (aplikasi InfoBMKG).

## Isi dashboard
| Bagian | Isi |
|---|---|
| Banner status | AMAN 🟢 / SIAGA 🟡 / BAHAYA 🔴 / PERLU EVAKUASI 🚨 (berkedip) |
| Grafik real-time | Getaran sesaat + STA, garis batas kuning & merah, arsiran saat alarm |
| 🔊 Suara | Pengumuman otomatis saat status berubah (BAHAYA/EVAKUASI diulang tiap 30 detik) |
| 🗺️ Denah evakuasi | Ruangan, pintu keluar, titik kumpul, titik lindung, jendela kaca; jalur dari ruangan Anda disorot |
| 🛡️ Mitigasi | Tindakan sesuai status sekarang, panduan sebelum/saat/sesudah gempa, nomor darurat, gempa terkini BMKG |
| 🤖 Evaluasi AI | Evaluasi otomatis (skor risiko, tren, perkiraan MMI) + analisis Claude (opsional, perlu API key) |
| 📜 Log & Data | Daftar kejadian, pesan dari alat, unduh CSV |

Status **PERLU EVAKUASI** muncul kalau level merah bertahan ≥ 5 detik atau STA ≥ 15 m/s² (bisa diubah di ⚙️ Pengaturan). Status ini **tidak hilang sendiri**; tekan tombol "Nyatakan aman" di sidebar setelah kondisi benar-benar aman.

## Lampu & buzzer dikendalikan Machine Learning (firmware v0.2.0)

Alur: **ESP32 → USB → dashboard (model ML memprediksi tiap 0,5 detik) → kirim `P0/P1/P2` → ESP32 menyalakan lampu & buzzer.**

| Prediksi model | Perintah | Lampu | Buzzer |
|---|---|---|---|
| diam | P0 | hijau | mati |
| guncang_sedang | P1 | kuning | bunyi pelan |
| guncang_kuat | P2 | merah | bunyi keras |

Langkah:
1. Upload `Novakala_WIN.ino` (v0.2.0) ke ESP32 lewat Arduino IDE.
2. Di Colab jalankan notebook sampai sel **Simpan model** → unduh `novakala_model.joblib`.
   Sel itu juga mencetak versi scikit-learn; di laptop jalankan `pip install scikit-learn==<versi itu> joblib`.
3. Taruh `novakala_model.joblib` di folder ini (atau unggah lewat sidebar **🧠 Model ML**).
4. `streamlit run app.py` → kartu **Prediksi Machine Learning** muncul di bawah grafik.

Cadangan: kalau dashboard ditutup / model tidak ada, ESP32 tidak menerima perintah selama 2 detik
lalu otomatis kembali ke aturan STA/LTA (Serial Monitor menulis `# INFO mode cadangan …`).
Prediksi dihaluskan dengan suara terbanyak dari 3 prediksi terakhir supaya lampu tidak berkedip.

## Cara menjalankan (Windows)
1. Install Python 3.10+ dari python.org (centang **Add Python to PATH**).
2. Buka folder ini di Command Prompt / PowerShell, lalu:
   ```
   pip install -r requirements.txt
   streamlit run app.py
   ```
3. Browser terbuka otomatis di `http://localhost:8501`.
4. Dashboard **langsung menyambung ke ESP32** (port dipilih otomatis, mis. COM3). Tunggu kalibrasi ±10 detik dengan sensor diam.
   Kalau port-nya salah, pilih port lain di sidebar lalu klik **Hubungkan**.
   **Tutup Serial Monitor Arduino IDE dan log_csv.py dulu**, karena satu port hanya bisa dipakai satu program.

Firmware harus mengirim CSV dengan format Novakala (v0.1.1 / v0.1.2) di 115200 baud.

## Suara
- Nyalakan **🔊 Pengumuman suara** di sidebar. Browser baru mengizinkan suara setelah Anda mengklik halaman, jadi klik juga **▶️ Tes suara** sekali.
- Suara dibuat dengan gTTS (Google, butuh internet saat pertama kali), lalu disimpan di folder `audio/`.
- Mau pakai rekaman suara sendiri? Taruh file di folder `audio/` dengan nama `aman.mp3`, `siaga.mp3`, `bahaya.mp3`, `evakuasi.mp3`, `error.mp3` (boleh `.wav`).
- Tanpa internet dan tanpa file sendiri, yang diputar bunyi sirene.

## Analisis AI (opsional)
Isi `ANTHROPIC_API_KEY` di sidebar (atau buat file `.streamlit/secrets.toml` berisi `ANTHROPIC_API_KEY = "..."`), lalu klik **Minta analisis AI** di tab Evaluasi AI. Jangan bagikan atau commit kunci API.

## Menyesuaikan denah
Edit bagian **Denah evakuasi** di `core.py`: `ROOMS`, `EXITS`, `ASSEMBLY` (titik kumpul), `SHELTERS`, `WINDOWS`, `DEVICE_POS`. Koordinat dalam meter (kira-kira). Anda juga bisa mengunggah gambar denah asli di tab Denah.

## Catatan ambang batas
Batas di firmware (kuning ≈ 2 m/s², merah 8 m/s²) cocok untuk tes guncangan tangan, tapi **jauh di atas** guncangan gempa biasa (gempa yang terasa kuat di dalam rumah ≈ 0,3–1 m/s²). Untuk pemantauan sungguhan, sensor harus dibaut ke lantai/dinding dan ambangnya diturunkan berdasarkan data latar dari tab Log.
