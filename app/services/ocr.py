"""
Servicio OCR para órdenes médicas escaneadas.

Estrategia:
1. pypdfium2 convierte el PDF a imagen (sin Poppler).
2. Tesseract TSV extrae texto + coordenadas + confianza por palabra.
3. Se busca cada CUPS conocido en su línea y se rastrea la cantidad
   más cercana (número arábigo o palabra escrita) dentro de esa misma
   fila visual, usando coordenadas en píxeles.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pypdfium2 as pdfium
import pytesseract
from PIL import Image

# ---------------------------------------------------------------------------
# Configuración de Tesseract — se lee en cada llamada para respetar .env
# ---------------------------------------------------------------------------

def _tess_setup() -> str:
    """Aplica la config de Tesseract y devuelve el config string para pytesseract."""
    cmd  = os.environ.get("TESSERACT_CMD", "tesseract")
    data = os.environ.get("TESSDATA_DIR", "")
    pytesseract.pytesseract.tesseract_cmd = cmd
    if data:
        os.environ["TESSDATA_PREFIX"] = data
    return "-l spa --psm 3"

# ---------------------------------------------------------------------------
# Procedimientos conocidos
# ---------------------------------------------------------------------------
PROCEDURES = {
    930860: {"name": "Electromiografía",    "pattern": re.compile(r"930860|electromiograf", re.I)},
    930893: {"name": "Análisis neur. mot.", "pattern": re.compile(r"930893|unidades.{0,10}motoras", re.I)},
    891509: {"name": "Neuroconducción",     "pattern": re.compile(r"891509|neuroconducci", re.I)},
    891508: {"name": "Neuroconducción (alt)", "pattern": re.compile(r"891508", re.I)},
}

# Palabras numéricas en español → entero
WORD_NUMBERS: dict[str, int] = {
    "un": 1, "una": 1, "uno": 1,
    "dos": 2, "tres": 3, "cuatro": 4,
    "cinco": 5, "seis": 6, "siete": 7,
    "ocho": 8, "nueve": 9, "diez": 10,
    "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15,
    "dieciseis": 16, "dieciséis": 16, "diecisiete": 17, "dieciocho": 18,
    "diecinueve": 19, "veinte": 20,
}

MAX_PAGES = 5


@dataclass
class OcrWord:
    text: str
    conf: float
    x: int
    y: int
    w: int
    h: int

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


@dataclass
class OcrRow:
    cups: Optional[int]
    quantity: Optional[int]
    unit: str
    confidence: float          # confianza del word de cantidad
    page: int
    quantity_box: Optional[tuple]   # (x, y, w, h) para resaltar en la imagen
    row_box: Optional[tuple]        # bounding box de toda la fila
    # Doble lectura: Tesseract (dígito) vs RapidOCR (cantidad en letras)
    qty_tesseract: Optional[int] = None
    qty_rapidocr: Optional[int] = None
    check: str = "solo_tesseract"   # coincide | difiere | solo_tesseract | solo_rapidocr


@dataclass
class OcrResult:
    pages: list[dict]          # [{image_b64, width, height}, ...]
    rows: list[OcrRow]
    document: str              # nro documento extraído
    order_date: str            # fecha de la orden YYYY-MM-DD
    raw_header: str            # texto del encabezado para depuración


# ---------------------------------------------------------------------------
# Conversión PDF → imagen
# ---------------------------------------------------------------------------

def _pdf_to_images(pdf_path: str, dpi: int = 200) -> list[Image.Image]:
    doc = pdfium.PdfDocument(pdf_path)
    if len(doc) > MAX_PAGES:
        raise ValueError(f"El PDF tiene {len(doc)} páginas. Máximo {MAX_PAGES}.")
    scale = dpi / 72
    images = []
    for i in range(len(doc)):
        page = doc[i]
        bmp = page.render(scale=scale)
        images.append(bmp.to_pil())
    return images


# ---------------------------------------------------------------------------
# Extracción de palabras TSV
# ---------------------------------------------------------------------------

def _image_to_words(img: Image.Image) -> list[OcrWord]:
    config = _tess_setup()
    data = pytesseract.image_to_data(img, config=config, output_type=pytesseract.Output.DICT)
    words = []
    for i, text in enumerate(data["text"]):
        text = text.strip()
        if not text:
            continue
        conf = float(data["conf"][i])
        if conf < 0:
            continue
        words.append(OcrWord(
            text=text,
            conf=conf,
            x=int(data["left"][i]),
            y=int(data["top"][i]),
            w=int(data["width"][i]),
            h=int(data["height"][i]),
        ))
    return words


# ---------------------------------------------------------------------------
# Agrupar palabras en líneas visuales
# ---------------------------------------------------------------------------

def _group_lines(words: list[OcrWord]) -> list[list[OcrWord]]:
    """Agrupa palabras cuyo centro vertical difiere menos de 1.2× la altura media."""
    if not words:
        return []
    sorted_words = sorted(words, key=lambda w: (w.y, w.x))
    lines: list[list[OcrWord]] = []
    current: list[OcrWord] = [sorted_words[0]]
    for word in sorted_words[1:]:
        ref = current[-1]
        tolerance = max(ref.h, word.h) * 0.7
        if abs(word.cy - ref.cy) <= tolerance:
            current.append(word)
        else:
            lines.append(sorted(current, key=lambda w: w.x))
            current = [word]
    lines.append(sorted(current, key=lambda w: w.x))
    return lines


# ---------------------------------------------------------------------------
# Extracción de cantidad en una línea
# ---------------------------------------------------------------------------

def _near_cups_code(line: list[OcrWord], idx: int) -> bool:
    """True si hay un código CUPS conocido en la misma línea."""
    cups_pat = re.compile(r"9308\d\d|89150[89]")
    return any(cups_pat.search(w.text) for w in line)


def _clean_digit(text: str) -> Optional[int]:
    """
    Extrae un número 1-20 de un token aunque venga con ruido del escáner.
    Acepta: '4', '"4.', '-::4', '(4)', '4;', etc.
    Rechaza tokens donde el dígito es claramente un ítem/secuencia (ej: ':930860').
    """
    # Quitar todo lo que no sea dígito
    digits = re.sub(r"[^\d]", "", text)
    if not digits or len(digits) > 2:
        return None
    n = int(digits)
    if 1 <= n <= 20:
        return n
    return None


def _match_word_number(text: str) -> Optional[int]:
    """
    Acepta palabras numéricas con ruido del OCR, comparando la raíz.
    'EUATRO' → 'uatro' → no matchea 'cuatro', pero sí si removemos la C inicial.
    Estrategia: buscar la palabra numérica más larga que sea sub-cadena del token limpio.
    """
    clean = re.sub(r"[^a-záéíóúüñ]", "", text.lower())
    if len(clean) < 2:          # una letra suelta ('o', 'e') es ruido, no un número
        return None
    if clean in WORD_NUMBERS:
        return WORD_NUMBERS[clean]
    # Palabras de 4+ letras con un carácter mal leído ('EUATRO' → cuatro)
    if len(clean) >= 4:
        for word, val in WORD_NUMBERS.items():
            if len(word) >= 4 and _edit_distance_le1(clean, word):
                return val
    return None


def _edit_distance_le1(a: str, b: str) -> bool:
    """True si a y b difieren en a lo sumo una sustitución, inserción o borrado."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    if len(a) > len(b):
        a, b = b, a
    return any(a == b[:i] + b[i + 1:] for i in range(len(b)))


# Etiqueta impresa a la derecha de la cantidad en la fila del procedimiento
_ANCHOR = re.compile(r"^(POS|PBS)\b", re.I)


def _quantity_before_anchor(line: list[OcrWord]) -> tuple[Optional[int], Optional[OcrWord]]:
    """
    En la orden, la cantidad va justo antes de la etiqueta 'POS'/'PBS?':
        1  930860  ELECTROMIOGRAFIA ... (UNO O MAS  2  POS  930860
    Recorre hacia la izquierda desde el ancla, salta ruido sin letras ('+', 'AA')
    y se detiene en la primera palabra real de la descripción.
    """
    anchor_idx = next((i for i, w in enumerate(line) if _ANCHOR.match(w.text)), None)
    if anchor_idx is None:
        return None, None
    for word in reversed(line[:anchor_idx]):
        qty = _clean_digit(word.text)
        if qty is not None and not re.search(r"\d{3,}", word.text):
            return qty, word
        if len(re.sub(r"[^A-Za-zÁÉÍÓÚÑáéíóúñ]", "", word.text)) >= 3:
            break   # llegamos a la descripción sin encontrar cantidad
    return None, None


def _confirm_in_next_lines(lines: list[list[OcrWord]], start: int, qty: int) -> Optional[OcrWord]:
    """
    Debajo de la fila suele venir la cantidad repetida ('4 EXTREMIDADES', 'CUATRO').
    Devuelve la palabra que confirma el mismo valor, para subir la confianza.
    """
    for next_line in lines[start + 1 : start + 4]:
        text = " ".join(w.text for w in next_line)
        if any(info["pattern"].search(text) for info in PROCEDURES.values()):
            break
        for w in next_line:
            if _match_word_number(w.text) == qty or re.fullmatch(rf"\(?{qty}\)?[.,;]?", w.text):
                return w
    return None


def _find_quantity_in_line(
    line: list[OcrWord],
    require_high_conf: bool = False,
) -> tuple[Optional[int], str, Optional[OcrWord]]:
    """
    Devuelve (cantidad, unidad, word_fuente).
    require_high_conf=True: solo acepta tokens con conf >= 65 (para líneas de contexto).
    """
    unit_patterns = [
        (re.compile(r"extremidad", re.I), "extremidad"),
        (re.compile(r"nervio",      re.I), "nervio"),
        (re.compile(r"cita",        re.I), "cita"),
        (re.compile(r"sesion",      re.I), "sesión"),
        (re.compile(r"unidad",      re.I), "unidad"),
    ]

    candidates: list[tuple[int, str, OcrWord]] = []
    full_text = " ".join(w.text for w in line).lower()

    # unidad en la línea completa
    line_unit = ""
    for pat, label in unit_patterns:
        if pat.search(full_text):
            line_unit = label
            break

    has_cups = _near_cups_code(line, 0)

    for idx, word in enumerate(line):
        if require_high_conf and word.conf < 65:
            continue

        # Número arábigo limpio
        m = re.match(r"^\(?(\d{1,2})\)?[.,;]?$", word.text)
        if m:
            qty = int(m.group(1))
            if 1 <= qty <= 20:
                context = " ".join(w.text for w in line[idx:idx+4]).lower()
                unit = line_unit
                for pat, label in unit_patterns:
                    if pat.search(context):
                        unit = label
                        break
                prev_text = line[idx - 1].text.lower() if idx > 0 else ""
                labelled = bool(re.match(r"^(?:cantidad|cant)[.:]?$", prev_text))

                # Excluir número de ítem: es el primero o segundo token de la línea
                # y está a la izquierda del primer CUPS de la línea
                cups_words = [w2 for w2 in line if re.search(r"\d{5,6}", w2.text)]
                first_cups_x = min((w2.x for w2 in cups_words), default=9999)
                # (aunque la línea tenga unidad: el ítem siempre va antes del CUPS)
                is_item_number = word.x < first_cups_x and not labelled

                if not is_item_number and (unit or labelled or has_cups):
                    candidates.append((qty, unit, word))
            continue

        # Número arábigo con ruido (ej: '"4.', '-::4') — solo en línea con CUPS
        if has_cups:
            qty = _clean_digit(word.text)
            if qty is not None and qty != 1:  # excluir 1 suelto (muy ambiguo con ítem)
                # Verificar que no sea un código CUPS largo
                if not re.search(r"\d{5,}", word.text):
                    unit = line_unit
                    # Crear word sintético con conf reducida para que no gane sobre uno limpio
                    synthetic = OcrWord(word.text, min(word.conf, 55), word.x, word.y, word.w, word.h)
                    candidates.append((qty, unit, synthetic))
            continue

        # Palabra numérica (con tolerancia a ruido del OCR)
        qty = _match_word_number(word.text)
        if qty is not None:
            candidates.append((qty, line_unit, word))

    if not candidates:
        return None, "", None

    # Preferir: 1) con unidad, 2) palabra numérica (más confiable que dígito suelto), 3) mayor confianza
    with_unit  = [c for c in candidates if c[1]]
    # Detectar si un candidato viene de palabra numérica (no de regex de dígito)
    # Los dígitos limpios pasan el regex ^\(?\d\)?; las palabras no
    word_nums  = [c for c in candidates if not re.match(r"^\(?(\d{1,2})\)?[.,;]?$", c[2].text)]
    pool = with_unit or word_nums or candidates
    pool.sort(key=lambda c: c[2].conf, reverse=True)
    return pool[0][0], pool[0][1], pool[0][2]


# ---------------------------------------------------------------------------
# Búsqueda de CUPS en líneas y extracción de filas
# ---------------------------------------------------------------------------

def _extract_rows(lines: list[list[OcrWord]], page: int) -> list[OcrRow]:
    rows: list[OcrRow] = []
    seen_cups: set[int] = set()

    for line_idx, line in enumerate(lines):
        line_text = " ".join(w.text for w in line)

        matched_cups: list[int] = []
        for cups, info in PROCEDURES.items():
            if info["pattern"].search(line_text):
                matched_cups.append(cups)

        if not matched_cups:
            continue

        # Deduplicar: si ya encontramos este CUPS en la página, skip
        new_cups = [c for c in matched_cups if c not in seen_cups]
        if not new_cups:
            continue
        for c in new_cups:
            seen_cups.add(c)

        cups_val = new_cups[0] if len(new_cups) >= 1 else None
        _, unit, _ = _find_quantity_in_line(line)

        # 1) Columna de cantidad: el número justo antes de 'POS'/'PBS'
        qty, qty_word = _quantity_before_anchor(line)
        from_anchor = qty is not None
        if from_anchor:
            # Si debajo se repite el mismo valor, usar la lectura más confiable
            confirm = _confirm_in_next_lines(lines, line_idx, qty)
            if confirm is not None and confirm.conf > qty_word.conf:
                qty_word = OcrWord(qty_word.text, confirm.conf,
                                   qty_word.x, qty_word.y, qty_word.w, qty_word.h)
        else:
            # 2) Sin ancla: heurística por candidatos en la línea
            qty, unit2, qty_word = _find_quantity_in_line(line)
            unit = unit2 or unit

        # Si no hay cantidad confiable en la línea del CUPS,
        # buscar en las siguientes líneas (donde el escáner pone la cantidad en letras)
        if qty is None or qty_word is None or (qty_word.conf < 50 and not from_anchor):
            prev_qty, prev_unit, prev_word = qty, unit, qty_word
            for next_line in lines[line_idx + 1 : line_idx + 5]:
                # Saltar si la siguiente línea también tiene un CUPS (es otro procedimiento)
                next_text = " ".join(w.text for w in next_line)
                if any(info["pattern"].search(next_text) for info in PROCEDURES.values()):
                    break
                q2, u2, w2 = _find_quantity_in_line(next_line, require_high_conf=True)
                if q2 is not None and w2 is not None and w2.conf >= 60:
                    qty, unit, qty_word = q2, u2, w2
                    break
            # Si encontramos algo mejor, usarlo; si no, conservar el anterior
            if qty is None:
                qty, unit, qty_word = prev_qty, prev_unit, prev_word

        # bounding box de la línea
        xs = [w.x for w in line]
        ys = [w.y for w in line]
        x2s = [w.x + w.w for w in line]
        y2s = [w.y + w.h for w in line]
        row_box = (min(xs), min(ys), max(x2s) - min(xs), max(y2s) - min(ys))

        rows.append(OcrRow(
            cups=cups_val,
            quantity=qty,
            unit=unit,
            confidence=qty_word.conf if qty_word else 0.0,
            page=page,
            quantity_box=(qty_word.x, qty_word.y, qty_word.w, qty_word.h) if qty_word else None,
            row_box=row_box,
        ))

    return rows


# ---------------------------------------------------------------------------
# Extracción de documento y fecha del encabezado
# ---------------------------------------------------------------------------

def _extract_header(words: list[OcrWord], img_height: int) -> tuple[str, str, str]:
    """Devuelve (documento, fecha_iso, texto_raw) del encabezado (mitad superior)."""
    header_words = [w for w in words if w.y < img_height * 0.55]
    text = " ".join(w.text for w in header_words)

    # Documento: busca patrones CC/TI/CE seguido de número, o "Dcto:" + número
    doc = ""
    m = re.search(r"(?:Dcto|CC|TI|CE)\s*[:\-.]?\s*(\d{5,12})", text, re.I)
    if m:
        doc = m.group(1)

    # Fecha: dd/mm/yyyy — toma la primera que aparezca en el encabezado
    date_iso = ""
    m = re.search(r"\b(\d{2})/(\d{2})/(20\d{2})\b", text)
    if m:
        date_iso = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"

    return doc, date_iso, text


# ---------------------------------------------------------------------------
# Punto de entrada principal
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Segunda lectura con RapidOCR (PaddleOCR en ONNX, CPU)
# La orden escribe la cantidad dos veces: el dígito en la fila del CUPS y
# la palabra ("CUATRO") justo debajo. Tesseract lee bien el dígito y su
# posición; RapidOCR lee mucho mejor la palabra. Si coinciden, es confiable.
# ---------------------------------------------------------------------------

_rapid_engine = None
_rapid_lock = threading.Lock()


def _rapid_words(img: Image.Image) -> list[OcrWord]:
    """Cajas de RapidOCR como OcrWord (conf 0-100). Lista vacía si no está instalado."""
    global _rapid_engine
    try:
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return []
    with _rapid_lock:   # un solo motor en memoria; ONNX ya usa todos los núcleos
        if _rapid_engine is None:
            _rapid_engine = RapidOCR()
        result, _ = _rapid_engine(np.array(img.convert("RGB")))
    words = []
    for box, text, score in result or []:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        words.append(OcrWord(text.strip(), float(score) * 100,
                             int(min(xs)), int(min(ys)),
                             int(max(xs) - min(xs)), int(max(ys) - min(ys))))
    return words


def _rapid_quantity(row: OcrRow, rapid: list[OcrWord], next_row_y: Optional[int]) -> Optional[OcrWord]:
    """
    Busca, debajo de la fila del CUPS y en la columna de cantidad, una caja de
    RapidOCR que sea solo un número ('CUATRO', 'DOS.', '4').
    """
    rx, ry, rw, rh = row.row_box
    top, bottom = ry - rh, ry + rh * 4
    if next_row_y is not None:
        bottom = min(bottom, next_row_y - 2)

    # Columna de cantidad: alrededor del dígito de Tesseract, o a la izquierda de 'POS'
    if row.quantity_box:
        qx, _, qw, _ = row.quantity_box
        col = (qx + qw / 2 - 130, qx + qw / 2 + 130)
    else:
        pos = [w for w in rapid if re.search(r"\b(POS|PBS)\b", w.text, re.I) and top <= w.y <= ry + rh * 2]
        if not pos:
            return None
        col = (pos[0].x - 220, pos[0].x + 30)

    best = None
    for w in rapid:
        if not (top <= w.y <= bottom and col[0] <= w.cx <= col[1]):
            continue
        if _box_number(w.text) is None:
            continue
        if best is None or w.conf > best.conf:
            best = w
    return best


def _box_number(text: str) -> Optional[int]:
    """Número si la caja entera es una cantidad: 'CUATRO', 'DOS.', '(4)'. Si no, None."""
    t = text.strip(" .,:;-()*'\"")
    if re.fullmatch(r"\d{1,2}", t):
        n = int(t)
        return n if 1 <= n <= 20 else None
    if " " in t:
        return None
    return _match_word_number(t)


def _cross_check(row: OcrRow, rapid_word: Optional[OcrWord]) -> None:
    """Combina la lectura de Tesseract con la de RapidOCR en la misma fila."""
    row.qty_tesseract = row.quantity
    row.qty_rapidocr = _box_number(rapid_word.text) if rapid_word else None
    t, r = row.qty_tesseract, row.qty_rapidocr

    if r is None:
        row.check = "solo_tesseract"
        return
    rbox = (rapid_word.x, rapid_word.y, rapid_word.w, rapid_word.h)
    if t is None:
        row.check = "solo_rapidocr"
        row.quantity, row.confidence, row.quantity_box = r, rapid_word.conf, rbox
    elif t == r:
        row.check = "coincide"
        row.confidence = max(row.confidence, rapid_word.conf)
    else:
        row.check = "difiere"
        if rapid_word.conf >= row.confidence:
            row.quantity, row.quantity_box = r, rbox
        row.confidence = min(row.confidence, rapid_word.conf, 40.0)   # forzar revisión


def scan_pdf(pdf_path: str) -> OcrResult:
    import base64
    from io import BytesIO

    images = _pdf_to_images(pdf_path)
    all_rows: list[OcrRow] = []
    pages_out: list[dict] = []
    document = ""
    order_date = ""
    raw_header = ""

    for page_idx, img in enumerate(images):
        words = _image_to_words(img)
        lines = _group_lines(words)
        rows = _extract_rows(lines, page_idx)

        rapid = _rapid_words(img) if rows or page_idx == 0 else []
        for i, row in enumerate(rows):
            next_y = rows[i + 1].row_box[1] if i + 1 < len(rows) else None
            _cross_check(row, _rapid_quantity(row, rapid, next_y))
        all_rows.extend(rows)

        if page_idx == 0:
            document, order_date, raw_header = _extract_header(words, img.height)
            if rapid and not (document and order_date):
                # Respaldo: mismas reglas sobre el texto de RapidOCR
                doc2, date2, _ = _extract_header(rapid, img.height)
                document = document or doc2
                order_date = order_date or date2

        buf = BytesIO()
        img.save(buf, format="PNG")
        pages_out.append({
            "image_b64": base64.b64encode(buf.getvalue()).decode(),
            "width": img.width,
            "height": img.height,
        })

    return OcrResult(
        pages=pages_out,
        rows=all_rows,
        document=document,
        order_date=order_date,
        raw_header=raw_header,
    )
