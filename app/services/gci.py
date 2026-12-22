"""
Conexión de solo lectura a GCI (Firebird, dialecto 1).

Lógica confirmada con datos reales (SESION=466769):
- La cantidad autorizada vive en HISSESIONESCUPS.HISCANTIDAD.
- En GCI el CUPS de Neuroconducción es siempre 891509 (no 930893).
- 930893 puede aparecer en la orden impresa; se mapea a 891509 para la búsqueda.
- Citas (CIT_CITA) se muestran como información adicional, no como fuente de cantidad.
"""

from __future__ import annotations

import os
from typing import Any

import fdb

# Mapeo CUPS-orden → CUPS-GCI (confirmado en GCI)
# Una orden puede traer 930893 pero GCI lo registra como 891509
CUPS_MAP = {
    930860: 930860,   # Electromiografía — igual en ambos lados
    891509: 891509,   # Neuroconducción
    891508: 891509,   # variante
    930893: 891509,   # CUPS de la orden impresa → GCI usa 891509
}

# Códigos de GE_CODIGOS.CODCUPS que GCI usa para EMG/NC → CUPS canónico.
# T10832 y 891502 son códigos alternos vistos en sesiones desde sep-2026.
GCI_CODES = {
    "930860": 930860,
    "T10832": 930860,   # ELECTROMIOGRAFIA POR CADA EXTREMIDAD
    "891509": 891509,
    "891508": 891509,
    "891502": 891509,   # NEUROCONDUCCION POR CADA EXTREMIDAD
}
_CODES_SQL = ", ".join(f"'{c}'" for c in GCI_CODES)

# Nombre para mostrar por CUPS de GCI
CUPS_NAME = {
    930860: "Electromiografía (cada extremidad)",
    891509: "Neuroconducción (cada nervio)",
}

ESTADO = {
    0: "Asignada",
    1: "Cancelada",
    2: "Atendida",
    3: "Incumplida",
    4: "Reprogramada",
    5: "Queja",
}


def _connect() -> fdb.Connection:
    host     = os.environ["GCI_HOST"]
    port     = os.environ.get("GCI_PORT", "3050")
    database = os.environ["GCI_DATABASE"]
    user     = os.environ["GCI_USER"]
    password = os.environ["GCI_PASSWORD"]
    charset  = os.environ.get("GCI_CHARSET", "UTF8")
    return fdb.connect(dsn=f"{host}/{port}:{database}",
                       user=user, password=password,
                       charset=charset, sql_dialect=1)


def existing_patient(candidates: list[str]) -> str | None:
    """Primer documento de la lista que existe como paciente en GCI."""
    if not candidates:
        return None
    conn = _connect()
    try:
        cur = conn.cursor()
        for doc in candidates:
            cur.execute("SELECT FIRST 1 1 FROM GE_TERCEROS WHERE TERNITCC = ?", [doc])
            if cur.fetchone():
                return doc
        return None
    finally:
        conn.close()


def query_order(document: str, order_date: str | None = None) -> list[dict[str, Any]]:
    """
    Busca las sesiones (HISSESIONES) de EMG/NC del paciente y extrae HISCANTIDAD
    por CUPS (la cantidad autorizada en la orden).

    No filtra por fecha en SQL: en GCI la HISFECHAOPS a veces no es la fecha
    impresa en la orden (se registró otra o el OCR tomó otra fecha del PDF).
    Trae todas y las ordena: primero la de fecha exacta, luego la más cercana.

    Retorna lista de sesiones, cada una con:
        session_id, ops (nro autorización), fecha_orden,
        dias_diferencia (fecha GCI - fecha orden; None si no hay fecha de orden),
        cups_quantities: [{cups, codigo_gci, nombre, cantidad}],
        citas:           [{citid, fecha, estado, estado_nombre, cups_list}]
    """
    params: list[Any] = [document]

    # Paso 1: sesiones con EMG o Neuroconducción
    sql_sessions = f"""
        SELECT DISTINCT S.HISIDSESION, S.HISNROOPS, S.HISFECHAOPS, S.HISNROSESIONES
        FROM HISSESIONES S
        JOIN GE_TERCEROS P ON P.TERID = S.HISPACIENTE
        WHERE P.TERNITCC = ?
          AND EXISTS (
              SELECT 1 FROM HISSESIONESCUPS D
              JOIN GE_CODIGOS G ON G.CODID = D.HISCODIGO
              WHERE D.HISIDSESION = S.HISIDSESION
                AND G.CODCUPS IN ({_CODES_SQL})
          )
        ORDER BY S.HISFECHAOPS DESC, S.HISIDSESION DESC
    """
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(sql_sessions, params)
        sessions_raw = cur.fetchall()

        results = []
        for sess in sessions_raw:
            session_id   = sess[0]
            ops          = (sess[1] or "").strip()
            fecha_orden  = str(sess[2])[:10] if sess[2] else ""
            nro_sesiones = sess[3]  # hipótesis: sesiones autorizadas (pendiente confirmar)

            # Paso 2: cantidades autorizadas por CUPS
            cur.execute(f"""
                SELECT G.CODCUPS, G.CODNOMBRE, D.HISCANTIDAD
                FROM HISSESIONESCUPS D
                JOIN GE_CODIGOS G ON G.CODID = D.HISCODIGO
                WHERE D.HISIDSESION = ?
                  AND G.CODCUPS IN ({_CODES_SQL})
                ORDER BY D.HISREGISTRO
            """, [session_id])
            cups_rows = cur.fetchall()
            cups_quantities = [
                {
                    "cups":       GCI_CODES[(r[0] or "").strip()],   # canónico 930860 / 891509
                    "codigo_gci": (r[0] or "").strip(),
                    "nombre":     (r[1] or "").strip(),
                    "cantidad":   int(r[2]) if r[2] is not None else None,
                }
                for r in cups_rows
            ]

            # Paso 3: citas asociadas a esta sesión
            cur.execute("""
                SELECT C.CITID, C.CITFECHA, C.CITESTADO,
                       C.CITCUPSQX, C.CITCUP1QX, C.CITCUP2QX
                FROM CIT_CITA C
                JOIN HISSESIONESCITAS SC ON SC.HISCITID = C.CITID
                WHERE SC.HISIDSESION = ?
                ORDER BY C.CITFECHA, C.CITID
            """, [session_id])
            cita_rows = cur.fetchall()
            citas = []
            for c in cita_rows:
                cups_list = [int(x) for x in [c[3], c[4], c[5]] if x]
                citas.append({
                    "citid":        int(c[0]),
                    "fecha":        str(c[1])[:10] if c[1] else "",
                    "estado":       int(c[2]) if c[2] is not None else None,
                    "estado_nombre": ESTADO.get(int(c[2]) if c[2] is not None else -1, "?"),
                    "cups_list":    cups_list,
                })

            results.append({
                "session_id":    session_id,
                "ops":           ops,
                "fecha_orden":   fecha_orden,
                "dias_diferencia": _days_between(order_date, fecha_orden),
                "nro_sesiones":  nro_sesiones,  # pendiente validar
                "cups_quantities": cups_quantities,
                "citas":         citas,
            })

        # Fecha exacta primero, luego la más cercana; sin fecha de orden, la más reciente
        if order_date:
            results.sort(key=lambda s: abs(s["dias_diferencia"])
                         if s["dias_diferencia"] is not None else 10**6)
        return results
    finally:
        conn.close()


def _days_between(order_date: str | None, gci_date: str) -> int | None:
    """Días de la fecha de la orden a la fecha GCI (positivo = GCI posterior)."""
    from datetime import date
    if not order_date or not gci_date:
        return None
    try:
        return (date.fromisoformat(gci_date) - date.fromisoformat(order_date)).days
    except ValueError:
        return None
