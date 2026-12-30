#!/usr/bin/env python3
"""AWAS Kalsel - model peluang banjir harian per kab/kota (eksperimen).

Data: data/kalibrasi/harian_kab_gsmap.csv (atau _chirps), data/kalibrasi/kejadian_banjir_dibi.csv,
      data/static/batas_kabkota_kalsel.geojson, dan ciri lahan per kab/kota (ciri_lahan_kab.csv, diringkas dari
      snapshot sel indeks cells_h0.geojson cabang data-cells, 29 Des 2026).
Label: catatan banjir DIBI berdampak (bukan rob) pada hari t atau t+1. Kab. Banjar dikeluarkan sebagai target.
Latih 2018-2023, uji 2024-2026. Penilaian episode memakai fungsi score() dari scripts/awas_kalibrasi.py.
Pemakaian:  python riset/ml-peluang-banjir/model_banjir.py --repo . [--ciri ciri_lahan_kab.csv | --cells cells_h0.geojson] [--sumber gsmap]
"""
import argparse, json, sys
from collections import defaultdict
from datetime import date
import numpy as np, pandas as pd
from shapely.geometry import shape
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

FITUR = ['maxd_mean','maxd_p90','maxd_max','s3_mean','s3_p90','s3_max','ante_mean','ante_p90','st1_mean','st2_mean','st3_mean',
         's9_mean','s15_mean','s9_p90','tetangga_s3_p90','tetangga_s9_mean','bln_sin','bln_cos',
         'hand_med','slope_med','vuln_mean','expo_mean','hulu_frac']
SEED = 42

def model_baru(nm):
    if nm == 'logistik':
        return make_pipeline(SimpleImputer(strategy='median'), StandardScaler(), LogisticRegression(C=0.5, class_weight='balanced', max_iter=2000))
    if nm == 'hgb':
        return HistGradientBoostingClassifier(learning_rate=0.05, max_iter=300, max_leaf_nodes=15, min_samples_leaf=40, l2_regularization=1.0, class_weight='balanced', random_state=SEED)
    return make_pipeline(SimpleImputer(strategy='median'), RandomForestClassifier(n_estimators=400, min_samples_leaf=20, max_features=0.4, class_weight='balanced_subsample', n_jobs=-1, random_state=SEED))

def bangun(repo, sumber, cells=None, ciri=None):
    R = repo + '/data/'
    gj = json.load(open(R + 'static/batas_kabkota_kalsel.geojson'))
    geo = {f['properties']['KODE']: shape(f['geometry']).buffer(0) for f in gj['features']}
    nama = {f['properties']['KODE']: f['properties']['NAMOBJ'] for f in gj['features']}
    tetangga = {k: [j for j in geo if j != k and geo[k].buffer(0.01).intersects(geo[j])] for k in geo}
    if cells is None:
        st = pd.read_csv(ciri, dtype={'kode': str}).set_index('kode')
    else:
      cp = pd.DataFrame([f['properties'] for f in json.load(open(cells))['features']])
      st = cp.groupby('kab').agg(hand_med=('hand','median'), slope_med=('slope','median'), vuln_mean=('vuln','mean'),
                               expo_mean=('expo','mean'), hulu_frac=('zone', lambda z: (z == 'hulu').mean()))
      kd = {v.lower(): k for k, v in nama.items()}
      st.index = [kd.get(i.lower(), i) for i in st.index]
    d = pd.read_csv(R + f'kalibrasi/harian_kab_{sumber}.csv', dtype={'kode': str}); d['tanggal'] = pd.to_datetime(d.tanggal)
    full = []
    for k, gk in d.groupby('kode'):
        gk = gk.set_index('tanggal').reindex(pd.date_range(gk.tanggal.min(), gk.tanggal.max())); gk['kode'] = k; full.append(gk)
    d = pd.concat(full).rename_axis('tanggal').reset_index().sort_values(['kode', 'tanggal'])
    g = d.groupby('kode', group_keys=False); sh = lambda c, n: g[c].shift(n)
    d['s9_mean'] = d.s3_mean + sh('s3_mean', 3) + sh('s3_mean', 6)
    d['s15_mean'] = d.s9_mean + sh('s3_mean', 9) + sh('s3_mean', 12)
    d['s9_p90'] = d.s3_p90 + sh('s3_p90', 3) + sh('s3_p90', 6)
    d['bln_sin'] = np.sin(2 * np.pi * d.tanggal.dt.month / 12); d['bln_cos'] = np.cos(2 * np.pi * d.tanggal.dt.month / 12)
    p3 = d.pivot(index='tanggal', columns='kode', values='s3_p90'); p9 = d.pivot(index='tanggal', columns='kode', values='s9_mean')
    for nm_, piv in (('tetangga_s3_p90', p3), ('tetangga_s9_mean', p9)):
        nb = pd.DataFrame({k: piv[tetangga[k]].max(axis=1) for k in piv.columns}).stack().rename(nm_).reset_index().rename(columns={'level_1': 'kode'})
        d = d.merge(nb, on=['tanggal', 'kode'], how='left')
    d = d[d.kode != '63.03'].merge(st, left_on='kode', right_index=True, how='left')
    ev = pd.read_csv(R + 'kalibrasi/kejadian_banjir_dibi.csv', dtype={'kode': str})
    ev = ev[(ev.jenis != 'Banjir Rob') & (ev.kode != '63.03')]
    ev = ev[ev[['jiwa', 'rumah_terendam', 'rusak', 'meninggal']].astype(float).sum(axis=1) > 0]
    ada = set(zip(ev.kode, pd.to_datetime(ev.tanggal)))
    d['y'] = [int((k, t) in ada or (k, t + pd.Timedelta(days=1)) in ada) for k, t in zip(d.kode, d.tanggal)]
    d['th'] = d.tanggal.dt.year
    return d.reset_index(drop=True)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--repo', required=True); ap.add_argument('--cells'); ap.add_argument('--ciri', default=str(__import__('pathlib').Path(__file__).with_name('ciri_lahan_kab.csv'))); ap.add_argument('--sumber', default='gsmap')
    a = ap.parse_args()
    sys.path.insert(0, a.repo + '/scripts'); import awas_kalibrasi as K
    D = bangun(a.repo, a.sumber, a.cells, a.ciri); L = D[D.th <= 2023]; U = D[D.th >= 2024]
    d0L, d1L, d0U, d1U = date(2018, 1, 1), date(2023, 12, 31), date(2024, 1, 1), U.tanggal.max().date()
    def skor(Dx, alarm, d0, d1):
        tab = defaultdict(dict)
        for k, t, v in zip(Dx.kode, Dx.tanggal.dt.date, alarm): tab[k][t] = {'a': v}
        return K.score(tab, K.load_episodes(d0, d1), lambda r: int(r['a']), 1)[0]
    atur = lambda Dx: (Dx[['st1_mean', 'st2_mean', 'st3_mean']].fillna(0).max(axis=1) >= 0.10).astype(int).values
    aL, aU = skor(L, atur(L), d0L, d1L), skor(U, atur(U), d0U, d1U)
    print('Aturan uji: POD %.3f FAR %.3f CSI %.3f' % (aU['POD'], aU['FAR'], aU['CSI']))
    for nm in ('logistik', 'hgb', 'rf'):
        oof = np.zeros(len(L))
        for th in sorted(L.th.unique()):
            m = (L.th == th).values; oof[m] = model_baru(nm).fit(L.loc[~m, FITUR], L.y[~m]).predict_proba(L.loc[m, FITUR])[:, 1]
        best = None
        for thr in np.unique(np.quantile(oof, np.linspace(0.85, 0.995, 40))):
            s = skor(L, oof >= thr, d0L, d1L)
            if s['POD'] >= aL['POD'] and (best is None or s['FAR'] < best[1]): best = (thr, s['FAR'])
        mod = model_baru(nm).fit(L[FITUR], L.y); p = mod.predict_proba(U[FITUR])[:, 1]
        s = skor(U, p >= best[0], d0U, d1U)
        print('%-8s ROC-AUC %.3f PR-AUC %.3f | POD %.3f FAR %.3f CSI %.3f palsu %d' % (nm, roc_auc_score(U.y, p), average_precision_score(U.y, p), s['POD'], s['FAR'], s['CSI'], s['peringatan_palsu']))

if __name__ == '__main__':
    main()
