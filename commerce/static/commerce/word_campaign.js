import { som } from "./api.js";

for (const label of document.querySelectorAll("[data-minor]")) {
  label.textContent = som(Number(label.dataset.minor));
}
