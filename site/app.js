"use strict";

const form = document.getElementById("run-filters");
const body = document.getElementById("run-rows");
const headers = Array.from(document.querySelectorAll(".run-table thead th[data-sort]"));
const count = document.getElementById("run-count");
const empty = document.getElementById("run-empty");
const missing = document.getElementById("run-missing");
const extra = document.getElementById("extra-filters");
const controls = Object.fromEntries(Array.from(form.elements)
  .filter(control => control.name)
  .map(control => [control.name, control]));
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
    row.cells[0].textContent, values.channel, ...models, ...requestedModels, ...statuses,
    `n=${values.length} seed ${values.seed}`, date, row.querySelector("time").textContent,
  ].join(" ").toLowerCase();
  return { row, values, date, models, statuses, text };
});

const initialSort = headers.find(header => header.hasAttribute("aria-sort")).dataset.sort;
let sortKey = initialSort;
let direction = "descending";

function fillSelect(name, values) {
  const options = [...new Set(values.filter(Boolean))].sort(collator.compare);
  controls[name].append(...options.map(value => new Option(value, value)));
}

function restoreState() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey));
    if (!saved) return;
    for (const [name, control] of Object.entries(controls)) {
      control.value = saved.filters?.[name] || "";
      if (control.selectedIndex === -1) control.selectedIndex = 0;
    }
    extra.open = controls.from.value || controls.to.value || controls.status.value;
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
  const { search, scenario, model, channel, length, from, to, status } = Object.fromEntries(new FormData(form));
  const words = search.toLowerCase().trim().split(/\s+/).filter(Boolean);
  let shown = 0;
  for (const { row, values, date, models, statuses, text } of runs) {
    row.hidden = !(
      (!scenario || values.scenario === scenario)
      && (!channel || values.channel === channel)
      && (!length || values.length === length)
      && (!model || models.includes(model))
      && (!status || statuses.includes(status))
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
  for (const name of ["scenario", "channel", "length"]) fillSelect(name, runs.map(run => run.values[name]));
  fillSelect("model", runs.flatMap(run => run.models));
  fillSelect("status", runs.flatMap(run => run.statuses));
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
  form.addEventListener("reset", () => queueMicrotask(filterRuns));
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
