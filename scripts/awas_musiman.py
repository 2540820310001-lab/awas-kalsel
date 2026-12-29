"""Prakiraan hujan musiman Kalsel dari gabungan model NMME (lewat IRI Data Library, OPeNDAP, tanpa kunci).

Untuk tiap model: rerata ansambel prakiraan terbaru (S terakhir) di kotak Kalsel, per bulan ke depan (lead),
dibandingkan klimatologi hindcast model itu sendiri untuk bulan awal dan lead yang sama → anomali %.
Lalu rerata antarmodel dan berapa model yang meramalkan lebih basah.

Keluaran: data/iklim/musiman.json
Dijalankan oleh .github/workflows/awas-musiman.yml (bulanan, NMME rilis ±tanggal 8–10).
"""
import json
import re
import sys
import os
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import requests
import xarray as xr

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "iklim" / "musiman.json"
WITA = timezone(timedelta(hours=8))
IRI = "https://iridl.ldeo.columbia.edu/SOURCES/.Models/.NMME"
# Kotak Kalsel (daratan utama), bujur 0–360
LON = (114.25, 116.75)
LAT = (-4.25, -1.25)
BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
CADANGAN = ["NCEP-CFSv2", "CanSIP-IC4", "GFDL-SPEAR", "NASA-GEOSS2S", "COLA-RSMAS-CCSM4", "COLA-RSMAS-CESM1",
            "CanCM4i-IC3", "GEM5.2-NEMO"]
JALUR_FC = ["FORECAST/.MONTHLY", "FORECAST/.EARLY_MONTH_SAMPLES/.MONTHLY"]
JALUR_HC = ["HINDCAST/.MONTHLY", "HINDCAST/.EARLY_MONTH_SAMPLES/.MONTHLY"]


def log(m):
    print(f"[MUSIMAN] {m}", flush=True)


def daftar_model():
    r = requests.get(IRI + "/", timeout=60, headers={"User-Agent": "awas-kalsel/1.0"})
    r.raise_for_status()
    nama = set(re.findall(r'href="\.([A-Za-z0-9_\-\.]+)/"', r.text))
    nama |= set(re.findall(r'\.NMME/\.([A-Za-z0-9_\-\.]+)/', r.text))
    if not nama:
        log("  contoh tautan di halaman: " + str(re.findall(r'href="([^"]+)"', r.text)[:40]))
        nama = set(CADANGAN)
    nama = sorted(n for n in nama if n.upper() not in ("ENSEMBLE", "ENSMEAN") and not n.startswith("_"))
    log(f"Model di IRI NMME: {nama}")
    return nama


def buka(model, jalur):
    for j in jalur:
        url = f"{IRI}/.{model}/.{j}/.prec/dods"
        try:
            ds = xr.open_dataset(url, decode_times=False)
            return ds["prec"], url
        except Exception as e:  # noqa: BLE001
            log(f"  {model}: {j} tidak bisa dibuka ({e.__class__.__name__})")
    return None, None


def kotak(da):
    x = da["X"].values
    y = da["Y"].values
    xs = slice(*LON) if x[0] < x[-1] else slice(LON[1], LON[0])
    ys = slice(*LAT) if y[0] < y[-1] else slice(LAT[1], LAT[0])
    return da.sel(X=xs, Y=ys)


def bulan_dari_S(s):
    """S IRI = bulan sejak Jan 1960."""
    s = int(round(float(s)))
    return 1960 + s // 12, s % 12 + 1


def satu_model(model):
    fc, url_fc = buka(model, JALUR_FC)
    hc, url_hc = buka(model, JALUR_HC)
    if fc is None or hc is None:
        return None
    s_akhir = float(fc["S"].values[-1])
    th, bl = bulan_dari_S(s_akhir)
    f = kotak(fc.sel(S=s_akhir)).mean(["X", "Y"])
    if "M" in f.dims:
        f = f.mean("M")
    f = f.load()
    # hindcast dengan bulan awal yang sama
    s_hc = [s for s in hc["S"].values if bulan_dari_S(s)[1] == bl]
    h = kotak(hc.sel(S=s_hc)).mean(["X", "Y"])
    h = h.mean([d for d in ("S", "M") if d in h.dims]).load()
    out = []
    for L in f["L"].values:
        try:
            fv, hv = float(f.sel(L=L)), float(h.sel(L=L))
        except KeyError:
            continue
        if not np.isfinite(fv) or not np.isfinite(hv) or hv <= 0:
            continue
        # L = 0,5 → bulan awal itu sendiri; target = S + floor(L)
        idx = (bl - 1) + int(np.floor(L))
        out.append({"tahun": th + idx // 12, "bulan": idx % 12 + 1, "anom_pct": round((fv / hv - 1) * 100)})
    log(f"  {model}: mulai {BULAN[bl - 1]} {th}, {len(out)} bulan, anomali {[o['anom_pct'] for o in out]}")
    return {"model": model, "mulai": f"{th}-{bl:02d}", "bulan": out, "sumber": url_fc}


def main():
    hasil = []
    for m in daftar_model():
        try:
            r = satu_model(m)
            if r:
                hasil.append(r)
        except Exception as e:  # noqa: BLE001
            log(f"  {m} gagal: {e.__class__.__name__}: {str(e)[:150]}")
    if not hasil:
        sys.exit("Tidak ada model yang berhasil dibaca")
    mulai_terbaru = max(r["mulai"] for r in hasil)
    pakai = [r for r in hasil if r["mulai"] == mulai_terbaru]
    kunci = sorted({(b["tahun"], b["bulan"]) for r in pakai for b in r["bulan"]})
    gab = []
    for t, b in kunci:
        v = [x["anom_pct"] for r in pakai for x in r["bulan"] if (x["tahun"], x["bulan"]) == (t, b)]
        if len(v) >= 2:
            gab.append({"tahun": t, "bulan": b, "label": f"{BULAN[b - 1]} {t}", "rerata_pct": round(statistics.mean(v)),
                        "min_pct": min(v), "maks_pct": max(v), "n_basah": sum(x > 0 for x in v), "n": len(v)})
    data = {"dibuat_wita": datetime.now(WITA).strftime("%Y-%m-%d %H:%M"), "mulai": mulai_terbaru,
            "kotak": {"bujur": LON, "lintang": LAT},
            "catatan": ("Anomali hujan bulanan rata-rata kotak Kalsel terhadap klimatologi hindcast tiap model; "
                        "NMME lewat IRI Data Library. Keandalan turun dengan makin jauhnya bulan."),
            "model": [r["model"] for r in pakai], "gabungan": gab, "per_model": pakai}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    log(f"Tersimpan: {len(pakai)} model mulai {mulai_terbaru}; gabungan {[(g['label'], g['rerata_pct'], g['n_basah'], g['n']) for g in gab]}")


if __name__ == "__main__":
    main()
