#!/usr/bin/env python3
"""
AWAS Kalsel - Indeks peluang banjir ML (EKSPERIMENTAL, berdampingan dengan status AWAS).

Model regresi logistik per kab/kota per hari, dilatih dari hujan GSMaP teramati dan catatan
banjir DIBI (lihat riset/ml-peluang-banjir/). Label: banjir berdampak pada hari t atau t+1.
Indeks ini TIDAK mengubah status AWAS, peta, atau pesan Telegram.

Mode:
  python scripts/awas_peluang_ml.py --latih     latih ulang, tulis data/ml/model_logistik.json
  python scripts/awas_peluang_ml.py             perbarui hujan (GEE, bila ada kunci), hitung indeks,
                                                tulis data/ml/peluang_ml.json
Env (mode harian): GEE_SERVICE_ACCOUNT_KEY, GEE_PROJECT, NO_GEE=1 untuk lewati pembaruan hujan.
"""
import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
KAL = DATA / "kalibrasi"
HULU_CSV = KAL / "hulu" / "hujan_hulu_kab_gsmap.csv"
CIRI = ROOT / "riset" / "ml-peluang-banjir" / "ciri_lahan_kab.csv"
MODEL = DATA / "ml" / "model_logistik.json"
OUT = DATA / "ml" / "peluang_ml.json"
sys.path.insert(0, str(ROOT / "scripts"))

DASAR = ['maxd_mean', 'maxd_p90', 'maxd_max', 's3_mean', 's3_p90', 's3_max', 'ante_mean', 'ante_p90',
         'st1_mean', 'st2_mean', 'st3_mean', 's9_mean', 's15_mean', 's9_p90',
         'tetangga_s3_p90', 'tetangga_s9_mean', 'bln_sin', 'bln_cos',
         'hand_med', 'slope_med', 'vuln_mean', 'expo_mean', 'hulu_frac']
HULU = ['hulu_s3', 'hulu_s9', 'hulu_s15']


def log(m):
    print(f"[ML] {m}", flush=True)


def fitur(dengan_hulu=True):
    from shapely.geometry import shape
    gj = json.loads((DATA / "static" / "batas_kabkota_kalsel.geojson").read_text())
    geo = {f['properties']['KODE']: shape(f['geometry']).buffer(0) for f in gj['features']}
    nama = {f['properties']['KODE']: f['properties']['NAMOBJ'] for f in gj['features']}
    tetangga = {k: [j for j in geo if j != k and geo[k].buffer(0.01).intersects(geo[j])] for k in geo}
    st = pd.read_csv(CIRI, dtype={'kode': str}).set_index('kode')
    d = pd.read_csv(KAL / "harian_kab_gsmap.csv", dtype={'kode': str})
    d['tanggal'] = pd.to_datetime(d.tanggal)
    full = []
    for k, gk in d.groupby('kode'):
        gk = gk.set_index('tanggal').reindex(pd.date_range(gk.tanggal.min(), gk.tanggal.max()))
        gk['kode'] = k
        full.append(gk)
    d = pd.concat(full).rename_axis('tanggal').reset_index().sort_values(['kode', 'tanggal'])
    g = d.groupby('kode', group_keys=False)
    sh = lambda c, n: g[c].shift(n)  # noqa: E731
    d['s9_mean'] = d.s3_mean + sh('s3_mean', 3) + sh('s3_mean', 6)
    d['s15_mean'] = d.s9_mean + sh('s3_mean', 9) + sh('s3_mean', 12)
    d['s9_p90'] = d.s3_p90 + sh('s3_p90', 3) + sh('s3_p90', 6)
    d['bln_sin'] = np.sin(2 * np.pi * d.tanggal.dt.month / 12)
    d['bln_cos'] = np.cos(2 * np.pi * d.tanggal.dt.month / 12)
    p3 = d.pivot(index='tanggal', columns='kode', values='s3_p90')
    p9 = d.pivot(index='tanggal', columns='kode', values='s9_mean')
    for nm_, piv in (('tetangga_s3_p90', p3), ('tetangga_s9_mean', p9)):
        nb = (pd.DataFrame({k: piv[tetangga[k]].max(axis=1) for k in piv.columns}).stack()
              .rename(nm_).reset_index().rename(columns={'level_1': 'kode'}))
        d = d.merge(nb, on=['tanggal', 'kode'], how='left')
    if dengan_hulu and HULU_CSV.exists():
        h = pd.read_csv(HULU_CSV, dtype={'kode': str})
        h['tanggal'] = pd.to_datetime(h.tanggal)
        hp = h.pivot(index='tanggal', columns='kode', values='hulu_mm').sort_index()
        hp = hp.reindex(pd.date_range(hp.index.min(), hp.index.max()))
        roll = {n: hp.rolling(n, min_periods=n).sum() for n in (3, 9, 15)}
        for n, r in roll.items():
            hh = (r.rename_axis(index='tanggal', columns='kode').reset_index()
                  .melt(id_vars='tanggal', var_name='kode', value_name=f'hulu_s{n}'))
            d = d.merge(hh, on=['tanggal', 'kode'], how='left')
        # kab/kota tanpa hulu luar: pakai hujan wilayahnya sendiri (tidak ada air kiriman tambahan)
        tanpa = set(d.kode) - set(h.kode)
        m = d.kode.isin(tanpa)
        d.loc[m, 'hulu_s3'] = d.loc[m, 's3_mean']
        d.loc[m, 'hulu_s9'] = d.loc[m, 's9_mean']
        d.loc[m, 'hulu_s15'] = d.loc[m, 's15_mean']
    d = d.merge(st, left_on='kode', right_index=True, how='left')
    d['wilayah'] = d.kode.map(nama)
    d['th'] = d.tanggal.dt.year
    return d.reset_index(drop=True)


def label(d):
    ev = pd.read_csv(KAL / "kejadian_banjir_dibi.csv", dtype={'kode': str})
    ev = ev[(ev.jenis != 'Banjir Rob') & (ev.kode != '63.03')]
    ev = ev[ev[['jiwa', 'rumah_terendam', 'rusak', 'meninggal']].astype(float).sum(axis=1) > 0]
    ada = set(zip(ev.kode, pd.to_datetime(ev.tanggal)))
    d = d[d.kode != '63.03'].copy()
    d['y'] = [int((k, t) in ada or (k, t + pd.Timedelta(days=1)) in ada) for k, t in zip(d.kode, d.tanggal)]
    return d


def model_logistik():
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    return make_pipeline(SimpleImputer(strategy='median'), StandardScaler(),
                         LogisticRegression(C=0.5, class_weight='balanced', max_iter=2000))


def skor_episode(K, Dx, alarm, d0, d1):
    tab = defaultdict(dict)
    for k, t, v in zip(Dx.kode, Dx.tanggal.dt.date, alarm):
        tab[k][t] = {'a': int(v)}
    return K.score(tab, K.load_episodes(d0, d1), lambda r: r['a'], 1)[0]


def latih():
    import awas_kalibrasi as K
    D = label(fitur())
    FIT = DASAR + [c for c in HULU if c in D.columns]
    D = D[D.tanggal >= '2018-01-15']
    d0, d1 = D.tanggal.min().date(), D.tanggal.max().date()
    atur = (D[['st1_mean', 'st2_mean', 'st3_mean']].fillna(0).max(axis=1) >= 0.10).values
    sA = skor_episode(K, D, atur, d0, d1)
    oof = np.zeros(len(D))
    for th in sorted(D.th.unique()):
        m = (D.th == th).values
        oof[m] = model_logistik().fit(D.loc[~m, FIT], D.y[~m]).predict_proba(D.loc[m, FIT])[:, 1]
    ambang = {}
    for thr in np.unique(np.quantile(oof, np.linspace(0.80, 0.995, 60))):
        s = skor_episode(K, D, oof >= thr, d0, d1)
        if s['POD'] >= sA['POD'] and ('tinggi' not in ambang or s['FAR'] < ambang['tinggi'][1]['FAR']):
            ambang['tinggi'] = (float(thr), s)
        if s['FAR'] <= sA['FAR'] and ('sedang' not in ambang or s['POD'] > ambang['sedang'][1]['POD']):
            ambang['sedang'] = (float(thr), s)
    mod = model_logistik().fit(D[FIT], D.y)
    imp, sc, lr = mod.steps[0][1], mod.steps[1][1], mod.steps[2][1]
    ringkas = lambda s: {k: (round(float(s[k]), 3) if isinstance(s[k], float) else s[k])  # noqa: E731
                         for k in ('POD', 'FAR', 'CSI', 'tertangkap', 'episode', 'peringatan_palsu') if k in s}
    out = {
        "dibuat_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "jenis": "regresi logistik (scikit-learn), bobot kelas seimbang, C=0.5",
        "data_latih": f"{d0} s/d {d1}, {len(D)} baris kab/kota-hari, {int(D.y.sum())} hari banjir DIBI",
        "fitur": FIT,
        "median_isi": [float(x) for x in imp.statistics_],
        "skala_rerata": [float(x) for x in sc.mean_], "skala_sd": [float(x) for x in sc.scale_],
        "koef": [float(x) for x in lr.coef_[0]], "intersep": float(lr.intercept_[0]),
        "ambang": {k: v[0] for k, v in ambang.items()},
        "skor_oof_per_tahun": {"aturan_awas": ringkas(sA), **{k: ringkas(v[1]) for k, v in ambang.items()}},
        "catatan": "Ambang 'tinggi' = POD setara aturan AWAS dengan alarm palsu paling sedikit; 'sedang' = FAR "
                   "setara aturan AWAS dengan tangkapan terbanyak. Skor dari validasi silang per tahun.",
    }
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    MODEL.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    log(f"Model tersimpan: {len(FIT)} fitur; aturan POD {sA['POD']:.3f} FAR {sA['FAR']:.3f}; "
        + "; ".join(f"{k}: ambang {v[0]:.3f} POD {v[1]['POD']:.3f} FAR {v[1]['FAR']:.3f} palsu {v[1]['peringatan_palsu']}"
                    for k, v in ambang.items()))


def perbarui_hujan():
    if os.environ.get("NO_GEE") == "1" or not os.environ.get("GEE_SERVICE_ACCOUNT_KEY"):
        log("Pembaruan hujan GEE dilewati")
        return
    kemarin = (datetime.now(timezone.utc) + timedelta(hours=8)).date() - timedelta(days=1)
    # mulai dari 3 hari sebelum data terakhir: permintaan kecil, hari yang belum lengkap ikut diperbarui
    akhir = pd.read_csv(KAL / "harian_kab_gsmap.csv", usecols=["tanggal"]).tanggal.max()
    mulai = min(datetime.strptime(akhir, "%Y-%m-%d").date() - timedelta(days=3), kemarin)
    try:
        import awas_kalibrasi as K
        K.build_daily_table("gsmap", mulai, kemarin)
    except Exception as e:  # noqa: BLE001  GEE sibuk: hitung dari data yang ada
        log(f"Pembaruan hujan kab/kota gagal ({str(e)[:160]}); pakai data yang ada")
    if HULU_CSV.exists():
        try:
            import awas_hulu_kab as H
            akhir_h = pd.read_csv(HULU_CSV, usecols=["tanggal"]).tanggal.max()
            os.environ["START"] = (datetime.strptime(akhir_h, "%Y-%m-%d").date() - timedelta(days=3)).isoformat()
            os.environ["END"] = kemarin.isoformat()
            H.main()
        except Exception as e:  # noqa: BLE001
            log(f"Pembaruan hujan hulu gagal ({str(e)[:160]}); pakai data yang ada")


def hitung():
    perbarui_hujan()
    M = json.loads(MODEL.read_text())
    D = fitur()
    FIT = M["fitur"]
    X = D[FIT].to_numpy(dtype=float)
    X = np.where(np.isnan(X), np.array(M["median_isi"]), X)
    z = ((X - np.array(M["skala_rerata"])) / np.array(M["skala_sd"])) @ np.array(M["koef"]) + M["intersep"]
    D["p"] = 1 / (1 + np.exp(-z))
    D["kontrib"] = list(((X - np.array(M["skala_rerata"])) / np.array(M["skala_sd"])) * np.array(M["koef"]))
    akhir = D.dropna(subset=["s3_mean"]).tanggal.max()
    if "hulu_s3" in FIT:  # tanggal terakhir yang hujan kab/kota dan hulunya sama-sama lengkap
        akhir = min(akhir, pd.to_datetime(pd.read_csv(HULU_CSV, usecols=["tanggal"]).tanggal.max()))
    D = D[D.tanggal <= akhir]
    a = M["ambang"]
    lv = lambda p: "tinggi" if p >= a["tinggi"] else ("sedang" if p >= a["sedang"] else "rendah")  # noqa: E731
    label_f = {"s9_mean": "hujan 9 hari", "s15_mean": "hujan 15 hari", "s3_mean": "hujan 3 hari",
               "s3_p90": "hujan 3 hari (bagian terbasah)", "maxd_max": "hujan harian tertinggi",
               "tetangga_s9_mean": "hujan 9 hari tetangga", "tetangga_s3_p90": "hujan 3 hari tetangga",
               "hulu_s3": "hujan 3 hari di hulu", "hulu_s9": "hujan 9 hari di hulu", "hulu_s15": "hujan 15 hari di hulu",
               "ante_mean": "hujan 3 hari sebelumnya"}
    wil = []
    for k, gk in D[D.tanggal > akhir - pd.Timedelta(days=14)].groupby("kode"):
        gk = gk.sort_values("tanggal")
        r = gk.iloc[-1]
        top = sorted([(c, v) for c, v in zip(FIT, r.kontrib) if c in label_f and v > 0], key=lambda x: -x[1])[:2]
        wil.append({
            "kode": k, "wilayah": r.wilayah, "peluang": round(float(r.p), 4), "tingkat": lv(r.p),
            "rasio_ambang": round(float(r.p / a["tinggi"]), 2),
            "pendorong": [label_f[c] for c, _ in top],
            "s9_mm": None if pd.isna(r.s9_mean) else round(float(r.s9_mean), 1),
            "hulu_s9_mm": None if "hulu_s9" not in r or pd.isna(r.hulu_s9) else round(float(r.hulu_s9), 1),
            "tanpa_validasi": k == "63.03",
            "seri": [{"t": t.strftime("%Y-%m-%d"), "p": round(float(p), 4)} for t, p in zip(gk.tanggal, gk.p)],
        })
    wil.sort(key=lambda w: -w["peluang"])
    out = {
        "dibuat_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "data_hujan_sampai": akhir.strftime("%Y-%m-%d"),
        "berlaku": "hari ini dan besok (dari hujan teramati sampai tanggal data)",
        "eksperimental": True,
        "ambang": a, "model": {k: M[k] for k in ("jenis", "data_latih", "skor_oof_per_tahun", "catatan")},
        "wilayah": wil,
    }
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    log(f"Data hujan sampai {out['data_hujan_sampai']}: " +
        ", ".join(f"{w['wilayah']} {w['tingkat']} ({w['peluang']:.3f})" for w in wil[:5]))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--latih", action="store_true")
    a = ap.parse_args()
    latih() if a.latih else hitung()
