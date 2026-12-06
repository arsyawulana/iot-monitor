# Purwarupa Pemantau Suhu & Kelembapan (Sensor → Edge → Backend → UI)

Tugas Kapita Selekta Informatika. Sensor DHT22 **disimulasikan** (`edge/simulator.py`); jalur HTTP, autentikasi,
validasi, penyimpanan, SSE, dan UI berjalan nyata. Firmware ESP32 (`edge/esp32_dht22/`) disertakan namun belum diuji di perangkat keras.

## Menjalankan
```bash
pip install -r requirements.txt
cp .env.example .env        # isi DEVICE_API_KEY dan ADMIN_TOKEN dengan nilai acak
python backend/app.py       # dashboard: http://127.0.0.1:5000
python edge/simulator.py --demo      # terminal lain: spike suhu, putus jaringan 30 dtk, payload rusak
python -m pytest -q tests            # 29 tes otomatis
```
Opsi simulator: `--outage 60:30 --spike 25:20 --invalid-rate 0.1 --duplicate-rate 0.2 --interval 2`.

## Endpoint
| Metode & jalur | Auth | Fungsi |
|---|---|---|
| POST /api/readings | X-Device-Key | ingest pembacaan (201 baru, 200 duplikat, 400 invalid, 401, 413) |
| GET /api/state, /api/readings, /api/events | – | status terkini, riwayat (`device_id`, `since_ms`, `after_id`, `limit`), log |
| PUT /api/config | X-Admin-Token | ubah ambang / batas status |
| POST /api/devices/{id}/commands | X-Admin-Token | perintah `set_interval` 1..60 dtk |
| GET /api/stream | – | SSE: reading, status, config, event |

Kontrak payload lengkap: lihat laporan dokumentasi. Dashboard bersifat baca-terbuka (khusus purwarupa lokal); produksi perlu login pengguna dan TLS.
