"use strict";
const $ = (id) => document.getElementById(id);
const KEY = document.querySelector('meta[name="app-key"]').content;
const STORES = [
  ["Death Wish Coffee", "deathwishcoffee.com", "t-ink"],
  ["Brooklinen", "brooklinen.com", "t-navy"],
  ["ColourPop", "colourpop.com", "t-plum"],
  ["Allbirds", "allbirds.com", "t-slate"],
  ["Kylie Cosmetics", "kyliecosmetics.com", "t-wine"],
];
const PROMPTS = [
  "Find Christmas gifts for my dad, mom and sister using my gift cards.",
  "Which of my gift cards expires first?",
  "Use my gift cards to pay for the gifts in the plan.",
];
let state = null, selected = null, justAdded = null, deciding = false, removing = null;
const postponed = new Set();
const drawn = {};

// Text always goes in as text, never as HTML, because Grok Bot writes some of it.
function el(tag, cls, ...kids) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...kids.filter((k) => k !== null && k !== undefined));
  return node;
}
function svg(id, cls = "ico") {
  const ns = "http://www.w3.org/2000/svg";
  const s = document.createElementNS(ns, "svg"), u = document.createElementNS(ns, "use");
  s.setAttribute("class", cls);
  s.setAttribute("aria-hidden", "true");
  u.setAttribute("href", "#" + id);
  s.append(u);
  return s;
}
function button(cls, onClick, ...kids) {
  const b = el("button", cls, ...kids);
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}
const money = (v) => "$" + Number(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const day = (iso) => new Date(iso + "T12:00").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
function changed(name, value) {
  const now = JSON.stringify(value);
  if (drawn[name] === now) return false;
  drawn[name] = now;
  return true;
}

function theme(website) {
  const known = STORES.find((s) => s[1] === website);
  if (known) return known[2];
  const all = ["t-pine", "t-slate", "t-wine", "t-navy"];
  return all[[...website].reduce((n, c) => n + c.charCodeAt(0), 0) % all.length];
}
function giftCard({ store, website, balance, expiry }) {
  const used = balance !== null && Number(balance) === 0;
  return el("div", `gcard ${theme(website || "")}${used ? " used" : ""}`,
    el("span", "g-top", el("span", "g-store", store || "Store name"),
      expiry && !used ? el("span", "g-exp", "Expires " + day(expiry)) : null),
    el("i", "rib-v"), el("i", "rib-h"), svg("i-bow", "g-bow"),
    el("span", "g-bal", used ? "Used up" : money(balance || 0)));
}

async function post(path, data) {
  let reply;
  try {
    reply = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-App-Key": KEY },
      body: JSON.stringify(data),
    });
  } catch {
    throw { error: "Can't reach the server. Check that it's running, then try again." };
  }
  const body = await reply.json().catch(() => ({}));
  if (!reply.ok) throw { error: "Something went wrong. Try again.", ...body };
  return body;
}
function toast(text) {
  $("toast").textContent = text;
  $("toast").classList.add("on");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => $("toast").classList.remove("on"), 3200);
}

/* Cards */
function drawCards() {
  const cards = state.cards;
  if (!cards.some((c) => c.website === selected)) selected = cards[0]?.website ?? null;
  if (!changed("cards", [cards, selected, justAdded])) return;
  const box = $("carousel"), info = $("card-info");
  if (!cards.length) {
    box.replaceChildren(button("slot now", openAdd, giftCard({ store: "Add your first gift card", balance: null })));
    info.replaceChildren(el("span", "muted", "Check your drawers, your wallet and old birthday cards."));
    return;
  }
  // Keep the same elements, so moving between cards animates.
  const old = new Map([...box.children].map((n) => [n.dataset.site, n]));
  const at = cards.findIndex((c) => c.website === selected), n = cards.length;
  const nodes = cards.map((c, i) => {
    let slot = old.get(c.website);
    if (!slot) {
      slot = button("slot", () => { selected = c.website; drawCards(); });
      slot.dataset.site = c.website;
    }
    const look = JSON.stringify(c);
    if (slot.dataset.look !== look) {
      slot.replaceChildren(giftCard(c));
      slot.dataset.look = look;
    }
    const away = (i - at + n) % n;
    const place = away === 0 ? "now" : away === 1 ? "next" : away === n - 1 ? "prev" : "far";
    slot.className = `slot ${place}${justAdded === c.website ? " new" : ""}`;
    slot.tabIndex = place === "far" ? -1 : 0;
    slot.setAttribute("aria-label", `${c.store}, ${money(c.balance)}, expires ${day(c.expiry)}`);
    slot.setAttribute("aria-current", String(place === "now"));
    return slot;
  });
  for (const node of [...box.children]) if (!nodes.includes(node)) node.remove();
  for (const node of nodes) if (node.parentNode !== box) box.append(node);
  const c = cards[at];
  info.replaceChildren(el("strong", "", c.store),
    el("span", "tag", svg("i-lock"), "Number kept in 1Password"),
    button("link", () => askRemove(c), "Remove"));
}
$("carousel").addEventListener("keydown", (e) => {
  const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key], n = state?.cards.length;
  if (!step || !n) return;
  e.preventDefault();
  const at = state.cards.findIndex((c) => c.website === selected);
  selected = state.cards[(at + step + n) % n].website;
  drawCards();
  document.querySelector(".slot.now")?.focus();
});

/* Panels */
function drawPanels() {
  const { cards, totals, plan, finished } = state;
  if (changed("panels", [cards, totals, plan])) {
    const results = $("results");
    results.hidden = !totals.gifts;
    results.replaceChildren(svg("i-bow", "bow"), el("h2", "", "You paid"),
      el("p", "big", money(totals.you_paid)),
      el("p", "", `For ${count(totals.gifts, "gift", "gifts")} worth ${money(totals.total)}. Your gift cards covered ${money(totals.cards_paid)}, before shipping and tax.`));

    const left = cards.reduce((t, c) => t + Number(c.balance), 0), spent = Number(totals.cards_paid);
    const next = cards.filter((c) => Number(c.balance) > 0 && c.days_left >= 0).sort((a, b) => a.days_left - b.days_left)[0];
    const bar = el("i");
    $("summary").hidden = !cards.length;
    $("summary").replaceChildren(
      el("h2", "", `${money(left)} ready to spend`),
      el("p", "muted", !next ? "Every card is used up. Nicely done."
        : next.days_left === 0 ? `Use ${next.store} first. It expires today.`
        : `Use ${next.store} first. It expires in ${count(next.days_left, "day", "days")}.`),
      el("div", "between bar-top", el("span", "", `${money(spent)} used`), el("span", "muted", count(cards.length, "card", "cards"))),
      el("div", "bar", bar));
    requestAnimationFrame(() => { bar.style.width = `${left + spent ? (100 * spent) / (left + spent) : 0}%`; });

    $("plan").hidden = !plan;
    if (plan) {
      $("plan").replaceChildren(el("h2", "", "Grok Bot's gift plan"),
        el("p", "muted", `${money(plan.total)} in gifts. You pay ${money(plan.you_pay)} before shipping and tax.`),
        el("ul", "rows", ...plan.plan.map((g) => el("li", "",
          el("div", "", el("strong", "", g.item), el("span", "muted", `For ${g.person}, from ${g.store}`)),
          el("div", "amt", el("strong", "", money(g.price)), el("span", "muted", `Card pays ${money(g.gift_card_pays)}`))))));
    }
  }
  if (changed("activity", finished)) {
    const words = { paid: "Approved by you", declined: "Declined by you", expired: "Nobody answered in time", failed: "The card balance had changed" };
    $("activity-list").replaceChildren(...(finished.length ? finished.map((p) => el("li", "",
      el("div", "", el("strong", "", p.item), el("span", "muted", `For ${p.person}. ${words[p.status]}${p.time ? ", " + p.time : ""}`)),
      el("div", "amt", el("strong", "", p.status === "paid" ? money(p.gift_card_pays) : "Not paid"), el("span", "muted", p.store))))
      : [el("li", "empty", "Payments you approve or decline will show up here.")]));
  }
  $("seen").textContent = state.seen_by_ai;
  $("seen").classList.toggle("bad", state.seen_by_ai > 0);
  $("checked").textContent = `${count(state.replies_checked, "reply", "replies")} to Grok Bot checked`;
}

/* Approvals */
function drawApprovals() {
  const { waiting } = state;
  document.title = waiting.length ? `(${waiting.length}) Approval needed` : "Wallet";
  if (changed("waiting", waiting)) {
    $("approvals").replaceChildren(el("h2", "", waiting.length ? "Waiting for you" : "Nothing needs your OK"),
      ...(waiting.length
        ? waiting.map((p) => button("waiting", () => openApproval(p),
          el("span", "", el("b", "", p.item), el("small", "", `For ${p.person}`)), el("b", "", money(p.gift_card_pays))))
        : [el("p", "muted", "When Grok Bot wants to use a card, it asks you here.")]));
  }
  if (deciding) return;
  const sheet = $("approve");
  if (sheet.open && !waiting.some((p) => p.payment_id === sheet.dataset.id)) sheet.close();
  const next = waiting.find((p) => !postponed.has(p.payment_id));
  if (next && !document.querySelector("dialog[open]")) openApproval(next);
}
function openApproval(p) {
  const sheet = $("approve"), card = state.cards.find((c) => c.store === p.store);
  const yes = button("btn btn-main btn-big wide", () => answer(p, "approve"), "Approve");
  const no = button("btn btn-quiet btn-big wide", () => answer(p, "decline"), "Decline");
  const amount = el("p", "amount", money(p.gift_card_pays));
  const error = el("p", "error");
  amount.id = "ap-amount";
  error.id = "ap-error";
  error.setAttribute("role", "alert");
  sheet.dataset.id = p.payment_id;
  sheet.replaceChildren(
    giftCard(card || { store: p.store, balance: p.gift_card_pays }),
    el("p", "ask", `Use your ${p.store} gift card?`), amount,
    el("p", "what", `${p.item} for ${p.person}`),
    el("ul", "rows",
      el("li", "", "Price", el("span", "amt", money(p.price))),
      el("li", "", "You pay yourself", el("span", "amt", money(p.you_pay)))),
    error, yes, no, el("p", "fine", "Simulated payment. No real money moves."));
  // The sheet can appear under the pointer, so a stray click shouldn't approve it.
  yes.disabled = no.disabled = true;
  setTimeout(() => { yes.disabled = no.disabled = false; }, 700);
  if (!sheet.open) sheet.showModal();
}
async function answer(p, choice) {
  const sheet = $("approve");
  deciding = true;
  for (const b of sheet.querySelectorAll("button")) b.disabled = true;
  try {
    const { status } = await post("/api/decide", { payment_id: p.payment_id, answer: choice });
    const paid = status === "paid";
    const words = paid ? "Approved" : status === "failed" ? "The card balance had changed" : "Declined";
    sheet.replaceChildren(el("div", `done${paid ? "" : " no"}`, svg(paid ? "i-check" : "i-close"), el("h2", "", words)));
    await new Promise((r) => setTimeout(r, 1300));
    sheet.close();
  } catch (e) {
    $("ap-error").textContent = e.error;
    for (const b of sheet.querySelectorAll("button")) b.disabled = false;
  }
  deciding = false;
  refresh();
}
$("approve").addEventListener("cancel", (e) => {
  if (deciding) e.preventDefault();
  else postponed.add($("approve").dataset.id);
});

/* Add a card */
const form = $("add-form");
function preview() {
  const f = form.elements;
  const balance = parseFloat(f.balance.value.replace("$", "")) || null;
  $("preview").replaceChildren(giftCard({ store: f.store.value, website: f.website.value.trim().toLowerCase(), balance, expiry: f.expiry.value }));
  for (const b of $("stores").children) b.setAttribute("aria-pressed", String(b.dataset.site === f.website.value));
}
function showError({ error = "", field = "" }) {
  $("add-error").textContent = error;
  for (const i of form.querySelectorAll("input")) i.setAttribute("aria-invalid", String(i.name === field));
  if (field) form.elements[field]?.focus();
}
function openAdd() {
  form.reset();
  showError({});
  preview();
  $("add-sheet").showModal();
  form.elements.store.focus();
}
for (const [store, site] of STORES) {
  const b = button("", () => {
    form.elements.store.value = store;
    form.elements.website.value = site;
    preview();
    showError({});
    form.elements.balance.focus();
  }, store);
  b.dataset.site = site;
  $("stores").append(b);
}
$("fake").addEventListener("click", () => {
  const digits = (n) => Array.from(crypto.getRandomValues(new Uint8Array(n)), (x) => x % 10);
  const couldBeReal = (d) => [...d].reverse().reduce((t, x, i) => t + (i % 2 ? (2 * x > 9 ? 2 * x - 9 : 2 * x) : x), 0) % 10 === 0;
  let number;
  do { number = [9, ...digits(15)]; } while (couldBeReal(number));
  form.elements.number.value = number.join("");
  form.elements.pin.value = [9, ...digits(7)].join("");
  showError({});
});
form.addEventListener("input", () => { preview(); showError({}); });
form.addEventListener("submit", async (e) => {
  e.preventDefault();
  showError({});
  const save = $("save"), label = save.querySelector("span");
  if (save.disabled) return;
  save.disabled = true;
  label.textContent = "Saving. Check for a 1Password pop-up.";
  try {
    const { saved } = await post("/api/cards", Object.fromEntries(new FormData(form)));
    $("add-sheet").close();
    await refresh();
    justAdded = selected = state.cards.find((c) => c.store === saved)?.website ?? selected;
    drawCards();
    toast(`${saved} card saved to 1Password`);
  } catch (err) {
    showError(err);
  }
  save.disabled = false;
  label.textContent = "Save to 1Password";
});
$("add").addEventListener("click", openAdd);
$("add-sheet").addEventListener("cancel", (e) => { if ($("save").disabled) e.preventDefault(); });
$("add-sheet").addEventListener("close", () => form.reset());

/* Remove a card */
function askRemove(c) {
  removing = c;
  $("rm-error").textContent = "";
  $("rm-title").textContent = `Remove your ${c.store} card?`;
  $("rm-text").textContent = "It moves to the archive in 1Password, where you can restore it.";
  $("remove-sheet").showModal();
}
$("rm-yes").addEventListener("click", async () => {
  $("rm-yes").disabled = true;
  try {
    await post("/api/cards/remove", { website: removing.website });
    $("remove-sheet").close();
    toast(`${removing.store} card removed`);
    await refresh();
  } catch (e) {
    $("rm-error").textContent = e.error;
  }
  $("rm-yes").disabled = false;
});
for (const b of document.querySelectorAll("[data-close]")) {
  b.addEventListener("click", () => { if (!$("save").disabled) b.closest("dialog").close(); });
}

/* Prompts to copy */
for (const text of PROMPTS) {
  $("prompts").append(button("", async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast("Copied. Paste it into Grok Bot.");
    } catch {
      toast("Couldn't copy that. Type it in instead.");
    }
  }, svg("i-copy"), text));
}

async function refresh() {
  try {
    const reply = await fetch("/api/state");
    if (!reply.ok) throw new Error();
    state = await reply.json();
    $("offline").hidden = true;
  } catch {
    $("offline").hidden = false;
    return;
  }
  drawCards();
  drawPanels();
  drawApprovals();
}
refresh();
setInterval(refresh, 1000);
