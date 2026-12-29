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
import requests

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


def kelaskan(rate):
    """mm/jam → citra RGB berkelas, transparan di bawah 0,5 mm/jam."""
    k = ee.Image(0)
    for i, b in enumerate(KELAS):
        k = k.where(rate.gte(b), i + 1)
    k = k.updateMask(k.gt(0))
    return k.visualize(min=1, max=len(KELAS), palette=[w.lstrip("#") for w in WARNA])


def thumb(img, path):
    region = ee.Geometry.Rectangle([BARAT, SELATAN, TIMUR, UTARA], None, False)
    url = img.getThumbURL({"region": region, "dimensions": LEBAR_PX, "format": "png", "crs": "EPSG:4326"})
    for i in range(3):
        try:
            r = requests.get(url, timeout=120)
            r.raise_for_status()
            path.write_bytes(r.content)
            return True
        except requests.RequestException as e:
            log(f"  unduh {path.name} gagal ({e.__class__.__name__}), coba lagi")
            time.sleep(3 * (i + 1))
    return False


def bingkai_gsmap():
    now = ee.Date(int(time.time() * 1000))
    for cid in ("JAXA/GPM_L3/GSMaP/v8/operational", "JAXA/GPM_L3/GSMaP/v7/operational"):
        col = (ee.ImageCollection(cid).filterDate(now.advance(-3, "day"), now)
               .select("hourlyPrecipRate").sort("system:time_start", False).limit(JAM_LALU))
        try:
            waktu = col.aggregate_array("system:time_start").getInfo()
        except ee.EEException as e:
            log(f"Lewati {cid}: {e}")
            continue
        if waktu:
            log(f"GSMaP: {cid}, {len(waktu)} jam, terakhir "
                f"{datetime.fromtimestamp(max(waktu) / 1000, WITA):%d %b %H.%M} WITA")
            out = []
            for t in sorted(waktu):
                img = ee.Image(col.filter(ee.Filter.eq("system:time_start", t)).first())
                # time_start = awal jam pengamatan; label pada akhir jam
                akhir = datetime.fromtimestamp(t / 1000, timezone.utc) + timedelta(hours=1)
                out.append(("obs", akhir, img.resample("bilinear")))
            return out, cid
    raise RuntimeError("GSMaP tidak tersedia")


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


def main():
    init_ee()
    OUT.mkdir(parents=True, exist_ok=True)
    obs, obs_src = bingkai_gsmap()
    gfs, run_utc = bingkai_gfs(obs[-1][1])
    semua = obs + gfs

    def kerja(item):
        jenis, akhir, rate = item
        nama = f"{jenis}_{akhir:%Y%m%d%H}.png"
        ok = thumb(kelaskan(rate), OUT / nama)
        return {"file": nama, "jenis": "pengamatan" if jenis == "obs" else "ramalan",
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
        "legenda": [{"warna": w, "label": lb} for w, lb in zip(WARNA, LABEL)],
        "frames": frames,
    }
    (OUT / "frames.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    ukuran = sum(p.stat().st_size for p in OUT.glob("*.png")) / 1e6
    log(f"Tersimpan {len(frames)} bingkai ({ukuran:.1f} MB): "
        f"{sum(f['jenis'] == 'pengamatan' for f in frames)} pengamatan, "
        f"{sum(f['jenis'] == 'ramalan' for f in frames)} ramalan")


if __name__ == "__main__":
    main()
