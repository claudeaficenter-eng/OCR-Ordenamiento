"""Prueba del OCR con órdenes reales: compara la cantidad leída con la esperada.
Uso: python smoke3.py   (sale con código 1 si alguna cantidad no coincide)"""
import os
import sys
from pathlib import Path
for line in (Path(__file__).parent / ".env").read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, _, v = line.partition("=")
    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

from app.services.ocr import scan_pdf, _match_word_number
from app.services.gci import CUPS_MAP

U = r"C:\Users\cesarb.AFICENTER1\.kiro\crew\uploads"
# (pdf, {cups_gci: cantidad esperada})
CASOS = [
    (rf"{U}\1ea0264d3a144ae38b832281d71ad780_Conf14122026_0013.pdf", {930860: 2, 891509: 2}),
    (rf"{U}\488e86bfa8764750a0f9c469cfd6ca09_Conf15122026_0001.pdf", {930860: 4, 891509: 4}),
]

fallos = 0
for txt, esperado in [("o", None), ("e", None), ("a", None), ("EUATRO", 4), ("cuatro", 4), ("dos", 2), ("doce", 12), ("trece", 13)]:
    if _match_word_number(txt) != esperado:
        print(f"FALLA palabra {txt!r}: {_match_word_number(txt)} != {esperado}"); fallos += 1

for pdf, esperado in CASOS:
    if not Path(pdf).exists():
        print(f"(omitido, no existe) {Path(pdf).name}"); continue
    import time; t0 = time.perf_counter()
    r = scan_pdf(pdf)
    seg = time.perf_counter() - t0
    print(f"\n=== {Path(pdf).name}  fecha={r.order_date}  ({seg:.1f}s)")
    leido = {CUPS_MAP.get(row.cups, row.cups): row for row in r.rows}
    for cups, qty in esperado.items():
        row = leido.get(cups)
        got = row.quantity if row else None
        ok = got == qty
        fallos += not ok
        conf = f"{row.confidence:.0f}%" if row else "-"
        print(f"  {'OK   ' if ok else 'FALLA'} CUPS {cups}: leído={got} esperado={qty} conf={conf}  [tesseract={row.qty_tesseract if row else None} rapidocr={row.qty_rapidocr if row else None} -> {row.check if row else None}]")

print(f"\n{'TODO OK' if not fallos else f'{fallos} FALLA(S)'}")
sys.exit(1 if fallos else 0)
