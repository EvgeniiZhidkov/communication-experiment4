"use strict";

const body = document.querySelector(".detail");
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
    const isPlot = link.dataset.preview === "plot";
    title.textContent = isPlot ? "График прогона" : "Промпт прогона";
    runLabel.textContent = body.dataset.runLabel;
    preview.classList.toggle("prompt-preview", !isPlot);
    plotPane.hidden = !isPlot;
    promptPane.hidden = isPlot;
    if (isPlot) {
      showPlot(link);
    } else {
      const source = body.querySelector(".prompt-data");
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
