# Model peluang banjir harian AWAS Kalsel: hasil eksperimen pertama

Penulis melatih tiga model machine learning untuk menduga peluang banjir per kabupaten/kota per hari, lalu membandingkannya dengan aturan ambang AWAS yang dipakai sekarang. Model dilatih dengan data 2018–2023 dan diuji pada 2024–2026, yaitu periode yang tidak pernah dilihat model saat dilatih.

## Ringkasan

- Dengan jumlah banjir tertangkap yang hampir sama, **regresi logistik mengurangi peringatan palsu dari 339 menjadi 242 rangkaian (−29%)**. Pada periode uji, POD-nya 0,48 (aturan 0,52), FAR 0,90 (aturan 0,92), dan CSI 0,088 (aturan 0,071).
- Pada ambang yang lebih rendah, yaitu dengan FAR setara aturan, model menangkap **41 dari 54 episode banjir** (POD 0,76), sedangkan aturan sekarang 28 episode. Imbalannya, peringatan palsu menjadi 446 rangkaian.
- **Ketiga model hampir setara** (ROC-AUC uji 0,84). Model sederhana (logistik) sudah cukup, sehingga penjelasannya ke BPBD tetap mudah.
- **Hujan 9 hari** adalah petunjuk terkuat, lebih kuat daripada hujan 3 hari yang dipakai aturan sekarang. Hujan di kabupaten tetangga ikut membantu, tetapi pengaruhnya kecil.
- Peluang yang dihasilkan **belum terkalibrasi baik** di periode uji, karena nilainya kira-kira 2× terlalu tinggi. Angka "peluang %" belum layak ditampilkan ke publik.

## Data dan cara

- **Unit:** satu kabupaten/kota per hari, 12 kab/kota (Kab. Banjar tidak ada di DIBI; hujannya tetap dipakai sebagai hujan tetangga), 39.396 baris.
- **Label:** ada catatan banjir DIBI yang berdampak (bukan rob) pada hari t atau t+1. Jumlahnya 563 hari banjir (1,4%).
- **Fitur (23):** hujan GSMaP harian maksimum, total 3, 9 dan 15 hari, hujan anteseden, persen luas di atas ambang AWAS, hujan 3 dan 9 hari di kab/kota tetangga, musim (sin/cos bulan), serta ciri lahan per kab/kota (median HAND dan lereng, rata-rata kerentanan dan eksposur, porsi zona hulu).
- **Model:** regresi logistik, HistGradientBoosting dan random forest (scikit-learn), dengan bobot kelas seimbang.
- **Pemilihan ambang:** dari prediksi luar-lipatan per tahun di periode latih. Dipilih ambang dengan FAR terendah yang POD-nya minimal sama dengan aturan sekarang.
- **Penilaian episode:** memakai fungsi `score()` yang sama dengan `scripts/awas_kalibrasi.py`. Episode tertangkap bila ada alarm dari H−1 sampai H+1. Peringatan palsu adalah rangkaian alarm yang tidak berada dalam ±3 hari dari episode mana pun.

## Hasil uji 2024–2026 (54 episode banjir)

| Pendekatan | Tertangkap | POD | FAR | CSI | Rangkaian peringatan palsu |
|---|---|---|---|---|---|
| Aturan AWAS sekarang | 28 | 0.519 | 0.924 | 0.071 | 339 |
| Regresi logistik, ambang POD≈aturan | 26 | 0.481 | 0.903 | 0.088 | 242 |
| Random forest, ambang POD≈aturan | 24 | 0.444 | 0.909 | 0.082 | 240 |
| Gradient boosting, ambang POD≈aturan | 22 | 0.407 | 0.912 | 0.078 | 228 |
| Regresi logistik, ambang FAR≈aturan | 41 | 0.759 | 0.916 | 0.082 | 446 |

Pada tingkat harian, ROC-AUC uji 0,843 (logistik), 0,838 (gradient boosting) dan 0,836 (random forest). Pada laju alarm palsu harian yang sama dengan aturan (9,0%), logistik menangkap 46% hari banjir, sedangkan aturan 35%.

`hasil_uji_2024_2026.csv`

![Kinerja model](kinerja_model_banjir.png)

(a) Kurva ROC dan (b) presisi–tangkapan pada periode uji; titik merah adalah aturan AWAS sekarang. (c) Kalibrasi peluang logistik: titik di bawah garis berarti peluang terlalu tinggi. (d) Sepuluh fitur terpenting random forest.

![Kasus](kasus_peluang_banjir.png)

Contoh garis waktu. Hulu Sungai Tengah Jan 2021 (peluang maks 13,9%) dan Tanah Laut Jan 2025 (7,1%) melewati ambang 6,7% pada hari banjir. Banjir Hulu Sungai Utara Feb–Apr 2023 terlewat (maks 5,8%), karena hujan setempat rendah; dugaan penulis, banjir ini air kiriman dari hulu.

## Pemeriksaan

- Tidak ada tanggal yang sama di data latih dan uji.
- Dengan hujan CHIRPS sebagai pembanding (regresi logistik), ROC-AUC uji 0,850, hampir sama dengan GSMaP. Karena itu GSMaP, yang sudah dipakai sistem harian, tetap dipilih.
- `model_banjir.py` dijalankan ulang dari awal sebagai proses terpisah dan memberi angka yang sama dengan tabel di atas.

## Keterbatasan

- **Hanya 54 episode uji**, sehingga satu episode saja sudah mengubah POD hampir 2 poin persen. Hasil ini menjanjikan, tetapi belum pasti.
- **DIBI tidak mencatat semua banjir.** Jumlah catatan 2024–2026 juga lebih sedikit daripada 2020–2022, dan inilah salah satu sebab peluang terlalu tinggi di periode uji.
- **Fitur memakai hujan teramati.** Dalam operasi, hujan 3 hari ke depan berasal dari ramalan GFS yang kurang akurat, sehingga kinerja nyata akan lebih rendah. Arsip ramalan GFS lama belum tersedia untuk menguji hal ini.
- **Ciri lahan diambil dari satu snapshot sel indeks**, dan nilainya tetap per kab/kota. Untuk 12 wilayah, fitur ini praktis berperan sebagai penanda wilayah.
- **Banjir kiriman (HSU, Barito Kuala) masih sulit ditangkap.** Fitur hujan hulu perlu diperbaiki, misalnya hujan di daerah tangkapan sungai, bukan sekadar kab/kota tetangga.

## Langkah berikutnya yang disarankan

1. Ganti fitur "tetangga" dengan hujan daerah tangkapan hulu (HydroBASINS) untuk HSU, Barito Kuala dan Banjarmasin.
2. Jalankan model berdampingan dengan aturan sekarang selama musim hujan 2026/2027, sebagai info eksperimental, sebelum dipakai menggantikan aturan.
3. Kalibrasi ulang peluang tiap tahun ketika data DIBI baru masuk.

## Tambahan 30 Des 2026: hujan daerah tangkapan hulu

Penulis menambahkan hujan 3, 9 dan 15 hari di daerah tangkapan hulu luar tiap kab/kota (sub-DAS HydroBASINS level 12 yang airnya masuk dari luar wilayah; `scripts/awas_hulu_kab.py`). Hulu HSU seluas 5.804 km² (Balangan, HST, Tabalong), sedangkan Barito Kuala dan Tapin mencakup DAS Barito di Kalteng (52–55 ribu km²). Uji memakai protokol yang sama, dengan data mulai 15 Jan 2018 agar hujan 15 hari lengkap.

| Model logistik, ambang POD≈aturan | Tertangkap | POD | FAR | CSI | Peringatan palsu | ROC-AUC |
|---|---|---|---|---|---|---|
| Tanpa fitur hulu | 30 | 0.556 | 0.899 | 0.093 | 268 | 0.843 |
| Dengan fitur hulu | 32 | 0.593 | 0.899 | 0.094 | 286 | 0.844 |

`hasil_uji_fitur_hulu.csv`

Fitur hulu hampir tidak mengubah kinerja. Banjir di HSU dan Barito Kuala periode uji tetap tidak tertangkap oleh kedua versi. Dugaan penulis, banjir di sana lebih ditentukan oleh genangan rawa yang bertahan berminggu-minggu dan tinggi muka air Sungai Negara/Barito, bukan oleh hujan beberapa hari. Data muka air (pos AWLR BWS) kemungkinan lebih berguna daripada hujan hulu untuk wilayah ini. Fitur hulu tetap dipakai di model operasional eksperimental karena tidak merugikan.
