"""Prueba de lectura con las órdenes reales de la carpeta Ordenes (sin GCI).
Los valores esperados se tomaron mirando la imagen de cada hoja.
Uso: python smoke_ordenes.py   (sale con código 1 si algo no coincide)"""
import json
import sys
from pathlib import Path

from app.services.ocr import scan_pdf

CARPETA = Path(__file__).parent / "Ordenes"
# Fuera de git: trae documentos de pacientes. null = debe dar error claro
CASOS = json.loads((CARPETA / "esperado.json").read_text(encoding="utf-8"))

fallos = 0
for n, esperado in ((int(k), v) for k, v in CASOS.items()):
    pdf = next(CARPETA.glob(f"Orden_{n:04d}*.pdf"), None)
    if not pdf:
        print(f"{n:02d} omitida, no existe"); continue
    try:
        r = scan_pdf(str(pdf))
    except ValueError as e:
        ok = esperado is None
        fallos += not ok
        print(f"{n:02d} {'OK   ' if ok else 'FALLA'} {e}"); continue
    if esperado is None:
        fallos += 1
        print(f"{n:02d} FALLA debía dar error"); continue
    doc, fecha = esperado["documento"], esperado["fecha"]
    cantidades = {int(k): v for k, v in esperado["cantidades"].items()}
    mal_escaneado = esperado["doc_mal_escaneado"]  # ningún código puede leerlo bien
    leido = {row.cups: row.quantity for row in r.rows}
    malos = []
    if doc not in r.document_candidates and not mal_escaneado:
        malos.append(f"documento {r.document} != {doc}")
    if r.order_date != fecha:
        malos.append(f"fecha {r.order_date} != {fecha}")
    if leido != cantidades or len(r.rows) != len(cantidades):
        malos.append(f"cantidades {leido} != {cantidades}")
    fallos += bool(malos)
    nota = f"  (escáner leyó mal el documento: {r.document}, es {doc})" if mal_escaneado else ""
    checks = [row.check for row in r.rows]
    print(f"{n:02d} {'FALLA ' + '; '.join(malos) if malos else 'OK   '} {r.document} {r.order_date} {leido} {checks}{nota}")

print("\nTODO OK" if not fallos else f"\n{fallos} FALLA(S)")
sys.exit(1 if fallos else 0)
