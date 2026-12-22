"""
Lectura de órdenes médicas desde la capa de texto que deja el escáner.

El escáner ya hace el OCR, así que no se corre Tesseract ni RapidOCR:
pypdfium2 lee el texto embebido y aquí solo se interpreta.

El escáner entrega el texto DESORDENADO ("Dcto:" puede quedar lejos de su
número, y "2 POS / DOS" al final de la hoja), así que no se busca por orden de
lectura sino por posición en la hoja. Todas las órdenes usan esta plantilla:

    21/04/2026 08:05                                  <- fecha (se repite 4 veces)
    Paciente:  Registro: ( 1234567 ) NOMBRE     Dcto: 12345678
    It CUPS    Descripcion                       #    PBS?  Código Interno
    1  930860  ELECTROMIOGRAFIA EN CADA ...      2    POS   930860
               MUSCULOS)                         DOS

La cantidad sale dos veces, en número y en letras: si coinciden, es confiable.
"""

from __future__ import annotations

import base64
import re
import unicodedata
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from io import BytesIO
from statistics import median
from typing import NamedTuple, Optional

import pypdfium2 as pdfium

from .gci import CUPS_MAP

MAX_PAGES = 5
VIEW_DPI = 150

WORD_NUMBERS = {
    "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5,
    "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
    "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15,
}

# Letras que el OCR del escáner confunde con dígitos
_LOOKALIKE = {"O": "0", "o": "0", "Q": "0", "D": "0", "Ó": "0", "G": "06", "I": "1", "l": "1",
              "i": "1", "|": "1", "!": "1", "/": "1", "Z": "2", "S": "5", "s": "5",
              "B": "8", "&": "8", "b": "6"}

# Distancias de la plantilla en puntos, desde el inicio de la columna
# Descripcion, para una hoja carta. Se escalan si la orden sale reducida.
_COL_CUPS = -48
_COL_POS = 297
_COL_CODE = 336
_QTY_FROM, _QTY_TO = 256, 295
_SAME_LINE = 6          # tolerancia vertical para "misma línea"


class Word(NamedTuple):
    text: str
    x0: float
    y0: float           # y crece hacia abajo
    x1: float
    y1: float

    @property
    def cx(self): return (self.x0 + self.x1) / 2

    @property
    def cy(self): return (self.y0 + self.y1) / 2


@dataclass
class OcrRow:
    cups: int
    quantity: Optional[int]
    unit: str
    confidence: float
    page: int
    quantity_box: Optional[tuple]   # (x, y, w, h) en píxeles de la imagen
    row_box: Optional[tuple]
    qty_digit: Optional[int] = None
    qty_word: Optional[int] = None
    check: str = "solo_digito"      # coincide | difiere | solo_digito | solo_letras | sin_cantidad


@dataclass
class OcrResult:
    pages: list[dict]
    rows: list[OcrRow]
    document: str
    document_candidates: list[str]
    order_date: str
    raw_header: str


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def _letters(text: str) -> str:
    return re.sub(r"[^a-z]", "", _fold(text))


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _lines(text: str) -> list[tuple[int, str]]:
    return [(m.start(), m.group()) for m in re.finditer(r"[^\r\n]+", text)]


def _page_text(page) -> tuple[str, object]:
    textpage = page.get_textpage()
    return textpage.get_text_range(), textpage


def _words(text: str, textpage, page_h: float) -> list[Word]:
    words = []
    for m in re.finditer(r"\S+", text):
        boxes = [textpage.get_charbox(i) for i in range(m.start(), m.end())]
        words.append(Word(m.group(),
                          min(b[0] for b in boxes), page_h - max(b[3] for b in boxes),
                          max(b[2] for b in boxes), page_h - min(b[1] for b in boxes)))
    return words


def _box(words: list[Word], scale: float) -> tuple:
    """Caja (x, y, w, h) en píxeles que encierra las palabras."""
    left, top = min(w.x0 for w in words), min(w.y0 for w in words)
    right, bottom = max(w.x1 for w in words), max(w.y1 for w in words)
    pad = 3
    return (round(left * scale) - pad, round(top * scale) - pad,
            round((right - left) * scale) + 2 * pad, round((bottom - top) * scale) + 2 * pad)


# ---------------------------------------------------------------------------
# Procedimientos y cantidades
# ---------------------------------------------------------------------------

def _keyword(word: Word) -> str:
    """'emg' / 'nc' si la palabra es el nombre del procedimiento."""
    letters = _letters(word.text)
    if len(letters) >= 9:
        for kind, name in (("emg", "electromiografia"), ("nc", "neuroconduccion")):
            if _similar(letters, name) >= 0.7:
                return kind
    return ""


def _code(word: Word) -> Optional[int]:
    """CUPS de 6 dígitos, tolerando puntuación y letras confundidas."""
    if sum(c.isdigit() for c in word.text) < 4:
        return None
    options = document_candidates(word.text)
    return int(options[0]) if options and len(options[0]) == 6 else None


def _is_pos(word: Word) -> bool:
    return bool(re.fullmatch(r"p[o0q][s5]\w?|pbs", re.sub(r"[^a-z0-9]", "", _fold(word.text))))


def _resolve_cups(codes: list[int], kind: str) -> int:
    """Solo se ordenan dos procedimientos: decide el nombre que sigue al código
    y, si no se lee, el CUPS conocido más parecido a los leídos."""
    if kind:
        return {"emg": 930860, "nc": 891508}[kind]
    return max(CUPS_MAP, key=lambda k: max(
        sum(a == b for a, b in zip(str(k), str(code))) for code in codes))


def _word_number(word: Word) -> Optional[int]:
    """Cantidad en letras, tolerando errores del OCR (DbS, CUÁT4RO, cuTRAo)."""
    letters = _letters(word.text)
    if len(letters) < 3:
        return None
    scores = {}
    for name, n in WORD_NUMBERS.items():
        scores[n] = max(scores.get(n, 0), _similar(letters, name))
    best = max(scores.values())
    winners = [n for n, s in scores.items() if s == best]
    return winners[0] if best >= 0.66 and len(winners) == 1 else None


def _find_row_lines(words: list[Word]) -> list[list[tuple[str, Word]]]:
    """Líneas de la tabla: las que tienen al menos dos señales entre CUPS,
    nombre del procedimiento, POS y Código Interno."""
    signals = []
    for w in words:
        kind = "kw" if _keyword(w) else "pos" if _is_pos(w) else "code" if _code(w) else ""
        if kind:
            signals.append((kind, w))
    signals.sort(key=lambda s: s[1].cy)
    groups: list[list[tuple[str, Word]]] = []
    for s in signals:
        if groups and s[1].cy - median(g[1].cy for g in groups[-1]) <= _SAME_LINE:
            groups[-1].append(s)
        else:
            groups.append([s])
    return [g for g in groups
            if len({k for k, _ in g}) >= 2 or sum(k == "code" for k, _ in g) >= 2]


def _extract_rows(words: list[Word], page_idx: int, scale: float) -> list[OcrRow]:
    groups = _find_row_lines(words)
    if not groups:
        return []

    # Escala de la plantilla: distancia CUPS -> Código Interno, o nombre -> POS
    ratios = []
    for g in groups:
        codes = sorted(w.x0 for k, w in g if k == "code")
        kws = [w.x0 for k, w in g if k == "kw"]
        pos = [w.x0 for k, w in g if k == "pos"]
        if len(codes) >= 2:
            ratios.append((codes[-1] - codes[0]) / (_COL_CODE - _COL_CUPS))
        if kws and pos and pos[-1] > kws[0]:
            ratios.append((pos[-1] - kws[0]) / _COL_POS)
    k = median(ratios) if ratios else 1.0

    # Inicio de la columna Descripcion, según cada señal
    starts = []
    for g in groups:
        for kind, w in g:
            if kind == "pos":
                starts.append(w.x0 - _COL_POS * k)
        codes = sorted((w.x0 for kind, w in g if kind == "code"))
        if len(codes) >= 2:
            starts.append(codes[0] - _COL_CUPS * k)
        elif not any(kind == "pos" for kind, _ in g):
            starts.extend(w.x0 for kind, w in g if kind == "kw")
    desc_x = median(starts)
    qty_words = [w for w in words if desc_x + _QTY_FROM * k <= w.cx <= desc_x + _QTY_TO * k]

    rows = []
    for g in groups:
        y = median(w.cy for _, w in g)
        kind = next((_keyword(w) for s, w in g if s == "kw"), "")
        codes = [_code(w) for s, w in sorted(g, key=lambda s: s[1].x0) if s == "code"]
        cups = _resolve_cups(codes, kind)

        # Número: misma línea. Si hay ruido, el más pegado al inicio de la columna
        digits = []
        for w in qty_words:
            clean = re.sub(r"\W|_", "", w.text)
            if abs(w.cy - y) <= _SAME_LINE and re.fullmatch(r"\d{1,2}", clean) and int(clean):
                digits.append((abs(w.x0 - (desc_x + 265 * k)), int(clean), w))
        digit, digit_w = min(digits)[1:] if digits else (None, None)

        # Letras: justo debajo del número
        below = sorted((w for w in qty_words if 3 * k < w.cy - y <= 20 * k), key=lambda w: w.cy)
        word, word_w = next(((n, w) for w in below if (n := _word_number(w))), (None, None))

        if digit and word:
            check = "coincide" if digit == word else "difiere"
        else:
            check = "solo_digito" if digit else "solo_letras" if word else "sin_cantidad"
        if check == "sin_cantidad" and not kind and not set(codes) & set(CUPS_MAP):
            continue        # ruido: registro médico, horas, sellos
        found = [w for w in (digit_w, word_w) if w]
        rows.append(OcrRow(
            cups=cups, quantity=digit or word,
            unit=next((n.upper() for n, v in WORD_NUMBERS.items() if v == word and n != "uno"), ""),
            confidence={"coincide": 100, "difiere": 30, "sin_cantidad": 0}.get(check, 70),
            page=page_idx,
            quantity_box=_box(found, scale) if found else None,
            row_box=_box([w for _, w in g], scale),
            qty_digit=digit, qty_word=word, check=check,
        ))
    return rows


# ---------------------------------------------------------------------------
# Encabezado: documento y fecha
# ---------------------------------------------------------------------------

def document_candidates(raw: str) -> list[str]:
    """Posibles lecturas numéricas de un documento con letras confundidas."""
    options = [""]
    for ch in raw:
        digits = ch if ch.isdigit() else _LOOKALIKE.get(ch, "")
        if digits:
            options = [o + d for o in options for d in digits][:8]
    return options if options != [""] else []


def _extract_document(words: list[Word]) -> list[str]:
    """Número a la derecha en la línea 'Registro: ( ... ) NOMBRE   Dcto: ...'."""
    labels = [w for w in words if _similar(_letters(w.text), "registro") >= 0.8]
    labels += [w for w in words if _similar(_letters(w.text), "dcto") >= 0.75]
    for label in labels:
        is_dcto = len(_letters(label.text)) <= 5
        line = sorted((w for w in words if abs(w.cy - label.cy) <= _SAME_LINE + 2
                       and w.x0 > label.x0), key=lambda w: w.x0)
        # Pedazos numéricos; se unen los que el OCR partió ("3861` 0420")
        pieces: list[list[Word]] = []
        for w in line:
            digits = sum(c.isdigit() for c in w.text)
            if digits < 3 or digits < len(w.text) * 0.6:
                continue
            if pieces and w.x0 - pieces[-1][-1].x1 < 10:
                pieces[-1].append(w)
            else:
                pieces.append([w])
        if not is_dcto:      # descartar el número de Registro, que va entre paréntesis
            start = label.x1 + 3 * (label.x1 - label.x0)
            pieces = [p for p in pieces if p[0].x0 > start]
        for piece in reversed(pieces):
            options = document_candidates("".join(w.text for w in piece))
            if options and 5 <= len(options[0]) <= 11:
                return options
    return []


_DATE = re.compile(r"(?<!\d)(\w{2})[/%¡jJf|;17] ?(\w{2})[/%¡jJf|;17] ?(2\w{2}[\w&])")


def _extract_date(text: str) -> str:
    """La fecha sale cuatro veces (arriba a la izquierda, Fecha, F. Aprueba e
    Impresión). Se vota día, mes y año por separado para corregir errores."""
    clean = re.sub(r"[`'\"^°.,:=~\[\]]", "", text.replace("Ó", "O").replace("o", "O"))
    votes = (Counter(), Counter(), Counter())
    for m in _DATE.finditer(clean):
        parts = [p.replace("O", "0") for p in m.groups()]
        for counter, part, low, high in zip(votes, parts, (1, 1, 2000), (31, 12, 2099)):
            if re.fullmatch(r"[0-9]+", part) and low <= int(part) <= high:
                counter[int(part)] += 1
    if not all(votes):
        return ""
    day, month, year = (c.most_common(1)[0][0] for c in votes)
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def _require_text(text: str) -> None:
    if len(re.findall(r"\w", text)) < 30:
        raise ValueError("El PDF no trae texto OCR. Escanéalo con la opción de OCR activada.")


def scan_pdf(pdf_path: str) -> OcrResult:
    rows: list[OcrRow] = []
    pages_out: list[dict] = []
    docs: list[str] = []
    order_date = raw_header = ""
    scale = VIEW_DPI / 72

    with closing(pdfium.PdfDocument(pdf_path)) as pdf:
        for page_idx in range(min(len(pdf), MAX_PAGES)):
            with closing(pdf[page_idx]) as page:
                text, textpage = _page_text(page)
                if page_idx == 0:
                    _require_text(text)
                    raw_header = text[:1500]
                words = _words(text, textpage, page.get_height())
                textpage.close()
                docs = docs or _extract_document(words)
                order_date = order_date or _extract_date(text)
                rows.extend(_extract_rows(words, page_idx, scale))

                img = page.render(scale=scale).to_pil()
                buf = BytesIO()
                img.save(buf, format="PNG")
                pages_out.append({
                    "image_b64": base64.b64encode(buf.getvalue()).decode(),
                    "width": img.width, "height": img.height,
                })

    if not rows and not docs and not order_date:
        raise ValueError("El texto del PDF no se entiende. Revisa que la hoja no esté "
                         "al revés y vuelve a escanearla con OCR.")

    return OcrResult(pages=pages_out, rows=rows, document=docs[0] if docs else "",
                     document_candidates=docs,
                     order_date=order_date, raw_header=raw_header)


# ---------------------------------------------------------------------------
# Ranking de médicos ordenantes
# ---------------------------------------------------------------------------

def identify_prescriber(lines: list[str]) -> str:
    candidates, confirmed = {}, {}
    for text in lines:
        match = re.search(
            r"\b(?:m.dico(?:\s+(?:tratante|ordenante|solicitante))?|profesional\s+(?:tratante|ordenante|solicitante))\s*[:.]\s*(.+)",
            text, re.I,
        )
        if not match:
            continue
        name = re.split(r"\b(?:Triage|Registro|Reg\.?\s*M[eé]d|Firma|Especialidad|Paciente|Fecha|RM)\b|[|\d]",
                        match.group(1), maxsplit=1, flags=re.I)[0]
        name = re.sub(r"^\s*Dr(?:a)?\.?\s+", "", name, flags=re.I)
        name = " ".join(re.findall(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*", name))
        if 2 <= len(name.split()) <= 8 and sum(len(part) >= 3 for part in name.split()) >= 2:
            candidates[name.casefold()] = name
            if re.search(r"\bTriage\b", match.group(1), re.I):
                confirmed[name.casefold()] = name
    if len(confirmed) == 1:
        return next(iter(confirmed.values()))
    return next(iter(candidates.values())) if len(candidates) == 1 else ""


def scan_prescribers(pdf_path: str) -> list[dict]:
    orders = []
    with closing(pdfium.PdfDocument(pdf_path)) as pdf:
        if len(pdf) > 50:
            raise ValueError("El ranking admite PDF de hasta 50 páginas.")
        for index in range(len(pdf)):
            with closing(pdf[index]) as page:
                text, textpage = _page_text(page)
                textpage.close()
            if index == 0:
                _require_text(text)
            if not re.search(r"\b(?:orden\s+(?:m[eé]dica|externa|de\s+medicina)|plan\s+de\s+manejo\s+externo)\b", text, re.I):
                continue
            number = re.search(r"\borden\s+m[eé]dica\s+(\d{4,})\b|\borden\s+de\s+medicina.{0,30}?n[oº°][.;:]?\s*(\d{4,})\b", text, re.I)
            orders.append({
                "page": index + 1,
                "physician": identify_prescriber([line for _, line in _lines(text)]),
                "number": next((p for p in number.groups() if p), "") if number else "",
            })
    return orders
