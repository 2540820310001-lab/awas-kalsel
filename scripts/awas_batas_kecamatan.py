"""Ambil batas kecamatan Kalimantan Selatan dari layanan BIG (geoservices.big.go.id).

Dijalankan di GitHub Actions (workflow awas-batas-kecamatan.yml), sekali saja.
Hasil: data/static/batas_kecamatan_kalsel.geojson  (kolom: kec, kab, kode, luas_km2)
       data/static/batas_kecamatan_kalsel.md        (ringkasan sumber dan jumlah)

Urutan sumber:
  1. BIG — layanan ArcGIS REST folder BATASWILAYAH, layer poligon kecamatan.
  2. Cadangan: GADM 4.1 level 3 (bila BIG tidak bisa diakses).
"""
import io
import math
import json
import os
import re
import sys
import time
import zipfile
from collections import defaultdict

import requests
from shapely import force_2d
from shapely.geometry import mapping, shape
from shapely.ops import unary_union

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "static", "batas_kecamatan_kalsel.geojson")
OUT_MD = os.path.join(ROOT, "data", "static", "batas_kecamatan_kalsel.md")
KAB = os.path.join(ROOT, "data", "static", "batas_kabkota_kalsel.geojson")
BIG = "https://geoservices.big.go.id/rbi/rest/services"
BBOX = "113.8,-5.8,117.2,-0.9"  # Kalsel, termasuk pulau-pulau kecil di selatan
S = requests.Session()
S.headers["User-Agent"] = "awas-kalsel/1.0 (peringatan dini banjir; github.com/2540820310001-lab/awas-kalsel)"


def log(*a):
    print("[BATAS]", *a, flush=True)


def get(url, **params):
    for i in range(3):
        try:
            r = S.get(url, params=params, timeout=120)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            log(f"  gagal ({e.__class__.__name__}: {str(e)[:120]}), coba lagi")
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"tidak bisa mengakses {url}")


def big_layers():
    """Cari layer poligon kecamatan di folder BATASWILAYAH."""
    root = get(f"{BIG}/BATASWILAYAH", f="json").json()
    svcs = root.get("services", [])
    log("Layanan BATASWILAYAH:", [s["name"] + "/" + s["type"] for s in svcs])
    cand = []
    for s in svcs:
        if "kec" not in s["name"].lower():
            continue
        url = f"{BIG}/{s['name']}/{s['type']}"
        info = get(url, f="json").json()
        for ly in info.get("layers", []):
            log(f"  {s['name']} layer {ly['id']}: {ly['name']} ({ly.get('geometryType', '?')})")
            nm = ly["name"].lower()
            if "kec" in nm and "desa" not in nm and ly.get("geometryType", "Polygon").endswith("Polygon"):
                cand.append((f"{url}/{ly['id']}", ly["name"]))
        if not cand:  # layanan berisi kecamatan+desa: ambil layer poligon pertama
            for ly in info.get("layers", []):
                if ly.get("geometryType", "").endswith("Polygon"):
                    cand.append((f"{url}/{ly['id']}", ly["name"]))
    return cand


def big_query(layer_url):
    meta = get(layer_url, f="json").json()
    fields = [f["name"] for f in meta.get("fields", [])]
    log("  kolom:", fields)
    where = "WADMPR='Kalimantan Selatan'" if "WADMPR" in fields else "1=1"
    feats, off = [], 0
    while True:
        r = get(f"{layer_url}/query", where=where, geometry=BBOX, geometryType="esriGeometryEnvelope",
                inSR=4326, spatialRel="esriSpatialRelIntersects", outFields="*", outSR=4326,
                returnGeometry="true", maxAllowableOffset=0.0003, resultOffset=off,
                resultRecordCount=200, f="geojson").json()
        if "error" in r:
            raise RuntimeError(f"query ditolak: {r['error']}")
        got = r.get("features", [])
        feats += got
        log(f"  offset {off}: +{len(got)} fitur")
        if len(got) < 200 and not r.get("exceededTransferLimit"):
            break
        off += len(got)
    return feats, fields


def pick(props, *keys):
    for k in keys:
        if props.get(k):
            return str(props[k]).strip()
    return None


def from_big():
    for url, name in big_layers():
        log(f"Mencoba layer: {name}")
        try:
            feats, fields = big_query(url)
        except RuntimeError as e:
            log("  ", e)
            continue
        rows = []
        for f in feats:
            p = f.get("properties") or {}
            if p.get("WADMPR") and "selatan" not in str(p["WADMPR"]).lower():
                continue
            kec = pick(p, "WADMKC", "NAMOBJ" if "WADMKC" not in fields else "", "KECAMATAN")
            kab = pick(p, "WADMKK", "KABKOT")
            if kec and kab and f.get("geometry"):
                rows.append((kab, kec, pick(p, "KDCPUM", "KDCBPS", "KODE") or "", f["geometry"]))
            else:
                log(f"  dilewati: kec={kec} kab={kab} kode={p.get('KDCPUM')} geometri={'ada' if f.get('geometry') else 'kosong'}")
        if len(rows) > 50:
            return rows, f"BIG geoservices — {url.replace(BIG, 'rbi/rest/services')} ({name})"
        log(f"  hanya {len(rows)} fitur Kalsel, lewati")
    raise RuntimeError("layer kecamatan BIG tidak ditemukan")


def from_gadm():
    url = "https://geodata.ucdavis.edu/gadm/gadm4.1/json/gadm41_IDN_3.json.zip"
    log("Cadangan GADM:", url)
    z = zipfile.ZipFile(io.BytesIO(get(url).content))
    g = json.loads(z.read(z.namelist()[0]))
    rows = []
    for f in g["features"]:
        p = f["properties"]
        if p.get("NAME_1", "").replace(" ", "").lower() == "kalimantanselatan":
            rows.append((p["NAME_2"], p["NAME_3"], p.get("GID_3", ""), f["geometry"]))
    return rows, "GADM 4.1 level 3 (cadangan; BIG tidak dapat diakses)"


def norm_kab(name, kab_names):
    """Samakan nama kab dengan file batas kab/kota (NAMOBJ), mis. 'Kab. Banjar' → 'Banjar'."""
    strip = lambda x: re.sub(r"^(kabupaten|kab\.?|kota)\s+", "", x.strip(), flags=re.I).lower().replace(" ", "")
    n = strip(name)
    for k in kab_names:
        if strip(k) == n:
            return k
    return name.strip()


def main():
    try:
        rows, src = from_big()
    except Exception as e:  # noqa: BLE001
        log("BIG gagal:", e)
        rows, src = from_gadm()
    kab_feats = json.load(open(KAB))["features"]
    kab_names = [f["properties"]["NAMOBJ"] for f in kab_feats]
    kab_shape = {f["properties"]["NAMOBJ"]: shape(f["geometry"]) for f in kab_feats}

    groups = defaultdict(list)
    kode = {}
    for kab, kec, kd, geom in rows:
        k = norm_kab(kab, kab_names)
        try:
            groups[(k, kec.title())].append(force_2d(shape(geom)).buffer(0))  # BIG menyimpan z = 0
        except Exception:  # noqa: BLE001
            continue
        kode.setdefault((k, kec.title()), kd)

    feats = []
    for (kab, kec), parts in sorted(groups.items()):
        g = unary_union(parts).simplify(0.0003, preserve_topology=True)
        if g.geom_type == "GeometryCollection":  # sisakan bagian poligon saja
            g = unary_union([x for x in g.geoms if x.geom_type in ("Polygon", "MultiPolygon")])
        if g.is_empty:
            continue
        if kab not in kab_shape:  # nama kab tak cocok: tentukan dari letak titik tengah
            c = g.representative_point()
            kab = next((n for n, s in kab_shape.items() if s.contains(c)), kab)
        geo = json.loads(json.dumps(mapping(g)), parse_float=lambda x: round(float(x), 5))
        luas = g.area * (111.32 ** 2) * abs(math.cos(math.radians(g.centroid.y)))
        feats.append({"type": "Feature",
                      "properties": {"kec": kec, "kab": kab, "kode": kode[(kab, kec)] if (kab, kec) in kode else "",
                                     "luas_km2": round(luas, 1)},
                      "geometry": geo})

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as fh:
        json.dump({"type": "FeatureCollection", "name": "batas_kecamatan_kalsel", "sumber": src,
                   "features": feats}, fh, separators=(",", ":"))
    per = defaultdict(int)
    for f in feats:
        per[f["properties"]["kab"]] += 1
    lines = [f"# Batas kecamatan Kalimantan Selatan", "", f"Sumber: {src}", "",
             f"Jumlah kecamatan: {len(feats)}", "", "| Kab/kota | Kecamatan |", "|---|---|"]
    lines += [f"| {k} | {n} |" for k, n in sorted(per.items())]
    open(OUT_MD, "w").write("\n".join(lines) + "\n")
    log(f"Tersimpan {len(feats)} kecamatan ({os.path.getsize(OUT) / 1e6:.2f} MB) dari {src}")
    for k, n in sorted(per.items()):
        log(f"  {k}: {n}")
    if len(feats) < 100:
        sys.exit("Jumlah kecamatan terlalu sedikit, periksa sumber")


if __name__ == "__main__":
    main()
