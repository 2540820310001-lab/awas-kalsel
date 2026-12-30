#!/usr/bin/env python3
"""
AWAS Kalsel - Prakiraan hujan bulanan 2027 (12 metode) dan akurasi produk satelit
di titik ibu kota kab/kota. Menambah kunci 'prakiraan' dan 'akurasi' ke
data/titik/hujan_ibukota.json (dibuat oleh awas_titik_ibukota.py).

Metode (deret CHIRPS bulanan titik itu, rata-rata radius 3 km):
  klimatologi, p50/p60/p70/p80     rerata / persentil 1991-2020 per bulan
  arima                            ARIMA(1,0,1) pada anomali baku bulanan
  sarima                           SARIMA(1,0,0)(1,1,1,12) pada akar hujan
  holt_winters                     Holt-Winters musiman aditif pada akar hujan
  enso_iod_regresi                 regresi anomali % per bulan ~ ONI + DMI; ONI 2027 dari
                                   C3S (Des-Mei) lalu skenario sesudah El Nino kuat, DMI meluruh
  enso_iod_analog                  6 tahun dengan ONI dan DMI Sep-Nov paling mirip; komposit
                                   anomali tahun berikutnya di titik itu
  seas5_hibrida                    anomali ECMWF SEAS5 (C3S) Jan-Mei, analog Jun-Des
  ensemble                         0,5 x campuran statistik berbobot 1/RMSE^2 (uji balik 2016-2025)
                                   + 0,5 x rerata tiga metode berbasis iklim
Akurasi: KGE, r, bias 5 produk satelit vs pos BWS terdekat (<= 20 km), bulan dengan >= 90% hari terisi.
"""
import json
import math
import sys
import warnings
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[1]
TITIK = ROOT / "data" / "titik" / "hujan_ibukota.json"
PRODUK = ROOT / "data" / "titik" / "produk_di_pos.json"
IKL = ROOT / "data" / "iklim"
DMI_CSV = IKL / "dmi_psl.csv"
DMI_URL = "https://psl.noaa.gov/gcos_wgsp/Timeseries/Data/dmi.had.long.data"
MUSIM = ["DJF", "JFM", "FMA", "MAM", "AMJ", "MJJ", "JJA", "JAS", "ASO", "SON", "OND", "NDJ"]
STAT = ["klimatologi", "p50", "arima", "sarima", "holt_winters"]
IKLIM = ["enso_iod_regresi", "enso_iod_analog", "seas5_hibrida"]
PRODUK_NAMA = {"imerg": "IMERG V07 Final (NASA)", "gsmap_g": "GSMaP v8 gauge-adj. (JAXA)",
               "persiann": "PERSIANN-CDR (NOAA)", "chirps": "CHIRPS v2.0 (UCSB)", "era5": "ERA5-Land (ECMWF)"}


def log(m):
    print(f"[PRAKIRAAN] {m}", flush=True)


# ---------------------------------------------------------------- indeks iklim
def oni_bulanan():
    o = pd.read_csv(IKL / "oni.csv")
    o["bulan"] = o.musim.map({m: i + 1 for i, m in enumerate(MUSIM)})
    return o.set_index(["tahun", "bulan"]).oni


def dmi_bulanan():
    try:
        import requests
        t = requests.get(DMI_URL, timeout=60).text.split("\n")
        rows = []
        for ln in t[1:]:
            p = ln.split()
            if len(p) == 13 and p[0].isdigit():
                for m, v in enumerate(p[1:], 1):
                    v = float(v)
                    if v > -99:
                        rows.append((int(p[0]), m, v))
        if len(rows) > 1000:
            pd.DataFrame(rows, columns=["tahun", "bulan", "dmi"]).to_csv(DMI_CSV, index=False)
            log(f"DMI PSL: {len(rows)} bulan, terakhir {rows[-1][:2]}")
    except Exception as e:  # noqa: BLE001
        log(f"DMI PSL tidak terambil ({str(e)[:100]}); pakai salinan lama bila ada")
    if DMI_CSV.exists():
        return pd.read_csv(DMI_CSV).set_index(["tahun", "bulan"]).dmi
    return None


def jalur_2027():
    """ONI (musim berpusat pada tiap bulan) dan DMI perkiraan untuk Jan-Des 2027."""
    m = json.loads((IKL / "musiman.json").read_text())
    a = json.loads((IKL / "analog_kalsel.json").read_text())
    ik = json.loads((IKL / "iklim.json").read_text())
    n34 = {(x["tahun"], x["bulan"]): x["rerata_c"] for x in m.get("nino34_gabungan", [])}
    kom = [k["rerata"] for k in a["oni_sesudah"]["komposit"]]
    akhir_c3s = max([b for (t, b) in n34 if t == 2027] or [0])
    oni = []
    for b in range(1, 13):
        if (2027, b) in n34:
            oni.append(n34[(2027, b)])
        else:
            oni.append(n34[(2027, akhir_c3s)] + kom[b - 1] - kom[akhir_c3s - 1])
    d0 = (ik.get("iod") or {}).get("dmi_4mgg") or 0.0
    dmi = [d0 * math.exp(-(b + 0.5) / 3) for b in range(1, 13)]
    return np.array(oni), np.array(dmi), akhir_c3s


def seas5_pct():
    m = json.loads((IKL / "musiman.json").read_text())
    for pm in m["per_model"]:
        if pm["model"].startswith("ECMWF"):
            return {x["bulan"]: x["anom_pct"] for x in pm["bulan"] if x["tahun"] == 2027}
    return {}


# ---------------------------------------------------------------- metode
def deret(t):
    b = t["bulanan"]
    s = pd.Series({pd.Period(k, "M"): v["c"] for k, v in b.items() if v.get("c") is not None}).sort_index()
    return s.asfreq("M")


def iklim_bulan(x, th0, th1):
    w = x[(x.index.year >= th0) & (x.index.year <= th1)]
    g = w.groupby(w.index.month)
    return g.mean().reindex(range(1, 13)).values, g.std().reindex(range(1, 13)).values, g


def ramal_statistik(x, akhir, nama, th):
    """Prakiraan Jan-Des tahun th dari data s.d. Period 'akhir'."""
    from statsmodels.tsa.arima.model import ARIMA
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    from statsmodels.tsa.statespace.sarimax import SARIMAX
    x = x[:akhir].dropna()
    h = (pd.Period(f"{th}-12", "M") - akhir).n
    nor, sd, g = iklim_bulan(x, 1991, 2020) if th >= 2021 else iklim_bulan(x, 1981, th - 1)
    if nama == "klimatologi":
        return nor
    if nama.startswith("p"):
        return g.quantile(int(nama[1:]) / 100).reindex(range(1, 13)).values
    y = x[x.index.year >= 1991]
    if nama == "arima":
        mm = y.index.month
        z = (y.values - nor[mm - 1]) / sd[mm - 1]
        f = ARIMA(z, order=(1, 0, 1)).fit().forecast(h)[-12:]
        return np.clip(nor + f * sd, 0, None)
    r = np.sqrt(y.values)
    if nama == "sarima":
        f = SARIMAX(r, order=(1, 0, 0), seasonal_order=(1, 1, 1, 12)).fit(disp=False).forecast(h)[-12:]
    else:
        f = ExponentialSmoothing(r, seasonal="add", seasonal_periods=12, trend=None).fit().forecast(h)[-12:]
    # deret dimulai Jan 1991, jadi indeks bulan prakiraan sudah urut Jan-Des
    return np.clip(np.asarray(f), 0, None) ** 2


def anomali_pct(x, nor):
    df = pd.DataFrame({"v": x.values, "th": x.index.year, "bl": x.index.month})
    df["pct"] = 100 * (df.v / nor[df.bl - 1] - 1)
    return df


def regresi(x, nor, oni, dmi, oni27, dmi27):
    df = anomali_pct(x, nor)
    out = []
    for b in range(1, 13):
        d = df[(df.bl == b) & (df.th <= 2025)].copy()
        d["oni"] = [oni.get((t, b), np.nan) for t in d.th]
        cols = ["oni"]
        if dmi is not None:
            d["dmi"] = [dmi.get((t, b), np.nan) for t in d.th]
            cols.append("dmi")
        d = d.dropna(subset=cols + ["pct"])
        X = np.column_stack([np.ones(len(d))] + [d[c].values for c in cols])
        beta, *_ = np.linalg.lstsq(X, d.pct.values, rcond=None)
        xp = [1, oni27[b - 1]] + ([dmi27[b - 1]] if dmi is not None else [])
        out.append(float(np.clip(np.dot(beta, xp), -90, 200)))
    return np.clip(nor * (1 + np.array(out) / 100), 0, None)


def analog(x, nor, oni, dmi, son_now, dmi_now, k=6):
    df = anomali_pct(x, nor)
    cand = []
    for y in range(1981, 2025):
        o = np.nanmean([oni.get((y, b), np.nan) for b in (9, 10, 11)])
        dd = np.nanmean([dmi.get((y, b), np.nan) for b in (9, 10, 11)]) if dmi is not None else 0
        if np.isnan(o) or (df.th == y + 1).sum() < 12:
            continue
        jarak = math.hypot(o - son_now, (dd - dmi_now) if dmi is not None and not np.isnan(dd) else 0)
        cand.append((jarak, y))
    ys = [y for _, y in sorted(cand)[:k]]
    pct = np.array([df[(df.th == y + 1)].sort_values("bl").pct.values for y in ys]).mean(axis=0)
    return np.clip(nor * (1 + pct / 100), 0, None), ys


def hari_hujan_dari(t, x):
    b = t["bulanan"]
    d = pd.DataFrame([(int(k[5:7]), v["c"], v["hh"]) for k, v in b.items() if v.get("c") is not None and v.get("hh") is not None
                      and int(k[:4]) <= 2025], columns=["bl", "c", "hh"])
    koef = {}
    for bl, g in d.groupby("bl"):
        koef[bl] = np.polyfit(g.c, g.hh, 1)
    r = float(np.corrcoef(d.c, d.hh)[0, 1])
    days = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    f = lambda mm: [round(float(np.clip(np.polyval(koef[i + 1], v), 0, days[i])), 1) for i, v in enumerate(mm)]  # noqa: E731
    return f, r


# ---------------------------------------------------------------- akurasi
def kge(s, o):
    s, o = np.asarray(s, float), np.asarray(o, float)
    if len(s) < 6 or o.std() == 0 or o.mean() == 0:
        return None
    r = np.corrcoef(s, o)[0, 1]
    return 1 - math.sqrt((r - 1) ** 2 + (s.std() / o.std() - 1) ** 2 + (s.mean() / o.mean() - 1) ** 2), r


def penakar_bulanan(slug):
    d = pd.read_csv(ROOT / "data" / "penakar" / "harian" / f"{slug}.csv")
    d["t"] = pd.to_datetime(d.tanggal)
    d = d.dropna(subset=["hujan_mm"])
    out = {}
    for p, g in d.groupby(d.t.dt.to_period("M")):
        nd = p.days_in_month
        if p >= pd.Period(date.today(), "M") or g.t.dt.day.nunique() < 0.9 * nd:
            continue
        out[str(p)] = g.hujan_mm.sum() * nd / g.t.dt.day.nunique()
    return out


def akurasi(T):
    if not PRODUK.exists():
        return {}
    P = json.loads(PRODUK.read_text())
    lengkap = {k: pd.Period(v[:7], "M") - (0 if v[8:10] >= "28" else 1) for k, v in P["akhir"].items()}
    hasil = {}
    for t in T["titik"]:
        dk = sorted((math.hypot((p["lat"] - t["lat"]) * 111, (p["lon"] - t["lon"]) * 111), p) for p in P["pos"]
                    if math.hypot((p["lat"] - t["lat"]) * 111, (p["lon"] - t["lon"]) * 111) <= 20)
        if not dk:
            continue
        jarak, p = dk[0]
        g = penakar_bulanan(p["slug"])
        sb = P["bulanan"].get(p["slug"], {})
        bulan = sorted(set(g) & set(sb))
        cek = set()
        for b in bulan:
            vs = [v for v in sb[b].values() if v is not None]
            md = float(np.median(vs)) if vs else 0
            if (md > 80 and g[b] < 0.35 * md) or (g[b] > 150 and g[b] > 3 * max(md, 1)):
                cek.add(b)
        baris = []
        for k, nm in PRODUK_NAMA.items():
            bs = [b for b in bulan if k in sb[b] and pd.Period(b, "M") <= lengkap[k]]
            a = kge([sb[b][k] for b in bs], [g[b] for b in bs])
            bs2 = [b for b in bs if b not in cek]
            a2 = kge([sb[b][k] for b in bs2], [g[b] for b in bs2])
            if a is None:
                continue
            bias = 100 * (np.mean([sb[b][k] for b in bs]) / np.mean([g[b] for b in bs]) - 1)
            baris.append({"produk": nm, "kode": k, "kge": round(a[0], 2), "r": round(a[1], 2), "bias_pct": round(bias),
                          "kge_bersih": None if a2 is None else round(a2[0], 2), "n": len(bs)})
        baris.sort(key=lambda r: -(r["kge_bersih"] if r["kge_bersih"] is not None else r["kge"]))
        hasil[t["kode"]] = {"pos": p["nama"], "jarak_km": round(jarak, 1), "bulan": [bulan[0], bulan[-1]] if bulan else None,
                            "n_bulan": len(bulan), "n_cek": len(cek), "bulan_cek": sorted(cek), "produk": baris}
    return hasil


# ---------------------------------------------------------------- utama
def main():
    T = json.loads(TITIK.read_text())
    oni, dmi = oni_bulanan(), dmi_bulanan()
    oni27, dmi27, akhir_c3s = jalur_2027()
    s5 = seas5_pct()
    son_now = np.nanmean([oni.get((2026, b), np.nan) for b in (9, 10, 11)])
    dmi_now = np.nanmean([dmi.get((2026, b), np.nan) for b in (9, 10, 11)]) if dmi is not None else 0
    if np.isnan(dmi_now):
        dmi_now = json.loads((IKL / "iklim.json").read_text())["iod"]["dmi_4mgg"]
    log(f"ONI Sep-Nov 2026 {son_now:.2f}, DMI {dmi_now:.2f}; ONI 2027 {np.round(oni27, 2).tolist()}")
    AK = akurasi(T)
    for t in T["titik"]:
        x = deret(t)
        akhir = x.dropna().index.max()
        nor, _, _ = iklim_bulan(x, 1991, 2020)
        M = {}
        for nm in ["klimatologi", "p50", "p60", "p70", "p80", "arima", "sarima", "holt_winters"]:
            M[nm] = ramal_statistik(x, akhir, nm, 2027)
        M["enso_iod_regresi"] = regresi(x, nor, oni, dmi, oni27, dmi27)
        M["enso_iod_analog"], ys = analog(x, nor, oni, dmi, son_now, dmi_now)
        M["seas5_hibrida"] = np.array([nor[b - 1] * (1 + s5[b] / 100) if b in s5 else M["enso_iod_analog"][b - 1]
                                       for b in range(1, 13)])
        # uji balik metode statistik: prakiraan Jan-Des tahun Y dari data s.d. Nov Y-1
        rmse = {}
        for nm in STAT:
            e = []
            for Y in range(2016, 2026):
                f = ramal_statistik(x, pd.Period(f"{Y - 1}-11", "M"), nm, Y)
                o = x[str(Y)].values
                if len(o) == 12:
                    e.append(np.mean((f - o) ** 2))
            rmse[nm] = float(np.sqrt(np.mean(e)))
        w = {nm: 1 / rmse[nm] ** 2 for nm in STAT}
        sw = sum(w.values())
        S = sum(w[nm] / sw * M[nm] for nm in STAT)
        C = np.mean([M[nm] for nm in IKLIM], axis=0)
        M["ensemble"] = 0.5 * S + 0.5 * C
        fhh, r_hh = hari_hujan_dari(t, x)
        t["prakiraan"] = {
            "data_sampai": str(akhir), "metode": {k: [round(float(v), 1) for v in a] for k, a in M.items()},
            "hari_hujan": {k: fhh(a) for k, a in M.items()}, "r_hari_hujan": round(r_hh, 2),
            "bobot": {k: round(0.5 * w[k] / sw, 3) for k in STAT} | {k: round(0.5 / 3, 3) for k in IKLIM},
            "rmse_uji_2016_2025": {k: round(v, 1) for k, v in rmse.items()},
            "analog_tahun": [y + 1 for y in ys], "c3s_sampai_bulan": akhir_c3s,
        }
        t["akurasi"] = AK.get(t["kode"])
        log(f"{t['ibukota']}: ensemble 2027 {sum(M['ensemble']):.0f} mm (klim {sum(M['klimatologi']):.0f}); "
            f"RMSE uji {rmse}; analog {[y + 1 for y in ys]}; akurasi {'ada' if t['akurasi'] else '-'}")
    T["prakiraan_meta"] = {"oni_2027": [round(float(v), 2) for v in oni27], "dmi_2027": [round(float(v), 2) for v in dmi27],
                           "oni_son_2026": round(float(son_now), 2), "dmi_son_2026": round(float(dmi_now), 2),
                           "dmi_tersedia": dmi is not None}
    TITIK.write_text(json.dumps(T, separators=(",", ":"), ensure_ascii=False))
    log("Tersimpan")


if __name__ == "__main__":
    sys.exit(main())
