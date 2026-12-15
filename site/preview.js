"use strict";

const zoom = document.getElementById("plot-scale");
if (zoom) {
  zoom.hidden = false;
  zoom.addEventListener("click", () => {
    const viewport = document.getElementById("plot-viewport");
    const enlarged = viewport.classList.toggle("plot-zoomed");
    zoom.textContent = enlarged ? "По ширине" : "Увеличить";
    viewport.scrollTo(0, 0);
  });
}
