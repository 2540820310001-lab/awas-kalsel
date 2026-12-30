"""Prakiraan hujan musiman Kalsel dari Copernicus C3S (multi-sistem), lewat CDS API.

Untuk tiap pusat model: rerata ansambel (ensemble_mean) prakiraan awal bulan terbaru dan klimatologi
hindcast-nya (hindcast_climate_mean), lead 1–6 bulan, kotak Kalsel → anomali % per bulan.
Lalu rerata antarmodel dan berapa model yang meramalkan lebih basah.

Butuh secret CDS_API_KEY (token pribadi dari cds.climate.copernicus.eu/how-to-api), dan lisensi dataset
"seasonal-monthly-single-levels" (CC-BY + non European contributions) sudah diterima di situs CDS.
Keluaran: data/iklim/musiman.json
"""
import json
import os
import statistics
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import cdsapi
import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "iklim" / "musiman.json"
WITA = timezone(timedelta(hours=8))
AREA = [-1.25, 114.25, -4.25, 116.75]  # N, W, S, E (daratan Kalsel)
BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
# Pusat dan nomor sistem yang dicoba, terbaru dulu (nomor sistem C3S berganti tiap pembaruan model)
PUSAT = {
    "ecmwf": ["51", "52"],
    "ukmo": ["605", "604", "603", "602"],
    "meteo_france": ["10", "9", "8"],
    "dwd": ["22", "21"],
    "cmcc": ["4", "35", "3"],
    "ncep": ["2"],
    "jma": ["4", "3"],
    "eccc": ["5", "4", "3"],
    "bom": ["2"],
}
NAMA = {"ecmwf": "ECMWF", "ukmo": "UK Met Office", "meteo_france": "Météo-France", "dwd": "DWD", "cmcc": "CMCC",
        "ncep": "NCEP", "jma": "JMA", "eccc": "ECCC", "bom": "BOM"}


def log(m):
    print(f"[C3S] {m}", flush=True)


def klien():
    key = os.environ.get("CDS_API_KEY", "").strip()
    if not key:
        sys.exit("Secret CDS_API_KEY belum diisi")
    if key.startswith("key:"):
        key = key[4:].strip()
    return cdsapi.Client(url="https://cds.climate.copernicus.eu/api", key=key, quiet=True, progress=False)


def rerata_kotak(path):
    ds = xr.open_dataset(path)
    var = next((v for v in ds.data_vars if v.startswith("tprate")), list(ds.data_vars)[0])
    da = ds[var]
    lat = next(d for d in da.dims if d.startswith("lat"))
    lon = next(d for d in da.dims if d.startswith("lon"))
    w = np.cos(np.deg2rad(da[lat]))
    da = da.weighted(w).mean([lat, lon])
    lead = next(d for d in da.dims if "month" in d.lower() or "lead" in d.lower() or d == "forecastMonth")
    lain = [d for d in da.dims if d != lead]
    if lain:
        da = da.mean(lain)
    return {int(k): float(v) * 86400 * 1000 for k, v in zip(da[lead].values, da.values)}  # mm/hari


def ambil(c, pusat, sistem, produk, th, bl, path):
    c.retrieve("seasonal-monthly-single-levels", {
        "originating_centre": pusat, "system": sistem, "variable": ["total_precipitation"],
        "product_type": [produk], "year": [str(th)], "month": [f"{bl:02d}"],
        "leadtime_month": [str(i) for i in range(1, 7)], "data_format": "netcdf", "area": AREA,
    }, str(path))


def satu_pusat(c, pusat, th, bl, tmp):
    for s in PUSAT[pusat]:
        try:
            f = Path(tmp) / f"{pusat}_{s}_fc.nc"
            h = Path(tmp) / f"{pusat}_{s}_hc.nc"
            ambil(c, pusat, s, "ensemble_mean", th, bl, f)
            ambil(c, pusat, s, "hindcast_climate_mean", th, bl, h)
            fv, hv = rerata_kotak(f), rerata_kotak(h)
        except Exception as e:  # noqa: BLE001
            msg = str(e).replace("\n", " ")[:160]
            log(f"  {pusat} sistem {s}: {e.__class__.__name__}: {msg}")
            if "licen" in msg.lower() or "required licences" in msg.lower():
                sys.exit("Lisensi dataset belum diterima di situs CDS")
            continue
        out = []
        for L in sorted(fv):
            if L in hv and hv[L] > 0:
                idx = (bl - 1) + (L - 1)  # lead 1 = bulan awal itu sendiri
                out.append({"tahun": th + idx // 12, "bulan": idx % 12 + 1,
                            "mm_hari": round(fv[L], 2), "normal_mm_hari": round(hv[L], 2),
                            "anom_pct": round((fv[L] / hv[L] - 1) * 100)})
        log(f"  {NAMA[pusat]} sistem {s}: {[(BULAN[o['bulan'] - 1], o['anom_pct']) for o in out]}")
        return {"model": f"{NAMA[pusat]} (sistem {s})", "pusat": pusat, "bulan": out}
    return None


def main():
    c = klien()
    # C3S rilis tanggal 13 tiap bulan; sebelum itu pakai inisialisasi bulan lalu
    t = date.today()
    th, bl = (t.year, t.month) if t.day >= 14 else ((t.year, t.month - 1) if t.month > 1 else (t.year - 1, 12))
    log(f"Inisialisasi {BULAN[bl - 1]} {th}")
    hasil = []
    with tempfile.TemporaryDirectory() as tmp:
        for p in PUSAT:
            r = satu_pusat(c, p, th, bl, tmp)
            if r:
                hasil.append(r)
    if len(hasil) < 2:
        sys.exit(f"Hanya {len(hasil)} model berhasil; data tidak disimpan")
    kunci = sorted({(b["tahun"], b["bulan"]) for r in hasil for b in r["bulan"]})
    gab = []
    for tt, bb in kunci:
        v = [x["anom_pct"] for r in hasil for x in r["bulan"] if (x["tahun"], x["bulan"]) == (tt, bb)]
        if len(v) >= 2:
            gab.append({"tahun": tt, "bulan": bb, "label": f"{BULAN[bb - 1]} {tt}", "rerata_pct": round(statistics.mean(v)),
                        "median_pct": round(statistics.median(v)), "min_pct": min(v), "maks_pct": max(v),
                        "n_basah": sum(x > 0 for x in v), "n": len(v)})
    data = {"dibuat_wita": datetime.now(WITA).strftime("%Y-%m-%d %H:%M"), "mulai": f"{th}-{bl:02d}",
            "sumber": "Copernicus C3S, seasonal-monthly-single-levels (CC-BY 4.0)", "area_nwse": AREA,
            "catatan": ("Anomali hujan bulanan rata-rata kotak Kalsel: rerata ansambel tiap model dibanding "
                        "klimatologi hindcast model itu sendiri (1993–2016). Keandalan menurun untuk bulan yang lebih jauh."),
            "model": [r["model"] for r in hasil], "gabungan": gab, "per_model": hasil}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    ringkas = ", ".join(f"{g['label']} {g['rerata_pct']:+d}% ({g['n_basah']}/{g['n']} basah)" for g in gab)
    log(f"Tersimpan {len(hasil)} model; gabungan: {ringkas}")


if __name__ == "__main__":
    main()
