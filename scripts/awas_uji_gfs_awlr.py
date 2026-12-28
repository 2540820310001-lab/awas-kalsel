#!/usr/bin/env python3
"""
AWAS Kalsel - Uji arsip prakiraan GFS untuk tangkapan pos AWLR.

Pertanyaan: kalau peringatan "sungai berpotensi naik" dikirim tiap pagi (run GFS 00 UTC
= 08.00 WITA), seberapa baik hujan prakiraan GFS 72 jam di tangkapan hulu menandai
kenaikan TMA dalam 3 hari berikutnya, dibanding hujan teramati (GSMaP, "prakiraan sempurna")?

Butuh hasil awas_tangkapan_awlr.py dulu:
  data/kalibrasi/awlr/tangkapan_awlr.geojson
  data/kalibrasi/awlr/hujan_tangkapan_gsmap.csv

Untuk hari terbit t (pagi hari t WITA):
  diketahui    : GSMaP sampai hari t-1
  prakiraan    : GFS run 00 UTC hari t, jam 0-72  (≈ hari t .. t+2)
  prediktor k  : GSMaP (t-k+3 .. t-1) + GFS72            (k = 3 → GFS saja)
  pembanding   : GSMaP (t-k+3 .. t+2)                    (prakiraan sempurna, jendela sama)
  target       : max TMA(t+1..t+3) - TMA(t) >= 1 m (dan 0,5 m); Tampa: mencapai >= 4,4 m

Keluaran di data/kalibrasi/awlr/: gfs72_tangkapan.csv, hasil_uji_gfs.json, RINGKASAN_UJI_GFS.md
Env: GEE_SERVICE_ACCOUNT_KEY, GEE_PROJECT, START, END, CHUNK_DAYS, ANALYZE_ONLY
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import awas_tangkapan_awlr as T  # noqa: E402

OUT = T.OUT
PRECIP = "total_precipitation_surface"
WINDOWS = [3, 5, 7, 10]


def log(m):
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {m}", flush=True)


# ---------------------------------------------------------------------------
# 1. GFS
# ---------------------------------------------------------------------------
def detect_mode(ee, gfs, day):
    """Sama dengan awas_gfs72.py: cumulative bila nilai tak pernah turun antara jam 6 dan 7."""
    t = ee.Date(day.isoformat())
    run = gfs.filterDate(t, t.advance(1, "hour")).filter(ee.Filter.eq("creation_time", t.millis()))
    p6 = ee.Image(run.filter(ee.Filter.eq("forecast_hours", 6)).first())
    p7 = ee.Image(run.filter(ee.Filter.eq("forecast_hours", 7)).first())
    box = ee.Geometry.Rectangle([95, -11, 141, 6], None, False)
    mn = T.retry(lambda: p7.subtract(p6).reduceRegion(ee.Reducer.min(), box, 27830, bestEffort=True,
                                                       maxPixels=1e9).get(PRECIP).getInfo(), f"mode GFS {day}")
    mode = "bucket6h" if (mn is not None and mn < -0.5) else "cumulative"
    log(f"GFS {day}: min(jam7 - jam6) = {mn} -> {mode}")
    return mode


def gfs72_image(ee, gfs, day, mode):
    t = ee.Date(day.isoformat())                       # 00 UTC hari itu
    run = gfs.filterDate(t, t.advance(1, "hour")).filter(ee.Filter.eq("creation_time", t.millis()))
    if mode == "cumulative":
        col = run.filter(ee.Filter.eq("forecast_hours", 72))
    else:
        col = run.filter(ee.Filter.inList("forecast_hours", list(range(6, 73, 6))))
    n_need = 1 if mode == "cumulative" else 12
    img = ee.Image(ee.Algorithms.If(col.size().eq(n_need), col.sum(), ee.Image.constant(-999).toFloat()))
    return img.max(-999).rename(f"d{day:%Y%m%d}")


def gfs_table(ee, catch, start, end, chunk):
    gfs = ee.ImageCollection("NOAA/GFS0P25").select(PRECIP)
    modes = {d: detect_mode(ee, gfs, d) for d in (start, start + (end - start) // 2, end)}
    if len(set(modes.values())) > 1:
        raise RuntimeError(f"Mode akumulasi GFS berubah dalam periode uji: {modes}")
    mode = next(iter(modes.values()))
    fc = ee.FeatureCollection([ee.Feature(ee.Geometry(c["geometry"]), {"nama": c["nama"]}) for c in catch])
    rows, d = [], start
    while d <= end:
        n = min(chunk, (end - d).days + 1)
        img = ee.Image.cat([gfs72_image(ee, gfs, d + timedelta(i), mode) for i in range(n)])
        res = T.retry(lambda: img.reduceRegions(fc, ee.Reducer.mean(), scale=5000, tileScale=4).getInfo(),
                      f"GFS {d}..{d + timedelta(n - 1)}")
        for f in res["features"]:
            pr = f["properties"]
            for k, v in pr.items():
                if k.startswith("d") and k[1:].isdigit():
                    ok = v is not None and v > -1
                    rows.append({"tanggal_terbit": f"{k[1:5]}-{k[5:7]}-{k[7:9]}", "pos": pr["nama"],
                                 "gfs72_mm": round(v, 2) if ok else None})
        log(f"GFS {d}..{d + timedelta(n - 1)} selesai")
        d += timedelta(n)
    return pd.DataFrame(rows), mode


# ---------------------------------------------------------------------------
# 2. ANALISIS
# ---------------------------------------------------------------------------
def score_block(x, y):
    m = x.notna() & y.notna()
    xx, yy = x[m], y[m].astype(bool)
    if yy.sum() < 3 or (~yy).sum() < 3:
        return None
    a = T.auc(xx[yy], xx[~yy])
    return {"n_hari": int(m.sum()), "n_naik": int(yy.sum()), "auc": None if a is None else round(a, 2),
            "terbaik": T.skill(xx.values, yy.values)}


def at_threshold(x, y, thr):
    m = x.notna() & y.notna()
    a, yy = (x[m] >= thr), y[m].astype(bool)
    hit = int((a & yy).sum()); fa = int((a & ~yy).sum()); miss = int((~a & yy).sum())
    return {"ambang_mm": thr, "pod": round(hit / (hit + miss), 2) if hit + miss else None,
            "far": round(fa / (hit + fa), 2) if hit + fa else None,
            "csi": round(hit / (hit + fa + miss), 2) if hit + fa + miss else None,
            "hit": hit, "alarm_palsu": fa, "luput": miss}


def analyze(rain, gfs):
    res = []
    for p in T.POS:
        try:
            h = T.load_tma(p)
        except FileNotFoundError:
            continue
        idx = pd.date_range(h.index.min(), h.index.max())
        H, S = h["h"].reindex(idx), h["seg"].reindex(idx)
        r = rain[rain["pos"] == p["nama"]].set_index("tanggal")["hujan_mm"].sort_index()
        r = r.reindex(pd.date_range(r.index.min(), r.index.max()))
        g = gfs[gfs["pos"] == p["nama"]].set_index("tanggal_terbit")["gfs72_mm"].reindex(idx)
        fut = pd.concat([H.shift(-i).where(S.shift(-i).eq(S)) for i in (1, 2, 3)], axis=1).max(axis=1)
        obs3 = r.rolling(3).sum().shift(-2).reindex(idx)            # GSMaP hari t..t+2
        both = g.notna() & obs3.notna()
        bias = {"n": int(both.sum()),
                "rerata_gfs72_mm": round(float(g[both].mean()), 1) if both.any() else None,
                "rerata_gsmap3h_mm": round(float(obs3[both].mean()), 1) if both.any() else None}
        if both.sum() > 20:
            from scipy.stats import spearmanr
            bias["spearman"] = round(float(spearmanr(g[both], obs3[both])[0]), 2)
        targets = {f"naik_{rise:g}m": ((fut - H) >= rise).where(H.notna() & fut.notna())
                   for rise in (T.CFG["RISE_M"], T.CFG["RISE_M_ALT"])}
        if p["nama"] == "Tampa":
            cut = pd.Timestamp(p["putus"][0])
            y = (fut >= T.CFG["TAMPA_LEVEL"]).where(H.notna() & fut.notna() & (H < T.CFG["TAMPA_LEVEL"])
                                                     & (idx < cut))
            targets["capai_4_4m"] = y
        out = {}
        for tname, y in targets.items():
            blk = {}
            for k in WINDOWS:
                past = r.rolling(k - 3).sum().shift(1).reindex(idx) if k > 3 else 0.0   # t-k+3 .. t-1
                xg = g + past
                xo = r.rolling(k).sum().shift(-2).reindex(idx)                         # t-k+3 .. t+2
                so, sg = score_block(xo, y), score_block(xg, y)
                if so is None or sg is None:
                    continue
                blk[f"{k}h"] = {"sempurna": so, "gfs": sg,
                                "gfs_pakai_ambang_sempurna": at_threshold(xg, y, so["terbaik"]["ambang_mm"])}
            out[tname] = blk
        res.append({"pos": p["nama"], "bias_gfs_vs_gsmap": bias, "uji": out})
    return res


def summary(res, mode, end):
    L = ["# Uji arsip GFS 72 jam di tangkapan pos AWLR", "",
         f"Dibuat {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Run GFS 00 UTC tiap hari (08.00 WITA), "
         f"mode akumulasi `{mode}`, sampai {end}.", "",
         "Prediktor GFS = GSMaP hari-hari sebelumnya + hujan GFS 72 jam. Pembanding 'sempurna' = GSMaP pada jendela yang sama.", "",
         "## Bias hujan GFS 72 jam vs GSMaP 3 hari (rata-rata tangkapan)", "",
         "| Pos | Hari | GFS 72 jam (mm) | GSMaP 3 hari (mm) | Spearman |", "|---|---|---|---|---|"]
    for r in res:
        b = r["bias_gfs_vs_gsmap"]
        L.append(f"| {r['pos']} | {b['n']} | {b['rerata_gfs72_mm']} | {b['rerata_gsmap3h_mm']} | {b.get('spearman')} |")
    L += ["", "## Skor (jendela dengan AUC GFS terbaik)", "",
          "| Pos | Target | Jendela | Kejadian | AUC sempurna | AUC GFS | Ambang GFS terbaik | POD | FAR | CSI |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in res:
        for tname, blk in r["uji"].items():
            if not blk:
                continue
            k = max(blk, key=lambda kk: blk[kk]["gfs"]["auc"] or 0)
            b = blk[k]; t = b["gfs"]["terbaik"]
            L.append(f"| {r['pos']} | {tname} | {k} | {b['gfs']['n_naik']} | {b['sempurna']['auc']} | {b['gfs']['auc']} | "
                     f"{t['ambang_mm']} mm | {t['pod']} | {t['far']} | {t['csi']} |")
    L += ["", "## Catatan", "",
          "- Ambang = hujan rata-rata seluruh tangkapan dalam jendela k hari, bukan hujan per piksel.",
          "- Ambang 'terbaik' dipilih dari data yang sama dengan skornya, jadi skor ini sedikit optimistis.",
          "- Target adalah kenaikan muka air sungai, belum tentu banjir."]
    return "\n".join(L) + "\n"


def main():
    start = datetime.strptime(os.environ.get("START") or "2024-03-01", "%Y-%m-%d").date()
    rain = pd.read_csv(OUT / "hujan_tangkapan_gsmap.csv")
    rain["tanggal"] = pd.to_datetime(rain["tanggal"])
    end_s = (os.environ.get("END") or "").strip()
    end = datetime.strptime(end_s, "%Y-%m-%d").date() if end_s else rain["tanggal"].max().date()
    gcsv = OUT / "gfs72_tangkapan.csv"
    if os.environ.get("ANALYZE_ONLY", "0") == "1":
        gfs = pd.read_csv(gcsv)
        mode = "dari CSV"
    else:
        ee = T.init_ee()
        catch = [{**f["properties"], "geometry": f["geometry"]}
                 for f in json.loads((OUT / "tangkapan_awlr.geojson").read_text())["features"]]
        gfs, mode = gfs_table(ee, catch, start, end, int(os.environ.get("CHUNK_DAYS") or 30))
        gfs.to_csv(gcsv, index=False)
        log(f"Tersimpan {gcsv.name}: {len(gfs)} baris, {gfs['gfs72_mm'].isna().sum()} kosong")
    gfs["tanggal_terbit"] = pd.to_datetime(gfs["tanggal_terbit"])
    res = analyze(rain, gfs)
    (OUT / "hasil_uji_gfs.json").write_text(json.dumps(
        {"dibuat": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mode": mode, "sampai": str(end),
         "hasil": res}, indent=1, ensure_ascii=False))
    (OUT / "RINGKASAN_UJI_GFS.md").write_text(summary(res, mode, end))
    log("Selesai")


if __name__ == "__main__":
    sys.exit(main())
