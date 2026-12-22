/* ── Auditoría GCI ────────────────────────────────────────────────────────── */
"use strict";

const $ = id => document.getElementById(id);

// Elementos
const pdfInput    = $("pdf-input");
const dropZone    = $("drop-zone");
const fileName    = $("file-name");
const cardGci     = $("card-gci");
const docInput    = $("doc-input");
const dateInput   = $("date-input");
const btnConsult  = $("btn-consultar");
const spinner     = $("spinner");
const spinnerMsg  = $("spinner-msg");
const errorBox    = $("error-box");
const errorMsg    = $("error-msg");
const cardResult  = $("card-result");
const procCards   = $("proc-cards");
const gciDetail   = $("gci-detail");
const pdfSidebar  = $("pdf-sidebar");
const pdfOverlay  = $("pdf-overlay");
const pdfViewer   = $("pdf-viewer");
const btnVerPdf   = $("btn-ver-pdf");

let ocrData = null;

// ── CUPS conocidos ───────────────────────────────────────────────────────────
const PROCS = [
  {
    cups_orden: 930860, cups_gci: 930860,
    nombre: "Electromiografía",
    icon: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>`,
  },
  {
    cups_orden: 930893, cups_gci: 891509,
    nombre: "Neuroconducción",
    icon: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 3H5a2 2 0 0 0-2 2v4m6-6h10a2 2 0 0 1 2 2v4M9 3v18m0 0h10a2 2 0 0 0 2-2V9M9 21H5a2 2 0 0 1-2-2V9m0 0h18"/></svg>`,
  },
];

// ── Drag & drop ──────────────────────────────────────────────────────────────
dropZone.addEventListener("dragover", e => { e.preventDefault(); dropZone.classList.add("drag-over"); });
dropZone.addEventListener("dragleave", () => dropZone.classList.remove("drag-over"));
dropZone.addEventListener("drop", e => {
  e.preventDefault(); dropZone.classList.remove("drag-over");
  if (e.dataTransfer.files[0]) handleFile(e.dataTransfer.files[0]);
});
pdfInput.addEventListener("change", () => { if (pdfInput.files[0]) handleFile(pdfInput.files[0]); });

// ── Cargar PDF ───────────────────────────────────────────────────────────────
async function handleFile(file) {
  if (!file.name.toLowerCase().endsWith(".pdf")) { showError("Solo se aceptan archivos PDF."); return; }

  dropZone.classList.add("has-file");
  fileName.textContent = "✓  " + file.name;
  hideError(); showSpinner("Leyendo PDF…"); hideResult();
  // Que no queden datos de la orden anterior
  ocrData = null; docInput.value = ""; dateInput.value = "";

  const form = new FormData();
  form.append("pdf", file);
  try {
    const res  = await fetch("/ocr", { method: "POST", body: form });
    const json = await res.json();
    if (!res.ok) { showError(json.error || "Error en OCR"); return; }
    ocrData = json;
    buildPdfViewer(json.pages, json.rows);
    docInput.value  = json.document;
    dateInput.value = json.order_date;
    const avisos = [];
    if (!json.document) avisos.push("No se encontró el documento en el PDF: escríbelo.");
    else if (json.document_in_gci === false)
      avisos.push(`El documento ${json.document} no existe en GCI: el escáner pudo leer mal un dígito. Compáralo con el PDF y corrígelo.`);
    if (!json.order_date) avisos.push("No se encontró la fecha de la orden: escríbela.");
    if (avisos.length) showError(avisos.join(" "));
    cardGci.style.display = "";
    cardGci.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    showError("No se pudo conectar con el servidor.");
  } finally {
    hideSpinner();
  }
}

// ── Consultar GCI ─────────────────────────────────────────────────────────────
btnConsult.addEventListener("click", async () => {
  const doc  = docInput.value.trim();
  const date = dateInput.value.trim();
  if (!doc) { showError("Ingresa el número de documento."); return; }
  hideError(); showSpinner("Consultando GCI…"); btnConsult.disabled = true;
  try {
    const res  = await fetch("/gci", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ document: doc, order_date: date || null }),
    });
    const json = await res.json();
    if (!res.ok) { showError(json.error || "Error GCI"); return; }
    renderResult(ocrData, json.sessions);
  } catch {
    showError("No se pudo conectar con GCI.");
  } finally {
    hideSpinner(); btnConsult.disabled = false;
  }
});

// ── Renderizar resultado ─────────────────────────────────────────────────────
function renderResult(ocr, sessions, selIdx = 0) {
  procCards.innerHTML = "";
  gciDetail.innerHTML = "";
  const session = sessions?.[selIdx] ?? null;

  // Aviso si la sesión elegida no tiene la misma fecha que la orden
  const dd = session?.dias_diferencia;
  if (session && dd !== null && dd !== undefined && dd !== 0) {
    procCards.insertAdjacentHTML("beforeend", `
      <div class="error-box" style="display:flex;grid-column:1/-1;background:#fff8e6;border-color:#f0c36d;color:#8a5a00">
        La sesión ${session.session_id} de GCI tiene fecha ${session.fecha_orden}:
        ${Math.abs(dd)} día(s) ${dd > 0 ? "después" : "antes"} de la fecha de la orden.
        Verifica que sea la misma orden${sessions.length > 1 ? " o elige otra sesión abajo" : ""}.
      </div>`);
  }

  // Una card por procedimiento
  const seen = new Set();
  for (const proc of PROCS) {
    if (seen.has(proc.cups_gci)) continue;
    seen.add(proc.cups_gci);

    const ocrRow  = ocr?.rows?.find(r => r.cups_gci === proc.cups_gci || r.cups === proc.cups_orden);
    const pdfQty  = ocrRow?.quantity   ?? null;
    const pdfUnit = ocrRow?.unit       || null;
    const pdfConf = ocrRow?.confidence ?? null;

    const gciEntry = session?.cups_quantities?.find(c => c.cups === proc.cups_gci);
    const gciQty   = gciEntry?.cantidad ?? null;

    // Veredicto
    let badge;
    if (ocrRow?.check === "difiere") badge = mkBadge("warn", "Número y letras no coinciden: revisa el PDF");
    else if (!session)  badge = mkBadge("warn", "Sin sesión en GCI");
    else if (pdfQty === null) badge = mkBadge("info", "OCR sin cantidad");
    else if (gciQty === null) badge = mkBadge("warn", "Sin cantidad en GCI");
    else if (pdfQty === gciQty) badge = mkBadge("ok", "✓ Coincide");
    else {
      const diff = gciQty - pdfQty;
      badge = mkBadge("err", diff < 0 ? `Faltan ${Math.abs(diff)} en GCI` : `Sobran ${diff} en GCI`);
    }

    const confHtml = pdfConf !== null
      ? `<span class="conf-pill ${confCls(pdfConf)}">${pdfConf}%</span>` : "";

    const unitStr = pdfUnit ? `<div class="proc-num-sub">${pdfUnit}</div>` : "";
    const lecturas = ocrRow
      ? `<div class="proc-num-sub" title="Cantidad en número y en letras según el texto del escáner">`
        + `${ocrRow.check === "coincide" ? "✓ " : ""}número ${ocrRow.qty_digit ?? "—"} · letras ${ocrRow.qty_word ?? "—"}</div>`
      : "";

    procCards.insertAdjacentHTML("beforeend", `
      <div class="proc-card">
        <div class="proc-card-title">${proc.icon} ${proc.nombre} <span style="margin-left:auto;font-weight:400;font-size:.7rem;color:var(--muted-light)">CUPS ${proc.cups_gci}</span></div>
        <div class="proc-nums">
          <div class="proc-num">
            <div class="proc-num-val" style="color:var(--blue)">${pdfQty !== null ? pdfQty : "—"}</div>
            <div class="proc-num-label">En el PDF</div>
            ${unitStr}
            ${lecturas}
            ${confHtml}
          </div>
          <div class="proc-arrow">→</div>
          <div class="proc-num">
            <div class="proc-num-val" style="color:var(--green)">${gciQty !== null ? gciQty : "—"}</div>
            <div class="proc-num-label">Autorizado GCI</div>
            <div class="proc-num-sub">HISCANTIDAD</div>
          </div>
        </div>
        <div class="proc-verdict">${badge}</div>
      </div>
    `);
  }

  // Detalle de sesiones GCI
  if (sessions?.length) {
    gciDetail.insertAdjacentHTML("beforeend", `<div class="gci-section-title" style="margin-top:.8rem">Sesiones encontradas en GCI</div>`);
    sessions.forEach((s, i) => {
      const estadoMap = {};
      for (const c of s.citas || []) estadoMap[c.estado_nombre] = (estadoMap[c.estado_nombre] || 0) + 1;
      const estadoStr = Object.entries(estadoMap).map(([k,v]) => `${v} ${k.toLowerCase()}`).join(" · ") || "sin citas";

      const cupsRows = (s.cups_quantities || []).map(c => `
        <tr>
          <td style="font-family:monospace">${c.cups}${c.codigo_gci && c.codigo_gci !== String(c.cups) ? ` <small>(${c.codigo_gci})</small>` : ""}</td>
          <td>${c.nombre}</td>
          <td style="text-align:center"><span class="qty-big">${c.cantidad ?? "—"}</span></td>
        </tr>
      `).join("");

      gciDetail.insertAdjacentHTML("beforeend", `
        <div class="gci-session" style="${i === selIdx ? "outline:2px solid var(--blue)" : ""}">
          <div class="gci-session-head">
            ${i === selIdx
              ? `<span class="badge badge-info">Comparando</span>`
              : `<button class="btn-ghost" data-sel="${i}">Comparar con esta</button>`}
            <span>Sesión <strong>${s.session_id}</strong></span>
            <span>OPS: <strong>${s.ops || "—"}</strong></span>
            <span>Fecha GCI: <strong>${s.fecha_orden}</strong>${s.dias_diferencia ? ` (${s.dias_diferencia > 0 ? "+" : ""}${s.dias_diferencia} d)` : s.dias_diferencia === 0 ? " ✓" : ""}</span>
            <span>Citas: <strong>${estadoStr}</strong></span>
          </div>
          <table>
            <thead><tr><th>CUPS</th><th>Nombre en GCI</th><th style="text-align:center">Cant. autorizada</th></tr></thead>
            <tbody>${cupsRows}</tbody>
          </table>
        </div>
      `);
    });
    gciDetail.querySelectorAll("[data-sel]").forEach(b =>
      b.addEventListener("click", () => renderResult(ocr, sessions, +b.dataset.sel)));
  } else {
    gciDetail.innerHTML = `<p style="color:var(--muted);font-size:.85rem;padding:.5rem 0">No se encontraron sesiones en GCI para los datos ingresados.</p>`;
  }

  cardResult.style.display = "";
  cardResult.scrollIntoView({ behavior: "smooth", block: "start" });
}

// ── Visor PDF (sidebar) ───────────────────────────────────────────────────────
function buildPdfViewer(pages, rows) {
  pdfViewer.innerHTML = "";
  pages.forEach((page, idx) => {
    const wrap = document.createElement("div");
    wrap.className = "pdf-page-wrap";
    const img = document.createElement("img");
    img.src = `data:image/png;base64,${page.image_b64}`;
    img.onload = () => {
      const scale = img.clientWidth / page.width;
      rows.filter(r => r.page === idx && r.quantity_box).forEach(r => {
        const [x, y, w, h] = r.quantity_box.map(v => v * scale);
        const box = document.createElement("div");
        box.className = "pdf-highlight";
        box.title = `${r.quantity} ${r.unit || ""} · conf ${r.confidence}%`;
        box.style.cssText = `left:${x}px;top:${y}px;width:${w}px;height:${h}px`;
        wrap.appendChild(box);
      });
    };
    wrap.appendChild(img);
    pdfViewer.appendChild(wrap);
  });
}

btnVerPdf.addEventListener("click", openPdf);

function openPdf() {
  pdfOverlay.style.display = "";
  pdfSidebar.classList.add("open");
}
function closePdf() {
  pdfSidebar.classList.remove("open");
  setTimeout(() => { pdfOverlay.style.display = "none"; }, 250);
}

// ── Helpers ──────────────────────────────────────────────────────────────────
function mkBadge(type, text) {
  const cls = { ok:"badge-ok", warn:"badge-warn", err:"badge-err", info:"badge-info" }[type] || "";
  return `<span class="badge ${cls}">${text}</span>`;
}
function confCls(c) { return c >= 85 ? "conf-high" : c >= 60 ? "conf-mid" : "conf-low"; }
function showSpinner(msg) { spinnerMsg.textContent = msg; spinner.style.display = "flex"; }
function hideSpinner()    { spinner.style.display = "none"; }
function showError(msg)   { errorMsg.textContent = msg; errorBox.style.display = "flex"; }
function hideError()      { errorBox.style.display = "none"; }
function hideResult()     { cardResult.style.display = "none"; }
