#!/usr/bin/env python3
"""
AWAS Kalsel — sel indeks potensi banjir harian H0..H7 (pengganti data demo web map)

Grid 0,05° (± 5,5 km) dipotong tepat pada batas Provinsi Kalimantan Selatan,
lalu setiap sel diisi parameter asli dari Google Earth Engine:

  Kerentanan lahan : HAND, luas area hulu, elevasi (MERIT Hydro), kemiringan,
                     tutupan lahan (ESA WorldCover), bukaan lahan (Hansen GFC)
  Pemicu cuaca     : hujan teramati 7 hari (JAXA GSMaP), hujan prakiraan 7 hari
                     (NOAA GFS), normal hujan 1991–2020 (CHIRPS), kelembapan tanah
                     (ERA5-Land)
  Eksposur         : penduduk (WorldPop 2020) dan area terbangun (WorldCover)
  Zona banjir      : dari elevasi, kemiringan, dan jarak ke laut (ETOPO1)

Keluaran: out_cells/cells_h0.geojson ... cells_h7.geojson + cells_meta.json
(workflow mendorongnya ke branch `data-cells` tanpa riwayat, supaya repo tidak membengkak).

Bobot dan ambang di CFG adalah NILAI AWAL dan perlu dikalibrasi dengan kejadian banjir.
"""

import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ee
import shapely
from shapely.geometry import box, mapping, shape
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from awas_gfs72 import init_ee, p_at, accum, detect_accum_mode, log  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BATAS = ROOT / "data" / "static" / "batas_kabkota_kalsel.geojson"
OUT = ROOT / "out_cells"
WITA = timezone(timedelta(hours=8))
MAX_DAY = 7

CFG = {
    "CELL_DEG": 0.05,
    "MIN_CELL_FRAC": 0.02,     # buang serpihan sel < 2% luas sel penuh
    # Zona banjir
    "HULU_ELEV_M": 100,        # elevasi rata-rata sel > nilai ini → hulu
    "HULU_SLOPE_DEG": 8,       # atau kemiringan rata-rata > nilai ini → hulu
    "PESISIR_DIST_M": 10000,   # jarak ke laut < nilai ini ...
    "PESISIR_ELEV_M": 15,      # ... dan elevasi < nilai ini → pesisir
    # Bobot kerentanan lahan (jumlah 1)
    "W_HAND": 0.30, "W_SLOPE": 0.15, "W_UPA": 0.15, "W_RUNOFF": 0.25, "W_LOSS": 0.15,
    # Bobot pemicu cuaca (jumlah 1)
    "W_RAIN3": 0.40, "W_ANOM": 0.30, "W_WET": 0.30,
    "RAIN3_FULL_MM": 200,      # hujan 3 hari yang dianggap skor 100
    "RAIN7_FULL_MM": 300,
    # Skor bahaya disamakan dengan ambang status AWAS (awas_gfs72.py):
    # hujan harian 50/100/150 mm atau 3 hari 100/150/200 mm → skor 30/60/80
    # (WASPADA/SIAGA/AWAS); 1,5× ambang AWAS → 100. Tanah jenuh (hujan teramati
    # 3 hari ≥100 mm) menaikkan satu tingkat, seperti aturan status kabupaten.
    "T_DAILY": (50, 100, 150),
    "T_3HARI": (100, 150, 200),
    "SKOR_TINGKAT": (30, 60, 80),
    "T_JENUH_MM": 100,
    "BOBOT_LAHAN": 0.2,        # kerentanan lahan menggeser skor ±10 (vuln 0…100)
    "LOSS_FULL_FRAC": 0.20,    # 20% luas sel hilang tutupan pohon dalam 3 tahun → skor 100
    "POP_FULL_PER_KM2": 3000,
    "BUILT_FULL_FRAC": 0.25,
}

COVER = {  # ESA WorldCover v200: kelas → (nama tampilan, skor limpasan)
    10: ("Pohon/hutan", 20), 20: ("Semak", 40), 30: ("Rumput", 50),
    40: ("Lahan pertanian/sawah", 55), 50: ("Terbangun", 90), 60: ("Lahan terbuka", 75),
    70: ("Lahan terbuka", 75), 80: ("Air", 0), 90: ("Lahan basah/rawa", 60),
    95: ("Mangrove", 25), 100: ("Semak", 40),
}


def clamp(v, lo=0.0, hi=100.0):
    return max(lo, min(hi, v))


# ---------------------------------------------------------------------------
# 1. GRID (lokal, shapely)
# ---------------------------------------------------------------------------
def build_cells(batas_path=BATAS, name_field="NAMOBJ"):
    fc = json.loads(Path(batas_path).read_text(encoding="utf-8"))
    kab_geoms, kab_names = [], []
    for f in fc["features"]:
        kab_geoms.append(shapely.make_valid(shape(f["geometry"])))
        kab_names.append(f["properties"].get(name_field) or "")
    prov = shapely.union_all(kab_geoms)
    tree = STRtree(kab_geoms)
    minx, miny, maxx, maxy = prov.bounds
    st = CFG["CELL_DEG"]
    full = st * st
    cells = []
    x0 = math.floor(minx / st) * st
    y0 = math.floor(miny / st) * st
    nx = int(math.ceil((maxx - x0) / st))
    ny = int(math.ceil((maxy - y0) / st))
    for i in range(nx):
        for j in range(ny):
            c = box(x0 + i * st, y0 + j * st, x0 + (i + 1) * st, y0 + (j + 1) * st)
            if not prov.intersects(c):
                continue
            g = prov.intersection(c)
            if g.is_empty or g.area < CFG["MIN_CELL_FRAC"] * full:
                continue
            if g.geom_type == "GeometryCollection":
                polys = [p for p in g.geoms if p.geom_type in ("Polygon", "MultiPolygon")]
                if not polys:
                    continue
                g = shapely.union_all(polys)
            # kab = wilayah dengan irisan terluas
            best, best_a = "", 0.0
            for k in tree.query(c):
                a = kab_geoms[k].intersection(c).area
                if a > best_a:
                    best, best_a = kab_names[k], a
            cells.append({"cid": len(cells), "geom": g, "kab": best})
    log(f"Grid: {len(cells)} sel {st}° di dalam Kalsel")
    return cells


# ---------------------------------------------------------------------------
# 2. EARTH ENGINE
# ---------------------------------------------------------------------------
def ee_cells(cells):
    feats = []
    for c in cells:
        g = c["geom"].simplify(0.0005, preserve_topology=True)
        feats.append(ee.Feature(ee.Geometry(mapping(g), None, False), {"cid": c["cid"]}))
    return ee.FeatureCollection(feats)


def reduce_props(img, fc, reducer, scale, tile=True):
    out = img.reduceRegions(collection=fc, reducer=reducer, scale=scale, tileScale=4 if tile else 1)
    out = out.map(lambda f: ee.Feature(None, f.toDictionary()))
    return {int(f["properties"]["cid"]): f["properties"] for f in out.getInfo()["features"]}


def latest_run_168():
    now = ee.Date(int(time.time() * 1000))
    gfs = ee.ImageCollection("NOAA/GFS0P25").filterDate(now.advance(-2, "day"), now.advance(1, "day"))
    creation = gfs.filter(ee.Filter.eq("forecast_hours", 168)).aggregate_max("creation_time").getInfo()
    if creation is None:
        raise RuntimeError("Tidak ada run GFS yang lengkap sampai jam ke-168")
    run = (gfs.filter(ee.Filter.eq("creation_time", creation))
              .filter(ee.Filter.lte("forecast_hours", 168)).select("total_precipitation_surface"))
    hours = sorted(run.aggregate_array("forecast_hours").getInfo())
    return int(creation), run, hours


def gsmap_daily(now):
    for cid in ("JAXA/GPM_L3/GSMaP/v8/operational", "JAXA/GPM_L3/GSMaP/v7/operational"):
        col = ee.ImageCollection(cid).filterDate(now.advance(-7, "day"), now).select("hourlyPrecipRate")
        try:
            if col.size().getInfo() > 0:
                imgs = [col.filterDate(now.advance(-k, "day"), now.advance(-(k - 1), "day")).sum()
                        .rename(f"O{k}") for k in range(1, 8)]
                native = ee.Image(col.first()).projection()
                return ee.Image.cat(imgs).setDefaultProjection(native), cid
        except ee.EEException as e:
            log(f"Lewati {cid}: {e}")
    raise RuntimeError("GSMaP tidak tersedia")


def chirps_normal(run_date):
    """Rata-rata dan simpangan baku hujan harian CHIRPS 1991–2020, jendela ±15 hari."""
    doy = run_date.timetuple().tm_yday
    a, b = doy - 15, doy + 15
    col = ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY").filterDate("1991-01-01", "2021-01-01")
    if a < 1:
        f = ee.Filter.Or(ee.Filter.calendarRange(a + 365, 366, "day_of_year"),
                         ee.Filter.calendarRange(1, b, "day_of_year"))
    elif b > 365:
        f = ee.Filter.Or(ee.Filter.calendarRange(a, 366, "day_of_year"),
                         ee.Filter.calendarRange(1, b - 365, "day_of_year"))
    else:
        f = ee.Filter.calendarRange(a, b, "day_of_year")
    col = col.filter(f).select("precipitation")
    native = ee.Image(col.first()).projection()
    return (col.mean().rename("mu").addBands(col.reduce(ee.Reducer.stdDev()).rename("sd"))
            .setDefaultProjection(native))


def hansen_loss():
    for cid, last in (("UMD/hansen/global_forest_change_2024_v1_12", 24),
                      ("UMD/hansen/global_forest_change_2023_v1_11", 23)):
        try:
            img = ee.Image(cid)
            img.bandNames().getInfo()
            ly = img.select("lossyear")
            log(f"Bukaan lahan: {cid} (tahun 20{last - 2}–20{last})")
            return ly.gte(last - 2).And(ly.lte(last)).unmask(0).rename("loss"), cid
        except ee.EEException as e:
            log(f"Lewati {cid}: {e}")
    raise RuntimeError("Hansen GFC tidak tersedia")


def latest_soil_moisture(now):
    col = (ee.ImageCollection("ECMWF/ERA5_LAND/DAILY_AGGR")
           .filterDate(now.advance(-30, "day"), now).select("volumetric_soil_water_layer_1")
           .sort("system:time_start", False))
    img = ee.Image(col.first())
    t = img.date().format("YYYY-MM-dd").getInfo()
    return img.rename("sm"), t


def compute_raw(cells):
    fc = ee_cells(cells)
    now = ee.Date(int(time.time() * 1000))

    # --- Medan: MERIT Hydro + jarak ke laut ---
    merit = ee.Image("MERIT/Hydro/v1_0_1")
    elv = merit.select("elv")
    slope = ee.Terrain.slope(elv).rename("slope")
    ocean = ee.Image("NOAA/NGDC/ETOPO1").select("bedrock").lt(0)
    dist = (ocean.selfMask().reproject("EPSG:4326", None, 1000)
            .distance(ee.Kernel.euclidean(30000, "meters")).unmask(30000).rename("dist"))
    terrain = ee.Image.cat(merit.select("hnd").rename("hand"), slope, elv.rename("elv"), dist)
    log("EE: statistik medan...")
    t1 = reduce_props(terrain, fc, ee.Reducer.mean(), 250)
    upa = reduce_props(merit.select("upa").rename("upa"), fc, ee.Reducer.max(), 250)

    # --- Lahan dan eksposur ---
    wc = ee.ImageCollection("ESA/WorldCover/v200").first().select("Map")
    classes = list(COVER.keys())
    runoff = wc.remap(classes, [COVER[k][1] for k in classes]).rename("runoff")
    built = wc.eq(50).rename("built")
    loss, loss_src = hansen_loss()
    pop = (ee.ImageCollection("WorldPop/GP/100m/pop").filter(ee.Filter.eq("country", "IDN"))
           .filter(ee.Filter.eq("year", 2020)).mosaic().select("population").unmask(0).rename("pop"))
    land = ee.Image.cat(runoff, built, loss, pop)
    log("EE: statistik lahan dan eksposur...")
    t2 = reduce_props(land, fc, ee.Reducer.mean(), 100)
    cover = reduce_props(wc.rename("cover"), fc, ee.Reducer.mode(), 100)

    # --- Cuaca ---
    creation_ms, run_raw, hours = latest_run_168()
    run_utc = datetime.fromtimestamp(creation_ms / 1000, tz=timezone.utc)
    mode = detect_accum_mode(run_raw, hours)
    # Citra hasil sum()/subtract() punya proyeksi bawaan 1°; tanpa setDefaultProjection,
    # resample("bilinear") menghaluskan hujan ke grid ±100 km dan puncak lokal hilang.
    gfs_proj = p_at(run_raw, 24 if 24 in hours else hours[-1]).projection()  # jam 0 tanpa band hujan
    fdays = [accum(run_raw, mode, 24 * (j - 1), 24 * j).rename(f"F{j}").setDefaultProjection(gfs_proj)
             for j in range(1, 8)]
    obs, obs_src = gsmap_daily(now)
    clim = chirps_normal(run_utc)
    sm, sm_date = latest_soil_moisture(now)
    weather = ee.Image.cat([b.resample("bilinear") for b in [obs] + fdays + [clim, sm]])
    log("EE: statistik cuaca...")
    t3 = reduce_props(weather, fc, ee.Reducer.mean(), 5000, tile=False)

    raw = {}
    for c in cells:
        k = c["cid"]
        r = {}
        for src in (t1, t2, t3):
            r.update({kk: vv for kk, vv in src.get(k, {}).items() if kk != "cid"})
        r["upa"] = upa.get(k, {}).get("upa")
        r["cover"] = cover.get(k, {}).get("cover")
        raw[k] = r
    meta = {
        "run_gfs_utc": run_utc.strftime("%Y-%m-%d %H:%M"),
        "run_gfs_wita": run_utc.astimezone(WITA).strftime("%Y-%m-%d %H:%M"),
        "accum_mode": mode,
        "sumber": {
            "medan": "MERIT Hydro v1.0.1, ETOPO1",
            "tutupan": "ESA WorldCover v200",
            "bukaan_lahan": loss_src,
            "penduduk": "WorldPop 2020 (100 m)",
            "hujan_teramati": obs_src,
            "hujan_prakiraan": "NOAA GFS 0.25° (NOAA/GFS0P25)",
            "normal_hujan": "CHIRPS daily 1991–2020, jendela ±15 hari",
            "kelembapan_tanah": f"ERA5-Land daily ({sm_date})",
        },
    }
    return raw, meta


# ---------------------------------------------------------------------------
# 3. SKOR DAN INDEKS (lokal, murni Python — bisa diuji tanpa EE)
# ---------------------------------------------------------------------------
def num(v, default=0.0):
    try:
        return float(v) if v is not None else default
    except (TypeError, ValueError):
        return default


def rain_window(r, d, span):
    """Jumlah hujan harian hari d-span+1..d; hari ≤0 = teramati (O), ≥1 = prakiraan (F)."""
    tot = 0.0
    for i in range(d - span + 1, d + 1):
        tot += num(r.get(f"O{1 - i}")) if i <= 0 else num(r.get(f"F{i}"))
    return tot


def static_props(r):
    hand = num(r.get("hand"), 30)
    slope = num(r.get("slope"))
    elv = num(r.get("elv"))
    dist = num(r.get("dist"), 30000)
    upa_log = clamp(math.log10(max(num(r.get("upa"), 1), 1)), 0, 3)
    runoff = num(r.get("runoff"), 40)
    loss_frac = num(r.get("loss"))
    loss = clamp(loss_frac / CFG["LOSS_FULL_FRAC"] * 100)
    dens = num(r.get("pop")) * 100.0  # orang per piksel 100 m → per km²
    pop_s = clamp(100 * math.log10(1 + dens) / math.log10(1 + CFG["POP_FULL_PER_KM2"]))
    built_s = clamp(num(r.get("built")) / CFG["BUILT_FULL_FRAC"] * 100)
    expo = 0.6 * pop_s + 0.4 * built_s

    s_hand = 100 * (1 - min(hand, 30) / 30)
    s_slope = 100 * (1 - min(slope, 15) / 15)
    s_upa = upa_log / 3 * 100
    vuln = (CFG["W_HAND"] * s_hand + CFG["W_SLOPE"] * s_slope + CFG["W_UPA"] * s_upa
            + CFG["W_RUNOFF"] * runoff + CFG["W_LOSS"] * loss)

    if elv > CFG["HULU_ELEV_M"] or slope > CFG["HULU_SLOPE_DEG"]:
        zone = "hulu"
    elif dist < CFG["PESISIR_DIST_M"] and elv < CFG["PESISIR_ELEV_M"]:
        zone = "pesisir"
    else:
        zone = "dataran"

    cov = r.get("cover")
    cover = COVER.get(int(cov), ("", 0))[0] if cov is not None else ""
    return {
        "vuln": round(vuln), "zone": zone, "expo": round(expo),
        "hand": round(hand, 1), "slope": round(slope, 1), "upa": round(upa_log, 1),
        "cover": cover, "runoff": round(runoff), "loss": round(loss),
        "_sm": num(r.get("sm"), 0.3), "_mu": num(r.get("mu")), "_sd": num(r.get("sd")),
    }


def skor_hujan(x, ambang):
    """0→0, ambang ke-1/2/3 → 30/60/80, 1,5× ambang ke-3 → 100 (linear di antaranya)."""
    xs = (0.0,) + tuple(float(a) for a in ambang) + (1.5 * ambang[-1],)
    ys = (0.0,) + tuple(float(v) for v in CFG["SKOR_TINGKAT"]) + (100.0,)
    if x <= 0:
        return 0.0
    for i in range(1, len(xs)):
        if x <= xs[i]:
            return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1])
    return 100.0


def naik_tingkat(skor):
    """Geser skor satu tingkat status ke atas (aturan tanah jenuh)."""
    t = (0.0,) + tuple(float(v) for v in CFG["SKOR_TINGKAT"]) + (100.0,)
    for i in range(1, len(t)):
        if skor < t[i]:
            frac = (skor - t[i - 1]) / (t[i] - t[i - 1])
            j = min(i + 1, len(t) - 1)
            return t[i] + frac * (t[j] - t[i]) if j > i else 100.0
    return 100.0


def day_props(r, st, d):
    rain3 = rain_window(r, d, 3)
    rain7 = rain_window(r, d, 7)
    mu3 = 3 * st["_mu"]
    sd3 = max(st["_sd"] * math.sqrt(3), 1.0)   # pendekatan: hari dianggap independen
    anom = clamp((rain3 - mu3) / sd3, -1, 6)
    sm_s = clamp((st["_sm"] - 0.15) / (0.45 - 0.15) * 100)
    wet = 0.5 * sm_s + 0.5 * clamp(rain7 / CFG["RAIN7_FULL_MM"] * 100)
    trig = (CFG["W_RAIN3"] * clamp(rain3 / CFG["RAIN3_FULL_MM"] * 100)
            + CFG["W_ANOM"] * clamp((anom + 1) / 5 * 100)
            + CFG["W_WET"] * wet)
    # --- skor bahaya berbasis ambang AWAS ---
    harian = num(r.get(f"O{1 - d}")) if d <= 0 else num(r.get(f"F{d}"))
    s_hujan = max(skor_hujan(harian, CFG["T_DAILY"]), skor_hujan(rain3, CFG["T_3HARI"]))
    ante = rain_window(r, min(d, 1) - 1, 3)            # hujan teramati 3 hari sebelum hari d
    jenuh = ante >= CFG["T_JENUH_MM"]
    if jenuh and s_hujan >= CFG["SKOR_TINGKAT"][0]:
        s_hujan = naik_tingkat(s_hujan)
    hazard = clamp(s_hujan + CFG["BOBOT_LAHAN"] * (st["vuln"] - 50))
    risk = clamp(hazard * (0.75 + 0.5 * st["expo"] / 100))
    return {"rain1": round(harian), "rain3": round(rain3), "rain7": round(rain7), "anom": round(anom, 1),
            "wet": round(wet), "jenuh": int(jenuh), "trig": round(trig),
            "hazard": round(hazard), "risk": round(risk)}


def round_geom(g, nd=4):
    return shapely.set_precision(g, 10 ** -nd)


def write_outputs(cells, raw, meta, out_dir=OUT):
    out_dir.mkdir(parents=True, exist_ok=True)
    statics = {c["cid"]: static_props(raw.get(c["cid"], {})) for c in cells}
    geoms = {c["cid"]: mapping(round_geom(c["geom"])) for c in cells}
    now_wita = datetime.now(WITA)
    meta = dict(meta, dibuat_wita=now_wita.strftime("%d %b %Y %H:%M") + " WITA",
                jumlah_sel=len(cells), ukuran_sel_derajat=CFG["CELL_DEG"], bobot_ambang=CFG,
                catatan="Bobot dan ambang adalah nilai awal, belum dikalibrasi.")
    for d in range(MAX_DAY + 1):
        feats = []
        for c in cells:
            st = statics[c["cid"]]
            props = {k: v for k, v in st.items() if not k.startswith("_")}
            props.update(day_props(raw.get(c["cid"], {}), st, d))
            props["kab"] = c["kab"]
            feats.append({"type": "Feature", "properties": props, "geometry": geoms[c["cid"]]})
        fc = {"type": "FeatureCollection", "awas": dict(meta, hari=d), "features": feats}
        (out_dir / f"cells_h{d}.geojson").write_text(
            json.dumps(fc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out_dir / "cells_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                             encoding="utf-8")
    zones = {}
    for s in statics.values():
        zones[s["zone"]] = zones.get(s["zone"], 0) + 1
    log(f"Tersimpan {MAX_DAY + 1} file sel di {out_dir} | zona: {zones}")


def main():
    init_ee()
    cells = build_cells(name_field=os.environ.get("NAME_FIELD") or "NAMOBJ")
    raw, meta = compute_raw(cells)
    write_outputs(cells, raw, meta)
    return 0


if __name__ == "__main__":
    sys.exit(main())
