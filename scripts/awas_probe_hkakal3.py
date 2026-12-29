#!/usr/bin/env python3
"""
AWAS Kalsel — uji coba sekali jalan: bisakah data pos BWS di hkakal3.higertech.com
diambil otomatis?

Versi 2: tidak menyimpan HTML mentah (halaman situs memuat token Mapbox milik BWS,
sehingga commit ditolak push protection GitHub). Semua temuan dicetak ke log, dan
yang disimpan ke repo hanya JSON hasil olahan yang sudah disaring dari pola token.

Yang dilakukan:
  1. Membaca halaman Tabel Monitoring, mencari daftar pos (slug, nama, GUID).
  2. Untuk tiap pos: membuka halaman detail, mencari stationId, deviceId, jenis pos.
  3. Untuk Mangunang: mencoba DataTableDetailStation dengan beberapa selectedTime,
     mencetak jumlah baris, kolom, serta baris pertama dan terakhir.

Keluaran: data/penakar/probe/
  stations.json   daftar pos yang ditemukan
  contoh.json     ringkasan jawaban DataTableDetailStation (beberapa baris saja)
  RINGKASAN.md    log singkat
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
for old in OUT.glob("*"):
    old.unlink()

S = requests.Session()
S.headers.update({"User-Agent": "AWAS-Kalsel/0.1 (riset peringatan dini banjir)"})
GUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
TOKEN = re.compile(r"\b(?:pk|sk|tk)\.[A-Za-z0-9_\-\.]{20,}|[A-Za-z0-9_\-]{40,}")
log = []


def clean(s):
    return TOKEN.sub("<disensor>", s)


def say(m):
    m = clean(str(m))
    print(m, flush=True)
    log.append(m)


def get(url):
    time.sleep(1)
    r = S.get(url, timeout=30)
    say(f"GET {url} -> {r.status_code}, {len(r.content)} byte")
    return r


def snippets(html, pat, n=4, before=250, after=350):
    out = []
    for m in list(re.finditer(pat, html))[:n]:
        a, b = max(0, m.start() - before), m.end() + after
        out.append(re.sub(r"\s+", " ", clean(html[a:b])))
    return out


def parse_detail(slug, html):
    info = {"slug": slug}
    m = re.search(r"stationId[\"'\s:=]+[\"']?(" + GUID + ")", html)
    guids = re.findall(GUID, html)
    info["stationId"] = m.group(1) if m else (guids[0] if guids else None)
    info["n_guid"] = len(set(guids))
    d = re.search(r"deviceId[\"'\s:=]+[\"']?(HGT\d+)", html) or re.search(r"\b(HGT\d+)\b", html)
    info["deviceId"] = d.group(1) if d else None
    t = re.search(r"stationType[\"'\s:=]+[\"']?([A-Za-z]{2,6})", html)
    info["stationType"] = t.group(1) if t else None
    return info


def datatable(st, filter_date, selected_time):
    form = {"draw": "1", "start": "0", "length": "-1", "search[value]": "", "search[regex]": "false",
            "stationId": st["stationId"], "deviceId": st["deviceId"], "filterDate": filter_date,
            "selectedTime": selected_time, "stationType": st.get("stationType") or "ARR"}
    cols = [("", "RowNumber"), ("readingAt", "ReadingAt"), ("readingAt", "ReadingAt"),
            ("rainfall", "Rainfall"), ("batteryVoltage", "BatteryVoltage"), ("batteryCapacity", "BatteryCapacity")]
    for i, (c, n) in enumerate(cols):
        form.update({f"columns[{i}][data]": c, f"columns[{i}][name]": n,
                     f"columns[{i}][searchable]": "true" if i else "false",
                     f"columns[{i}][orderable]": "false", f"columns[{i}][search][value]": "",
                     f"columns[{i}][search][regex]": "false"})
    time.sleep(1)
    return S.post(f"{BASE}/Station/DataTableDetailStation", data=form, timeout=60,
                  headers={"X-Requested-With": "XMLHttpRequest",
                           "Referer": f"{BASE}/Station/Detail/{st['slug']}"})


def main():
    # 1. Daftar pos
    slugs = {"pch-mangunang", "pch-mantewe"}
    r = get(BASE + "/Home/TabelMonitoring")
    if r.ok:
        html = r.text
        found = set(re.findall(r"Station/Detail/([A-Za-z0-9_\-]+)", html))
        found |= set(re.findall(r"[\"'/]((?:pch|pda|awlr|aws|arr|awr|pos)-[a-z0-9\-]+)[\"'/]", html, flags=re.I))
        say(f"slug di Tabel Monitoring: {len(found)}")
        slugs |= {s.lower() for s in found}
        say(f"jumlah GUID di Tabel Monitoring: {len(set(re.findall(GUID, html)))}")
        for i, s in enumerate(snippets(html, r"Detail", 3)):
            say(f"[potongan Detail {i}] {s}")
        for i, s in enumerate(snippets(html, GUID, 3)):
            say(f"[potongan GUID {i}] {s}")
        for i, s in enumerate(snippets(html, r"(?i)\$\.ajax|fetch\(|url\s*:", 5, 100, 300)):
            say(f"[potongan ajax {i}] {s}")

    # 1b. Semua alamat permintaan di halaman (untuk mencari daftar pos)
    for path in ("/", "/Home/TabelMonitoring", "/Station/Detail/pch-mangunang"):
        try:
            h = get(BASE + path).text
            urls = sorted(set(re.findall(r"""['"](/[A-Z][A-Za-z]+/[A-Za-z][A-Za-z0-9_]+)['"?]""", h)))
            say(f"alamat di {path}: {urls}")
            for i, sn in enumerate(snippets(h, r"(?i)arr-table|awlr-table|aws-table", 2, 50, 600)):
                say(f"[potongan tabel {path} {i}] {sn}")
        except Exception as e:  # noqa: BLE001
            say(f"gagal {path}: {type(e).__name__}")

    # 1c. Skrip JS situs sendiri: cari alamat permintaan daftar pos
    for path in ("/", "/Home/TabelMonitoring"):
        try:
            h = get(BASE + path).text
            srcs = sorted(set(re.findall(r"<script[^>]+src=['\"]([^'\"]+)['\"]", h)))
            own = [x for x in srcs if x.startswith("/") and not x.startswith("//")]
            say(f"skrip di {path}: {own}")
            for js in own:
                if any(k in js.lower() for k in ("jquery", "bootstrap", "leaflet", "mapbox", "highcharts", "datatables", "i18n", "moment", "select2", "sweetalert")):
                    continue
                t = get(BASE + js).text
                urls = sorted(set(re.findall(r"['\"`](/[A-Z][A-Za-z]+/[A-Za-z][A-Za-z0-9_]+)", t)))
                say(f"  alamat di {js}: {urls}")
        except Exception as e:  # noqa: BLE001
            say(f"gagal skrip {path}: {type(e).__name__}")
    for path in ("/Home/GetOfflineStations",):
        try:
            rr = get(BASE + path)
            say(f"isi {path}: {rr.text[:1500]}")
        except Exception as e:  # noqa: BLE001
            say(f"gagal {path}: {type(e).__name__}")

    # 1d. Daftar semua pos dari /Home/Markers dan /Home/GetOfflineStations
    semua = {}
    for path in ("/Home/Markers", "/Home/GetOfflineStations"):
        try:
            rr = get(BASE + path)
            j = rr.json()
            items = j if isinstance(j, list) else (j.get("data") or j.get("markers") or j.get("items") or [])
            say(f"{path}: tipe {type(j).__name__}, {len(items)} item; kunci contoh: {sorted(items[0].keys()) if items else (sorted(j.keys()) if isinstance(j, dict) else '-')}")
            if items:
                say(f"   contoh: {json.dumps(items[0], ensure_ascii=False)[:900]}")
            for it in items:
                if isinstance(it, dict) and it.get("stationId"):
                    semua.setdefault(it["stationId"], {}).update({k: v for k, v in it.items() if not isinstance(v, (dict, list))})
        except Exception as e:  # noqa: BLE001
            say(f"gagal {path}: {type(e).__name__}: {str(e)[:200]}")
    (OUT / "semua_pos.json").write_text(clean(json.dumps(list(semua.values()), indent=1, ensure_ascii=False)))
    say(f"pos unik: {len(semua)}")
    from collections import Counter
    say(f"jenis: {Counter(v.get('type') for v in semua.values())}")
    for v in sorted(semua.values(), key=lambda v: (str(v.get('type')), str(v.get('stationName')))):
        say(f"   {v.get('type')} | {v.get('stationName')} | {v.get('slug')} | {v.get('deviceId')} | {v.get('status')}")
    # contoh jenis lain
    for tp in ("AWLR", "AWS", "AWLR_ARR"):
        st = next((v for v in semua.values() if v.get("type") == tp), None)
        if not st:
            continue
        ref2 = {"slug": st.get("slug"), "stationId": st["stationId"], "deviceId": st.get("deviceId"), "stationType": tp}
        try:
            rr = datatable(ref2, "2026-12-28", "day")
            d = (rr.json().get("data") or []) if rr.ok else []
            say(f"contoh {tp} {st.get('stationName')} day -> {rr.status_code}, {len(d)} baris; kolom {sorted(d[0].keys()) if d else '-'}")
            say(f"   akhir: {json.dumps(d[-2:], ensure_ascii=False)[:700]}")
        except Exception as e:  # noqa: BLE001
            say(f"gagal contoh {tp}: {type(e).__name__}: {str(e)[:200]}")
    say(f"slug total: {sorted(slugs)[:80]}")

    # 2. Detail tiap pos
    stations = []
    for slug in sorted(slugs)[:80]:
        try:
            rr = get(f"{BASE}/Station/Detail/{slug}")
            if rr.ok:
                info = parse_detail(slug, rr.text)
                stations.append(info)
                say(f"  {info}")
        except Exception as e:  # noqa: BLE001
            say(f"gagal detail {slug}: {type(e).__name__}")
    (OUT / "stations.json").write_text(json.dumps(stations, indent=1, ensure_ascii=False))

    # 3. Contoh data Mangunang
    ref = next((s for s in stations if s["slug"] == "pch-mangunang" and s["stationId"]), None) or {
        "slug": "pch-mangunang", "stationId": "d57a9eae-03c7-437b-a4af-9c90522b26ff",
        "deviceId": "HGT622", "stationType": "ARR"}
    k = (date.today() - timedelta(days=1)).isoformat()
    contoh = {}
    for sel, fd in [("minute", k), ("hour", k), ("day", k), ("day", k[:7]), ("day", "2025-01-15"),
                    ("hour", "2025-01-20")]:
        try:
            rr = datatable(ref, fd, sel)
            key = f"{sel}_{fd}"
            if not rr.ok:
                say(f"POST {key} -> {rr.status_code}")
                contoh[key] = {"status": rr.status_code}
                continue
            j = rr.json()
            data = j.get("data") or []
            info = {"status": rr.status_code, "kunci": sorted(j.keys()), "n": len(data),
                    "kolom": sorted(data[0].keys()) if data else [], "awal": data[:3], "akhir": data[-3:]}
            contoh[key] = info
            say(f"POST {key} -> {rr.status_code}, {len(data)} baris, kunci {info['kunci']}")
            say(f"   kolom: {info['kolom']}")
            say(f"   awal: {json.dumps(data[:2], ensure_ascii=False)[:600]}")
            say(f"   akhir: {json.dumps(data[-2:], ensure_ascii=False)[:600]}")
        except Exception as e:  # noqa: BLE001
            say(f"gagal {sel} {fd}: {type(e).__name__}: {str(e)[:200]}")
    (OUT / "contoh.json").write_text(clean(json.dumps(contoh, indent=1, ensure_ascii=False)))

    ok = sum(1 for s in stations if s["stationId"])
    L = ["# Uji coba akses data hkakal3 (versi 2)", "", f"- Pos dibuka: {len(stations)}, dengan stationId: {ok}",
         "", "## Log", ""] + [f"- {m}" for m in log]
    (OUT / "RINGKASAN.md").write_text("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
