#!/usr/bin/env python3
"""
AWAS Kalsel — Alert hujan 72 jam (NOAA GFS 0.25° via Google Earth Engine)

Dijalankan otomatis oleh GitHub Actions setiap 6 jam:
  1. Ambil run GFS terbaru yang sudah lengkap sampai jam ke-72
  2. Hitung hujan H+1, H+2, H+3, akumulasi 72 jam, dan hujan anteseden 3 hari (GSMaP)
  3. Tentukan status AMAN / WASPADA / SIAGA / AWAS per kabupaten/kota Kalsel
  4. Tulis data/latest.json, data/latest.csv, dan arsip data/history/
  5. Kirim notifikasi Telegram bila ada wilayah yang naik status atau kembali aman

Variabel lingkungan:
  GEE_SERVICE_ACCOUNT_KEY  isi JSON key service account (GitHub Secret)
  GEE_PROJECT              ID Google Cloud project (default: awas-kalsel)
  BOUNDARY_ASSET           opsional, asset batas BIG 13 kab/kota
  NAME_FIELD               kolom nama wilayah di asset (default: NAMOBJ)
  ACCUM_MODE               auto | cumulative | bucket6h (default: auto)
  TELEGRAM_BOT_TOKEN       opsional
  TELEGRAM_CHAT_ID         opsional
  ALERT_MIN_STATUS         status minimum yang dikirim: 1 Waspada, 2 Siaga, 3 Awas (default 2)
  FORCE                    1 = proses ulang walau run GFS sama dengan sebelumnya
"""

import csv
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ee
import requests

# ---------------------------------------------------------------------------
# KONFIGURASI
# ---------------------------------------------------------------------------
CFG = {
    "LOOKBACK_DAYS": 2,
    "SCALE_GFS": 27830,
    "SCALE_STATS": 5000,
    # Ambang hujan harian (mm/hari) — kategori intensitas BMKG
    "T_SEDANG": 20,
    "T_WASPADA": 50,
    "T_SIAGA": 100,
    "T_AWAS": 150,
    # Ambang akumulasi 72 jam (mm) — NILAI AWAL, perlu kalibrasi
    "T72_WASPADA": 100,
    "T72_SIAGA": 150,
    "T72_AWAS": 200,
    # Hujan anteseden 3 hari (tanah jenuh)
    "T_ANTECEDENT": 100,
    # Bila status dasar AMAN, tanah jenuh baru menaikkan ke WASPADA
    # kalau akumulasi ramalan 72 jam ≥ nilai ini (70% ambang Waspada)
    "T72_ANTE_MIN": 70,
    # Status kab/kota = level tertinggi yang dilampaui ≥ fraksi luas ini
    "AREA_FRAC": 0.10,
}

# Info sungai (EKSPERIMENTAL): hujan GFS 72 jam rata-rata tangkapan hulu pos AWLR.
# Ambang dari uji arsip GFS 00 UTC, Mar 2024–Des 2026 (data/kalibrasi/awlr/RINGKASAN_UJI_GFS.md):
# Lampihong ≥ 40 mm → 77% peringatan diikuti kenaikan TMA ≥ 0,5 m dalam 3 hari (FAR 0,23, POD 0,43).
# Tidak mengubah status AWAS per kab/kota.
SUNGAI = [
    {"pos": "Lampihong", "nama": "Sungai Balangan", "ambang_mm": 40,
     "keterangan": "3 dari 4 peringatan serupa di arsip 2024–2026 diikuti kenaikan muka air ≥ 0,5 m dalam 3 hari"},
]

T_DAILY_LVL = {1: CFG["T_WASPADA"], 2: CFG["T_SIAGA"], 3: CFG["T_AWAS"]}
T_72_LVL = {1: CFG["T72_WASPADA"], 2: CFG["T72_SIAGA"], 3: CFG["T72_AWAS"]}

STATUS_LABEL = ["AMAN", "WASPADA", "SIAGA", "AWAS"]
STATUS_ICON = ["🟢", "🟡", "🟠", "🔴"]
WITA = timezone(timedelta(hours=8))

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
LATEST_JSON = DATA / "latest.json"
LATEST_CSV = DATA / "latest.csv"

PRECIP = "total_precipitation_surface"
TANGKAPAN = DATA / "kalibrasi" / "awlr" / "tangkapan_awlr.geojson"
# Info penakar BWS (EKSPERIMENTAL): hujan teramati pos BWS Kalimantan III, diambil oleh
# scripts/awas_penakar.py. Ambang 80 mm/hari atau 150 mm/3 hari dari uji 2024–2026:
# di 6 kab/kota berpenakar, banjir DIBI tertangkap naik dari 11 menjadi 16 dari 20 episode.
PENAKAR_TERKINI = DATA / "penakar" / "terkini.json"
TMA_TERKINI = DATA / "penakar" / "terkini_tma.json"


def sungai_info(t72_raw):
    """Hujan GFS 72 jam rata-rata tangkapan (tanpa resample, sama dengan uji arsip). Gagal → []."""
    if not TANGKAPAN.exists():
        log("Info sungai dilewati: tangkapan_awlr.geojson tidak ada")
        return []
    try:
        feats = {f["properties"]["nama"]: f for f in json.loads(TANGKAPAN.read_text())["features"]}
        out = []
        for s in SUNGAI:
            f = feats.get(s["pos"])
            if not f:
                continue
            v = t72_raw.reduceRegion(ee.Reducer.mean(), ee.Geometry(f["geometry"]), 5000,
                                     tileScale=4).get("mm").getInfo()
            mm = None if v is None else round(float(v), 1)
            out.append({**s, "t72_mm": mm, "aktif": mm is not None and mm >= s["ambang_mm"],
                        "luas_km2": f["properties"].get("luas_km2")})
            log(f"Info sungai {s['nama']} (tangkapan AWLR {s['pos']}): GFS 72 jam {mm} mm, ambang {s['ambang_mm']} mm")
        return out
    except Exception as e:  # noqa: BLE001 — info eksperimental tidak boleh menggagalkan alert utama
        log(f"Info sungai gagal dihitung: {e}")
        return []


def penakar_info():
    """Pos BWS yang hujan teramatinya melewati ambang (data ≤1 hari). Gagal → {}."""
    try:
        if not PENAKAR_TERKINI.exists():
            log("Info penakar dilewati: data/penakar/terkini.json tidak ada")
            return {}
        d = json.loads(PENAKAR_TERKINI.read_text())
        segar = [p for p in d.get("pos", []) if (p.get("umur_hari") is not None and p["umur_hari"] <= 1)]
        aktif = [{"slug": p["slug"], "nama": p["nama"], "tanggal": p["tanggal"],
                  "hujan_1h": p.get("hujan_1h"), "hujan_3h": p.get("hujan_3h")}
                 for p in segar if p.get("lewat_ambang")]
        log(f"Info penakar: {len(segar)} pos segar, {len(aktif)} lewat ambang")
        return {"dibuat": d.get("dibuat"), "ambang_1h": d.get("ambang_1h"), "ambang_3h": d.get("ambang_3h"),
                "n_pos": len(segar), "aktif": aktif}
    except Exception as e:  # noqa: BLE001 — info eksperimental tidak boleh menggagalkan alert utama
        log(f"Info penakar gagal dibaca: {e}")
        return {}


def muka_air_info():
    """Pos BWS dengan TMA sangat tinggi (≥ persentil 98 arsipnya) atau naik cepat, data ≤1 hari. Gagal → {}."""
    try:
        if not TMA_TERKINI.exists():
            log("Info muka air dilewati: data/penakar/terkini_tma.json tidak ada")
            return {}
        d = json.loads(TMA_TERKINI.read_text())
        segar = [p for p in d.get("pos", []) if p.get("umur_hari") is not None and p["umur_hari"] <= 1
                 and p.get("kelas") in ("normal", "tinggi", "sangat_tinggi")]
        aktif = [{k: p.get(k) for k in ("slug", "nama", "tanggal", "rerata_m", "ubah_m", "p98_m", "kelas",
                                        "naik_cepat")}
                 for p in segar if p["kelas"] == "sangat_tinggi" or p.get("naik_cepat")]
        log(f"Info muka air: {len(segar)} pos segar dan sah, {len(aktif)} sangat tinggi/naik cepat")
        return {"dibuat": d.get("dibuat"), "acuan": d.get("acuan"), "n_pos": len(segar), "aktif": aktif}
    except Exception as e:  # noqa: BLE001
        log(f"Info muka air gagal dibaca: {e}")
        return {}


def nama_pos(n):
    """'PCH LIANG ANGGANG' → 'PCH Liang Anggang'."""
    return " ".join(w if w in ("PCH", "PDA", "ARR", "AWS", "AWLR", "POS", "ULM") else w.title()
                    for w in str(n).split())


KECAMATAN = Path(__file__).resolve().parent.parent / "data" / "static" / "batas_kecamatan_kalsel.geojson"
KEC_TOP = 3          # kecamatan yang disebut per kab/kota berstatus WASPADA ke atas
KEC_SCALE = 2000     # m; kecamatan terkecil di Banjarmasin ±20 km²


def kunci(nama):
    """Kunci nama wilayah: 'Hulusungai Selatan', 'Hulu Sungai Selatan' → 'hulusungaiselatan'."""
    return "".join(ch for ch in str(nama or "").lower() if ch.isalpha())


def poligon(gj):
    """GeoJSON → ee.Geometry; GeometryCollection dari unary_union diambil bagian poligonnya saja."""
    if gj.get("type") == "GeometryCollection":
        polys = []
        for g in gj.get("geometries", []):
            if g["type"] == "Polygon":
                polys.append(g["coordinates"])
            elif g["type"] == "MultiPolygon":
                polys += g["coordinates"]
        if not polys:
            return None
        gj = {"type": "MultiPolygon", "coordinates": polys}
    def dua_d(c):  # buang z: validator ee menolak titik 3 nilai
        return [round(c[0], 5), round(c[1], 5)] if c and isinstance(c[0], (int, float)) else [dua_d(x) for x in c]
    gj = {"type": gj["type"], "coordinates": dua_d(gj["coordinates"])}
    try:
        return ee.Geometry(gj, None, False)
    except ee.EEException:
        return None


def kecamatan_teratas(rows, status, t72, max_daily):
    """Kecamatan dengan hujan ramalan tertinggi di tiap kab/kota berstatus ≥ WASPADA.

    Info pendamping, bukan status: kecamatan yang ikut melewati ambang, urut menurut rata-rata hujan 72 jam.
    Mengembalikan {wilayah: [{kec, status_maks, t72, puncak}, ...]}.
    """
    aktif = {kunci(r["wilayah"]): r["wilayah"] for r in rows if r["status"] >= 1}
    if not aktif or not KECAMATAN.exists():
        return {}
    feats = []
    for f in json.loads(KECAMATAN.read_text())["features"]:
        p = f["properties"]
        if kunci(p["kab"]) in aktif:
            geom = poligon(f["geometry"])
            if geom is None:
                log(f"  lewati Kec. {p['kec']}: geometri tidak sah")
                continue
            feats.append(ee.Feature(geom, {"kec": p["kec"], "kab": aktif[kunci(p["kab"])]}))
    if not feats:
        return {}
    img = (status.rename("st").addBands(t72.rename("t72")).addBands(max_daily.rename("pk"))).toFloat()
    try:
        out = img.reduceRegions(collection=ee.FeatureCollection(feats),
                                reducer=ee.Reducer.mean().combine(ee.Reducer.max(), "", True),
                                scale=KEC_SCALE).getInfo()
    except ee.EEException as e:
        log(f"Peringatan: statistik kecamatan gagal ({e}); baris kecamatan dilewati")
        return {}
    per = {}
    for f in out["features"]:
        p = f["properties"]
        if p.get("t72_mean") is None:
            continue
        per.setdefault(p["kab"], []).append({
            "kec": p["kec"], "st_mean": p.get("st_mean") or 0,
            "status_maks": int(round(p.get("st_max") or 0)),
            "t72": round(float(p["t72_mean"]), 1), "puncak": round(float(p.get("pk_mean") or 0), 1)})
    hasil = {}
    for kab, lst in per.items():
        lst.sort(key=lambda d: (-(d["status_maks"] >= 1), -d["t72"]))  # yang kena ambang dulu, lalu hujan 72 jam
        hasil[kab] = [{k: v for k, v in d.items() if k != "st_mean"} for d in lst[:KEC_TOP]
                      if d["status_maks"] >= 1] or [{k: v for k, v in lst[0].items() if k != "st_mean"}]
    log("Kecamatan teratas: " + "; ".join(f"{k}: " + ", ".join(d["kec"] for d in v) for k, v in hasil.items()))
    return hasil


def log(msg):
    print(f"[AWAS] {msg}", flush=True)


# ---------------------------------------------------------------------------
# EARTH ENGINE
# ---------------------------------------------------------------------------
def init_ee():
    project = os.environ.get("GEE_PROJECT", "awas-kalsel")
    key = os.environ.get("GEE_SERVICE_ACCOUNT_KEY", "").strip()
    if key:
        info = json.loads(key)
        creds = ee.ServiceAccountCredentials(info["client_email"], key_data=key)
        ee.Initialize(creds, project=project)
        log(f"EE login sebagai {info['client_email']} (project {project})")
    else:
        # Untuk uji lokal setelah `earthengine authenticate`
        ee.Initialize(project=project)
        log(f"EE login kredensial lokal (project {project})")


def load_regions():
    asset = os.environ.get("BOUNDARY_ASSET", "").strip()
    if asset:
        field = os.environ.get("NAME_FIELD", "NAMOBJ")
        fc = ee.FeatureCollection(asset)
        log(f"Batas wilayah: asset {asset} (kolom {field})")
    else:
        field = "ADM2_NAME"
        fc = ee.FeatureCollection("FAO/GAUL/2015/level2").filter(
            ee.Filter.eq("ADM1_NAME", "Kalimantan Selatan"))
        log("Batas wilayah: FAO GAUL 2015 level 2 (cadangan)")
    return fc.map(lambda f: ee.Feature(f.geometry(), {"wilayah": f.get(field)}))


def latest_complete_run():
    now = ee.Date(int(time.time() * 1000))
    gfs = ee.ImageCollection("NOAA/GFS0P25").filterDate(
        now.advance(-CFG["LOOKBACK_DAYS"], "day"), now.advance(1, "day"))
    creation = gfs.filter(ee.Filter.eq("forecast_hours", 72)).aggregate_max("creation_time").getInfo()
    if creation is None:
        raise RuntimeError("Tidak ada run GFS dengan jam ke-72 dalam rentang pencarian.")
    run = (gfs.filter(ee.Filter.eq("creation_time", creation))
              .filter(ee.Filter.lte("forecast_hours", 72))
              .select(PRECIP))
    hours = sorted(run.aggregate_array("forecast_hours").getInfo())
    return int(creation), run, hours


def p_at(run, h):
    return ee.Image(run.filter(ee.Filter.eq("forecast_hours", h)).first())


def detect_accum_mode(run, hours):
    """Cumulative: nilai tidak pernah turun. Bucket 6 jam: turun tajam dari jam 6 ke jam 7."""
    forced = os.environ.get("ACCUM_MODE", "auto").strip().lower()
    if forced in ("cumulative", "bucket6h"):
        return forced
    if 6 not in hours or 7 not in hours:
        log("Peringatan: jam 6/7 tidak tersedia, deteksi gagal → pakai 'cumulative'")
        return "cumulative"
    box = ee.Geometry.Rectangle([95, -11, 141, 6], None, False)  # Maritime Continent
    diff = p_at(run, 7).subtract(p_at(run, 6))
    mn = diff.reduceRegion(ee.Reducer.min(), box, CFG["SCALE_GFS"],
                           bestEffort=True, maxPixels=1e9).get(PRECIP).getInfo()
    mode = "bucket6h" if (mn is not None and mn < -0.5) else "cumulative"
    log(f"Deteksi akumulasi: min(jam7 − jam6) = {mn} → {mode}")
    return mode


def accum(run, mode, a, b):
    if mode == "cumulative":
        img = p_at(run, b) if a == 0 else p_at(run, b).subtract(p_at(run, a))
    else:
        hours = list(range(a + 6, b + 1, 6))
        img = run.filter(ee.Filter.inList("forecast_hours", hours)).sum()
    return img.max(0).rename("mm")


def antecedent_3day():
    now = ee.Date(int(time.time() * 1000))
    for cid in ("JAXA/GPM_L3/GSMaP/v8/operational", "JAXA/GPM_L3/GSMaP/v7/operational"):
        try:
            col = ee.ImageCollection(cid).filterDate(now.advance(-3, "day"), now)
            n = col.size().getInfo()
            if n > 0:
                log(f"Anteseden: {cid} ({n} citra per jam)")
                return col.select("hourlyPrecipRate").sum().rename("mm"), cid
        except ee.EEException as e:
            log(f"Lewati {cid}: {e}")
    log("Peringatan: GSMaP tidak tersedia, anteseden = 0")
    return ee.Image.constant(0).rename("mm"), None


def classify(p):
    """Status kab/kota dari fraksi luas, plus alasan pemicunya.

    p berisi <band>_mean (fraksi luas 0–1) dan <band>_max dari reduceRegions.
    Mengembalikan (status, status_piksel_maks, luas_pct, alasan).
    """
    def fr(k):
        v = p.get(f"{k}_mean")
        return float(v) if v is not None else 0.0

    st = 0
    for k in (3, 2, 1):
        if fr(f"st{k}") >= CFG["AREA_FRAC"]:
            st = k
            break

    st_px = 0
    for k in (3, 2, 1):
        if (p.get(f"st{k}_max") or 0) >= 1:
            st_px = k
            break

    lvl = st if st > 0 else 1
    luas_pct = round(100 * fr(f"st{lvl}"))

    alasan = ""
    if st > 0:
        kandidat = [
            (f"hujan harian ≥{T_DAILY_LVL[st]} mm", fr(f"d{st}")),
            (f"akumulasi 72 jam ≥{T_72_LVL[st]} mm", fr(f"a{st}")),
            (f"tanah jenuh (hujan 3 hari ≥{CFG['T_ANTECEDENT']} mm)", fr(f"j{st}")),
        ]
        kandidat = sorted([c for c in kandidat if c[1] > 0], key=lambda c: -c[1])
        if kandidat:
            top = kandidat[0][1]
            alasan = "; ".join(c[0] for c in kandidat if c[1] >= 0.25 * top)
    return st, st_px, luas_pct, alasan


# ---------------------------------------------------------------------------
# PROSES UTAMA
# ---------------------------------------------------------------------------
def compute():
    regions = load_regions()
    creation_ms, run_raw, hours = latest_complete_run()
    run_utc = datetime.fromtimestamp(creation_ms / 1000, tz=timezone.utc)
    log(f"Run GFS: {run_utc:%Y-%m-%d %H:%M} UTC, {len(hours)} langkah waktu")

    for h in (24, 48, 72):
        if h not in hours:
            raise RuntimeError(f"Run GFS belum lengkap: jam {h} tidak ada")

    mode = detect_accum_mode(run_raw, hours)
    run = run_raw.map(lambda i: i.resample("bilinear"))

    h1, h2, h3 = accum(run, mode, 0, 24), accum(run, mode, 24, 48), accum(run, mode, 48, 72)
    t72 = accum(run, mode, 0, 72)
    max_daily = h1.max(h2).max(h3)
    ante, ante_src = antecedent_3day()
    ante = ante.resample("bilinear") if ante_src else ante

    s_daily = (max_daily.gte(CFG["T_WASPADA"]).add(max_daily.gte(CFG["T_SIAGA"]))
               .add(max_daily.gte(CFG["T_AWAS"])))
    s_72 = (t72.gte(CFG["T72_WASPADA"]).add(t72.gte(CFG["T72_SIAGA"]))
            .add(t72.gte(CFG["T72_AWAS"])))
    # Status dasar dari ramalan hujan
    base = s_daily.max(s_72)
    # Tanah jenuh (anteseden):
    #  - status dasar ≥ WASPADA → naik 1 tingkat
    #  - status dasar AMAN      → WASPADA hanya bila akumulasi 72 jam ≥ T72_ANTE_MIN
    wet = ante.gte(CFG["T_ANTECEDENT"])
    bump_up = wet.And(base.gte(1))
    bump_new = wet.And(base.eq(0)).And(t72.gte(CFG["T72_ANTE_MIN"]))
    status = base.add(bump_up).add(bump_new).min(3)

    # Fraksi luas per level: status (st), pemicu hujan harian (d),
    # pemicu akumulasi 72 jam (a), dan kenaikan karena tanah jenuh (j)
    frac_bands = []
    for k in (1, 2, 3):
        frac_bands += [
            status.gte(k).rename(f"st{k}"),
            s_daily.gte(k).rename(f"d{k}"),
            s_72.gte(k).rename(f"a{k}"),
            status.gte(k).And(base.lt(k)).rename(f"j{k}"),
        ]

    stack = (h1.rename("h1").addBands(h2.rename("h2")).addBands(h3.rename("h3"))
             .addBands(t72.rename("t72")).addBands(ante.rename("ante"))
             .addBands(ee.Image.cat(frac_bands)).toFloat())

    stats = stack.reduceRegions(
        collection=regions,
        reducer=ee.Reducer.mean().combine(ee.Reducer.max(), "", True),
        scale=CFG["SCALE_STATS"],
    ).getInfo()

    rows = []
    for f in stats["features"]:
        p = f["properties"]

        def g(k):
            v = p.get(k)
            return round(float(v), 1) if v is not None else None

        st, st_px, luas_pct, alasan = classify(p)
        daily = {"H+1": g("h1_max"), "H+2": g("h2_max"), "H+3": g("h3_max")}
        peak_day = max(daily, key=lambda k: daily[k] or -1)
        rows.append({
            "wilayah": p.get("wilayah"),
            "status": st,
            "status_label": STATUS_LABEL[st],
            "luas_pct": luas_pct,
            "alasan": alasan,
            "status_piksel_maks": STATUS_LABEL[st_px],
            "h1_mean": g("h1_mean"), "h1_max": g("h1_max"),
            "h2_mean": g("h2_mean"), "h2_max": g("h2_max"),
            "h3_mean": g("h3_mean"), "h3_max": g("h3_max"),
            "t72_mean": g("t72_mean"), "t72_max": g("t72_max"),
            "ante_mean": g("ante_mean"),
            "puncak_hari": peak_day,
            "puncak_mm": daily[peak_day],
        })

    rows.sort(key=lambda r: (-r["status"], -(r["t72_max"] or 0)))
    try:
        kec = kecamatan_teratas(rows, status, t72, max_daily)
    except Exception as e:  # noqa: BLE001 — info pendamping tidak boleh menggagalkan alert
        log(f"Peringatan: kecamatan teratas dilewati ({e.__class__.__name__}: {e})")
        kec = {}
    for r in rows:
        r["kec_teratas"] = "; ".join(f"{d['kec']} {d['t72']:g} mm" for d in kec.get(r["wilayah"], []))

    run_wita = run_utc.astimezone(WITA)
    meta = {
        "sistem": "AWAS Kalsel — alert hujan 72 jam",
        "run_gfs_utc": run_utc.strftime("%Y-%m-%d %H:%M"),
        "run_gfs_wita": run_wita.strftime("%Y-%m-%d %H:%M"),
        "berlaku_sampai_wita": (run_wita + timedelta(hours=72)).strftime("%Y-%m-%d %H:%M"),
        "dibuat_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "accum_mode": mode,
        "sumber": ["NOAA GFS 0.25° (NOAA/GFS0P25)", ante_src or "anteseden tidak tersedia"],
        "ambang": CFG,
        "skala": "Peringatan tingkat kabupaten/kota (resolusi GFS ±28 km), bukan per kecamatan.",
        "aturan_status": (f"Status kab/kota = level tertinggi yang dilampaui ≥{int(CFG['AREA_FRAC'] * 100)}% "
                          f"luas wilayah. Tanah jenuh menaikkan 1 tingkat; dari AMAN ke WASPADA hanya "
                          f"bila akumulasi 72 jam ≥{CFG['T72_ANTE_MIN']} mm."),
        "catatan": "Ambang awal, belum dikalibrasi dengan kejadian banjir historis.",
        "sungai": sungai_info(accum(run_raw, mode, 0, 72)),
        "penakar": penakar_info(),
        "muka_air": muka_air_info(),
        "kecamatan_teratas": kec,
        "kecamatan_catatan": ("Kecamatan dengan rata-rata hujan ramalan tertinggi di kab/kota berstatus WASPADA ke "
                              "atas. Info pendamping, bukan status kecamatan (resolusi GFS ±28 km)."),
    }
    return meta, rows, run_utc


# ---------------------------------------------------------------------------
# OUTPUT
# ---------------------------------------------------------------------------
CSV_FIELDS = ["wilayah", "status", "status_label", "luas_pct", "alasan", "status_piksel_maks",
              "puncak_hari", "puncak_mm",
              "h1_mean", "h1_max", "h2_mean", "h2_max", "h3_mean", "h3_max",
              "t72_mean", "t72_max", "ante_mean", "kec_teratas"]


def write_csv(path, meta, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["run_gfs_wita", "berlaku_sampai_wita"] + CSV_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({"run_gfs_wita": meta["run_gfs_wita"],
                        "berlaku_sampai_wita": meta["berlaku_sampai_wita"],
                        **{k: r[k] for k in CSV_FIELDS}})


def write_outputs(meta, rows, run_utc):
    DATA.mkdir(parents=True, exist_ok=True)
    with open(LATEST_JSON, "w", encoding="utf-8") as fh:
        json.dump({"meta": meta, "wilayah": rows}, fh, ensure_ascii=False, indent=2)
    write_csv(LATEST_CSV, meta, rows)
    hist = DATA / "history" / f"{run_utc:%Y}" / f"awas_gfs72_{run_utc:%Y%m%d%H}.csv"
    write_csv(hist, meta, rows)
    log(f"Tersimpan: {LATEST_JSON.name}, {LATEST_CSV.name}, {hist.relative_to(ROOT)}")


def load_previous():
    if LATEST_JSON.exists():
        try:
            return json.loads(LATEST_JSON.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    return None


# ---------------------------------------------------------------------------
# TELEGRAM
# ---------------------------------------------------------------------------
def build_message(meta, rows, prev_status, min_status, force_send=False, prev_sungai=None, prev_penakar=None,
                  prev_tma=None):
    naik = [r for r in rows if r["status"] >= min_status
            and r["status"] > prev_status.get(r["wilayah"], 0)]
    turun = [r for r in rows if r["status"] < min_status
             and prev_status.get(r["wilayah"], 0) >= min_status]
    prev_sungai = prev_sungai or {}
    sungai = meta.get("sungai", [])
    s_on = [s for s in sungai if s["aktif"] and not prev_sungai.get(s["pos"], False)]
    s_off = [s for s in sungai if not s["aktif"] and prev_sungai.get(s["pos"], False)]
    pk = meta.get("penakar") or {}
    pk_aktif = {p["slug"]: p for p in pk.get("aktif", [])}
    prev_penakar = set(prev_penakar or [])
    p_on = [p for k, p in pk_aktif.items() if k not in prev_penakar]
    p_off = sorted(prev_penakar - set(pk_aktif)) if pk else []
    ma = meta.get("muka_air") or {}
    ma_aktif = {p["slug"]: p for p in ma.get("aktif", [])}
    prev_tma = set(prev_tma or [])
    t_on = [p for k, p in ma_aktif.items() if k not in prev_tma]
    t_off = sorted(prev_tma - set(ma_aktif)) if ma else []
    if (not naik and not turun and not s_on and not s_off and not p_on and not p_off and not t_on and not t_off
            and not force_send):
        return None

    aktif = [r for r in rows if r["status"] >= 1]
    BLN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
    run = datetime.strptime(meta["run_gfs_wita"], "%Y-%m-%d %H:%M")
    sampai = datetime.strptime(meta["berlaku_sampai_wita"], "%Y-%m-%d %H:%M")
    tgl = lambda d: f"{d.day} {BLN[d.month - 1]} {d:%H.%M}"  # noqa: E731
    mm = lambda v: "-" if v is None else f"{float(v):.0f}"  # noqa: E731
    m_ = lambda v: f"{float(v):.2f}".replace(".", ",")  # noqa: E731

    def hari(h):  # "H+3" -> "H+3, 1 Jan"
        try:
            d = run + timedelta(days=int(str(h).split("+")[1]) - 1)
            return f"{h}, {d.day} {BLN[d.month - 1]}"
        except (IndexError, ValueError):
            return str(h)

    judul = ("📋 <b>AWAS Kalsel · Ringkasan hujan 72 jam</b>" if force_send and not naik and not turun
             else "⚠️ <b>AWAS Kalsel · Prakiraan hujan 72 jam</b>")
    lines = [judul, f"<i>Berlaku {tgl(run)} – {tgl(sampai)} WITA (GFS)</i>"]
    kec_all = meta.get("kecamatan_teratas") or {}
    if aktif:
        for st in (3, 2, 1):
            grup = sorted([r for r in aktif if r["status"] == st], key=lambda r: -(r["t72_max"] or 0))
            if not grup:
                continue
            lines += ["", f"{STATUS_ICON[st]} <b>{STATUS_LABEL[st]}</b> · {len(grup)} wilayah"]
            for r in grup:
                lines.append(f"<b>{r['wilayah']}</b>{' ⬆️' if r in naik else ''} · {r['luas_pct']}% wilayah")
                lines.append(f"   ☔ 72 jam {mm(r['t72_max'])} mm · puncak {mm(r['puncak_mm'])} mm ({hari(r['puncak_hari'])})")
                if "tanah jenuh" in (r.get("alasan") or ""):
                    lines.append(f"   💧 tanah jenuh: hujan 3 hari lalu {mm(r['ante_mean'])} mm")
                kec = kec_all.get(r["wilayah"]) or []
                if kec:
                    lines.append("   📍 " + " · ".join(f"{d['kec']} {mm(d['t72'])}" for d in kec) + " mm")
    else:
        lines += ["", "🟢 Semua kabupaten/kota <b>AMAN</b>"]
    if force_send:
        lines += ["", "<b>Hujan 72 jam tertinggi</b>"]
        for r in sorted(rows, key=lambda r: -(r["t72_max"] or 0))[:3]:
            lines.append(f"   • {r['wilayah']}: {mm(r['t72_max'])} mm (puncak {mm(r['puncak_mm'])} mm, {hari(r['puncak_hari'])})")
    if turun:
        lines += ["", "✅ Kembali aman: " + ", ".join(r["wilayah"] for r in turun)]

    info = []
    for s in sungai:
        if s["aktif"]:
            info += ["", f"🌊 <b>{s['nama']}</b>{' ⬆️' if s in s_on else ''} <i>(eksperimen)</i>",
                     f"   Hujan hulu (tangkapan AWLR {s['pos']}) 72 jam {mm(s['t72_mm'])} mm, ambang {mm(s['ambang_mm'])} mm",
                     f"   {s['keterangan'][0].upper() + s['keterangan'][1:]}"]
        elif s in s_off:
            info += ["", f"✅ {s['nama']}: hujan hulu kembali di bawah {mm(s['ambang_mm'])} mm ({mm(s['t72_mm'])} mm)"]
    if pk_aktif:
        info += ["", f"🌧️ <b>Hujan teramati pos BWS</b>{' ⬆️' if p_on else ''} <i>(eksperimen)</i>"]
        for p in sorted(pk_aktif.values(), key=lambda p: -(p.get("hujan_3h") or p.get("hujan_1h") or 0)):
            info.append(f"   • {nama_pos(p['nama'])}: {mm(p['hujan_1h'])} mm hari ini, "
                        f"{mm(p['hujan_3h'])} mm 3 hari{' ⬆️' if p in p_on else ''}")
    elif p_off:
        info += ["", "✅ Hujan pos BWS: semua kembali di bawah ambang"]
    if ma_aktif:
        info += ["", f"📈 <b>Muka air pos BWS</b>{' ⬆️' if t_on else ''} <i>(eksperimen)</i>"]
        for p in sorted(ma_aktif.values(), key=lambda p: (not p.get("naik_cepat"), p["nama"])):
            ket = []
            if p.get("naik_cepat"):
                ket.append(f"naik {m_(p['ubah_m'])} m/hari")
            if p["kelas"] == "sangat_tinggi":
                ket.append(f"di atas acuan tinggi {m_(p['p98_m'])} m")
            info.append(f"   • {nama_pos(p['nama'])}: {m_(p['rerata_m'])} m, {' · '.join(ket)}{' ⬆️' if p in t_on else ''}")
    elif t_off:
        info += ["", "✅ Muka air pos BWS: semua kembali di bawah acuan tinggi"]
    lines += info

    ket = [f"WASPADA/SIAGA/AWAS = hujan harian ≥{T_DAILY_LVL[1]}/{T_DAILY_LVL[2]}/{T_DAILY_LVL[3]} mm "
           f"atau 72 jam ≥{T_72_LVL[1]}/{T_72_LVL[2]}/{T_72_LVL[3]} mm di ≥{round(CFG['AREA_FRAC'] * 100)}% wilayah"]
    if any(kec_all.get(r["wilayah"]) for r in aktif):
        ket.append("📍 = Kecamatan dengan hujan ramalan tertinggi (mm/72 jam), bukan status kecamatan")
    if pk_aktif:
        ket.append("hari pengamatan pos mulai 07.00 WITA")
    if ma_aktif:
        ket.append("acuan muka air = persentil 98 arsip pos 2024–2026, bukan siaga resmi BWS")
    lines += ["", "<i>" + ". ".join(k[0].upper() + k[1:] for k in ket) + ". Ambang belum dikalibrasi penuh. Sumber: NOAA GFS, JAXA GSMaP, "
                  "BWS Kalimantan III.</i>"]
    return "\n".join(lines)


def send_telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        log("Telegram tidak dikonfigurasi, notifikasi dilewati")
        return
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=30,
    )
    if r.ok:
        log("Notifikasi Telegram terkirim")
    else:
        log(f"Telegram gagal: {r.status_code} {r.text[:200]}")


# ---------------------------------------------------------------------------
def main():
    init_ee()
    prev = load_previous()
    meta, rows, run_utc = compute()

    notify_now = os.environ.get("NOTIFY_NOW") == "1"
    if (prev and prev.get("meta", {}).get("run_gfs_utc") == meta["run_gfs_utc"]
            and os.environ.get("FORCE") != "1" and not notify_now):
        log("Run GFS sama dengan sebelumnya — tidak ada pembaruan.")
        return 0

    prev_status = {r["wilayah"]: r["status"] for r in (prev or {}).get("wilayah", [])}
    write_outputs(meta, rows, run_utc)

    for r in rows:
        log(f"  {r['status_label']:<8} {r['wilayah']:<22} luas {r['luas_pct']:>3}% | "
            f"puncak {r['puncak_mm']} mm ({r['puncak_hari']}), 72j {r['t72_max']} mm | "
            f"{r['alasan'] or '-'}")

    min_status = int(os.environ.get("ALERT_MIN_STATUS", "2"))
    prev_sungai = {s["pos"]: s.get("aktif", False)
                   for s in (prev or {}).get("meta", {}).get("sungai", [])}
    prev_penakar = [p["slug"] for p in ((prev or {}).get("meta", {}).get("penakar") or {}).get("aktif", [])]
    prev_tma = [p["slug"] for p in ((prev or {}).get("meta", {}).get("muka_air") or {}).get("aktif", [])]
    msg = build_message(meta, rows, prev_status, min_status, force_send=notify_now,
                        prev_sungai=prev_sungai, prev_penakar=prev_penakar, prev_tma=prev_tma)
    if msg:
        send_telegram(msg)
    else:
        log("Tidak ada perubahan status di atas ambang — tanpa notifikasi")
    return 0


if __name__ == "__main__":
    sys.exit(main())
