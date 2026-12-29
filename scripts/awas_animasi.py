"""Bingkai animasi hujan untuk peta AWAS: 24 jam terakhir (JAXA GSMaP) disambung ramalan 72 jam (NOAA GFS).

Keluaran di out_animasi/ (diterbitkan workflow ke branch data-animasi, tanpa riwayat):
  frames.json            daftar bingkai: file, waktu WITA, jenis (pengamatan/ramalan), batas peta, legenda
  obs_YYYYMMDDHH.png     hujan teramati per jam (mm/jam), GSMaP
  gfs_YYYYMMDDHH.png     ramalan GFS, rata-rata mm/jam dalam jendela 3 jam yang berakhir pada jam itu
Piksel < 0,5 mm/jam transparan. Kelas warna sama untuk pengamatan dan ramalan.
"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ee
import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from awas_gfs72 import detect_accum_mode, init_ee, log, p_at  # noqa: E402

OUT = Path(os.environ.get("OUT_DIR", "out_animasi"))
WITA = timezone(timedelta(hours=8))
# Kalsel plus tepi ±0,5° supaya hujan yang mendekat ikut terlihat
BARAT, SELATAN, TIMUR, UTARA = 113.8, -4.7, 117.0, -0.8
LEBAR_PX = 640
JAM_LALU = 24
JAM_RAMALAN = 72
LANGKAH_GFS = 3
# Batas kelas (mm/jam) dan warnanya; kelas pertama dimulai dari 0,5 mm/jam
KELAS = [0.5, 1, 2, 5, 10, 20, 50]
WARNA = ["#a6dcf7", "#4fb3ec", "#1f78d1", "#2ca25f", "#f2c12e", "#e66b1f", "#b3261e"]
LABEL = ["0,5–1", "1–2", "2–5", "5–10", "10–20", "20–50", "≥50"]


TINGGI_PX = round(LEBAR_PX * (UTARA - SELATAN) / (TIMUR - BARAT))
GRID = {"dimensions": {"width": LEBAR_PX, "height": TINGGI_PX},
        "affineTransform": {"scaleX": (TIMUR - BARAT) / LEBAR_PX, "shearX": 0, "translateX": BARAT,
                            "shearY": 0, "scaleY": -(UTARA - SELATAN) / TINGGI_PX, "translateY": UTARA},
        "crsCode": "EPSG:4326"}
RGBA = np.array([[0, 0, 0, 0]] + [[int(w[i:i + 2], 16) for i in (1, 3, 5)] + [215] for w in WARNA], dtype=np.uint8)


def gambar(rate, path):
    """mm/jam → PNG berkelas, transparan di bawah 0,5 mm/jam. Dihitung dengan computePixels
    (izin komputasi biasa), lalu diwarnai di sini, jadi tidak perlu izin thumbnails EE."""
    for i in range(3):
        try:
            arr = ee.data.computePixels({"expression": rate.rename("r").unmask(0).toFloat(),
                                         "fileFormat": "NUMPY_NDARRAY", "grid": GRID})
            r = np.nan_to_num(arr["r"].astype(float))
            k = np.digitize(r, KELAS)  # 0 = di bawah 0,5 mm/jam
            Image.fromarray(RGBA[k], "RGBA").save(path, optimize=True)
            return float(r.max())
        except Exception as e:  # noqa: BLE001
            log(f"  {path.name} gagal ({e.__class__.__name__}: {str(e)[:120]}), coba lagi")
            time.sleep(3 * (i + 1))
    return None


SUMBER_OBS = [  # (koleksi, band, menit per citra); dipilih yang paling baru
    ("JAXA/GPM_L3/GSMaP/v8/operational", "hourlyPrecipRate", 60),
    ("NASA/GPM_L3/IMERG_V07", "precipitation", 30),
]


def bingkai_gsmap():
    """Hujan teramati per jam, 24 jam terakhir yang tersedia, dari sumber satelit paling baru di GEE."""
    now = ee.Date(int(time.time() * 1000))
    terbaik = None
    for cid, band, menit in SUMBER_OBS:
        try:
            t = (ee.ImageCollection(cid).filterDate(now.advance(-5, "day"), now)
                 .aggregate_max("system:time_start").getInfo())
        except ee.EEException as e:
            log(f"Lewati {cid}: {str(e)[:100]}")
            continue
        if t:
            log(f"Pengamatan {cid}: citra terakhir {datetime.fromtimestamp(t / 1000, WITA):%d %b %H.%M} WITA")
            if terbaik is None or t > terbaik[3]:
                terbaik = (cid, band, menit, t)
    if not terbaik:
        raise RuntimeError("Tidak ada data hujan satelit")
    cid, band, menit, t_akhir = terbaik
    akhir_jam = datetime.fromtimestamp(t_akhir / 1000, timezone.utc).replace(minute=0, second=0, microsecond=0)
    if menit == 30:  # dua citra setengah jam → rata-rata mm/jam untuk jam itu
        akhir_jam = (datetime.fromtimestamp(t_akhir / 1000, timezone.utc) + timedelta(minutes=30)).replace(
            minute=0, second=0, microsecond=0)
    else:
        akhir_jam += timedelta(hours=1)
    col = ee.ImageCollection(cid).select(band)
    out = []
    for j in range(JAM_LALU, 0, -1):
        akhir = akhir_jam - timedelta(hours=j - 1)
        awal = akhir - timedelta(hours=1)
        img = (col.filterDate(awal.strftime("%Y-%m-%dT%H:%M:%S"), akhir.strftime("%Y-%m-%dT%H:%M:%S"))
               .mean().setDefaultProjection(ee.Image(col.first()).projection()))
        out.append(("obs", akhir, img.resample("bilinear")))
    log(f"Dipakai {cid}: {JAM_LALU} jam s.d. {akhir_jam.astimezone(WITA):%d %b %H.%M} WITA")
    return out, cid


def run_gfs():
    now = ee.Date(int(time.time() * 1000))
    gfs = ee.ImageCollection("NOAA/GFS0P25").filterDate(now.advance(-2, "day"), now.advance(1, "day"))
    creation = gfs.filter(ee.Filter.eq("forecast_hours", JAM_RAMALAN)).aggregate_max("creation_time").getInfo()
    if creation is None:
        raise RuntimeError("Run GFS lengkap 72 jam tidak ada")
    run = (gfs.filter(ee.Filter.eq("creation_time", creation))
              .filter(ee.Filter.lte("forecast_hours", JAM_RAMALAN)).select("total_precipitation_surface"))
    return int(creation), run, sorted(run.aggregate_array("forecast_hours").getInfo())


def hujan_jendela(run, mode, a, b):
    """Jumlah hujan (mm) dalam (a, b] jam; b − a ≤ 6 dan tidak melintasi batas ember 6 jam."""
    if mode == "cumulative":
        img = p_at(run, b) if a == 0 else p_at(run, b).subtract(p_at(run, a))
    else:  # bucket6h: nilai jam h = akumulasi sejak kelipatan 6 jam terakhir
        img = p_at(run, b) if a % 6 == 0 else p_at(run, b).subtract(p_at(run, a))
    return img.max(0)


def bingkai_gfs(sejak_utc):
    creation_ms, run, hours = run_gfs()
    run_utc = datetime.fromtimestamp(creation_ms / 1000, timezone.utc)
    mode = detect_accum_mode(run, hours)
    proj = p_at(run, LANGKAH_GFS).projection()
    out = []
    for b in range(LANGKAH_GFS, JAM_RAMALAN + 1, LANGKAH_GFS):
        akhir = run_utc + timedelta(hours=b)
        if akhir <= sejak_utc or b not in hours or (b - LANGKAH_GFS) not in hours:
            continue
        rate = hujan_jendela(run, mode, b - LANGKAH_GFS, b).divide(LANGKAH_GFS)
        out.append(("gfs", akhir, rate.setDefaultProjection(proj).resample("bilinear")))
    log(f"GFS: run {run_utc:%Y-%m-%d %H:%M} UTC ({mode}), {len(out)} bingkai ramalan setelah pengamatan terakhir")
    return out, run_utc


def bingkai_isi(obs_akhir, run_utc):
    """Isi jeda antara pengamatan satelit terakhir dan run GFS terbaru dengan jam 0–6
    dari run GFS sebelumnya (tiap run 6 jam: jendela (0,3] dan (3,6])."""
    if run_utc - obs_akhir < timedelta(hours=LANGKAH_GFS):
        return []
    awal = obs_akhir - timedelta(hours=6)
    gfs = (ee.ImageCollection("NOAA/GFS0P25")
           .filterDate(awal.strftime("%Y-%m-%dT%H:%M:%S"), run_utc.strftime("%Y-%m-%dT%H:%M:%S"))
           .filter(ee.Filter.lte("forecast_hours", 6)).select("total_precipitation_surface"))
    runs = sorted(set(gfs.aggregate_array("creation_time").getInfo()))
    out = []
    for c in runs:
        c_utc = datetime.fromtimestamp(c / 1000, timezone.utc)
        run = gfs.filter(ee.Filter.eq("creation_time", c))
        hours = run.aggregate_array("forecast_hours").getInfo()
        if not all(h in hours for h in (3, 6)):
            continue
        mode = "cumulative" if 1 not in hours else detect_accum_mode(run, sorted(hours))
        proj = p_at(run, 3).projection()
        for a, b in ((0, 3), (3, 6)):
            akhir = c_utc + timedelta(hours=b)
            if akhir <= obs_akhir or akhir > run_utc:
                continue
            rate = hujan_jendela(run, mode, a, b).divide(b - a)
            out.append(("isi", akhir, rate.setDefaultProjection(proj).resample("bilinear")))
    log(f"Pengisi jeda: {len(out)} bingkai dari {len(runs)} run GFS sebelumnya")
    return out


def main():
    init_ee()
    OUT.mkdir(parents=True, exist_ok=True)
    obs, obs_src = bingkai_gsmap()
    gfs, run_utc = bingkai_gfs(obs[-1][1])
    isi = bingkai_isi(obs[-1][1], run_utc)
    semua = obs + isi + gfs

    def kerja(item):
        jenis, akhir, rate = item
        nama = f"{jenis}_{akhir:%Y%m%d%H}.png"
        maks = gambar(rate, OUT / nama)
        ok = maks is not None
        return {"maks_mm_jam": round(maks, 1) if ok else None,
                "file": nama, "jenis": {"obs": "pengamatan", "isi": "model", "gfs": "ramalan"}[jenis],
                "waktu_utc": akhir.strftime("%Y-%m-%dT%H:%MZ"),
                "waktu_wita": akhir.astimezone(WITA).strftime("%Y-%m-%d %H:%M"),
                "satuan": "mm/jam" if jenis == "obs" else f"mm/jam (rata-rata {LANGKAH_GFS} jam)"} if ok else None

    with ThreadPoolExecutor(max_workers=8) as ex:
        frames = [f for f in ex.map(kerja, semua) if f]
    if len(frames) < 10:
        raise RuntimeError(f"Bingkai terlalu sedikit ({len(frames)})")
    meta = {
        "dibuat_wita": datetime.now(WITA).strftime("%Y-%m-%d %H:%M"),
        "batas": [[SELATAN, BARAT], [UTARA, TIMUR]],
        "sumber_pengamatan": obs_src,
        "sumber_ramalan": "NOAA GFS 0.25° (NOAA/GFS0P25)",
        "run_gfs_wita": run_utc.astimezone(WITA).strftime("%Y-%m-%d %H:%M"),
        "pengamatan_terakhir_wita": obs[-1][1].astimezone(WITA).strftime("%Y-%m-%d %H:%M"),
        # jeda antara pengamatan terakhir dan bingkai ramalan pertama (data satelit di GEE bisa tertinggal)
        "jeda_jam": round((run_utc - obs[-1][1]).total_seconds() / 3600, 1),
        "catatan_model": ("Bingkai 'model' mengisi jeda antara pengamatan satelit terakhir dan run GFS terbaru, "
                          "memakai ramalan 0–6 jam dari run GFS sebelumnya."),
        "legenda": [{"warna": w, "label": lb} for w, lb in zip(WARNA, LABEL)],
        "frames": frames,
    }
    (OUT / "frames.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    ukuran = sum(p.stat().st_size for p in OUT.glob("*.png")) / 1e6
    log(f"Tersimpan {len(frames)} bingkai ({ukuran:.1f} MB): "
        f"{sum(f['jenis'] == 'pengamatan' for f in frames)} pengamatan, "
        f"{sum(f['jenis'] == 'model' for f in frames)} model pengisi jeda, "
        f"{sum(f['jenis'] == 'ramalan' for f in frames)} ramalan")


if __name__ == "__main__":
    main()
