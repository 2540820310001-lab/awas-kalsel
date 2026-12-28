# Hujan tangkapan hulu vs TMA pos AWLR

Dibuat 2026-12-28 14:25 UTC. Hujan: GSMaP v8 operasional, hari WITA, sampai 2026-12-26.

## Daerah tangkapan (HydroBASINS level 12)

| Pos | Sungai/lokasi | Luas tangkapan (km²) | Sub-DAS | Cara pilih outlet |
|---|---|---|---|---|
| Lampihong | Balangan (Kab. Balangan) | 1,863 | 15 | sub-DAS yang memuat titik pos |
| Tanjung | Tabalong (Kab. Tabalong) | 2,974 | 19 | sub-DAS yang memuat titik pos |
| Tampa | Kec. Paku, Barito Timur (Kalteng) | 431 | 3 | sub-DAS yang memuat titik pos |

Periksa bentuk tangkapan di `tangkapan_awlr.geojson` (buka di geojson.io atau QGIS) sebelum memakai angka di bawah.

## Hasil

| Pos | Hari TMA | Jeda terbaik (Spearman kenaikan vs hujan) | Naik ≥ 1 m: jendela AUC terbaik | AUC | Ambang CSI terbaik | POD | FAR | CSI |
|---|---|---|---|---|---|---|---|---|
| Lampihong | 256 | jeda1_hujan1h (ρ = 0.17) | 3h | 0.87 | 20 mm | 0.59 | 0.53 | 0.36 |
| Tanjung | 84 | jeda1_hujan1h (ρ = 0.57) | 5h | 0.82 | 15 mm | 1.0 | 0.55 | 0.45 |
| Tampa | 623 | jeda1_hujan3h (ρ = 0.3) | 5h | 0.69 | 40 mm | 0.35 | 0.87 | 0.11 |

Tampa mencapai ≥ 4,4 m dalam 3 hari (sebelum pemasangan ulang 4 Nov 2026): jendela 7h, AUC 0.88, ambang 65 mm (POD 0.52, FAR 0.73, CSI 0.21; 23 hari naik dari 527).

## Catatan

- Prediktor = hujan k hari yang berakhir H+3, jadi mengandaikan prakiraan 72 jam sempurna; skor nyata dengan GFS akan lebih rendah.
- Kenaikan dihitung di dalam segmen yang sama saja (segmen baru setelah celah > 60 hari atau pemasangan ulang), karena datum bisa berubah.
- AUC 0,5 = tidak lebih baik dari acak; > 0,8 = pemisahan baik.
- Data TMA dari rekaman layar situs hkakal3.higertech.com; lihat sheet Keterangan di tiap file Excel.
