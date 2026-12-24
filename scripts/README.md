# AWAS Kalsel — Alert Hujan 72 Jam

Sistem peringatan dini hujan pemicu banjir untuk 13 kabupaten/kota Kalimantan Selatan.
Berjalan otomatis di GitHub Actions setiap 6 jam, menghitung ramalan hujan NOAA GFS 0.25°
lewat Google Earth Engine, lalu menulis hasil ke `data/` dan mengirim notifikasi Telegram.

## Struktur

```
.github/workflows/awas-gfs72.yml   jadwal & langkah otomatis
scripts/awas_gfs72.py              logika utama (Python Earth Engine API)
requirements.txt
data/latest.json                   hasil terbaru (dibaca dashboard Apps Script)
data/latest.csv
data/history/YYYY/*.csv            arsip setiap run
```

## Status peringatan

| Status  | Hujan harian maks | atau akumulasi 72 jam |
|---------|-------------------|-----------------------|
| WASPADA | ≥ 50 mm           | ≥ 100 mm              |
| SIAGA   | ≥ 100 mm          | ≥ 150 mm              |
| AWAS    | ≥ 150 mm          | ≥ 200 mm              |

**Tanah jenuh** (hujan 3 hari terakhir GSMaP ≥ 100 mm):
- status dasar WASPADA ke atas → naik 1 tingkat;
- status dasar AMAN → menjadi WASPADA hanya bila akumulasi ramalan 72 jam ≥ 70 mm.

**Status kabupaten/kota** = level tertinggi yang dilampaui oleh **≥ 10% luas wilayah**
(kolom `luas_pct`). Kolom `status_piksel_maks` mencatat level terburuk di satu titik saja,
dan `alasan` menyebut pemicunya: hujan harian, akumulasi 72 jam, atau tanah jenuh.

Ini **peringatan tingkat kabupaten/kota** (resolusi GFS ± 28 km), bukan per kecamatan.
Ambang adalah nilai awal dan perlu dikalibrasi dengan kejadian banjir historis.

## Setup (sekali saja)

### 1. Service account Earth Engine
1. Google Cloud Console → project **awas-kalsel** → IAM & Admin → Service Accounts → **Create**.
2. Beri peran **Earth Engine Resource Viewer** (atau Writer) dan **Service Usage Consumer**.
3. Pastikan Earth Engine API aktif dan project sudah terdaftar di Earth Engine.
4. Service account → Keys → **Add key → JSON**. Simpan file JSON-nya (rahasia).
5. Bila memakai asset batas BIG, bagikan asset itu ke email service account.

### 2. Repo GitHub
1. Buat repo baru (misalnya `awas-kalsel`), unggah seluruh isi folder ini.
2. Settings → Secrets and variables → Actions → **Secrets**:
   - `GEE_SERVICE_ACCOUNT_KEY` — tempel seluruh isi file JSON key
   - `TELEGRAM_BOT_TOKEN` — opsional, dari @BotFather
   - `TELEGRAM_CHAT_ID` — opsional, ID grup/kanal penerima
3. Tab **Variables** (opsional):
   - `BOUNDARY_ASSET` — mis. `projects/awas-kalsel/assets/batas_kabkota_kalsel`
   - `NAME_FIELD` — kolom nama wilayah, mis. `NAMOBJ`
   Bila kosong, dipakai batas FAO GAUL 2015.

### 3. Uji pertama
Actions → **AWAS Kalsel - Alert Hujan 72 Jam** → **Run workflow** (isi force = 1).
Periksa log: jumlah wilayah harus 13, mode akumulasi terdeteksi, dan `data/latest.json` ter-commit.

### 4. Telegram
1. Buat bot lewat @BotFather, salin token.
2. Masukkan bot ke grup, kirim satu pesan, lalu buka
   `https://api.telegram.org/bot<TOKEN>/getUpdates` untuk melihat `chat.id` (grup bernilai negatif).
3. Notifikasi hanya dikirim bila ada wilayah yang **naik** ke SIAGA/AWAS atau **kembali** di bawah ambang,
   supaya tidak spam setiap 6 jam. Ubah `ALERT_MIN_STATUS` di workflow ke `1` untuk ikut mengirim WASPADA.

## Membaca hasil dari Apps Script

```javascript
function ambilAwas() {
  var url = 'https://raw.githubusercontent.com/<USER>/awas-kalsel/main/data/latest.json';
  var data = JSON.parse(UrlFetchApp.fetch(url).getContentText());
  return data; // data.meta, data.wilayah[]
}
```
Untuk repo privat, tambahkan header `Authorization: token <PAT read-only>`.

## Uji lokal

```bash
pip install -r requirements.txt
earthengine authenticate
GEE_PROJECT=awas-kalsel FORCE=1 python scripts/awas_gfs72.py
```

## Catatan
- Resolusi GFS ± 28 km: cocok untuk peringatan tingkat kabupaten/kota, belum tingkat desa.
- Mode akumulasi hujan GFS dideteksi otomatis (`ACCUM_MODE: auto`); cek baris "Deteksi akumulasi" di log.
- Jadwal GitHub Actions bisa terlambat beberapa menit hingga ± 1 jam saat server sibuk.
