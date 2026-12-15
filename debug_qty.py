"""Debug: candidatos de cantidad para la línea EMG del PDF nuevo."""
import os, re
from pathlib import Path
for line in (Path(__file__).parent / ".env").read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, _, v = line.partition("=")
    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

from app.services.ocr import _pdf_to_images, _image_to_words, _group_lines, _tess_setup, PROCEDURES

_tess_setup()
PDF = r"C:\Users\cesarb.AFICENTER1\.kiro\crew\uploads\488e86bfa8764750a0f9c469cfd6ca09_Conf15122026_0001.pdf"
images = _pdf_to_images(PDF)
words  = _image_to_words(images[0])
lines  = _group_lines(words)

target = re.compile(r"930860|electromiograf", re.I)
for i, ln in enumerate(lines):
    text = " ".join(w.text for w in ln)
    if not target.search(text):
        continue
    print(f"Línea {i} — CUPS words con 5+ dígitos:")
    cups_words = [w for w in ln if re.search(r"\d{5,6}", w.text)]
    first_cups_x = min((w.x for w in cups_words), default=9999)
    print(f"  first_cups_x={first_cups_x}")
    print("  Tokens:")
    for idx2, w in enumerate(ln):
        m = re.match(r"^\(?(\d{1,2})\)?[.,;]?$", w.text)
        if m:
            qty = int(m.group(1))
            is_item = idx2 <= 1 and w.x < first_cups_x
            print(f"    idx={idx2} '{w.text}' qty={qty} conf={w.conf:.0f} x={w.x} is_item={is_item}")
    print("  Siguientes 4 líneas:")
    for ln2 in lines[i+1:i+5]:
        t2 = " ".join(w.text for w in ln2)
        print(f"    {t2}")
        for w in ln2:
            clean = re.sub(r"[^a-záéíóúüñ]", "", w.text.lower())
            nums = re.match(r"^\(?(\d{1,2})\)?[.,;]?$", w.text)
            if clean in ["uno","dos","tres","cuatro","cinco","seis","ocho","diez","catorce"] or nums:
                print(f"      -> '{w.text}' clean={clean!r} conf={w.conf:.0f}")
