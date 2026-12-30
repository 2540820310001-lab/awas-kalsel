#!/usr/bin/env python3
"""
AWAS Kalsel — pengambil data pos BWS Kalimantan III (hkakal3.higertech.com)

Mengambil data HARIAN semua pos telemetri (penakar hujan ARR, duga air AWLR, AWS)
langsung dari alamat data situs, menggantikan rekaman layar.

Cara kerja:
  1. Daftar pos: /Home/Markers (pos online) + /Home/GetOfflineStations (pos offline).
  2. Untuk tiap pos dan tiap tahun: POST /Station/DataTableDetailStation dengan
     selectedTime=day. Situs mengembalikan satu tahun penuh data harian.
  3. Disimpan per pos ke data/penakar/harian/<slug>.csv (digabung dengan data lama;
     tanggal yang sama ditimpa nilai terbaru).
  4. Ringkasan terkini (hujan 1 hari dan 3 hari terakhir per pos hujan) disimpan ke
     data/penakar/terkini.json untuk dipakai pesan peringatan.

Tanggal mengikuti situs: hari pengamatan pukul 07.00 s.d. 06.59 WITA esok harinya.

Variabel lingkungan:
  ARSIP=1        ambil semua tahun sejak TAHUN_AWAL (default 2024); default hanya
                 tahun berjalan (dan tahun lalu bila bulan Januari)
  TAHUN_AWAL     default 2024

Permintaan dikirim pelan (jeda 1 detik) agar tidak membebani situs.
"""
import csv
import json
import os
import re
import statistics
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

BASE = "https://hkakal3.higertech.com"
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "penakar"
HARIAN = OUT / "harian"
HARIAN.mkdir(parents=True, exist_ok=True)

WITA = timezone(timedelta(hours=8))
TODAY = datetime.now(WITA).date()
ARSIP = os.environ.get("ARSIP", "0") == "1"
TAHUN_AWAL = int(os.environ.get("TAHUN_AWAL", "2024"))

# Ambang uji coba (lihat analisis penakar vs DIBI 2024–2026)
AMBANG_1H = 80.0   # mm dalam 1 hari
AMBANG_3H = 150.0  # mm dalam 3 hari

S = requests.Session()
S.headers.update({"User-Agent": "AWAS-Kalsel/0.2 (riset peringatan dini banjir)"})
TOKEN = re.compile(r"\b(?:pk|sk|tk)\.[A-Za-z0-9_\-\.]{20,}")

# Kolom yang disimpan per jenis pos (nama situs -> nama CSV)
KOLOM = {
    "hujan": [("rainfall", "hujan_mm"), ("intensity", "intensitas")],
    "tma": [("waterLevelAvg", "tma_rerata_m"), ("waterLevelMin", "tma_min_m"), ("waterLevelMax", "tma_maks_m"),
            ("debitAvg", "debit_rerata"), ("siaga1", "siaga1"), ("siaga2", "siaga2"), ("siaga3", "siaga3"),
            ("warningStatus", "status_peringatan")],
    "aws": [("humidity", "kelembaban"), ("temperature", "suhu"), ("pressure", "tekanan"),
            ("windSpeedAvg", "angin_rerata"), ("solarRadiation", "radiasi")],
}


def log(m):
    print(TOKEN.sub("<disensor>", str(m)), flush=True)


def get_json(path):
    time.sleep(1)
    r = S.get(BASE + path, timeout=30)
    r.raise_for_status()
    return r.json()


def daftar_pos():
    pos = {}
    for it in get_json("/Home/Markers"):
        sid = it.get("id")
        if not sid:
            continue
        pos[sid] = {"stationId": sid, "slug": it.get("slug"), "nama": it.get("name"), "jenis": it.get("type"),
                    "deviceId": it.get("deviceId"), "lat": it.get("latitude"), "lon": it.get("longitude"),
                    "status": it.get("deviceStatus"), "bacaan_terakhir": it.get("lastReading")}
    for it in get_json("/Home/GetOfflineStations"):
        sid = it.get("stationId")
        if not sid:
            continue
        p = pos.setdefault(sid, {"stationId": sid, "lat": None, "lon": None})
        p.update({"slug": it.get("slug") or p.get("slug"), "nama": it.get("stationName") or p.get("nama"),
                  "jenis": it.get("type") or p.get("jenis"), "deviceId": it.get("deviceId") or p.get("deviceId"),
                  "status": "offline", "bacaan_terakhir": it.get("lastReadingTime")})
    return sorted(pos.values(), key=lambda p: (str(p["jenis"]), str(p["nama"])))


def harian_setahun(p, tahun):
    tgl = TODAY.isoformat() if tahun == TODAY.year else f"{tahun}-06-30"
    form = {"draw": "1", "start": "0", "length": "-1", "search[value]": "", "search[regex]": "false",
            "stationId": p["stationId"], "deviceId": p["deviceId"], "filterDate": tgl,
            "selectedTime": "day", "stationType": p["jenis"]}
    time.sleep(1)
    r = S.post(f"{BASE}/Station/DataTableDetailStation", data=form, timeout=90,
               headers={"X-Requested-With": "XMLHttpRequest", "Referer": f"{BASE}/Station/Detail/{p['slug']}"})
    r.raise_for_status()
    return r.json().get("data") or []


def kelompok(jenis):
    j = (jenis or "").upper()
    g = []
    if "ARR" in j or j == "AWS":
        g.append("hujan")
    if "AWLR" in j:
        g.append("tma")
    if j == "AWS":
        g.append("aws")
    return g


def ke_baris(rec, grup):
    d = (rec.get("readingDate") or "")[:10]
    if not d:
        return None
    row = {"tanggal": d}
    for g in grup:
        for src, dst in KOLOM[g]:
            v = rec.get(src)
            row[dst] = "" if v is None else v
    return row


def simpan(p, rows, grup):
    fn = HARIAN / f"{p['slug']}.csv"
    cols = ["tanggal"] + [dst for g in grup for _, dst in KOLOM[g]]
    lama = {}
    if fn.exists():
        with fn.open() as f:
            for r in csv.DictReader(f):
                lama[r["tanggal"]] = r
    for r in rows:
        lama[r["tanggal"]] = {**lama.get(r["tanggal"], {}), **r}
    with fn.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for d in sorted(lama):
            w.writerow(lama[d])
    return len(lama)


def ringkas_hujan(p):
    fn = HARIAN / f"{p['slug']}.csv"
    if not fn.exists():
        return None
    hujan = {}
    with fn.open() as f:
        for r in csv.DictReader(f):
            try:
                hujan[r["tanggal"]] = float(r.get("hujan_mm") or "nan")
            except ValueError:
                pass
    if not hujan:
        return None
    akhir = max(hujan)
    d_akhir = date.fromisoformat(akhir)
    h3 = [hujan.get((d_akhir - timedelta(i)).isoformat()) for i in range(3)]
    h3v = [x for x in h3 if x is not None and x == x]
    return {"slug": p["slug"], "nama": p["nama"], "lat": p["lat"], "lon": p["lon"], "tanggal": akhir,
            "umur_hari": (TODAY - d_akhir).days, "hujan_1h": hujan.get(akhir),
            "hujan_3h": round(sum(h3v), 1) if len(h3v) == 3 else None,
            "lewat_ambang": bool((hujan.get(akhir) or 0) >= AMBANG_1H or (len(h3v) == 3 and sum(h3v) >= AMBANG_3H))}


# --- Muka air: BWS tidak mengisi ambang siaga1–3, jadi dipakai acuan statistik arsip pos sendiri ---
TMA_P_TINGGI = 0.90        # persentil TMA rerata harian → "tinggi"
TMA_P_SANGAT = 0.98        # → "sangat tinggi"
TMA_NAIK_CEPAT_M = 0.5     # kenaikan rerata harian (m/hari)
TMA_MIN_HARI = 120         # hari data sah minimal untuk acuan
TMA_HARI_MACET = 3         # hari berturut-turut tanpa variasi → sensor diragukan
# catatan: lonjakan >2 m/hari dengan rentang harian <0,2 m juga dianggap sensor diragukan


def _persentil(xs, p):
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    i = int(k)
    return xs[i] + (xs[min(i + 1, len(xs) - 1)] - xs[i]) * (k - i)


def ringkas_tma(p):
    """Kelas muka air terkini terhadap acuan statistik arsip pos (bukan ambang siaga resmi BWS)."""
    v = []
    for r in baca_csv(p):
        a, mn, mx = angka(r.get("tma_rerata_m")), angka(r.get("tma_min_m")), angka(r.get("tma_maks_m"))
        if a is not None and mn is not None and mx is not None:
            v.append((r["tanggal"], a, mn, mx))
    if len(v) < 2:
        return None
    datar = lambda x: x[3] - x[2] < 0.005  # noqa: E731 — sensor tidak berubah sepanjang hari
    acuan = [x[1] for x in v[:-3] if not datar(x)]
    out = {"slug": p["slug"], "nama": p["nama"], "tanggal": v[-1][0],
           "umur_hari": (TODAY - date.fromisoformat(v[-1][0])).days,
           "rerata_m": v[-1][1], "maks_m": v[-1][3], "ubah_m": round(v[-1][1] - v[-2][1], 2),
           "n_acuan": 0, "p90_m": None, "p98_m": None, "naik_cepat": False}
    if len(acuan) < TMA_MIN_HARI:
        out["kelas"] = "data_kurang"
        return out
    med = statistics.median(acuan)
    mad = statistics.median(abs(x - med) for x in acuan) or 0.05
    batas = 8 * 1.4826 * mad
    acuan = [x for x in acuan if abs(x - med) <= batas]
    p90, p98 = _persentil(acuan, TMA_P_TINGGI), _persentil(acuan, TMA_P_SANGAT)
    out.update({"n_acuan": len(acuan), "p90_m": round(p90, 2), "p98_m": round(p98, 2)})
    macet = len(v) >= TMA_HARI_MACET and all(datar(x) for x in v[-TMA_HARI_MACET:])
    # lonjakan tak wajar: naik/turun >2 m dari hari data sebelumnya tetapi nyaris rata sepanjang hari
    # (pola pergeseran datum/sensor, bukan banjir yang naik bertahap)
    lonjak = abs(out["ubah_m"]) > 2.0 and (v[-1][3] - v[-1][2]) < 0.2
    # pergeseran level: lompatan seperti itu dalam 30 hari terakhir dan level belum kembali
    # (sensor/datum berpindah lalu stabil di level baru, bukan banjir yang naik-turun)
    for j in range(len(v) - 1, max(0, len(v) - 31), -1):
        a, b = v[j - 1], v[j]
        if abs(b[1] - a[1]) > 2.0 and (b[3] - b[2]) < 0.2:
            if abs(v[-1][1] - a[1]) > 1.5:
                lonjak = True
                out["catatan"] = f"level bergeser {b[1] - a[1]:+.2f} m pada {b[0]} dan belum kembali"
            break
    if macet or lonjak or abs(v[-1][1] - med) > batas:
        out["kelas"] = "diragukan"
    elif v[-1][1] >= p98:
        out["kelas"] = "sangat_tinggi"
    elif v[-1][1] >= p90:
        out["kelas"] = "tinggi"
    else:
        out["kelas"] = "normal"
    out["naik_cepat"] = out["kelas"] != "diragukan" and out["ubah_m"] >= TMA_NAIK_CEPAT_M
    return out


def baca_csv(p):
    fn = HARIAN / f"{p['slug']}.csv"
    if not fn.exists():
        return []
    with fn.open() as f:
        return list(csv.DictReader(f))


def angka(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def koordinat(p):
    lat, lon = angka(p.get("lat")), angka(p.get("lon"))
    if lat is None or lon is None:
        return None
    # salah ketik di situs, mis. -33279 / 1147141 untuk -3.3279 / 114.7141
    # (wilayah BWS Kal III: lintang −6…+2, bujur 110…120)
    while abs(lat) > 6:
        lat /= 10
    while lon > 120:
        lon /= 10
    return round(lon, 5), round(lat, 5)


def tulis_geojson(pos, terkini, tma=None):
    th = {t["slug"]: t for t in terkini}
    tm = {t["slug"]: t for t in (tma or [])}
    feats = []
    for p in pos:
        xy = koordinat(p)
        if not xy:
            continue
        prop = {k: p.get(k) for k in ("nama", "slug", "jenis", "deviceId", "status", "bacaan_terakhir")}
        prop["url"] = f"{BASE}/Station/Detail/{p['slug']}"
        if p["slug"] in th:
            t = th[p["slug"]]
            prop.update({"hujan_tanggal": t["tanggal"], "hujan_1h": t["hujan_1h"], "hujan_3h": t["hujan_3h"],
                         "hujan_umur_hari": t["umur_hari"], "lewat_ambang": t["lewat_ambang"]})
        if "tma" in kelompok(p["jenis"]):
            rows = [r for r in baca_csv(p) if angka(r.get("tma_rerata_m")) is not None]
            if rows:
                r = rows[-1]
                prev = rows[-2] if len(rows) > 1 else None
                prop.update({"tma_tanggal": r["tanggal"], "tma_rerata_m": angka(r["tma_rerata_m"]),
                             "tma_maks_m": angka(r.get("tma_maks_m")),
                             "tma_umur_hari": (TODAY - date.fromisoformat(r["tanggal"])).days,
                             "tma_ubah_m": round(angka(r["tma_rerata_m"]) - angka(prev["tma_rerata_m"]), 2)
                             if prev else None})
            if p["slug"] in tm:
                t = tm[p["slug"]]
                prop.update({"tma_kelas": t["kelas"], "tma_p90_m": t["p90_m"], "tma_p98_m": t["p98_m"],
                             "tma_naik_cepat": t["naik_cepat"], "tma_n_acuan": t["n_acuan"],
                             "tma_catatan": t.get("catatan")})
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": list(xy)}, "properties": prop})
    gj = {"type": "FeatureCollection", "dibuat_wita": datetime.now(WITA).strftime("%Y-%m-%d %H:%M"),
          "ambang_1h": AMBANG_1H, "ambang_3h": AMBANG_3H,
          "sumber": "BWS Kalimantan III, hkakal3.higertech.com", "features": feats}
    (OUT / "penakar.geojson").write_text(json.dumps(gj, ensure_ascii=False))
    return len(feats)


def main():
    pos = daftar_pos()
    log(f"pos ditemukan: {len(pos)}")
    tahun = list(range(TAHUN_AWAL, TODAY.year + 1)) if ARSIP else (
        [TODAY.year - 1, TODAY.year] if TODAY.month == 1 else [TODAY.year])
    with (OUT / "pos.csv").open("w", newline="") as f:
        cols = ["stationId", "slug", "nama", "jenis", "deviceId", "lat", "lon", "status", "bacaan_terakhir"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for p in pos:
            w.writerow({k: p.get(k) for k in cols})

    gagal = []
    for p in pos:
        grup = kelompok(p["jenis"])
        if not grup or not p.get("slug") or not p.get("deviceId"):
            log(f"lewati {p.get('nama')} ({p.get('jenis')})")
            continue
        rows = []
        for th in tahun:
            try:
                data = harian_setahun(p, th)
                rows += [r for r in (ke_baris(x, grup) for x in data) if r and r["tanggal"][:4] == str(th)]
            except Exception as e:  # noqa: BLE001
                gagal.append(f"{p['slug']} {th}: {type(e).__name__}")
        n = simpan(p, rows, grup) if rows else 0
        log(f"{p['jenis']:9s} {p['nama']}: {len(rows)} baris baru, {n} total")

    terkini = [x for x in (ringkas_hujan(p) for p in pos if "hujan" in kelompok(p["jenis"])) if x]
    (OUT / "terkini.json").write_text(json.dumps(
        {"dibuat": datetime.now(WITA).isoformat(timespec="minutes"), "ambang_1h": AMBANG_1H,
         "ambang_3h": AMBANG_3H, "pos": terkini}, indent=1, ensure_ascii=False))
    tma = [x for x in (ringkas_tma(p) for p in pos if "tma" in kelompok(p["jenis"])) if x]
    (OUT / "terkini_tma.json").write_text(json.dumps(
        {"dibuat": datetime.now(WITA).isoformat(timespec="minutes"),
         "acuan": (f"Persentil {int(TMA_P_TINGGI * 100)} dan {int(TMA_P_SANGAT * 100)} TMA rerata harian "
                   f"arsip pos sejak {TAHUN_AWAL}; bukan ambang siaga resmi BWS (tidak tersedia di data BWS)"),
         "naik_cepat_m": TMA_NAIK_CEPAT_M, "pos": tma}, indent=1, ensure_ascii=False))
    for t in tma:
        log(f"TMA {t['nama']}: {t['rerata_m']} m ({t['tanggal']}), p90 {t['p90_m']}, p98 {t['p98_m']} → "
            f"{t['kelas']}{' NAIK CEPAT' if t['naik_cepat'] else ''}")
    log(f"titik di peta: {tulis_geojson(pos, terkini, tma)}")
    for g in gagal:
        log(f"GAGAL {g}")
    lewat = [t for t in terkini if t["lewat_ambang"] and t["umur_hari"] <= 1]
    log(f"pos hujan: {len(terkini)}, lewat ambang hari ini: {[t['nama'] for t in lewat]}")


if __name__ == "__main__":
    main()
