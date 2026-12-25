#!/usr/bin/env python3
"""
AWAS Kalsel — Kalibrasi ambang dengan arsip kejadian banjir DIBI BNPB

Pertanyaan yang dijawab:
  Seandainya ramalan hujan 72 jam AWAS sempurna (sama dengan hujan yang benar-benar
  turun), berapa banyak kejadian banjir DIBI yang tertangkap oleh ambang sekarang,
  berapa banyak peringatan palsu, dan kombinasi ambang mana yang paling seimbang?

Cara kerja:
  1. Hujan harian teramati (CHIRPS 0,05°, cadangan GSMaP v8) untuk setiap hari dan
     setiap kab/kota dari START sampai END, dihitung di Google Earth Engine.
     Untuk hari t:
       maxd  = hujan harian tertinggi di jendela t-2 … t   (setara H+1…H+3)
       s3    = jumlah hujan t-2 … t                        (setara akumulasi 72 jam)
       ante  = jumlah hujan t-5 … t-3                      (hujan anteseden 3 hari)
     Status per piksel memakai aturan yang sama dengan awas_gfs72.py, lalu status
     kab/kota = level tertinggi yang dilampaui ≥10% luas.
     Disimpan juga persentil-90 tiap variabel: "≥10% luas melampaui T" setara
     dengan p90 ≥ T, sehingga ambang bisa diuji ulang tanpa memanggil GEE lagi.
  2. Kejadian DIBI digabung menjadi episode (kab/kota yang sama, selisih ≤3 hari).
  3. Skor: POD (kejadian tertangkap), episode peringatan palsu, FAR, CSI,
     untuk tiga tingkat keparahan dampak:
       WASPADA  semua episode dengan dampak (jiwa atau rumah terendam > 0)
       SIAGA    episode dengan ≥ 1.000 jiwa terdampak
       AWAS     episode dengan ≥ 10.000 jiwa terdampak
     Pembagian tingkat keparahan ini adalah ASUMSI awal, silakan diubah di CFG.
  4. Sapuan ambang: kombinasi T_harian × T_72jam dicari yang CSI-nya tertinggi
     dengan syarat POD minimum.

Keluaran (data/kalibrasi/):
  harian_kab_<sumber>.csv   satu baris per kab/kota per hari
  hasil_kalibrasi.json      skor aturan sekarang + hasil sapuan
  RINGKASAN.md              ringkasan yang bisa dibaca langsung di GitHub

Variabel lingkungan:
  GEE_SERVICE_ACCOUNT_KEY, GEE_PROJECT   sama dengan workflow lain
  RAIN_SOURCE    chirps (default) | gsmap
  START, END     rentang analisis (default 2018-01-01 s/d data terakhir)
  ANALYZE_ONLY   1 = lewati GEE, hitung ulang skor dari CSV harian yang sudah ada
"""

import csv
import json
import math
import os
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KAL = ROOT / "data" / "kalibrasi"
BATAS = ROOT / "data" / "static" / "batas_kabkota_kalsel.geojson"
EVENTS = KAL / "kejadian_banjir_dibi.csv"

CFG = {
    # Aturan yang sedang dipakai awas_gfs72.py
    "T_DAILY": {1: 50, 2: 100, 3: 150},
    "T_72": {1: 100, 2: 150, 3: 200},
    "T_ANTECEDENT": 100,
    "T72_ANTE_MIN": 70,
    "AREA_FRAC": 0.10,
    # Episode & pencocokan
    "MERGE_DAYS": 3,          # kejadian kab sama dengan selisih ≤ ini = satu episode
    "HIT_BEFORE": 1,          # peringatan dihitung tertangkap bila muncul H-1 …
    "HIT_AFTER": 1,           # … sampai H+1 dari tanggal kejadian (tanggal laporan tidak presisi)
    "QUIET_DAYS": 3,          # hari dalam ±3 hari episode tidak dihitung peringatan palsu
    # Tingkat keparahan dampak (jiwa terdampak minimum) — ASUMSI
    "SEVERITY": {1: 1, 2: 1000, 3: 10000},
    # Kab/kota tanpa catatan DIBI dikeluarkan dari skor (semua peringatan akan tampak palsu)
    "EXCLUDE_KODE": ["63.03"],  # Kab. Banjar
    "EXCLUDE_JENIS": ["Banjir Rob"],  # banjir pasang, bukan dipicu hujan
    # Sapuan ambang
    "SWEEP_DAILY": list(range(20, 210, 10)),
    "SWEEP_72": list(range(40, 320, 20)),
    "MIN_POD": {1: 0.70, 2: 0.70, 3: 0.70},
    "CHUNK_DAYS": int(os.environ.get("CHUNK_DAYS") or 92),
    "SCALE": 5000,
}
LEVEL = {1: "WASPADA", 2: "SIAGA", 3: "AWAS"}


def log(m):
    print(f"[KALIBRASI] {m}", flush=True)


def d2s(d):
    return d.strftime("%Y-%m-%d")


def s2d(s):
    return datetime.strptime(s[:10], "%Y-%m-%d").date()


# ---------------------------------------------------------------------------
# 1. EARTH ENGINE: tabel harian per kab/kota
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


def load_regions(ee):
    from shapely.geometry import shape, mapping
    gj = json.loads(BATAS.read_text())
    feats = []
    for f in gj["features"]:
        p = f["properties"]
        g = shape(f["geometry"]).simplify(0.003, preserve_topology=True)
        feats.append(ee.Feature(ee.Geometry(mapping(g), None, False),
                                {"kode": p["KODE"], "wilayah": p["NAMOBJ"]}))
    log(f"Batas: {len(feats)} kab/kota dari {BATAS.name}")
    return ee.FeatureCollection(feats)


def rain_source(ee, name):
    if name == "gsmap":
        col = ee.ImageCollection("JAXA/GPM_L3/GSMaP/v8/operational").select("hourlyPrecipRate")

        def daily(d):  # hari WITA = 16:00 UTC hari sebelumnya s/d 16:00 UTC
            t = ee.Date(d).advance(-8, "hour")
            return col.filterDate(t, t.advance(1, "day")).sum().rename("p")
    else:
        col = ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY").select("precipitation")

        def daily(d):
            t = ee.Date(d)
            return col.filterDate(t, t.advance(1, "day")).sum().rename("p")
    last = ee.Date(col.aggregate_max("system:time_start")).format("YYYY-MM-dd").getInfo()
    return daily, s2d(last)


def day_stack(ee, daily, d):
    t = ee.Date(d)
    p = [daily(t.advance(-k, "day")) for k in range(6)]  # p[0] = hari t
    maxd = p[0].max(p[1]).max(p[2])
    s3 = p[0].add(p[1]).add(p[2])
    ante = p[3].add(p[4]).add(p[5])
    td, t7 = CFG["T_DAILY"], CFG["T_72"]
    s_d = maxd.gte(td[1]).add(maxd.gte(td[2])).add(maxd.gte(td[3]))
    s_7 = s3.gte(t7[1]).add(s3.gte(t7[2])).add(s3.gte(t7[3]))
    base = s_d.max(s_7)
    wet = ante.gte(CFG["T_ANTECEDENT"])
    status = (base.add(wet.And(base.gte(1)))
                  .add(wet.And(base.eq(0)).And(s3.gte(CFG["T72_ANTE_MIN"])))
                  .min(3))
    return ee.Image.cat([
        maxd.rename("maxd"), s3.rename("s3"), ante.rename("ante"),
        status.gte(1).rename("st1"), status.gte(2).rename("st2"), status.gte(3).rename("st3"),
    ]).toFloat()


FIELDS = ["maxd_mean", "maxd_p90", "maxd_max", "s3_mean", "s3_p90", "s3_max",
          "ante_mean", "ante_p90", "st1_mean", "st2_mean", "st3_mean"]


def fetch_chunk(ee, daily, regions, d0, n):
    reducer = (ee.Reducer.mean()
               .combine(ee.Reducer.percentile([90], ["p90"]), sharedInputs=True)
               .combine(ee.Reducer.max(), sharedInputs=True))
    days = ee.List.sequence(0, n - 1).map(lambda i: ee.Date(d2s(d0)).advance(i, "day"))

    def per_day(d):
        d = ee.Date(d)
        fc = day_stack(ee, daily, d).reduceRegions(regions, reducer, CFG["SCALE"])
        return fc.map(lambda f: ee.Feature(None).copyProperties(f, FIELDS + ["kode"])
                      .set("tanggal", d.format("YYYY-MM-dd")))

    fc = ee.FeatureCollection(days.map(per_day)).flatten()
    for attempt in range(4):
        try:
            return [f["properties"] for f in fc.getInfo()["features"]]
        except Exception as e:  # batas waktu / kuota sementara
            log(f"  percobaan {attempt + 1} gagal: {str(e)[:160]}")
            time.sleep(20 * (attempt + 1))
    raise RuntimeError(f"Gagal mengambil {d2s(d0)} (+{n} hari)")


def build_daily_table(source, start, end):
    ee = init_ee()
    regions = load_regions(ee)
    daily, last = rain_source(ee, source)
    end = min(end, last)
    log(f"Sumber hujan {source}: data terakhir {d2s(last)}; analisis {d2s(start)} s/d {d2s(end)}")
    out = KAL / f"harian_kab_{source}.csv"
    done = set()
    rows = []
    if out.exists():  # lanjutkan dari hasil sebelumnya, jangan ulang dari awal
        with out.open() as f:
            rows = list(csv.DictReader(f))
        done = {r["tanggal"] for r in rows}
        log(f"Lanjutkan: {len(done)} hari sudah ada di {out.name}")
    d = start
    while d <= end:
        n = min(CFG["CHUNK_DAYS"], (end - d).days + 1)
        span = {d2s(d + timedelta(i)) for i in range(n)}
        if span <= done:
            d += timedelta(n)
            continue
        t0 = time.time()
        got = fetch_chunk(ee, daily, regions, d, n)
        rows = [r for r in rows if r["tanggal"] not in span] + got
        write_daily(out, rows)
        log(f"  {d2s(d)} +{n} hari: {len(got)} baris ({time.time() - t0:.0f} dtk)")
        d += timedelta(n)
    return out


def write_daily(path, rows):
    rows = sorted(rows, key=lambda r: (r["tanggal"], r["kode"]))
    cols = ["tanggal", "kode"] + FIELDS
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(float(r[k]), 3) if k in FIELDS and r.get(k) not in (None, "") else r.get(k))
                        for k in cols})


# ---------------------------------------------------------------------------
# 2. KEJADIAN → EPISODE
# ---------------------------------------------------------------------------
def load_episodes(start, end):
    ev = defaultdict(list)
    with EVENTS.open() as f:
        for r in csv.DictReader(f):
            d = s2d(r["tanggal"])
            if not (start <= d <= end):
                continue
            if r["kode"] in CFG["EXCLUDE_KODE"] or r["jenis"] in CFG["EXCLUDE_JENIS"]:
                continue
            jiwa, rumah = int(float(r["jiwa"])), int(float(r["rumah_terendam"]))
            if jiwa + rumah + int(float(r["rusak"])) + int(float(r["meninggal"])) == 0:
                continue  # catatan tanpa dampak sama sekali
            ev[r["kode"]].append((d, jiwa, rumah, r["kabupaten"]))
    episodes = []
    for kode, lst in ev.items():
        lst.sort()
        cur = None
        for d, jiwa, rumah, kab in lst:
            if cur and (d - cur["akhir"]).days <= CFG["MERGE_DAYS"]:
                cur["akhir"] = d
                cur["jiwa"] = max(cur["jiwa"], jiwa)  # laporan berulang biasanya kumulatif
                cur["rumah"] = max(cur["rumah"], rumah)
                cur["n_catatan"] += 1
            else:
                cur = {"kode": kode, "kabupaten": kab, "mulai": d, "akhir": d,
                       "jiwa": jiwa, "rumah": rumah, "n_catatan": 1}
                episodes.append(cur)
    for e in episodes:
        e["tingkat"] = max([k for k, v in CFG["SEVERITY"].items() if e["jiwa"] >= v] or [1])
    return episodes


# ---------------------------------------------------------------------------
# 3. SKOR
# ---------------------------------------------------------------------------
def load_daily(path):
    tab = defaultdict(dict)  # kode -> tanggal(date) -> row(float)
    with path.open() as f:
        for r in csv.DictReader(f):
            if r["kode"] in CFG["EXCLUDE_KODE"]:
                continue
            tab[r["kode"]][s2d(r["tanggal"])] = {k: float(r[k]) if r[k] not in ("", None) else 0.0
                                                 for k in FIELDS}
    return tab


def status_now(r):
    for k in (3, 2, 1):
        if r[f"st{k}_mean"] >= CFG["AREA_FRAC"]:
            return k
    return 0


def score(tab, episodes, alarm_level, level):
    """alarm_level(row) -> 0..3. Skor untuk episode dengan tingkat ≥ level."""
    target = [e for e in episodes if e["tingkat"] >= level and e["kode"] in tab]
    hits = 0
    detail = []
    for e in target:
        days = tab[e["kode"]]
        win = [e["mulai"] + timedelta(i) for i in
               range(-CFG["HIT_BEFORE"], (e["akhir"] - e["mulai"]).days + CFG["HIT_AFTER"] + 1)]
        lv = max([alarm_level(days[d]) for d in win if d in days] or [-1])
        if lv < 0:
            continue  # di luar rentang data hujan
        ok = lv >= level
        hits += ok
        detail.append((e, lv, ok))
    n = len(detail)
    # Episode peringatan palsu: rangkaian hari berturut-turut dengan level ≥ level
    # yang tidak berada dalam ±QUIET_DAYS dari episode banjir mana pun (semua tingkat).
    quiet = defaultdict(set)
    for e in episodes:
        for i in range(-CFG["QUIET_DAYS"], (e["akhir"] - e["mulai"]).days + CFG["QUIET_DAYS"] + 1):
            quiet[e["kode"]].add(e["mulai"] + timedelta(i))
    fa, alarm_runs = 0, 0
    for kode, days in tab.items():
        runs, cur, prev = [], [], None
        for d in sorted(days):
            if alarm_level(days[d]) >= level:
                if cur and prev == d - timedelta(1):
                    cur.append(d)
                else:
                    if cur:
                        runs.append(cur)
                    cur = [d]
                prev = d
        if cur:
            runs.append(cur)
        alarm_runs += len(runs)
        fa += sum(1 for run in runs if not any(d in quiet[kode] for d in run))
    misses = n - hits
    pod = hits / n if n else float("nan")
    far = fa / (hits + fa) if (hits + fa) else float("nan")
    csi = hits / (hits + misses + fa) if (hits + misses + fa) else float("nan")
    return {"episode": n, "tertangkap": hits, "terlewat": misses, "peringatan_palsu": fa,
            "rangkaian_peringatan": alarm_runs, "POD": pod, "FAR": far, "CSI": csi}, detail


def sweep(tab, episodes, level):
    best, grid = None, []
    for td in CFG["SWEEP_DAILY"]:
        for t7 in CFG["SWEEP_72"]:
            f = (lambda r, td=td, t7=t7, lv=level:
                 lv if (r["maxd_p90"] >= td or r["s3_p90"] >= t7) else 0)
            s, _ = score(tab, episodes, f, level)
            grid.append({"T_harian": td, "T_72jam": t7, **s})
            if s["POD"] >= CFG["MIN_POD"][level] and (best is None or s["CSI"] > best["CSI"]):
                best = grid[-1]
    return best, grid


def fmt(x, pct=False):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "–"
    return f"{100 * x:.0f}%" if pct else str(x)


def analyze(path, start, end, source):
    tab = load_daily(path)
    d_min = min(min(v) for v in tab.values())
    d_max = max(max(v) for v in tab.values())
    start, end = max(start, d_min), min(end, d_max)
    episodes = load_episodes(start, end)
    log(f"Hari hujan: {d2s(d_min)} s/d {d2s(d_max)}, {len(tab)} kab/kota; "
        f"{len(episodes)} episode banjir")

    hasil = {"sumber_hujan": source, "rentang": [d2s(start), d2s(end)], "cfg": CFG,
             "aturan_sekarang": {}, "sapuan": {}, "terlewat": []}
    for lv in (1, 2, 3):
        s, det = score(tab, episodes, status_now, lv)
        hasil["aturan_sekarang"][LEVEL[lv]] = s
        if lv == 1:
            for e, got, ok in det:
                if not ok:
                    r = max((tab[e["kode"]].get(e["mulai"] + timedelta(i)) or {"maxd_p90": 0, "s3_p90": 0}
                             for i in range(-1, 2)), key=lambda r: r["s3_p90"])
                    hasil["terlewat"].append({
                        "kode": e["kode"], "kabupaten": e["kabupaten"], "mulai": d2s(e["mulai"]),
                        "jiwa": e["jiwa"], "maxd_p90": round(r["maxd_p90"], 1), "s3_p90": round(r["s3_p90"], 1)})
        best, grid = sweep(tab, episodes, lv)
        hasil["sapuan"][LEVEL[lv]] = {"terbaik": best,
                                      "top10": sorted([g for g in grid if g["POD"] >= CFG["MIN_POD"][lv]],
                                                      key=lambda g: -g["CSI"])[:10]}
    hasil["terlewat"].sort(key=lambda x: -x["jiwa"])
    (KAL / "hasil_kalibrasi.json").write_text(json.dumps(hasil, ensure_ascii=False, indent=1, default=str))
    write_summary(hasil)
    return hasil


def write_summary(h):
    L = [f"# Kalibrasi ambang AWAS dengan kejadian banjir DIBI",
         "",
         f"Hujan teramati: **{h['sumber_hujan'].upper()}**, {h['rentang'][0]} s/d {h['rentang'][1]}. "
         "Anggapan: ramalan 72 jam sempurna (hujan ramalan = hujan teramati). "
         "Kab. Banjar dikeluarkan karena tidak ada di DIBI; banjir rob dikeluarkan.",
         "",
         "## Aturan sekarang",
         "",
         "| Tingkat | Episode | Tertangkap | POD | Peringatan palsu | FAR | CSI |",
         "|---|---|---|---|---|---|---|"]
    for lv, s in h["aturan_sekarang"].items():
        L.append(f"| {lv} | {s['episode']} | {s['tertangkap']} | {fmt(s['POD'], 1)} | "
                 f"{s['peringatan_palsu']} | {fmt(s['FAR'], 1)} | {fmt(s['CSI'], 1)} |")
    L += ["", "## Ambang terbaik dari sapuan (≥10% luas melampaui)", "",
          "| Tingkat | Hujan harian ≥ | Akumulasi 72 jam ≥ | POD | FAR | CSI |", "|---|---|---|---|---|---|"]
    for lv, s in h["sapuan"].items():
        b = s["terbaik"]
        if b:
            L.append(f"| {lv} | {b['T_harian']} mm | {b['T_72jam']} mm | {fmt(b['POD'], 1)} | "
                     f"{fmt(b['FAR'], 1)} | {fmt(b['CSI'], 1)} |")
        else:
            L.append(f"| {lv} | – | – | POD minimum tidak tercapai | | |")
    L += ["", "## 15 episode terbesar yang terlewat (aturan WASPADA sekarang)", "",
          "| Tanggal | Kab/kota | Jiwa | Hujan harian p90 | Akumulasi 3 hari p90 |", "|---|---|---|---|---|"]
    for t in h["terlewat"][:15]:
        L.append(f"| {t['mulai']} | {t['kabupaten']} | {t['jiwa']:,} | {t['maxd_p90']} mm | {t['s3_p90']} mm |")
    L += ["", "Catatan: tingkat keparahan (SIAGA ≥1.000 jiwa, AWAS ≥10.000 jiwa) adalah asumsi awal. "
          "Episode yang terlewat dengan hujan rendah sering berarti banjir kiriman dari hulu, "
          "banjir pasang, atau tanggal laporan yang meleset."]
    (KAL / "RINGKASAN.md").write_text("\n".join(L) + "\n")


def main():
    source = os.environ.get("RAIN_SOURCE", "chirps").strip().lower() or "chirps"
    start = s2d(os.environ.get("START") or "2018-01-01")
    end = s2d(os.environ.get("END") or d2s(date.today()))
    path = KAL / f"harian_kab_{source}.csv"
    if os.environ.get("ANALYZE_ONLY", "0") != "1":
        path = build_daily_table(source, start, end)
    if not path.exists():
        sys.exit(f"Tidak ada {path}")
    h = analyze(path, start, end, source)
    for lv, s in h["aturan_sekarang"].items():
        log(f"{lv}: POD {fmt(s['POD'], 1)}, FAR {fmt(s['FAR'], 1)}, CSI {fmt(s['CSI'], 1)}")


if __name__ == "__main__":
    main()
