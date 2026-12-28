#!/usr/bin/env python3
"""
AWAS Kalsel - Hujan tangkapan hulu pos AWLR vs muka air (TMA).

Langkah:
  1. Delineasi daerah tangkapan hulu tiap pos AWLR dari HydroBASINS level 12
     (WWF/HydroSHEDS v1) dengan menelusuri NEXT_DOWN ke hulu.
  2. Hujan harian GSMaP v8 (hari WITA) rata-rata per tangkapan.
  3. Uji hubungan hujan tangkapan dengan TMA harian dari file Excel
     di data/kalibrasi/ (Tampa, Lampihong, Tanjung):
       - korelasi Spearman kenaikan harian TMA vs hujan dengan jeda 0-4 hari
       - kemampuan hujan k hari (berakhir H+3, anggap prakiraan sempurna)
         membedakan hari sebelum kenaikan TMA >= 1 m dalam 3 hari (AUC, POD, FAR, CSI)
       - khusus Tampa sebelum 4 Nov 2026: TMA >= 4,4 m dalam 3 hari
  4. Simpan ke data/kalibrasi/awlr/:
       tangkapan_awlr.geojson, hujan_tangkapan_gsmap.csv,
       hasil_awlr.json, RINGKASAN_AWLR.md, tma_vs_hujan_tangkapan.png

Env:
  GEE_SERVICE_ACCOUNT_KEY, GEE_PROJECT   sama dengan workflow lain
  START (default 2024-01-15), END (kosong = data GSMaP terakhir)
  CHUNK_DAYS (default 30), ANALYZE_ONLY=1 (pakai CSV hujan yang sudah ada)
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "kalibrasi"
OUT = DATA / "awlr"

POS = [
    # nama, lon, lat, file excel, tanggal pemasangan ulang yang diketahui (datum bisa berubah)
    {"nama": "Lampihong", "lon": 115.3770, "lat": -2.3364, "xlsx": "TMA_AWLR_Lampihong.xlsx",
     "sungai": "Balangan (Kab. Balangan)", "putus": []},
    {"nama": "Tanjung", "lon": 115.38786, "lat": -2.16115, "xlsx": "TMA_AWLR_Tanjung.xlsx",
     "sungai": "Tabalong (Kab. Tabalong)", "putus": []},
    {"nama": "Tampa", "lon": 115.1195, "lat": -1.9281, "xlsx": "TMA_AWLR_Tampa.xlsx",
     "sungai": "Kec. Paku, Barito Timur (Kalteng)", "putus": ["2026-11-04"]},
]
BBOX = [113.8, -3.8, 116.8, -0.2]   # cukup luas untuk hulu Tabalong/Balangan/Barito Timur
CFG = {
    "RISE_M": 1.0,           # kenaikan TMA yang dianggap "naik tajam" (m) dalam H+1..H+3
    "RISE_M_ALT": 0.5,
    "WINDOWS": [1, 3, 5, 7, 10, 15],
    "LAGS": [0, 1, 2, 3, 4],
    "SWEEP": list(range(5, 405, 5)),
    "GAP_SEGMEN": 60,        # celah > 60 hari = segmen baru (datum bisa berubah)
    "TAMPA_LEVEL": 4.4,
}


def log(m):
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {m}", flush=True)


# ---------------------------------------------------------------------------
# 1. EARTH ENGINE
# ---------------------------------------------------------------------------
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
        log(f"EE login kredensial lokal (project {project})")
    return ee


def retry(fn, what, tries=5):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001  (GEE melempar EEException/HTTP error)
            log(f"{what}: gagal ({e}); coba lagi {i + 1}/{tries}")
            time.sleep(10 * (i + 1))
    raise RuntimeError(f"{what}: gagal {tries} kali")


def delineate(ee):
    """Kembalikan list dict per pos: hybas outlet, daftar id hulu, luas, geometri (GeoJSON)."""
    hyb = ee.FeatureCollection("WWF/HydroSHEDS/v1/Basins/hybas_12").filterBounds(ee.Geometry.Rectangle(BBOX))
    props = retry(lambda: hyb.reduceColumns(ee.Reducer.toList(4), ["HYBAS_ID", "NEXT_DOWN", "SUB_AREA", "UP_AREA"])
                  .get("list").getInfo(), "daftar HydroBASINS")
    tab = pd.DataFrame(props, columns=["id", "down", "sub", "up"]).astype({"id": "int64", "down": "int64"})
    log(f"HydroBASINS level 12 dalam kotak: {len(tab)} sub-DAS")
    kids = {}
    for r in tab.itertuples():
        kids.setdefault(r.down, []).append(r.id)
    out = []
    for p in POS:
        pt = ee.Geometry.Point([p["lon"], p["lat"]])
        cand = retry(lambda: hyb.filterBounds(pt.buffer(1500)).reduceColumns(
            ee.Reducer.toList(2), ["HYBAS_ID", "UP_AREA"]).get("list").getInfo(), f"outlet {p['nama']}")
        inside = retry(lambda: hyb.filterBounds(pt).aggregate_array("HYBAS_ID").getInfo(), f"titik {p['nama']}")
        up_of = {int(a): float(b) for a, b in cand}
        if inside and up_of.get(int(inside[0]), 0) >= 50:
            outlet, cara = int(inside[0]), "sub-DAS yang memuat titik pos"
        else:
            outlet = max(up_of, key=up_of.get)
            cara = "sub-DAS dengan UP_AREA terbesar dalam radius 1,5 km (titik pos jatuh di sub-DAS kecil)"
        ids, stack = [], [outlet]
        while stack:
            x = stack.pop()
            ids.append(x)
            stack.extend(kids.get(x, []))
        row = tab.set_index("id")
        luas = float(row.loc[ids, "sub"].sum())
        up = float(row.loc[outlet, "up"])
        geom = retry(lambda: hyb.filter(ee.Filter.inList("HYBAS_ID", ids)).geometry()
                     .dissolve(100).simplify(150).getInfo(), f"geometri {p['nama']}")
        log(f"{p['nama']}: outlet {outlet} ({cara}); {len(ids)} sub-DAS, {luas:,.0f} km² "
            f"(UP_AREA outlet {up:,.0f} km², cakupan {100 * luas / up:.0f}%)")
        out.append({**p, "outlet": outlet, "cara": cara, "n_subdas": len(ids), "luas_km2": round(luas, 1),
                    "up_area_km2": round(up, 1), "geometry": geom})
    return out


def rain_table(ee, catch, start, end, chunk):
    col = ee.ImageCollection("JAXA/GPM_L3/GSMaP/v8/operational").select("hourlyPrecipRate")
    last = retry(lambda: ee.Date(col.aggregate_max("system:time_start")).format("YYYY-MM-dd").getInfo(), "tanggal GSMaP")
    last = datetime.strptime(last, "%Y-%m-%d").date() - timedelta(days=1)   # hari terakhir yang lengkap
    end = min(end, last) if end else last
    fc = ee.FeatureCollection([ee.Feature(ee.Geometry(c["geometry"]), {"nama": c["nama"]}) for c in catch])
    rows, d = [], start
    while d <= end:
        n = min(chunk, (end - d).days + 1)
        bands = []
        for i in range(n):
            t = ee.Date((d + timedelta(i)).isoformat()).advance(-8, "hour")   # hari WITA
            bands.append(col.filterDate(t, t.advance(1, "day")).sum().rename(f"d{(d + timedelta(i)):%Y%m%d}"))
        img = ee.Image.cat(bands)
        res = retry(lambda: img.reduceRegions(fc, ee.Reducer.mean(), scale=5000, tileScale=4)
                    .getInfo(), f"hujan {d}..{d + timedelta(n - 1)}")
        for f in res["features"]:
            pr = f["properties"]
            for k, v in pr.items():
                if k.startswith("d") and k[1:].isdigit():
                    rows.append({"tanggal": f"{k[1:5]}-{k[5:7]}-{k[7:9]}", "pos": pr["nama"],
                                 "hujan_mm": None if v is None else round(v, 2)})
        log(f"hujan {d}..{d + timedelta(n - 1)} selesai")
        d += timedelta(n)
    return pd.DataFrame(rows), end


# ---------------------------------------------------------------------------
# 2. ANALISIS
# ---------------------------------------------------------------------------
def load_tma(p):
    f = DATA / p["xlsx"]
    if not f.exists():
        f = OUT / p["xlsx"]
    df = pd.read_excel(f, sheet_name="Data TMA harian")
    df = df.rename(columns={"Tanggal": "tanggal", "Rerata (m)": "h", "Valid": "valid"})
    df["tanggal"] = pd.to_datetime(df["tanggal"]).dt.normalize()
    df = df[df["valid"].astype(str).str.lower() == "ya"][["tanggal", "h"]].dropna().sort_values("tanggal")
    seg, s, prev = [], 0, None
    putus = [pd.Timestamp(x) for x in p["putus"]]
    for t in df["tanggal"]:
        if prev is not None and ((t - prev).days > CFG["GAP_SEGMEN"] or any(prev < b <= t for b in putus)):
            s += 1
        seg.append(s)
        prev = t
    df["seg"] = seg
    return df.set_index("tanggal")


def auc(pos, neg):
    from scipy.stats import mannwhitneyu
    if len(pos) < 3 or len(neg) < 3:
        return None
    return float(mannwhitneyu(pos, neg).statistic / (len(pos) * len(neg)))


def skill(x, y):
    """x: prediktor (mm), y: 0/1. Sapu ambang; kembalikan ambang CSI terbaik."""
    best = None
    for t in CFG["SWEEP"]:
        a = x >= t
        hit = int((a & y).sum()); fa = int((a & ~y).sum()); miss = int((~a & y).sum())
        if hit + miss == 0:
            continue
        pod = hit / (hit + miss); far = fa / (hit + fa) if hit + fa else 0.0
        csi = hit / (hit + fa + miss)
        if best is None or csi > best["csi"]:
            best = {"ambang_mm": t, "pod": round(pod, 2), "far": round(far, 2), "csi": round(csi, 2),
                    "hit": hit, "alarm_palsu": fa, "luput": miss}
    return best


def analyze_pos(p, rain):
    h = load_tma(p)
    r = rain[rain["pos"] == p["nama"]].set_index("tanggal")["hujan_mm"].sort_index()
    r = r.reindex(pd.date_range(r.index.min(), r.index.max()))
    H = h["h"].reindex(pd.date_range(h.index.min(), h.index.max()))
    S = h["seg"].reindex(H.index)
    res = {"pos": p["nama"], "sungai": p["sungai"], "hari_tma": int(h.shape[0]),
           "segmen": int(h["seg"].max() + 1), "periode": [str(h.index.min().date()), str(h.index.max().date())]}
    from scipy.stats import spearmanr
    # (a) kenaikan harian vs hujan dengan jeda
    dH = H.diff().where(S.eq(S.shift(1)))
    lag = {}
    for L in CFG["LAGS"]:
        for k in (1, 3):
            x = r.rolling(k).sum().shift(L).reindex(dH.index)
            m = dH.notna() & x.notna()
            if m.sum() > 20:
                rho, pv = spearmanr(dH[m], x[m])
                lag[f"jeda{L}_hujan{k}h"] = {"rho": round(float(rho), 2), "p": float(pv), "n": int(m.sum())}
    res["kenaikan_vs_hujan"] = lag
    best = max(lag.items(), key=lambda kv: kv[1]["rho"]) if lag else None
    res["jeda_terbaik"] = best[0] if best else None
    # (b) prediksi kenaikan >= RISE dalam H+1..H+3 dari hujan k hari berakhir H+3
    fut = pd.concat([H.shift(-i).where(S.shift(-i).eq(S)) for i in (1, 2, 3)], axis=1).max(axis=1)
    out = {}
    for rise in (CFG["RISE_M"], CFG["RISE_M_ALT"]):
        y = (fut - H) >= rise
        ok = H.notna() & fut.notna()
        blk = {}
        for k in CFG["WINDOWS"]:
            x = r.rolling(k).sum().shift(-3).reindex(H.index)
            m = ok & x.notna()
            yy, xx = y[m].astype(bool), x[m]
            if yy.sum() < 3:
                continue
            blk[f"{k}h"] = {"n_hari": int(m.sum()), "n_naik": int(yy.sum()),
                            "auc": None if auc(xx[yy], xx[~yy]) is None else round(auc(xx[yy], xx[~yy]), 2),
                            "terbaik": skill(xx.values, yy.values)}
        out[f"naik_{rise:g}m"] = blk
    res["prediksi_kenaikan"] = out
    # (c) Tampa: level >= 4,4 m sebelum pemasangan ulang
    if p["nama"] == "Tampa":
        cut = pd.Timestamp(p["putus"][0])
        Hp = H[H.index < cut]
        futp = fut[fut.index < cut]
        y = futp >= CFG["TAMPA_LEVEL"]
        blk = {}
        for k in CFG["WINDOWS"]:
            x = r.rolling(k).sum().shift(-3).reindex(Hp.index)
            m = Hp.notna() & futp.notna() & x.notna() & (Hp < CFG["TAMPA_LEVEL"])
            yy, xx = y[m].astype(bool), x[m]
            if yy.sum() < 3:
                continue
            a = auc(xx[yy], xx[~yy])
            blk[f"{k}h"] = {"n_hari": int(m.sum()), "n_naik": int(yy.sum()),
                            "auc": None if a is None else round(a, 2), "terbaik": skill(xx.values, yy.values)}
        res["tampa_capai_4_4m"] = blk
    return res, H, S, r


def best_window(blk):
    ok = {k: v for k, v in blk.items() if v.get("auc") is not None}
    if not ok:
        return None, None
    k = max(ok, key=lambda kk: ok[kk]["auc"])
    return k, ok[k]


def figure(series, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    fig, axs = plt.subplots(len(series), 1, figsize=(10, 2.6 * len(series)), sharex=True)
    for ax, (nama, H, S, r) in zip(axs, series):
        x0, x1 = H.first_valid_index(), H.last_valid_index()
        rr = r[(r.index >= x0) & (r.index <= x1)]
        ax2 = ax.twinx()
        ax2.bar(rr.index, rr.values, width=1.0, color="#9DB4C0", alpha=0.8, lw=0)
        ax2.set_ylim(0, max(60, float(rr.max() or 0) * 2.2))
        ax2.invert_yaxis()
        ax2.set_ylabel("Hujan tangkapan\n(mm/hari)", fontsize=9, color="#4A6572")
        for s in sorted(S.dropna().unique()):
            hs = H.where(S == s)
            ax.plot(hs.index, hs.values, color="#1F4E5A", lw=1.1)
        ax.set_ylabel(f"TMA {nama} (m)", fontsize=10)
        ax.set_zorder(ax2.get_zorder() + 1); ax.patch.set_visible(False)
        ax.grid(axis="y", color="#E5E5E5", lw=0.6)
        for sp in ("top",):
            ax.spines[sp].set_visible(False)
    axs[-1].xaxis.set_major_locator(mdates.MonthLocator(bymonth=[1, 4, 7, 10]))
    axs[-1].xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
    axs[0].set_title("TMA harian pos AWLR dan hujan GSMaP rata-rata tangkapan hulunya", loc="left", fontsize=11)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def summary(catch, results, end):
    L = ["# Hujan tangkapan hulu vs TMA pos AWLR", "",
         f"Dibuat {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Hujan: GSMaP v8 operasional, hari WITA, sampai {end}.", "",
         "## Daerah tangkapan (HydroBASINS level 12)", "",
         "| Pos | Sungai/lokasi | Luas tangkapan (km²) | Sub-DAS | Cara pilih outlet |",
         "|---|---|---|---|---|"]
    for c in catch:
        L.append(f"| {c['nama']} | {c['sungai']} | {c['luas_km2']:,.0f} | {c['n_subdas']} | {c['cara']} |")
    L += ["", "Periksa bentuk tangkapan di `tangkapan_awlr.geojson` (buka di geojson.io atau QGIS) sebelum memakai angka di bawah.", "",
          "## Hasil", "",
          "| Pos | Hari TMA | Jeda terbaik (Spearman kenaikan vs hujan) | Naik ≥ 1 m: jendela AUC terbaik | AUC | Ambang CSI terbaik | POD | FAR | CSI |",
          "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        j = r["jeda_terbaik"]
        rho = r["kenaikan_vs_hujan"][j]["rho"] if j else None
        k, b = best_window(r["prediksi_kenaikan"].get(f"naik_{CFG['RISE_M']:g}m", {}))
        if b:
            t = b["terbaik"]
            L.append(f"| {r['pos']} | {r['hari_tma']} | {j} (ρ = {rho}) | {k} | {b['auc']} | {t['ambang_mm']} mm | {t['pod']} | {t['far']} | {t['csi']} |")
        else:
            L.append(f"| {r['pos']} | {r['hari_tma']} | {j} (ρ = {rho}) | - | - | - | - | - | - |")
    tp = next((r for r in results if r["pos"] == "Tampa"), None)
    if tp and tp.get("tampa_capai_4_4m"):
        k, b = best_window(tp["tampa_capai_4_4m"])
        if b:
            t = b["terbaik"]
            L += ["", f"Tampa mencapai ≥ 4,4 m dalam 3 hari (sebelum pemasangan ulang 4 Nov 2026): jendela {k}, "
                  f"AUC {b['auc']}, ambang {t['ambang_mm']} mm (POD {t['pod']}, FAR {t['far']}, CSI {t['csi']}; "
                  f"{b['n_naik']} hari naik dari {b['n_hari']})."]
    L += ["", "## Catatan", "",
          "- Prediktor = hujan k hari yang berakhir H+3, jadi mengandaikan prakiraan 72 jam sempurna; skor nyata dengan GFS akan lebih rendah.",
          "- Kenaikan dihitung di dalam segmen yang sama saja (segmen baru setelah celah > 60 hari atau pemasangan ulang), karena datum bisa berubah.",
          "- AUC 0,5 = tidak lebih baik dari acak; > 0,8 = pemisahan baik.",
          "- Data TMA dari rekaman layar situs hkakal3.higertech.com; lihat sheet Keterangan di tiap file Excel."]
    return "\n".join(L) + "\n"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    start = datetime.strptime(os.environ.get("START") or "2024-01-15", "%Y-%m-%d").date()
    end_s = (os.environ.get("END") or "").strip()
    end = datetime.strptime(end_s, "%Y-%m-%d").date() if end_s else None
    chunk = int(os.environ.get("CHUNK_DAYS") or 30)
    rain_csv = OUT / "hujan_tangkapan_gsmap.csv"
    geo = OUT / "tangkapan_awlr.geojson"
    if os.environ.get("ANALYZE_ONLY", "0") == "1":
        rain = pd.read_csv(rain_csv)
        catch = [{**p, **f["properties"]} for p in POS for f in json.loads(geo.read_text())["features"]
                 if f["properties"]["nama"] == p["nama"]]
        end = rain["tanggal"].max()
    else:
        ee = init_ee()
        catch = delineate(ee)
        geo.write_text(json.dumps({"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": c["geometry"],
             "properties": {k: c[k] for k in ("nama", "sungai", "outlet", "cara", "n_subdas", "luas_km2", "up_area_km2")}}
            for c in catch]}))
        rain, end = rain_table(ee, catch, start, end, chunk)
        rain.to_csv(rain_csv, index=False)
        log(f"Tersimpan {rain_csv.name}: {len(rain)} baris")
    rain["tanggal"] = pd.to_datetime(rain["tanggal"])
    results, series = [], []
    for p in POS:
        try:
            res, H, S, r = analyze_pos(p, rain)
        except FileNotFoundError:
            log(f"{p['nama']}: file {p['xlsx']} tidak ada, dilewati")
            continue
        results.append(res)
        series.append((p["nama"], H, S, r))
        log(f"{p['nama']}: {res['hari_tma']} hari TMA, jeda terbaik {res['jeda_terbaik']}")
    (OUT / "hasil_awlr.json").write_text(json.dumps(
        {"dibuat": datetime.now(timezone.utc).isoformat(timespec="seconds"), "hujan_sampai": str(end),
         "cfg": CFG, "hasil": results}, indent=1, ensure_ascii=False))
    (OUT / "RINGKASAN_AWLR.md").write_text(summary(catch, results, end))
    if series:
        figure(series, OUT / "tma_vs_hujan_tangkapan.png")
    log("Selesai")


if __name__ == "__main__":
    sys.exit(main())
