#!/usr/bin/env python3
"""
AWAS Kalsel - Ubin elevasi FABDEM untuk alat profil di peta web.

FABDEM V1 (Hawker dkk., 2022; hutan dan bangunan dihapus dari Copernicus GLO-30),
grid 1 arc-second (+-30 m), dipotong per blok 0,25 x 0,25 derajat (900 x 900 piksel)
yang menyentuh Kalimantan Selatan.

Tiap blok disimpan sebagai PNG RGB tanpa kompresi rugi:
    kode = R * 256 + G ;  elevasi (m) = kode / 10 - 1000 ;  kode 0 = tanpa data (laut)
Nama berkas: <bujur barat>_<lintang selatan>.png, mis. 114.75_-3.50.png
Keluaran: folder OUT (default data_dem/) berisi blok PNG dan index.json.
Lisensi FABDEM: CC BY-NC-SA 4.0 (non-komersial, berbagi serupa).
"""
import json
import math
import os
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("OUT", ROOT / "data_dem"))
BLOK, PX = 0.25, 900          # derajat, piksel per sisi (1 arc-second)


def log(m):
    print(f"[DEM] {m}", flush=True)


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


def daftar_blok():
    from shapely.geometry import box, shape
    from shapely.ops import unary_union
    gj = json.loads((ROOT / "data" / "static" / "batas_kabkota_kalsel.geojson").read_text())
    u = unary_union([shape(f["geometry"]).simplify(0.005) for f in gj["features"]]).buffer(0.03)
    x0, y0, x1, y1 = u.bounds
    out = []
    for i in range(math.floor(x0 / BLOK), math.ceil(x1 / BLOK)):
        for j in range(math.floor(y0 / BLOK), math.ceil(y1 / BLOK)):
            b = box(i * BLOK, j * BLOK, (i + 1) * BLOK, (j + 1) * BLOK)
            if b.intersects(u):
                out.append((round(i * BLOK, 2), round(j * BLOK, 2)))
    return out


def unduh(ee, img, lon0, lat0):
    """computePixels (izin komputasi biasa; tidak perlu izin thumbnails/download EE)."""
    res = 1 / 3600
    grid = {"dimensions": {"width": PX, "height": PX},
            "affineTransform": {"scaleX": res, "shearX": 0, "translateX": lon0,
                                "shearY": 0, "scaleY": -res, "translateY": lat0 + BLOK},
            "crsCode": "EPSG:4326"}
    for i in range(5):
        try:
            a = ee.data.computePixels({"expression": img.rename("z").toFloat(), "fileFormat": "NUMPY_NDARRAY", "grid": grid})
            return a["z"]
        except Exception as e:  # noqa: BLE001
            log(f"blok {lon0},{lat0}: gagal ({str(e)[:120]}); coba lagi {i + 1}/5")
            time.sleep(10 * (i + 1))
    raise RuntimeError(f"blok {lon0},{lat0} gagal diunduh")


def main():
    ee = init_ee()
    OUT.mkdir(parents=True, exist_ok=True)
    fab = ee.ImageCollection("projects/sat-io/open-datasets/FABDEM").mosaic().select(0).unmask(-1000)
    blok = daftar_blok()
    log(f"{len(blok)} blok 0,25 derajat")
    ada = []
    for k, (lon0, lat0) in enumerate(blok, 1):
        nama = f"{lon0:.2f}_{lat0:.2f}"
        f = OUT / f"{nama}.png"
        if not f.exists():
            e = unduh(ee, fab, lon0, lat0).astype("float64")
            kode = np.where(e <= -999, 0, np.clip(np.round((e + 1000) * 10), 1, 65535)).astype("uint16")
            if not (kode > 0).any():
                log(f"{nama}: laut seluruhnya, dilewati")
                continue
            rgb = np.zeros((PX, PX, 3), "uint8")
            rgb[..., 0], rgb[..., 1] = kode >> 8, kode & 255
            Image.fromarray(rgb, "RGB").save(f, optimize=True)
        ada.append(nama)
        if k % 10 == 0:
            log(f"{k}/{len(blok)} blok")
    (OUT / "index.json").write_text(json.dumps({
        "sumber": "FABDEM V1 (Hawker dkk., 2022), projects/sat-io/open-datasets/FABDEM",
        "lisensi": "CC BY-NC-SA 4.0",
        "blok_derajat": BLOK, "piksel": PX, "resolusi_derajat": 1 / 3600,
        "kode": "elevasi_m = (R*256+G)/10 - 1000; 0 = tanpa data",
        "nama": "bujurBarat_lintangSelatan, sudut kiri bawah blok",
        "blok": sorted(ada),
    }, indent=1))
    tot = sum(p.stat().st_size for p in OUT.glob("*.png"))
    log(f"Selesai: {len(ada)} blok, {tot / 1e6:.1f} MB")


if __name__ == "__main__":
    sys.exit(main())
