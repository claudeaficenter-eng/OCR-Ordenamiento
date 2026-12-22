const physicianForm = document.getElementById("physician-form");
const physicianFiles = document.getElementById("physician-pdfs");
const physicianStatus = document.getElementById("physician-status");
const physicianRanking = document.getElementById("physician-ranking");
const physicianErrors = document.getElementById("physician-errors");

function physicianKey(name) {
  return name.normalize("NFD").replace(/\p{M}/gu, "").toLocaleLowerCase("es");
}

function cleanPhysicianName(name) {
  const words = name.trim().split(/\s+/);
  const label = words.findIndex((word, index) => index >= 3
    && /^(?:triagez?|tfage|thager)$/i.test(physicianKey(word)));
  if (label >= 0) words.splice(label);
  while (words.length > 3 && physicianKey(words.at(-1)).length <= 2) words.pop();
  while (words.length > 3 && physicianKey(words[0]).length === 1) words.shift();
  return words.join(" ");
}

function mergePhysicians(doctors) {
  const ranked = [];
  for (const entry of doctors.values()) {
    const candidates = [...doctors.values()].filter((candidate) => {
      const full = entry.name.split(" ");
      const base = physicianKey(candidate.name).split(" ");
      if (base.length < 3 || full.length !== base.length + 2) return false;
      // Two mixed-case OCR fragments can surround parts of an otherwise uppercase name.
      let matched = 0;
      const fragments = [];
      for (const [index, word] of full.entries()) {
        if (physicianKey(word) === base[matched]) {
          matched++;
        } else {
          if (word === word.toLocaleUpperCase("es")) return false;
          fragments.push(index);
        }
      }
      return matched === base.length && fragments[0] === 0 && fragments[1] < full.length - 1;
    });
    const target = candidates.length === 1 ? candidates[0] : entry;
    const existing = ranked.find((row) => row.name === target.name);
    if (existing) existing.count += entry.count;
    else ranked.push({ name: target.name, count: entry.count });
  }
  return ranked;
}

physicianForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const files = [...physicianFiles.files];
  const button = physicianForm.querySelector("button");
  button.disabled = physicianFiles.disabled = true;
  physicianRanking.hidden = physicianErrors.hidden = true;
  physicianRanking.tBodies[0].replaceChildren();
  physicianErrors.replaceChildren();
  const doctors = new Map();
  let recognized = 0;
  let unidentified = 0;
  let failed = 0;

  try {
    for (const [index, file] of files.entries()) {
      physicianStatus.textContent = `Leyendo PDF ${index + 1} de ${files.length}…`;
      const form = new FormData();
      form.append("pdf", file);
      try {
        const response = await fetch("/medicos", { method: "POST", body: form });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || "Error al leer el PDF");

        const orders = new Map();
        for (const order of data.orders) {
          const orderKey = order.number ? `orden-${order.number}` : `pagina-${order.page}`;
          if (!orders.has(orderKey)) orders.set(orderKey, new Map());
          if (order.physician) {
            const name = cleanPhysicianName(order.physician);
            if (name) orders.get(orderKey).set(physicianKey(name), name);
          }
        }
        for (const names of orders.values()) {
          if (names.size !== 1) {
            unidentified++;
            continue;
          }
          const [[key, name]] = names;
          if (!doctors.has(key)) doctors.set(key, { name, count: 0 });
          doctors.get(key).count++;
          recognized++;
        }
      } catch (error) {
        failed++;
        const item = document.createElement("li");
        item.textContent = `${file.name} · ${error.message}`;
        physicianErrors.append(item);
      }
    }
    const ranked = mergePhysicians(doctors).sort(
      (a, b) => b.count - a.count || a.name.localeCompare(b.name, "es"),
    );
    for (const { name, count } of ranked) {
      const row = physicianRanking.tBodies[0].insertRow();
      row.insertCell().textContent = name;
      row.insertCell().textContent = count;
    }
    physicianRanking.hidden = ranked.length === 0;
    physicianErrors.hidden = failed === 0;
    physicianStatus.textContent = `${recognized} órdenes con médico identificado · ${unidentified} sin médico identificado`
      + (failed ? ` · ${failed} PDF con error` : "");
  } finally {
    button.disabled = physicianFiles.disabled = false;
  }
});
