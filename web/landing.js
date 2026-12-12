"use strict";
const card = document.getElementById("see-card");
const text = document.getElementById("see-text");
const buttons = document.querySelectorAll(".seg button");
const words = {
  vault: "This is the whole card, the way 1Password keeps it.",
  ai: "Grok Bot gets the store, balance and expiry date. That's enough to shop, with nothing to steal.",
};
for (const button of buttons) {
  button.addEventListener("click", () => {
    for (const b of buttons) b.setAttribute("aria-pressed", String(b === button));
    card.classList.toggle("ai", button.dataset.view === "ai");
    text.textContent = words[button.dataset.view];
  });
}
