# Eksperimen ML peluang banjir (Des 2026)

Model peluang banjir harian per kab/kota dari hujan GSMaP dan catatan banjir DIBI.
Ini **eksperimen**, belum dipakai untuk status AWAS di peta atau Telegram.

- `REPORT.md`: hasil, tabel perbandingan dengan aturan AWAS, keterbatasan
- `kinerja_model_banjir.png`, `kasus_peluang_banjir.png`: gambar laporan
- `hasil_uji_2024_2026.csv`: skor tiap model pada periode uji
- `model_banjir.py`: skrip latih dan uji yang bisa dijalankan ulang
- `ciri_lahan_kab.csv`: ciri lahan per kab/kota (median HAND, lereng, kerentanan, paparan, fraksi hulu),
  diringkas dari `cells_h0.geojson` cabang `data-cells`, 29 Des 2026

Jalankan dari akar repo (butuh pandas, scikit-learn, shapely):

    python riset/ml-peluang-banjir/model_banjir.py --repo .
