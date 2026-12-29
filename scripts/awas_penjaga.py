"""Penjaga AWAS: cek apakah data alert, sel peta dan pos BWS masih segar.

Dijalankan tiap jam oleh .github/workflows/awas-penjaga.yml.
- Data basi → picu ulang workflow pembuatnya (sekali, bila tidak ada run dalam 2 jam terakhir)
  dan buka issue GitHub "AWAS penjaga: data basi" (pemilik repo menerima email dari GitHub).
- Semua segar kembali → issue ditutup.
- Opsional: kirim juga ke Telegram admin bila secret TELEGRAM_ADMIN_CHAT_ID diisi
  (bukan grup publik, supaya warga tidak bingung).
"""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone

import requests

REPO = os.environ.get("GITHUB_REPOSITORY", "2540820310001-lab/awas-kalsel")
RAW = f"https://raw.githubusercontent.com/{REPO}"
WITA = timezone(timedelta(hours=8))
NOW = datetime.now(timezone.utc)
JUDUL = "AWAS penjaga: data basi"

# nama, workflow pembuat, batas umur (jam), fungsi pembaca waktu
PERIKSA = [
    ("Alert hujan 72 jam (run GFS)", "awas-gfs72.yml", 14),   # GFS tiap 6 jam + jeda GEE 4–6 jam
    ("Sel peta H0–H7", "awas-cells.yml", 8),                  # 4× sehari
    ("Pos BWS (hujan & muka air)", "awas-penakar.yml", 8),    # 4× sehari
]


def log(m):
    print(f"[PENJAGA] {m}", flush=True)


def gh(*args):
    r = subprocess.run(["gh", *args, "-R", REPO], capture_output=True, text=True)
    if r.returncode:
        log(f"gh {' '.join(args[:2])} gagal: {r.stderr.strip()[:200]}")
    return r.stdout


def ambil(url):
    r = requests.get(url, params={"t": int(NOW.timestamp())}, timeout=60)
    r.raise_for_status()
    return r.json()


def waktu_alert():
    m = ambil(f"{RAW}/main/data/latest.json")["meta"]
    return datetime.strptime(m["run_gfs_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)


def waktu_sel():
    a = ambil(f"{RAW}/data-cells/cells_h0.geojson")["awas"]
    return datetime.strptime(a["dibuat_wita"].replace(" WITA", ""), "%d %b %Y %H:%M").replace(tzinfo=WITA)


def waktu_penakar():
    return datetime.fromisoformat(ambil(f"{RAW}/main/data/penakar/terkini.json")["dibuat"])


PEMBACA = [waktu_alert, waktu_sel, waktu_penakar]


def baru_dijalankan(wf, jam=2):
    out = gh("run", "list", "--workflow", wf, "-L", "5", "--json", "createdAt")
    try:
        runs = json.loads(out or "[]")
    except json.JSONDecodeError:
        return False
    batas = NOW - timedelta(hours=jam)
    return any(datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00")) > batas for r in runs)


def telegram_admin(teks):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_ADMIN_CHAT_ID", "")
    if token and chat:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": teks}, timeout=30)
        log("Telegram admin " + ("terkirim" if r.ok else f"gagal ({r.status_code})"))


def main():
    basi, baris = [], []
    for (nama, wf, batas), baca in zip(PERIKSA, PEMBACA):
        try:
            t = baca()
            umur = (NOW - t).total_seconds() / 3600
            ok = umur <= batas
            baris.append(f"- {'✅' if ok else '⚠️'} {nama}: {umur:.1f} jam (batas {batas} jam), "
                         f"terakhir {t.astimezone(WITA):%d %b %H.%M} WITA")
        except Exception as e:  # noqa: BLE001
            ok = False
            baris.append(f"- ⚠️ {nama}: tidak bisa dibaca ({type(e).__name__})")
        log(baris[-1])
        if not ok:
            basi.append((nama, wf))
            if baru_dijalankan(wf):
                log(f"  {wf} sudah dijalankan dalam 2 jam terakhir, tidak dipicu lagi")
            else:
                gh("workflow", "run", wf, "--ref", "main")
                log(f"  {wf} dipicu ulang")
                baris[-1] += f" → `{wf}` dipicu ulang"

    terbuka = gh("issue", "list", "--state", "open", "--search", f'"{JUDUL}" in:title',
                 "--json", "number", "-q", ".[0].number").strip()
    ringkas = "\n".join(baris)
    if basi and not terbuka:
        gh("issue", "create", "--title", JUDUL, "--body",
           "Penjaga menemukan data AWAS yang tidak diperbarui:\n\n" + ringkas +
           "\n\nPeta web dan alert Telegram mungkin menampilkan data lama. Workflow pembuatnya sudah "
           "dipicu ulang otomatis; bila tetap gagal, buka tab Actions untuk melihat log galatnya.\n\n"
           "Issue ini ditutup otomatis saat semua data segar kembali.")
        telegram_admin("⚠️ AWAS belum diperbarui:\n" + ringkas.replace("`", ""))
    elif basi and terbuka:
        log(f"Issue #{terbuka} sudah terbuka")
    elif terbuka:
        gh("issue", "close", terbuka, "--comment", "Semua data AWAS segar kembali:\n\n" + ringkas)
        telegram_admin("✅ AWAS kembali normal:\n" + ringkas.replace("`", ""))
    log("Selesai: " + ("ada data basi" if basi else "semua segar"))


if __name__ == "__main__":
    main()
