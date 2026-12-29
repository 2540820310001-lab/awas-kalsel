#!/usr/bin/env python3
"""
AWAS Kalsel — uji coba sekali jalan: bisakah data pos BWS di hkakal3.higertech.com
diambil otomatis?

Yang dilakukan:
  1. Mengambil halaman utama dan Tabel Monitoring, mencari semua tautan
     /Station/Detail/<slug>.
  2. Untuk tiap pos: membuka halaman detail, mencari stationId (GUID),
     deviceId (HGTnnn) dan jenis pos (ARR/AWLR/AWS/...).
  3. Untuk satu pos contoh (Mangunang), mencoba DataTableDetailStation dengan
     beberapa nilai selectedTime, lalu menyimpan jawaban mentahnya.

Keluaran: data/penakar/probe/
  stations.json        daftar pos yang ditemukan
  snippets.txt         potongan HTML di sekitar stationId (untuk diagnosis)
  sample_<waktu>.json  jawaban DataTableDetailStation
  RINGKASAN.md         ringkasan singkat

Permintaan dikirim pelan (jeda 1 detik) agar tidak membebani situs.
"""
import json
import re
import time
from datetime import date, timedelta
from pathlib import Path

import requests

BASE = "https://hkakal3.higertech.com"
OUT = Path(__file__).resolve().parent.parent / "data" / "penakar" / "probe"
OUT.mkdir(parents=True, exist_ok=True)

S = requests.Session()
S.headers.update({"User-Agent": "AWAS-Kalsel/0.1 (riset peringatan dini banjir)"})

GUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
log = []


def say(m):
    print(m, flush=True)
    log.append(m)


def get(url):
    time.sleep(1)
    r = S.get(url, timeout=30)
    say(f"GET {url} -> {r.status_code}, {len(r.content)} byte")
    return r


def find_slugs(html):
    return sorted(set(re.findall(r"/Station/Detail/([A-Za-z0-9_\-]+)", html)))


def parse_detail(slug, html, snippets):
    info = {"slug": slug}
    m = re.search(r"stationId[\"'\s:=]+[\"']?(" + GUID + ")", html)
    guids = re.findall(GUID, html)
    info["stationId"] = m.group(1) if m else (guids[0] if guids else None)
    info["guid_lain"] = sorted(set(guids))[:5]
    d = re.search(r"deviceId[\"'\s:=]+[\"']?(HGT\d+)", html) or re.search(r"\b(HGT\d+)\b", html)
    info["deviceId"] = d.group(1) if d else None
    t = re.search(r"stationType[\"'\s:=]+[\"']?([A-Z]{2,5})", html)
    info["stationType"] = t.group(1) if t else None
    nm = re.search(r"<h\d[^>]*>\s*((?:PCH|PDA|AWLR|AWS|ARR|PCH-|POS)[^<]{2,60})</h\d>", html)
    info["nama"] = nm.group(1).strip() if nm else None
    for key in ("stationId", "deviceId", "stationType", "DataTableDetailStation", "GetChartDataArr"):
        for mm in list(re.finditer(key, html))[:2]:
            a, b = max(0, mm.start() - 200), mm.end() + 300
            snippets.append(f"--- {slug} :: {key} ---\n{html[a:b]}\n")
    return info


def datatable(st, filter_date, selected_time):
    form = {
        "draw": "1", "start": "0", "length": "-1",
        "search[value]": "", "search[regex]": "false",
        "stationId": st["stationId"], "deviceId": st["deviceId"],
        "filterDate": filter_date, "selectedTime": selected_time,
        "stationType": st.get("stationType") or "ARR",
    }
    cols = ["", "readingAt", "readingAt", "rainfall", "batteryVoltage", "batteryCapacity"]
    names = ["RowNumber", "ReadingAt", "ReadingAt", "Rainfall", "BatteryVoltage", "BatteryCapacity"]
    for i, (c, n) in enumerate(zip(cols, names)):
        form[f"columns[{i}][data]"] = c
        form[f"columns[{i}][name]"] = n
        form[f"columns[{i}][searchable]"] = "true" if i else "false"
        form[f"columns[{i}][orderable]"] = "false"
        form[f"columns[{i}][search][value]"] = ""
        form[f"columns[{i}][search][regex]"] = "false"
    time.sleep(1)
    r = S.post(f"{BASE}/Station/DataTableDetailStation", data=form, timeout=60,
               headers={"X-Requested-With": "XMLHttpRequest",
                        "Referer": f"{BASE}/Station/Detail/{st['slug']}"})
    say(f"POST DataTableDetailStation {st['slug']} {selected_time} {filter_date} -> "
        f"{r.status_code}, {len(r.content)} byte")
    return r


def main():
    slugs = set()
    for path in ("/", "/Station/TabelMonitoring", "/Home/TabelMonitoring", "/Station"):
        try:
            r = get(BASE + path)
            if r.ok:
                slugs |= set(find_slugs(r.text))
                (OUT / f"halaman{path.replace('/', '_') or '_root'}.html").write_text(r.text[:400000])
        except Exception as e:  # noqa: BLE001
            say(f"gagal {path}: {type(e).__name__}")
    slugs |= {"pch-mangunang", "pch-mantewe"}
    say(f"slug ditemukan: {len(slugs)}")

    stations, snippets = [], []
    for slug in sorted(slugs):
        try:
            r = get(f"{BASE}/Station/Detail/{slug}")
            if r.ok:
                stations.append(parse_detail(slug, r.text, snippets))
        except Exception as e:  # noqa: BLE001
            say(f"gagal detail {slug}: {type(e).__name__}")
    (OUT / "stations.json").write_text(json.dumps(stations, indent=1, ensure_ascii=False))
    (OUT / "snippets.txt").write_text("\n".join(snippets[:60]))

    ref = next((s for s in stations if s["slug"] == "pch-mangunang" and s["stationId"]), None)
    if ref is None:
        ref = {"slug": "pch-mangunang", "stationId": "d57a9eae-03c7-437b-a4af-9c90522b26ff",
               "deviceId": "HGT622", "stationType": "ARR"}
        say("stationId Mangunang tidak ditemukan di HTML; memakai nilai dari DevTools")
    kemarin = (date.today() - timedelta(days=1)).isoformat()
    tries = [("minute", kemarin), ("hour", kemarin), ("day", kemarin[:7]), ("day", kemarin),
             ("month", kemarin[:4]), ("year", kemarin[:4])]
    for sel, fd in tries:
        try:
            r = datatable(ref, fd, sel)
            fn = OUT / f"sample_{sel}_{fd}.json"
            fn.write_text(r.text[:300000])
        except Exception as e:  # noqa: BLE001
            say(f"gagal {sel} {fd}: {type(e).__name__}")

    ok = sum(1 for s in stations if s["stationId"])
    L = ["# Uji coba akses data hkakal3", "",
         f"- Pos ditemukan: {len(stations)}, dengan stationId: {ok}", "", "## Log", ""]
    L += [f"- {m}" for m in log]
    (OUT / "RINGKASAN.md").write_text("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
