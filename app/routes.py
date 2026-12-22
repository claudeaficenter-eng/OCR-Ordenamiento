"""Rutas Flask de la aplicación."""

from __future__ import annotations

import uuid
from pathlib import Path

from flask import Blueprint, jsonify, render_template, request

from .services.gci import query_order, existing_patient, CUPS_MAP
from .services.ocr import scan_pdf, scan_prescribers

bp = Blueprint("main", __name__)

UPLOAD_DIR = Path(__file__).parent.parent / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
MAX_MB = 12


@bp.get("/")
def index():
    return render_template("index.html")


@bp.post("/ocr")
def ocr():
    if "pdf" not in request.files:
        return jsonify({"error": "Sin archivo PDF"}), 400
    f = request.files["pdf"]
    if not f.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Solo se aceptan archivos PDF"}), 400

    tmp_path = UPLOAD_DIR / f"{uuid.uuid4()}.pdf"
    try:
        f.save(tmp_path)
        if tmp_path.stat().st_size > MAX_MB * 1024 * 1024:
            return jsonify({"error": f"El PDF supera {MAX_MB} MB"}), 400

        result = scan_pdf(str(tmp_path))

        # Confirmar el documento en GCI: resuelve letras ambiguas y detecta
        # dígitos mal leídos. None = GCI no respondió, no se pudo confirmar.
        document = result.document
        document_in_gci = None
        if result.document_candidates:
            try:
                found = existing_patient(result.document_candidates)
                document_in_gci = found is not None
                document = found or document
            except Exception:
                pass

        rows_out = []
        for row in result.rows:
            rows_out.append({
                "cups":         row.cups,
                # Mapear al CUPS de GCI para que el contraste sea directo
                "cups_gci":     CUPS_MAP.get(row.cups, row.cups),
                "quantity":     row.quantity,
                "unit":         row.unit,
                "confidence":   round(row.confidence, 1),
                "page":         row.page,
                "quantity_box": row.quantity_box,
                "row_box":      row.row_box,
                "qty_digit":    row.qty_digit,
                "qty_word":     row.qty_word,
                "check":         row.check,
            })

        return jsonify({
            "document":   document,
            "document_in_gci": document_in_gci,
            "order_date": result.order_date,
            "rows":       rows_out,
            "pages":      result.pages,
            "raw_header": result.raw_header,
        })

    except ValueError as e:
        return jsonify({"error": str(e)}), 422
    except Exception as e:
        return jsonify({"error": f"Error OCR: {e}"}), 500
    finally:
        tmp_path.unlink(missing_ok=True)


@bp.post("/medicos")
def medicos():
    pdf = request.files.get("pdf")
    if not pdf or not pdf.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Selecciona un PDF."}), 400

    tmp_path = UPLOAD_DIR / f"{uuid.uuid4()}.pdf"
    try:
        pdf.save(tmp_path)
        if tmp_path.stat().st_size > 40 * 1024 * 1024:
            return jsonify({"error": "El PDF supera 40 MB."}), 400
        try:
            return jsonify({"orders": scan_prescribers(str(tmp_path))})
        except ValueError as error:
            return jsonify({"error": str(error)}), 422
        except Exception:
            return jsonify({"error": "No se pudo leer el PDF con OCR."}), 422
    finally:
        tmp_path.unlink(missing_ok=True)


@bp.post("/gci")
def gci():
    data = request.get_json(force=True) or {}
    document   = (data.get("document") or "").strip()
    order_date = (data.get("order_date") or "").strip() or None

    if not document:
        return jsonify({"error": "Ingresa el número de documento"}), 400

    try:
        sessions = query_order(document, order_date)
        return jsonify({"sessions": sessions})
    except Exception as e:
        return jsonify({"error": f"GCI no respondió: {e}"}), 503
