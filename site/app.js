"use strict";

const picker = document.getElementById("run");
const panels = Array.from(document.querySelectorAll(".run"));
const panelsById = new Map(panels.map(panel => [panel.id, panel]));
const list = document.getElementById("run-list");
const search = document.getElementById("run-search");
const count = document.getElementById("run-count");
const empty = document.getElementById("run-empty");
const missing = document.getElementById("run-missing");
const announcement = document.getElementById("run-announcement");
const entries = Array.from(list.querySelectorAll("[data-run]"), link => ({
  link,
  row: link.parentElement,
  text: link.textContent.toLowerCase(),
}));
let selected;

function selectRun(run, announce = false) {
  if (selected === run) return;
  selected = run;
  picker.value = run.id;
  for (const panel of panels) panel.hidden = panel !== run;
  for (const { link } of entries) {
    if (link.dataset.run === run.id) link.setAttribute("aria-current", "true");
    else link.removeAttribute("aria-current");
  }
  if (announce) announcement.textContent = `Выбран прогон ${picker.selectedOptions[0].textContent}`;
}

function chooseRun(run) {
  if (!run) return;
  missing.hidden = true;
  if (selected !== run) {
    window.history.pushState(null, "", `#${encodeURIComponent(run.id)}`);
  }
  selectRun(run, true);
}

function selectFromHash() {
  const hash = window.location.hash.slice(1);
  missing.hidden = true;
  if (!hash) {
    selectRun(panels[0]);
    return;
  }
  if (["top", "results", "method"].includes(hash)) return;
  const run = panels.find(panel => encodeURIComponent(panel.id) === hash || panel.dataset.alias === hash);
  if (!run) {
    missing.hidden = false;
    return;
  }
  selectRun(run);
  run.querySelector("h2").focus({ preventScroll: true });
  run.scrollIntoView({ block: "nearest" });
  const entry = list.querySelector('[aria-current="true"]');
  if (entry?.offsetHeight && !entry.parentElement.hidden) {
    const row = entry.getBoundingClientRect();
    const viewport = list.getBoundingClientRect();
    if (row.bottom > viewport.bottom) list.scrollTop += row.bottom - viewport.bottom;
    if (row.top < viewport.top) list.scrollTop += row.top - viewport.top;
  }
}

function filterRuns() {
  const words = search.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
  let visible = 0;
  for (const { row, text } of entries) {
    row.hidden = !words.every(word => text.includes(word));
    if (!row.hidden) visible += 1;
  }
  if (words.length === 0) count.textContent = `Всего прогонов: ${entries.length}`;
  else count.textContent = `Найдено ${visible} из ${entries.length}`;
  empty.hidden = visible !== 0;
}

if (panels.length) {
  document.getElementById("run-browser").hidden = false;
  document.getElementById("run-select").hidden = false;
  document.querySelector(".run-workspace").classList.add("with-archive");
  picker.disabled = false;
  picker.addEventListener("change", () => chooseRun(panelsById.get(picker.value)));
  list.addEventListener("click", event => {
    const link = event.target.closest("[data-run]");
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    chooseRun(panelsById.get(link.dataset.run));
  });
  search.addEventListener("input", filterRuns);
  window.addEventListener("hashchange", selectFromHash);
  selectRun(panels[0]);
  filterRuns();
  selectFromHash();
}
