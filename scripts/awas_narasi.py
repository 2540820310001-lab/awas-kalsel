"""Buat narasi suara untuk video penjelasan AWAS.

Model: facebook/mms-tts-ind atau facebook/mms-tts-eng (argumen ke-3) (Meta MMS-TTS, lisensi CC BY-NC 4.0, hanya non-komersial).
Masukan : video/narasi_id.txt  (baris "sNN|teks" atau satu kalimat per baris)
Keluaran: narasi/sNN.wav (16 kHz mono) dan narasi/durasi.txt
"""
import pathlib
import sys

import numpy as np
import scipy.io.wavfile as wavfile
import torch
from transformers import AutoTokenizer, VitsModel

src = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "video/narasi_id.txt")
out = pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else "narasi")
out.mkdir(parents=True, exist_ok=True)

baris = [b.strip() for b in src.read_text(encoding="utf-8").splitlines() if b.strip()]
item = []
for i, b in enumerate(baris, 1):
    if "|" in b:
        k, t = b.split("|", 1)
    else:
        k, t = f"s{i:02d}", b
    item.append((k.strip(), t.strip()))

nama = sys.argv[3] if len(sys.argv) > 3 else "facebook/mms-tts-ind"
tok = AutoTokenizer.from_pretrained(nama)
model = VitsModel.from_pretrained(nama).eval()
model.speaking_rate = 1.0
model.noise_scale = 0.5

durasi = []
for k, t in item:
    torch.manual_seed(0)
    x = tok(t.lower(), return_tensors="pt")
    with torch.no_grad():
        y = model(**x).waveform[0].numpy()
    y = y / max(1e-6, float(np.abs(y).max())) * 0.9
    sr = model.config.sampling_rate
    wavfile.write(out / f"{k}.wav", sr, (y * 32767).astype(np.int16))
    durasi.append(f"{k} {len(y) / sr:.2f}")
    print(k, durasi[-1], flush=True)

(out / "durasi.txt").write_text("\n".join(durasi) + "\n")
print("total", round(sum(float(d.split()[1]) for d in durasi), 2))
