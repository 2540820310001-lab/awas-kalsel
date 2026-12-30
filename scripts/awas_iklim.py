"""Panel "Kondisi iklim" dan "Analog sejarah Kalsel" untuk peta AWAS.

Dijalankan harian oleh .github/workflows/awas-iklim.yml. Keluaran di data/iklim/:
  iklim.json                  status dan deret ENSO, IOD, MJO + ringkasan ramalan resmi
  chirps_kalsel_bulanan.csv   hujan bulanan rata-rata wilayah Kalsel (CHIRPS), 1981–kini (ditambah bertahap)
  oni.csv                     ONI resmi NOAA CPC (musim 3-bulanan), 1950–kini
  analog_kalsel.json          hujan Kalsel pada tahun sesudah El Niño kuat vs tahun El Niño-nya

Sumber:
  ONI dan Niño 3.4 mingguan  : NOAA CPC (cpc.ncep.noaa.gov/data/indices)
  IOD (DMI) dan Niño 3.4 harian: dihitung dari NOAA OISST v2.1 (anomali, Earth Engine)
  MJO (RMM)                   : Bureau of Meteorology Australia
  Hujan Kalsel                : CHIRPS daily (UCSB-CHG), Earth Engine
"""
import csv
import json
import os
import re
import statistics
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import ee
import requests
from shapely.geometry import mapping, shape
from shapely.ops import unary_union

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from awas_gfs72 import init_ee, log  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "iklim"
KAB = ROOT / "data" / "static" / "batas_kabkota_kalsel.geojson"
WITA = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (awas-kalsel; peringatan dini banjir; github.com/2540820310001-lab/awas-kalsel)"}
KLIM = (1991, 2020)          # periode normal
AMBANG_KUAT = 1.5            # ONI puncak ≥ 1,5 °C = El Niño kuat
BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]

# Ringkasan pernyataan resmi terbaru (diperbarui manual saat lembaga merilis pembaruan)
RAMALAN_RESMI = [
    {"lembaga": "NOAA CPC", "tanggal": "2026-12-10",
     "isi": "El Niño sangat kuat; diperkirakan memuncak dalam 1–2 bulan lalu melemah pada Mar–Mei 2027.",
     "url": "https://www.cpc.ncep.noaa.gov/products/analysis_monitoring/enso_advisory/ensodisc.shtml"},
    {"lembaga": "WMO", "tanggal": "2026-12-03",
     "isi": "Peluang El Niño ±100% s.d. Jan–Mar 2027, 90% Feb–Apr, 80% Mar–Mei; peluang La Niña dalam periode itu nyaris nol.",
     "url": "https://wmo.int/themes/el-nino-la-nina-phenomena"},
    {"lembaga": "BMKG", "tanggal": "2026-12-24",
     "isi": "El Niño melemah setelah puncak akhir 2026, ENSO menuju netral Mei–Jul dan berpeluang La Niña; 2027 diperkirakan lebih basah dari 2026.",
     "url": "https://www.bmkg.go.id"},
]


def ambil(url, **kw):
    for i in range(3):
        try:
            r = requests.get(url, headers=UA, timeout=60, **kw)
            r.raise_for_status()
            return r.text
        except requests.RequestException as e:
            log(f"  {url.split('/')[2]} gagal ({e.__class__.__name__}), coba lagi")
            time.sleep(5 * (i + 1))
    return None


# --------------------------------------------------------------------------- ENSO resmi
MUSIM = ["DJF", "JFM", "FMA", "MAM", "AMJ", "MJJ", "JJA", "JAS", "ASO", "SON", "OND", "NDJ"]


def oni_cpc():
    """[(tahun, idx_musim 0..11, anomali)], idx 0 = DJF (bulan tengah Jan)."""
    t = ambil("https://www.cpc.ncep.noaa.gov/data/indices/oni.ascii.txt")
    out = []
    for ln in (t or "").splitlines():
        m = re.match(r"\s*([A-Z]{3})\s+(\d{4})\s+(-?\d+\.\d+)\s+(-?\d+\.\d+)", ln)
        if m and m.group(1) in MUSIM:
            out.append((int(m.group(2)), MUSIM.index(m.group(1)), float(m.group(4))))
    log(f"ONI CPC: {len(out)} musim" + (f", terakhir {MUSIM[out[-1][1]]} {out[-1][0]} = {out[-1][2]:+.2f}" if out else ""))
    return out


def nino34_mingguan_cpc():
    t = ambil("https://www.cpc.ncep.noaa.gov/data/indices/wksst9120.for")
    out = []
    for ln in (t or "").splitlines():
        m = re.match(r"\s*(\d{2}[A-Z]{3}\d{4})\s+(.*)", ln)
        if not m:
            continue
        angka = re.findall(r"-?\d+\.\d", m.group(2))
        if len(angka) == 8:
            d = datetime.strptime(m.group(1).title(), "%d%b%Y").date()
            out.append((d.isoformat(), float(angka[5])))
    baris = [ln for ln in (t or "").splitlines() if re.match(r"\s*\d{2}[A-Z]{3}\d{4}", ln)]
    if baris:
        log(f"  contoh baris terakhir: {baris[-1]!r}")
    log(f"Niño 3.4 mingguan CPC: {len(out)} minggu" + (f", terakhir {out[-1]}" if out else ""))
    return out[-104:]


def soi_cpc():
    """SOI bulanan NOAA CPC (Tahiti - Darwin, terstandar). [(tahun, bulan, nilai)].
    Berkas berisi dua tabel (anomali, lalu terstandar) dengan baris tahun yang sama; tabel kedua menimpa yang pertama."""
    t = ambil("https://www.cpc.ncep.noaa.gov/data/indices/soi")
    nilai = {}
    for ln in (t or "").splitlines():
        # kolom lebar tetap: "-999.9" bisa menempel ke angka sebelumnya tanpa spasi
        m = re.match(r"\s*(\d{4})\s*((?:-?\d+\.\d)+.*)$", ln)
        if not m or not (1900 < int(m.group(1)) < 2100):
            continue
        y = int(m.group(1))
        for i, v in enumerate(re.findall(r"-?\d+\.\d", m.group(2))[:12]):
            v = float(v)
            if v > -99:
                nilai[(y, i + 1)] = v
    out = [(y, b, v) for (y, b), v in sorted(nilai.items())]
    log(f"SOI CPC: {len(out)} bulan" + (f", terakhir {out[-1]}" if out else ""))
    return out


def status_soi(v):
    if v is None:
        return "-"
    if v <= -1.0:
        return "Negatif kuat (mendukung El Niño)"
    if v <= -0.5:
        return "Negatif (mendukung El Niño)"
    if v >= 1.0:
        return "Positif kuat (mendukung La Niña)"
    if v >= 0.5:
        return "Positif (mendukung La Niña)"
    return "Netral"


def oni_sesudah(oni, kejadian):
    """Lintasan ONI pada tahun sesudah El Niño kuat (DJF..NDJ) dan kompositnya: bahan prakiraan ENSO analog."""
    o = {(y, s): v for y, s, v in oni}
    baris = []
    for k in kejadian:
        y = k["tahun_sesudah"]
        seri = [o.get((y, s)) for s in range(12)]
        if any(v is not None for v in seri):
            baris.append({"tahun": y, "oni_puncak": k["oni_puncak"], "oni": seri,
                          "akhir_tahun": seri[10] if seri[10] is not None else None})
    komp = []
    for s in range(12):
        v = sorted(r["oni"][s] for r in baris if r["oni"][s] is not None)
        if not v:
            komp.append({"musim": MUSIM[s], "rerata": None})
            continue
        q = statistics.quantiles(v, n=4, method="inclusive") if len(v) >= 2 else [v[0]] * 3
        komp.append({"musim": MUSIM[s], "rerata": round(statistics.mean(v), 2), "q25": round(q[0], 2),
                     "q75": round(q[2], 2), "min": v[0], "maks": v[-1], "n_lanina": sum(x <= -0.5 for x in v), "n": len(v)})
    return {"tahun": baris, "komposit": komp}


# --------------------------------------------------------------------------- IOD dan Niño 3.4 dari OISST
KOTAK = {
    "nino34": [-170, -5, -120, 5],
    "iod_barat": [50, -10, 70, 10],
    "iod_timur": [90, -10, 110, 0],
}


def oisst_mingguan(minggu=104):
    col = ee.ImageCollection("NOAA/CDR/OISST/V2_1").select("anom")
    akhir = ee.Date(col.aggregate_max("system:time_start"))
    t_akhir = datetime.fromtimestamp(akhir.millis().getInfo() / 1000, timezone.utc).date()
    fc = ee.FeatureCollection([ee.Feature(ee.Geometry.Rectangle(b, None, False), {"k": k}) for k, b in KOTAK.items()])

    def satu(i):
        a = akhir.advance(ee.Number(i).multiply(-7), "day")
        img = col.filterDate(a.advance(-6, "day"), a.advance(1, "day")).mean().multiply(0.01)
        return img.reduceRegions(fc, ee.Reducer.mean(), 25000).map(
            lambda f: f.set("t", a.format("YYYY-MM-dd")))

    feats = []
    for i0 in range(0, minggu, 8):  # sedikit-sedikit: EE membatasi agregasi bersamaan
        blok = ee.FeatureCollection(ee.List.sequence(i0, min(i0 + 8, minggu) - 1).map(satu)).flatten().getInfo()
        feats += blok["features"]
    per = {}
    for f in feats:
        p = f["properties"]
        if p.get("mean") is not None:
            per.setdefault(p["t"], {})[p["k"]] = p["mean"]
    seri = []
    for t in sorted(per):
        v = per[t]
        if len(v) == 3:
            seri.append({"t": t, "nino34": round(v["nino34"], 2), "dmi": round(v["iod_barat"] - v["iod_timur"], 2)})
    log(f"OISST: {len(seri)} minggu s.d. {t_akhir} (DMI terakhir {seri[-1]['dmi']:+.2f}, Niño3.4 {seri[-1]['nino34']:+.2f})")
    return seri, t_akhir.isoformat()


# --------------------------------------------------------------------------- MJO
def mjo_bom(hari=90):
    t = None
    for url in ("https://www.bom.gov.au/clim_data/IDCKGEM000/rmm.74toRealtime.txt",
                "http://www.bom.gov.au/climate/mjo/graphics/rmm.74toRealtime.txt"):
        t = ambil(url)
        if t and "RMM" in t[:400].upper() or (t and re.search(r"^\s*\d{4}\s+\d+\s+\d+\s+-?\d", t, re.M)):
            log(f"MJO dari {url}")
            break
        t = None
    out = []
    for ln in (t or "").splitlines():
        a = ln.split()
        if len(a) >= 7 and a[0].isdigit() and len(a[0]) == 4:
            try:
                r1, r2, fase, amp = float(a[3]), float(a[4]), int(a[5]), float(a[6])
            except ValueError:
                continue
            if abs(r1) > 100:  # nilai hilang 1e36
                continue
            out.append({"t": f"{a[0]}-{int(a[1]):02d}-{int(a[2]):02d}", "rmm1": round(r1, 2), "rmm2": round(r2, 2),
                        "fase": fase, "amp": round(amp, 2)})
    log(f"MJO BOM: {len(out)} hari" + (f", terakhir {out[-1]}" if out else " (gagal diambil)"))
    if not out:
        out = mjo_romi()
    return out[-hari:]


def fase_rmm(r1, r2):
    """Fase 1–8 dari sudut (RMM1, RMM2), konvensi Wheeler & Hendon (2004)."""
    import math
    sudut = math.degrees(math.atan2(r2, r1)) % 360
    return int(((sudut - 180) % 360) // 45) + 1


def mjo_romi():
    """Cadangan: ROMI real-time NOAA PSL (Kiladis dkk. 2014). RMM1 ≈ PC2, RMM2 ≈ −PC1."""
    t = ambil("https://psl.noaa.gov/mjo/mjoindex/romi.cpcolr.1x.txt")
    out = []
    for ln in (t or "").splitlines():
        a = ln.split()
        if len(a) >= 7 and a[0].isdigit() and len(a[0]) == 4:
            try:
                pc1, pc2, amp = float(a[4]), float(a[5]), float(a[6])
            except ValueError:
                continue
            r1, r2 = pc2, -pc1
            out.append({"t": f"{a[0]}-{int(a[1]):02d}-{int(a[2]):02d}", "rmm1": round(r1, 2), "rmm2": round(r2, 2),
                        "fase": fase_rmm(r1, r2), "amp": round(amp, 2), "indeks": "ROMI (NOAA PSL)"})
    log(f"MJO ROMI PSL: {len(out)} hari" + (f", terakhir {out[-1]}" if out else " (gagal diambil)"))
    return out


# --------------------------------------------------------------------------- Hujan Kalsel (CHIRPS)
def geom_kalsel():
    fs = json.loads(KAB.read_text())["features"]
    g = unary_union([shape(f["geometry"]).buffer(0) for f in fs]).simplify(0.01, preserve_topology=True)

    def dua_d(c):
        return [round(c[0], 4), round(c[1], 4)] if isinstance(c[0], (int, float)) else [dua_d(x) for x in c]
    gj = mapping(g)
    return ee.Geometry({"type": gj["type"], "coordinates": dua_d(json.loads(json.dumps(gj))["coordinates"])}, None, False)


def chirps_bulanan():
    """Tambah bulan yang belum ada ke chirps_kalsel_bulanan.csv (hanya bulan yang sudah lengkap di CHIRPS)."""
    fn = OUT / "chirps_kalsel_bulanan.csv"
    ada = {}
    if fn.exists():
        for r in csv.DictReader(fn.open()):
            ada[(int(r["tahun"]), int(r["bulan"]))] = float(r["hujan_mm"])
    col = ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY").select("precipitation")
    akhir = datetime.fromtimestamp(col.aggregate_max("system:time_start").getInfo() / 1000, timezone.utc).date()
    # bulan dianggap lengkap bila hari terakhirnya sudah ada
    batas = (akhir + timedelta(days=1)).replace(day=1)
    geom = geom_kalsel()
    perlu = []
    y, m = 1981, 1
    while date(y, m, 1) < batas:
        if (y, m) not in ada:
            perlu.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    log(f"CHIRPS: data s.d. {akhir}, {len(ada)} bulan tersimpan, {len(perlu)} bulan baru")
    for i in range(0, len(perlu), 24):  # 24 bulan per permintaan
        blok = perlu[i:i + 24]
        fc = ee.FeatureCollection([
            ee.Feature(None, {"y": y, "m": m, "mm": col.filterDate(f"{y}-{m:02d}-01", ee.Date(f"{y}-{m:02d}-01")
                                                                  .advance(1, "month")).sum()
                              .reduceRegion(ee.Reducer.mean(), geom, 5566, maxPixels=1e9).get("precipitation")})
            for y, m in blok])
        for f in fc.getInfo()["features"]:
            p = f["properties"]
            if p.get("mm") is not None:
                ada[(p["y"], p["m"])] = round(p["mm"], 1)
        log(f"  {blok[0][0]}-{blok[0][1]:02d} … {blok[-1][0]}-{blok[-1][1]:02d} selesai")
    with fn.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["tahun", "bulan", "hujan_mm"])
        for (y, m) in sorted(ada):
            w.writerow([y, m, ada[(y, m)]])
    return ada, akhir.isoformat()


# --------------------------------------------------------------------------- Analog
def analog(oni, hujan):
    o = {(y, s): v for y, s, v in oni}
    # puncak El Niño di sekitar pergantian tahun: JAS..NDJ tahun Y-1 dan DJF tahun Y
    tahun = sorted({y for y, _, _ in oni})
    kejadian = []
    for y in tahun:
        vals = [o.get((y - 1, s)) for s in range(7, 12)] + [o.get((y, 0))]
        vals = [v for v in vals if v is not None]
        if vals and max(vals) >= AMBANG_KUAT:
            kejadian.append({"tahun_elnino": y - 1, "tahun_sesudah": y, "oni_puncak": max(vals)})
    norm = {m: statistics.mean([hujan[(y, m)] for y in range(KLIM[0], KLIM[1] + 1) if (y, m) in hujan])
            for m in range(1, 13)}
    norm_th = sum(norm.values())

    def tahunan(y):
        return sum(hujan[(y, m)] for m in range(1, 13)) if all((y, m) in hujan for m in range(1, 13)) else None

    def anom_bulan(y):
        return [round((hujan[(y, m)] / norm[m] - 1) * 100) if (y, m) in hujan else None for m in range(1, 13)]

    baris = []
    for k in kejadian:
        a, b = tahunan(k["tahun_elnino"]), tahunan(k["tahun_sesudah"])
        if a is None or b is None:
            continue
        baris.append({**k, "hujan_elnino_mm": round(a), "hujan_sesudah_mm": round(b),
                      "anom_elnino_pct": round((a / norm_th - 1) * 100), "anom_sesudah_pct": round((b / norm_th - 1) * 100),
                      "sesudah_lebih_basah": b > a, "bulanan_sesudah_pct": anom_bulan(k["tahun_sesudah"]),
                      "bulanan_elnino_pct": anom_bulan(k["tahun_elnino"])})
    komposit = []
    for i in range(12):
        v = [r["bulanan_sesudah_pct"][i] for r in baris if r["bulanan_sesudah_pct"][i] is not None]
        komposit.append({"bulan": BULAN[i], "rerata_pct": round(statistics.mean(v)) if v else None,
                         "min_pct": min(v) if v else None, "maks_pct": max(v) if v else None,
                         "n_basah": sum(x > 0 for x in v), "n": len(v)})
    y_now = max(y for y, _ in hujan)
    sekarang = {"tahun": y_now, "bulanan_pct": anom_bulan(y_now),
                "oni_terakhir": {"musim": MUSIM[oni[-1][1]], "tahun": oni[-1][0], "nilai": oni[-1][2]} if oni else None}
    banjir = banjir_per_tahun()
    return {"oni_sesudah": oni_sesudah(oni, kejadian),"ambang_oni": AMBANG_KUAT, "normal": f"{KLIM[0]}–{KLIM[1]}",
            "normal_bulanan_mm": [round(norm[m]) for m in range(1, 13)], "normal_tahunan_mm": round(norm_th),
            "kejadian": baris, "komposit_sesudah": komposit, "tahun_berjalan": sekarang,
            "ringkas": {"n": len(baris), "n_sesudah_lebih_basah": sum(r["sesudah_lebih_basah"] for r in baris),
                        "rerata_anom_sesudah_pct": round(statistics.mean(r["anom_sesudah_pct"] for r in baris)) if baris else None,
                        "rerata_anom_elnino_pct": round(statistics.mean(r["anom_elnino_pct"] for r in baris)) if baris else None},
            "banjir_dibi_per_tahun": banjir}


def banjir_per_tahun():
    fn = ROOT / "data" / "kalibrasi" / "kejadian_banjir_dibi.csv"
    if not fn.exists():
        return {}
    n = {}
    for r in csv.DictReader(fn.open()):
        if "banjir" in r["jenis"].lower():
            n[r["tanggal"][:4]] = n.get(r["tanggal"][:4], 0) + 1
    return dict(sorted(n.items()))


# --------------------------------------------------------------------------- Status
def status_enso(v):
    if v is None:
        return "-"
    if v >= 2.0:
        return "El Niño sangat kuat"
    if v >= 1.5:
        return "El Niño kuat"
    if v >= 1.0:
        return "El Niño sedang"
    if v >= 0.5:
        return "El Niño lemah"
    if v > -0.5:
        return "Netral"
    if v > -1.0:
        return "La Niña lemah"
    if v > -1.5:
        return "La Niña sedang"
    return "La Niña kuat"


def status_iod(v):
    if v is None:
        return "-"
    return "IOD positif" if v >= 0.4 else ("IOD negatif" if v <= -0.4 else "IOD netral")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    init_ee()
    oni = oni_cpc()
    if oni:
        with (OUT / "oni.csv").open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["tahun", "musim", "oni"])
            for y, s, v in oni:
                w.writerow([y, MUSIM[s], v])
    wk = nino34_mingguan_cpc()
    soi = soi_cpc()
    try:
        oisst, oisst_akhir = oisst_mingguan()
    except Exception as e:  # noqa: BLE001
        log(f"OISST gagal: {e}")
        oisst, oisst_akhir = [], None
    mjo = mjo_bom()
    hujan, chirps_akhir = chirps_bulanan()

    n34 = wk[-1][1] if wk else (oisst[-1]["nino34"] if oisst else None)
    dmi = statistics.mean(x["dmi"] for x in oisst[-4:]) if oisst else None
    iklim = {
        "dibuat_wita": datetime.now(WITA).strftime("%Y-%m-%d %H:%M"),
        "enso": {"nino34_mingguan": n34, "tanggal": wk[-1][0] if wk else None, "status": status_enso(n34),
                 "oni_terakhir": {"musim": MUSIM[oni[-1][1]], "tahun": oni[-1][0], "nilai": oni[-1][2]} if oni else None,
                 "seri_mingguan": [{"t": t, "v": v} for t, v in wk],
                 "oni_24": [{"t": f"{MUSIM[s]} {y}", "v": v} for y, s, v in oni[-24:]],
                 "sumber": "NOAA CPC (Niño 3.4 mingguan, ONI)"},
        "iod": {"dmi_4mgg": round(dmi, 2) if dmi is not None else None, "tanggal": oisst[-1]["t"] if oisst else None,
                "status": status_iod(dmi), "seri": [{"t": x["t"], "v": x["dmi"]} for x in oisst],
                "sumber": "Dihitung dari NOAA OISST v2.1 (anomali thd 1971–2000), rata-rata 4 minggu"},
        "mjo": {"terakhir": mjo[-1] if mjo else None, "seri": mjo,
                "catatan": "Fase 4–5 = pusat MJO di atas Benua Maritim (Kalimantan); bila amplitudo ≥1, hujan lebat lebih mungkin.",
                "sumber": (mjo[-1].get("indeks") if mjo and mjo[-1].get("indeks") else "Bureau of Meteorology Australia (RMM)")},
        "soi": {"nilai": soi[-1][2] if soi else None, "bulan": f"{soi[-1][0]}-{soi[-1][1]:02d}" if soi else None,
                "rerata_3bln": round(statistics.mean(v for _, _, v in soi[-3:]), 2) if len(soi) >= 3 else None,
                "status": status_soi(statistics.mean(v for _, _, v in soi[-3:]) if len(soi) >= 3 else None),
                "seri": [{"t": f"{y}-{b:02d}", "v": v} for y, b, v in soi[-24:]],
                "catatan": "SOI = beda tekanan udara Tahiti dan Darwin (terstandar). Negatif berkepanjangan = El Niño, positif = La Niña.",
                "sumber": "NOAA CPC (Southern Oscillation Index)"},
        "ramalan_resmi": RAMALAN_RESMI,
        "chirps_sampai": chirps_akhir,
    }
    (OUT / "iklim.json").write_text(json.dumps(iklim, ensure_ascii=False, indent=1))
    an = analog(oni, hujan) if oni else {}
    an["dibuat_wita"] = iklim["dibuat_wita"]
    an["chirps_sampai"] = chirps_akhir
    (OUT / "analog_kalsel.json").write_text(json.dumps(an, ensure_ascii=False, indent=1))
    log(f"ENSO: {iklim['enso']['status']} (Niño3.4 {n34}); IOD: {iklim['iod']['status']} ({iklim['iod']['dmi_4mgg']}); "
        f"MJO: {mjo[-1] if mjo else '-'}")
    for r in an.get("kejadian", []):
        log(f"  El Niño {r['tahun_elnino']} (ONI {r['oni_puncak']:+.1f}): {r['hujan_elnino_mm']} mm "
            f"({r['anom_elnino_pct']:+d}%) → {r['tahun_sesudah']}: {r['hujan_sesudah_mm']} mm ({r['anom_sesudah_pct']:+d}%)")
    log(f"Ringkas analog: {an.get('ringkas')}")
    log(f"SOI: {iklim['soi']['nilai']} ({iklim['soi']['bulan']}), 3 bulan {iklim['soi']['rerata_3bln']} → {iklim['soi']['status']}")
    for r in an.get("oni_sesudah", {}).get("tahun", []):
        log(f"  ONI {r['tahun']}: {r['oni']}")


if __name__ == "__main__":
    main()
