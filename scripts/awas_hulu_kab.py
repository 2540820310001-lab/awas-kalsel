#!/usr/bin/env python3
"""
AWAS Kalsel - Hujan daerah tangkapan hulu tiap kab/kota (fitur banjir kiriman).

Langkah:
  1. Sub-DAS HydroBASINS level 12 (WWF/HydroSHEDS v1) dibagi ke kab/kota menurut
     letak titik tengahnya.
  2. Hulu luar kab/kota K = semua sub-DAS di hulu sub-DAS milik K (ditelusuri lewat
     NEXT_DOWN), dikurangi sub-DAS milik K sendiri. Inilah daerah yang airnya masuk ke K
     dari luar (mis. Balangan/HST/Tabalong untuk HSU; DAS Barito di Kalteng untuk Barito Kuala).
  3. Hujan harian GSMaP v8 (hari WITA) rata-rata per hulu luar.
  4. Simpan ke data/kalibrasi/hulu/:
       tangkapan_hulu_kab.geojson, hujan_hulu_kab_gsmap.csv, RINGKASAN_HULU.md

Env:
  GEE_SERVICE_ACCOUNT_KEY, GEE_PROJECT   sama dengan workflow lain
  START (default 2018-01-01), END (kosong = data GSMaP terakhir)
  CHUNK_DAYS (default 30). CSV yang sudah ada dilanjutkan, tidak diulang.
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BATAS = ROOT / "data" / "static" / "batas_kabkota_kalsel.geojson"
OUT = ROOT / "data" / "kalibrasi" / "hulu"
BBOX = [112.6, -4.3, 117.0, 1.4]   # Kalsel + seluruh DAS Barito di Kalteng


def log(m):
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {m}", flush=True)


def init_ee():
    import ee
    project = os.environ.get("GEE_PROJECT", "awas-kalsel")
    key = os.environ.get("GEE_SERVICE_ACCOUNT_KEY", "").strip()
    if key:
        info = json.loads(key)
        ee.Initialize(ee.ServiceAccountCredentials(info["client_email"], key_data=key), project=project)
        log(f"EE login sebagai {info['client_email']} (project {project})")
    else:
        ee.Initialize(project=project)
    return ee


def retry(fn, what, tries=5):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            log(f"{what}: gagal ({str(e)[:160]}); coba lagi {i + 1}/{tries}")
            time.sleep(15 * (i + 1))
    raise RuntimeError(f"{what}: gagal {tries} kali")


def delineate(ee):
    from shapely.geometry import shape, mapping
    gj = json.loads(BATAS.read_text())
    hyb = ee.FeatureCollection("WWF/HydroSHEDS/v1/Basins/hybas_12").filterBounds(ee.Geometry.Rectangle(BBOX))
    props = retry(lambda: hyb.reduceColumns(ee.Reducer.toList(3), ["HYBAS_ID", "NEXT_DOWN", "SUB_AREA"])
                  .get("list").getInfo(), "daftar HydroBASINS")
    tab = pd.DataFrame(props, columns=["id", "down", "sub"]).astype({"id": "int64", "down": "int64"}).set_index("id")
    log(f"HydroBASINS level 12 dalam kotak: {len(tab)} sub-DAS")
    kids = {}
    for i, r in tab.iterrows():
        kids.setdefault(int(r.down), []).append(int(i))
    out = []
    for f in gj["features"]:
        kode, nama = f["properties"]["KODE"], f["properties"]["NAMOBJ"]
        g = ee.Geometry(mapping(shape(f["geometry"]).simplify(0.003, preserve_topology=True)), None, False)
        milik = retry(lambda: hyb.filterBounds(g)
                      .map(lambda b: b.set("di", g.contains(b.geometry().centroid(100), 100)))
                      .filter(ee.Filter.eq("di", True)).aggregate_array("HYBAS_ID").getInfo(), f"sub-DAS {nama}")
        milik = {int(x) for x in milik}
        hulu, stack = set(), [k for m in milik for k in kids.get(m, [])]
        while stack:
            x = stack.pop()
            if x in hulu or x in milik:
                continue
            hulu.add(x)
            stack.extend(kids.get(x, []))
        luas = float(tab.loc[sorted(hulu), "sub"].sum()) if hulu else 0.0
        geom = None
        if hulu:
            geom = retry(lambda: hyb.filter(ee.Filter.inList("HYBAS_ID", sorted(hulu))).geometry()
                         .dissolve(200).simplify(300).getInfo(), f"geometri hulu {nama}")
        log(f"{nama}: {len(milik)} sub-DAS sendiri, hulu luar {len(hulu)} sub-DAS, {luas:,.0f} km²")
        out.append({"kode": kode, "wilayah": nama, "n_sendiri": len(milik), "n_hulu": len(hulu),
                    "luas_hulu_km2": round(luas, 1), "geometry": geom})
    return out


def rain_table(ee, catch, start, end, chunk, done):
    col = ee.ImageCollection("JAXA/GPM_L3/GSMaP/v8/operational").select("hourlyPrecipRate")
    ts = retry(lambda: col.aggregate_max("system:time_start").getInfo(), "waktu GSMaP")
    # hari WITA lengkap terakhir: citra jam terakhir (awal jam) + 8 jam WITA + 1 jam durasi
    last = (datetime.fromtimestamp(ts / 1000, timezone.utc) + timedelta(hours=9)).date() - timedelta(days=1)
    end = min(end, last) if end else last
    fc = ee.FeatureCollection([ee.Feature(ee.Geometry(c["geometry"]), {"kode": c["kode"]})
                               for c in catch if c["geometry"]])
    rows, d = [], start
    while d <= end:
        n = min(chunk, (end - d).days + 1)
        span = {(d + timedelta(i)).isoformat() for i in range(n)}
        if span <= done:
            d += timedelta(n)
            continue
        bands = []
        for i in range(n):
            t = ee.Date((d + timedelta(i)).isoformat()).advance(-8, "hour")   # hari WITA
            bands.append(col.filterDate(t, t.advance(1, "day")).sum().rename(f"d{(d + timedelta(i)):%Y%m%d}"))
        img = ee.Image.cat(bands)
        res = retry(lambda: img.reduceRegions(fc, ee.Reducer.mean(), scale=5000, tileScale=4).getInfo(),
                    f"hujan {d}..{d + timedelta(n - 1)}")
        for f in res["features"]:
            pr = f["properties"]
            for k, v in pr.items():
                if k.startswith("d") and k[1:].isdigit():
                    rows.append({"tanggal": f"{k[1:5]}-{k[5:7]}-{k[7:9]}", "kode": pr["kode"],
                                 "hulu_mm": None if v is None else round(v, 2)})
        log(f"hujan {d}..{d + timedelta(n - 1)} selesai")
        d += timedelta(n)
        yield rows
        rows = []


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    start = datetime.strptime(os.environ.get("START") or "2018-01-01", "%Y-%m-%d").date()
    end_s = (os.environ.get("END") or "").strip()
    end = datetime.strptime(end_s, "%Y-%m-%d").date() if end_s else None
    chunk = int(os.environ.get("CHUNK_DAYS") or 30)
    geo, csv = OUT / "tangkapan_hulu_kab.geojson", OUT / "hujan_hulu_kab_gsmap.csv"
    ee = init_ee()
    if geo.exists():
        catch = [{**f["properties"], "geometry": f["geometry"]} for f in json.loads(geo.read_text())["features"]]
        log(f"Pakai tangkapan yang sudah ada ({geo.name})")
    else:
        catch = delineate(ee)
        geo.write_text(json.dumps({"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": c["geometry"], "properties": {k: v for k, v in c.items() if k != "geometry"}}
            for c in catch]}))
    old = pd.read_csv(csv, dtype={"kode": str}) if csv.exists() else pd.DataFrame(columns=["tanggal", "kode", "hulu_mm"])
    done = set(old.tanggal)
    for rows in rain_table(ee, catch, start, end, chunk, done):
        old = pd.concat([old[~old.tanggal.isin({r["tanggal"] for r in rows})], pd.DataFrame(rows)])
        old.sort_values(["tanggal", "kode"]).to_csv(csv, index=False)
    log(f"Tersimpan {csv.name}: {len(old)} baris, {old.tanggal.min()} s/d {old.tanggal.max()}")
    lines = ["# Daerah tangkapan hulu luar tiap kab/kota", "",
             "Sub-DAS HydroBASINS level 12 yang airnya masuk ke kab/kota dari luar wilayahnya.", "",
             "| Kab/kota | Sub-DAS sendiri | Sub-DAS hulu luar | Luas hulu luar (km²) |", "|---|---|---|---|"]
    lines += [f"| {c['wilayah']} | {c['n_sendiri']} | {c['n_hulu']} | {c['luas_hulu_km2']:,.0f} |" for c in catch]
    (OUT / "RINGKASAN_HULU.md").write_text("\n".join(lines) + "\n")
    log("Selesai")


if __name__ == "__main__":
    sys.exit(main())
