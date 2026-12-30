#!/usr/bin/env python3
"""
AWAS Kalsel - Hujan bulanan di titik ibu kota 13 kab/kota (gaya J-FEW).

Sumber (rata-rata lingkaran radius 3 km di sekitar titik):
  CHIRPS v2 harian (UCSB-CHG/CHIRPS/DAILY, 0,05°, dikoreksi data stasiun) 1981-sekarang:
      hujan bulanan, hari hujan (>= 1 mm) dan hari hujan lebat (>= 50 mm).
  IMERG V07 Final bulanan (NASA/GPM_L3/IMERG_MONTHLY_V07, 0,1°).
  GSMaP v8 operasional (JAXA) sebagai nilai sementara untuk bulan sesudah IMERG Final terakhir.
Keluaran: data/titik/hujan_ibukota.json
Env: GEE_SERVICE_ACCOUNT_KEY, GEE_PROJECT, FULL=1 untuk hitung ulang semua tahun.
"""
import json
import os
import sys
import time
from calendar import monthrange
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "titik" / "hujan_ibukota.json"

# Koordinat pusat kota (perkiraan, dari peta umum; bukan titik stasiun)
TITIK = [
    ("63.01", "Tanah Laut", "Pelaihari", -3.7997, 114.7633),
    ("63.02", "Kotabaru", "Kotabaru", -3.2353, 116.2253),
    ("63.03", "Banjar", "Martapura", -3.4136, 114.8486),
    ("63.04", "Barito Kuala", "Marabahan", -2.9886, 114.7550),
    ("63.05", "Tapin", "Rantau", -2.9417, 115.1625),
    ("63.06", "Hulu Sungai Selatan", "Kandangan", -2.7864, 115.2672),
    ("63.07", "Hulu Sungai Tengah", "Barabai", -2.5847, 115.3833),
    ("63.08", "Hulu Sungai Utara", "Amuntai", -2.4167, 115.2500),
    ("63.09", "Tabalong", "Tanjung", -2.1667, 115.3833),
    ("63.10", "Tanah Bumbu", "Batulicin", -3.4472, 115.9853),
    ("63.11", "Balangan", "Paringin", -2.3328, 115.4644),
    ("63.71", "Kota Banjarmasin", "Banjarmasin", -3.3186, 114.5944),
    ("63.72", "Kota Banjarbaru", "Banjarbaru", -3.4425, 114.8317),
]
RADIUS = 3000


def log(m):
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {m}", flush=True)


def init_ee():
    import ee
    key = os.environ.get("GEE_SERVICE_ACCOUNT_KEY", "").strip()
    project = os.environ.get("GEE_PROJECT", "awas-kalsel")
    if key:
        info = json.loads(key)
        ee.Initialize(ee.ServiceAccountCredentials(info["client_email"], key_data=key), project=project)
    else:
        ee.Initialize(project=project)
    return ee


def retry(fn, what, tries=5):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            log(f"{what}: gagal ({str(e)[:150]}); coba lagi {i + 1}/{tries}")
            time.sleep(20 * (i + 1))
    raise RuntimeError(f"{what}: gagal {tries} kali")


def utm50s(lat, lon):
    from pyproj import Transformer
    e, n = Transformer.from_crs("EPSG:4326", "EPSG:32750", always_xy=True).transform(lon, lat)
    return round(e, 1), round(n, 1)


def ambil(ee, fc, img, scale, what):
    res = retry(lambda: img.reduceRegions(fc, ee.Reducer.mean(), scale=scale).getInfo(), what)
    return {f["properties"]["kode"]: f["properties"] for f in res["features"]}


def produk_di_pos(ee):
    """Hujan bulanan 5 produk satelit di titik pos BWS dalam 20 km dari ibu kota (2024-sekarang)."""
    import csv
    from math import hypot
    pos = []
    with open(ROOT / "data" / "penakar" / "pos.csv") as f:
        for r in csv.DictReader(f):
            try:
                la, lo = float(r["lat"]), float(r["lon"])
            except ValueError:
                continue
            hj = ROOT / "data" / "penakar" / "harian" / f"{r['slug']}.csv"
            if not hj.exists() or "hujan_mm" not in hj.read_text().split("\n")[0]:
                continue
            dk = min((hypot((la - t[3]) * 111, (lo - t[4]) * 111), t[0]) for t in TITIK)
            if dk[0] <= 20:
                pos.append({"slug": r["slug"], "nama": r["nama"], "lat": la, "lon": lo})
    fc = ee.FeatureCollection([ee.Feature(ee.Geometry.Point([p["lon"], p["lat"]]), {"kode": p["slug"]}) for p in pos])
    col = {
        "imerg": ee.ImageCollection("NASA/GPM_L3/IMERG_MONTHLY_V07").select("precipitation"),
        "gsmap_g": ee.ImageCollection("JAXA/GPM_L3/GSMaP/v8/operational")
                   .filter(ee.Filter.listContains("system:band_names", "gaugeCalibratedPrecipitation"))
                   .select("gaugeCalibratedPrecipitation"),
        "persiann": ee.ImageCollection("NOAA/PERSIANN-CDR").select("precipitation"),
        "chirps": ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY").select("precipitation"),
        "era5": ee.ImageCollection("ECMWF/ERA5_LAND/MONTHLY_AGGR").select("total_precipitation_sum"),
    }
    akhir = {k: retry(lambda c=c: ee.Date(c.aggregate_max("system:time_start")).format("YYYY-MM-dd").getInfo(), f"tanggal {k}")
             for k, c in col.items()}
    now = datetime.now(timezone.utc)
    out = {p["slug"]: {} for p in pos}
    for y in range(2024, now.year + 1):
        for k, c in col.items():
            bands = []
            for m in range(1, 13):
                d0 = f"{y}-{m:02d}-01"
                if d0 > now.strftime("%Y-%m-%d") or d0 > akhir[k]:
                    break
                c2 = c.filterDate(d0, ee.Date(d0).advance(1, "month"))
                jam = monthrange(y, m)[1] * 24
                img = {"imerg": lambda: c2.first().multiply(jam), "era5": lambda: c2.first().multiply(1000)}.get(k, lambda: c2.sum())()
                bands.append(img.rename(f"{k}_{m}"))
            if not bands:
                continue
            try:
                res = retry(lambda: ee.Image.cat(bands).reduceRegions(fc, ee.Reducer.first(), scale=5000).getInfo(),
                            f"{k} pos {y}", tries=3)
            except RuntimeError as e:
                log(str(e))
                continue
            for f in res["features"]:
                pr = f["properties"]
                for b, v in pr.items():
                    if b.startswith(k + "_") and b.rsplit("_", 1)[1].isdigit() and v is not None:
                        out[pr["kode"]].setdefault(f"{y}-{int(b.rsplit('_', 1)[1]):02d}", {})[k] = round(v, 1)
        log(f"produk pos {y} selesai")
    # bulan berjalan / produk yang belum lengkap sebulan tidak dipakai untuk akurasi
    return {"pos": pos, "akhir": akhir, "bulanan": out}


def main():
    ee = init_ee()
    fc = ee.FeatureCollection([ee.Feature(ee.Geometry.Point([lon, lat]).buffer(RADIUS), {"kode": k})
                               for k, _, _, lat, lon in TITIK])
    old = json.loads(OUT.read_text()) if OUT.exists() and os.environ.get("FULL") != "1" else None
    data = {k: {} for k, *_ in TITIK}
    if old:
        for t in old["titik"]:
            data[t["kode"]] = t["bulanan"]
    now = datetime.now(timezone.utc)
    chirps = ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY").select("precipitation")
    imerg = ee.ImageCollection("NASA/GPM_L3/IMERG_MONTHLY_V07").select("precipitation")
    gsmap = ee.ImageCollection("JAXA/GPM_L3/GSMaP/v8/operational").select("hourlyPrecipRate")
    tgl = lambda col: retry(lambda: ee.Date(col.aggregate_max("system:time_start")).format("YYYY-MM-dd").getInfo(), "tanggal")  # noqa: E731
    ch_akhir, im_akhir, gs_akhir = tgl(chirps), tgl(imerg), tgl(gsmap)
    log(f"Data terakhir: CHIRPS {ch_akhir}, IMERG Final {im_akhir}, GSMaP {gs_akhir}")
    sudah = {k[:4] for k in data["63.01"]} if old else set()
    th_baru = [y for y in range(1981, now.year + 1) if str(y) not in sudah or y >= now.year - 1]

    for y in th_baru:
        rec = {k: {} for k in data}
        # CHIRPS: hujan, hari hujan, hari lebat per bulan
        bands = []
        for m in range(1, 13):
            d0 = f"{y}-{m:02d}-01"
            if d0 > ch_akhir:
                break
            c = chirps.filterDate(d0, ee.Date(d0).advance(1, "month"))
            bands += [c.sum().rename(f"c{m}"), c.map(lambda i: i.gte(1)).sum().rename(f"h{m}"),
                      c.map(lambda i: i.gte(50)).sum().rename(f"l{m}")]
        if bands:
            r = ambil(ee, fc, ee.Image.cat(bands), 5566, f"CHIRPS {y}")
            for k, p in r.items():
                for m in range(1, 13):
                    if f"c{m}" in p and p[f"c{m}"] is not None:
                        rec[k][f"{y}-{m:02d}"] = {"c": round(p[f"c{m}"], 1), "hh": round(p[f"h{m}"], 1),
                                                  "hl": round(p[f"l{m}"], 1)}
        # IMERG Final (mm/jam rata-rata bulanan -> mm/bulan), lalu GSMaP sementara
        bands, sumber = [], {}
        for m in range(1, 13):
            d0 = f"{y}-{m:02d}-01"
            if d0 > now.strftime("%Y-%m-%d") or (y, m) < (2000, 6):
                continue
            jam = monthrange(y, m)[1] * 24
            if d0 <= im_akhir:
                bands.append(imerg.filterDate(d0, ee.Date(d0).advance(1, "month")).first()
                             .multiply(jam).rename(f"i{m}"))
                sumber[m] = "F"
            elif d0 <= gs_akhir:
                bands.append(gsmap.filterDate(d0, ee.Date(d0).advance(1, "month")).sum().rename(f"i{m}"))
                sumber[m] = "P"
        if bands:
            r = ambil(ee, fc, ee.Image.cat(bands), 11132, f"IMERG/GSMaP {y}")
            for k, p in r.items():
                for m, s in sumber.items():
                    v = p.get(f"i{m}")
                    if v is not None:
                        rec[k].setdefault(f"{y}-{m:02d}", {}).update({"i": round(v, 1), "s": s})
        for k in data:
            data[k] = {b: v for b, v in data[k].items() if not b.startswith(f"{y}-")}
            data[k].update(rec[k])
        log(f"{y} selesai")

    titik = []
    for k, kab, kota, lat, lon in TITIK:
        e, n = utm50s(lat, lon)
        b = dict(sorted(data[k].items()))
        normal = []
        for m in range(1, 13):
            xs = [b[f"{y}-{m:02d}"]["c"] for y in range(1991, 2021) if "c" in b.get(f"{y}-{m:02d}", {})]
            normal.append(round(sum(xs) / len(xs), 1) if xs else None)
        titik.append({"kode": k, "kab": kab, "ibukota": kota, "lat": lat, "lon": lon, "utm_e": e, "utm_n": n,
                      "normal_chirps_1991_2020": normal, "bulanan": b})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    try:
        pp = produk_di_pos(ee)
        (OUT.parent / "produk_di_pos.json").write_text(json.dumps(pp, separators=(",", ":"), ensure_ascii=False))
        log(f"Produk satelit di {len(pp['pos'])} pos tersimpan")
    except Exception as e:  # noqa: BLE001
        log(f"Produk di pos gagal: {str(e)[:200]}")
    OUT.write_text(json.dumps({
        "dibuat_utc": now.strftime("%Y-%m-%d %H:%M"), "radius_m": RADIUS,
        "sampai": {"chirps": ch_akhir, "imerg_final": im_akhir, "gsmap": gs_akhir},
        "catatan": "Rata-rata lingkaran radius 3 km di sekitar pusat kota (koordinat perkiraan). "
                   "c = CHIRPS mm/bulan, hh = hari hujan >=1 mm, hl = hari hujan >=50 mm (CHIRPS), "
                   "i = IMERG V07 Final mm/bulan (s=F) atau GSMaP v8 sementara (s=P). Bulan berjalan belum lengkap.",
        "titik": titik}, separators=(",", ":"), ensure_ascii=False))
    log(f"Tersimpan {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    sys.exit(main())
