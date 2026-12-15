"""Debug: mostrar todas las líneas con EMG/Neuro y sus palabras."""
import os
from pathlib import Path
for line in (Path(__file__).parent / ".env").read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, _, v = line.partition("=")
    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

import re
from app.services.ocr import _pdf_to_images, _image_to_words, _group_lines, _tess_setup

_tess_setup()
PDF = r"C:\Users\cesarb.AFICENTER1\.kiro\crew\uploads\488e86bfa8764750a0f9c469cfd6ca09_Conf15122026_0001.pdf"

images = _pdf_to_images(PDF)
words  = _image_to_words(images[0])
lines  = _group_lines(words)

target = re.compile(r"930860|89150[89]|930893|electromiograf|neuroconducci|electro|neuro", re.I)

print(f"Total líneas: {len(lines)}\n")
for i, line in enumerate(lines):
    text = " ".join(w.text for w in line)
    # Mostrar también las 2 líneas antes y después de un match
    is_target = bool(target.search(text))
    if is_target:
        # Contexto: líneas i-2 .. i+3
        for j in range(max(0, i-2), min(len(lines), i+4)):
            marker = ">>>" if j == i else "   "
            lt = " ".join(w.text for w in lines[j])
            print(f"{marker} Línea {j:3d}: {lt}")
            if j == i:
                for w in lines[j]:
                    print(f"       '{w.text}' conf={w.conf:.0f} pos=({w.x},{w.y},{w.w},{w.h})")
        print()
