"use strict";

const form = document.getElementById("run-filters");
const body = document.getElementById("run-rows");
const headers = Array.from(document.querySelectorAll(".run-table thead th[data-sort]"));
const count = document.getElementById("run-count");
const empty = document.getElementById("run-empty");
const missing = document.getElementById("run-missing");
const extra = document.getElementById("extra-filters");
const facets = new Map();
const collator = new Intl.Collator("ru", { numeric: true, sensitivity: "base" });
const storageKey = "e4-filters:" + window.location.pathname;

const runs = Array.from(body.querySelectorAll("tr[id]"), row => {
  const values = Object.fromEntries(headers.map(header => [
    header.dataset.sort, row.cells[header.cellIndex].dataset.value,
  ]));
  const models = JSON.parse(row.dataset.models);
  const requestedModels = JSON.parse(row.dataset.requestedModels || "[]");
  const statuses = Array.from(row.querySelectorAll("[data-status]"), item => item.dataset.status);
  const date = row.dataset.date;
  const text = [
    row.cells[0].textContent, values.experiment, values.channel, ...models, ...requestedModels, ...statuses,
    `n=${values.length} seed ${values.seed}`, date, row.querySelector("time").textContent,
  ].join(" ").toLowerCase();
  const fields = { experiment: [values.experiment.split(" · ")[0]], scenario: [values.scenario], channel: [values.channel], length: [values.length],
    model: models, status: statuses };
  return { row, values, date, fields, text };
});

const initialSort = headers.find(header => header.hasAttribute("aria-sort")).dataset.sort;
let sortKey = initialSort;
let direction = "descending";

function createFacet(control) {
  const name = control.dataset.field;
  const summary = control.querySelector("summary");
  const allLabel = summary.textContent;
  const list = control.querySelector(".facet-options");
  const values = [...new Set(runs.flatMap(run => run.fields[name]).filter(Boolean))].sort(collator.compare);

  // With one experiment, keep a deliberate E4 choice distinct from an unrestricted archive.
  const singleExperiment = name === "experiment" && values.length === 1;

  function option(title, index) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = singleExperiment ? "radio" : "checkbox";
    if (singleExperiment) input.name = name;
    input.value = values[index] ?? "";
    input.defaultChecked = !singleExperiment || index === undefined;
    label.append(input, title);
    list.append(label);
    return input;
  }

  const all = option(singleExperiment ? allLabel : "Выбрать всё");
  const items = values.map(option);
  let selected = null;

  function sync() {
    const checked = values.filter((_, i) => items[i].checked);
    all.checked = singleExperiment ? !checked.length : checked.length === values.length;
    all.indeterminate = !singleExperiment && !all.checked && checked.length > 0;
    selected = all.checked ? null : new Set(checked);
    const text = all.checked ? allLabel : checked.length === 1 ? checked[0] : `Выбрано ${checked.length}`;
    summary.textContent = text;
    summary.setAttribute("aria-label", list.getAttribute("aria-label") + " · " + text);
    summary.title = all.checked ? allLabel : checked.join(", ");
    control.classList.toggle("restricted", !all.checked);
  }

  list.addEventListener("input", event => {
    if (!singleExperiment && event.target === all) {
      for (const item of items) item.checked = all.checked;
    }
    sync();
  });
  control.addEventListener("keydown", event => {
    if (event.key === "Escape" && control.open) {
      control.open = false;
      summary.focus();
    }
  });
  sync();
  facets.set(name, {
    matches: entries => selected === null || entries.some(value => selected.has(value)),
    selection: () => selected && [...selected],
    restore(saved) {
      const choices = typeof saved === "string" && saved ? [saved] : saved;
      const valid = Array.isArray(choices) && (!choices.length || values.some(value => choices.includes(value)));
      items.forEach((item, i) => { item.checked = valid ? choices.includes(values[i]) : !singleExperiment; });
      sync();
    },
  });
}

document.addEventListener("click", event => {
  for (const control of form.querySelectorAll(".facet[open]")) {
    if (!control.contains(event.target)) control.open = false;
  }
});

function restoreState() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey));
    if (!saved) return;
    for (const input of form.querySelectorAll("input[name]:not([type=radio])")) {
      input.value = saved.filters?.[input.name] || "";
    }
    for (const [name, facet] of facets) facet.restore(saved.filters?.[name]);
    extra.open = Boolean(form.elements.from.value || form.elements.to.value || facets.get("status").selection());
    if (headers.some(header => header.dataset.sort === saved.sortKey)) {
      sortKey = saved.sortKey;
      direction = saved.direction === "ascending" ? "ascending" : "descending";
    }
  } catch {
    // The table still works if browser storage is unavailable.
  }
}

function saveState() {
  const filters = Object.fromEntries(new FormData(form));
  for (const [name, facet] of facets) filters[name] = facet.selection();
  try {
    sessionStorage.setItem(storageKey, JSON.stringify({ filters, sortKey, direction }));
  } catch {
    // The table still works if browser storage is unavailable.
  }
}

function sortRuns() {
  const active = headers.find(header => header.dataset.sort === sortKey);
  const numeric = active.hasAttribute("data-number");
  const sign = direction === "ascending" ? 1 : -1;
  for (const header of headers) header.removeAttribute("aria-sort");
  active.setAttribute("aria-sort", direction);

  const ordered = [...runs].sort((a, b) => {
    const first = a.values[sortKey];
    const second = b.values[sortKey];
    if (!first || !second) return Number(!first) - Number(!second);
    const difference = numeric ? Number(first) - Number(second) : collator.compare(first, second);
    return sign * difference;
  });
  const fragment = document.createDocumentFragment();
  for (const run of ordered) fragment.append(run.row);
  body.append(fragment);
}

function filterRuns() {
  const { search, from, to } = Object.fromEntries(new FormData(form));
  const words = search.toLowerCase().trim().split(/\s+/).filter(Boolean);
  let shown = 0;
  for (const { row, fields, date, text } of runs) {
    row.hidden = !(
      [...facets].every(([name, facet]) => facet.matches(fields[name]))
      && (!from || date >= from)
      && (!to || date <= to)
      && words.every(word => text.includes(word))
    );
    if (!row.hidden) shown += 1;
  }
  count.textContent = shown === runs.length ? `Всего прогонов: ${shown}` : `Показано ${shown} из ${runs.length}`;
  empty.hidden = shown > 0;
  empty.textContent = from && to && from > to
    ? "Начальная дата должна быть раньше конечной или совпадать с ней."
    : "По этим фильтрам прогонов нет.";
  saveState();
}

function showLinkedRun() {
  body.querySelector(".linked-run")?.classList.remove("linked-run");
  missing.hidden = true;
  let hash = window.location.hash.slice(1);
  try {
    hash = decodeURIComponent(hash);
  } catch {
    // Treat a malformed fragment as an unknown run.
  }
  if (!hash || ["top", "results", "method"].includes(hash)) return;
  const run = runs.find(({ row }) => row.id === hash || row.dataset.alias === hash);
  if (!run) {
    missing.hidden = false;
    return;
  }
  if (run.row.hidden) form.reset();
  run.row.classList.add("linked-run");
  requestAnimationFrame(() => {
    run.row.cells[0].focus({ preventScroll: true });
    run.row.scrollIntoView({ block: "nearest", inline: "nearest" });
  });
}

if (runs.length) {
  form.querySelectorAll(".facet").forEach(createFacet);
  for (const header of headers) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = header.textContent;
    button.addEventListener("click", () => {
      const key = header.dataset.sort;
      direction = sortKey === key && direction === "ascending" ? "descending" : "ascending";
      sortKey = key;
      sortRuns();
      saveState();
    });
    header.replaceChildren(button);
  }

  restoreState();
  form.hidden = false;
  form.addEventListener("input", filterRuns);
  form.addEventListener("reset", event => {
    event.preventDefault();
    for (const input of form.querySelectorAll("input[name]:not([type=radio])")) input.value = "";
    for (const facet of facets.values()) facet.restore(null);
    filterRuns();
  });
  form.addEventListener("submit", event => event.preventDefault());
  window.addEventListener("hashchange", showLinkedRun);
  sortRuns();
  filterRuns();
  showLinkedRun();
}

const preview = document.getElementById("run-preview");
if (typeof preview?.showModal === "function") {
  const title = document.getElementById("preview-title");
  const runLabel = document.getElementById("preview-run");
  const plotPane = document.getElementById("plot-pane");
  const promptPane = document.getElementById("prompt-pane");
  const viewport = document.getElementById("plot-viewport");
  const status = document.getElementById("plot-status");
  const scale = document.getElementById("plot-scale");
  const download = document.getElementById("plot-download");
  const role = document.getElementById("prompt-role");
  const context = document.getElementById("prompt-context");
  const promptText = document.getElementById("prompt-text");
  const image = new Image();
  image.alt = "График результатов прогона";
  image.hidden = true;
  viewport.append(image);
  let trigger;
  let promptEntries = [];

  for (const link of body.querySelectorAll("a[data-preview]")) {
    link.setAttribute("aria-haspopup", "dialog");
  }

  function showPlot(link) {
    download.href = link.href;
    viewport.classList.remove("plot-zoomed");
    scale.textContent = "Увеличить";
    scale.hidden = true;
    image.hidden = true;
    status.textContent = "Загружаю график…";
    status.hidden = false;
    image.src = link.href;
  }

  function showPrompt() {
    const entry = promptEntries[role.selectedIndex];
    context.textContent = "Первое сохранённое сообщение · " + entry.dataset.context;
    promptText.textContent = entry.textContent;
    promptText.scrollTop = 0;
  }
  role.addEventListener("change", showPrompt);

  body.addEventListener("click", event => {
    const link = event.target.closest("a[data-preview]");
    if (!link || event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    trigger = link;
    const row = link.closest("tr");
    const isPlot = link.dataset.preview === "plot";
    title.textContent = isPlot ? "График прогона" : "Промпт прогона";
    runLabel.textContent = row.dataset.runLabel;
    preview.classList.toggle("prompt-preview", !isPlot);
    plotPane.hidden = !isPlot;
    promptPane.hidden = isPlot;
    if (isPlot) {
      showPlot(link);
    } else {
      const source = row.querySelector(".prompt-data");
      promptEntries = Array.from(source.content.children);
      role.replaceChildren(...promptEntries.map(entry => new Option(entry.dataset.role)));
      showPrompt();
    }
    preview.showModal();
    if (isPlot) viewport.scrollTo(0, 0);
    else promptText.scrollTop = 0;
  });

  image.addEventListener("load", () => {
    if (!preview.open || plotPane.hidden) return;
    status.hidden = true;
    image.hidden = false;
    scale.hidden = false;
  });

  image.addEventListener("error", () => {
    if (preview.open && !plotPane.hidden) status.textContent = "Не удалось загрузить график.";
  });

  scale.addEventListener("click", () => {
    const zoomed = viewport.classList.toggle("plot-zoomed");
    scale.textContent = zoomed ? "По ширине" : "Увеличить";
    viewport.scrollTo(0, 0);
  });

  preview.addEventListener("click", event => {
    if (event.target === preview) preview.close();
  });

  preview.addEventListener("close", () => {
    image.removeAttribute("src");
    trigger?.focus({ preventScroll: true });
  });
}
