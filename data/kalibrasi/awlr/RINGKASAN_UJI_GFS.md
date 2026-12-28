# Uji arsip GFS 72 jam di tangkapan pos AWLR

Dibuat 2026-12-28 14:40 UTC. Run GFS 00 UTC tiap hari (08.00 WITA), mode akumulasi `bucket6h`, sampai 2026-12-26.

Prediktor GFS = GSMaP hari-hari sebelumnya + hujan GFS 72 jam. Pembanding 'sempurna' = GSMaP pada jendela yang sama.

## Bias hujan GFS 72 jam vs GSMaP 3 hari (rata-rata tangkapan)

| Pos | Hari | GFS 72 jam (mm) | GSMaP 3 hari (mm) | Spearman |
|---|---|---|---|---|
| Lampihong | 1017 | 22.2 | 13.7 | 0.68 |
| Tanjung | 1019 | 23.3 | 12.6 | 0.65 |
| Tampa | 1019 | 22.4 | 13.2 | 0.62 |

## Skor (jendela dengan AUC GFS terbaik)

| Pos | Target | Jendela | Kejadian | AUC sempurna | AUC GFS | Ambang GFS terbaik | POD | FAR | CSI |
|---|---|---|---|---|---|---|---|---|---|
| Lampihong | naik_1m | 3h | 28 | 0.91 | 0.88 | 25 mm | 0.79 | 0.65 | 0.32 |
| Lampihong | naik_0.5m | 3h | 47 | 0.89 | 0.88 | 20 mm | 0.83 | 0.51 | 0.44 |
| Tanjung | naik_1m | 3h | 24 | 0.88 | 0.63 | 15 mm | 0.83 | 0.64 | 0.33 |
| Tanjung | naik_0.5m | 3h | 29 | 0.89 | 0.63 | 10 mm | 0.93 | 0.6 | 0.39 |
| Tampa | naik_1m | 5h | 40 | 0.72 | 0.69 | 60 mm | 0.4 | 0.8 | 0.15 |
| Tampa | naik_0.5m | 5h | 100 | 0.77 | 0.73 | 15 mm | 0.95 | 0.76 | 0.24 |
| Tampa | capai_4_4m | 10h | 23 | 0.88 | 0.81 | 95 mm | 0.39 | 0.83 | 0.13 |

## Catatan

- Ambang = hujan rata-rata seluruh tangkapan dalam jendela k hari, bukan hujan per piksel.
- Ambang 'terbaik' dipilih dari data yang sama dengan skornya, jadi skor ini sedikit optimistis.
- Target adalah kenaikan muka air sungai, belum tentu banjir.
