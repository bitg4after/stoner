"use strict";

// Arrow keys go from card to card: up and down in a column, left and right to the one beside it. They only move the focus, to the title of
// a card or to a button that shows more, never to a button that answers. With Alt they move the card itself (board-move.js).
(() => {
  const root = document.getElementById("board");
  const stops = column => [...column.querySelectorAll(".card .open, .body > .link")];
  function go(el) {
    el.focus({preventScroll: true, focusVisible: true});  // Safari shows no focus by itself once the mouse was used
    el.closest(".card")?.scrollIntoView({block: "nearest"});
    el.scrollIntoView({block: "nearest"});  // of a card that is taller than its column
    return true;
  }
  // The card at the same height, or else the nearest one. A folded column is as tall as the board: its name counts.
  function level(list, from) {
    const {top, height} = from.getBoundingClientRect(), y = top + Math.min(height, 60) / 2;
    const away = el => {
      const box = (el.closest(".card") || el).getBoundingClientRect();
      return Math.max(box.top - y, y - box.bottom, 0);
    };
    return list.reduce((best, el) => away(el) < away(best) ? el : best);
  }
  function along(column, from, by) {
    const list = stops(column), next = list[list.indexOf(from) + by];  // from the name of the column: down to the first one
    return Boolean(next) && go(next);
  }
  function across(column, from, by) {
    const tabs = [...root.querySelectorAll(".tabs button")];
    if (tabs.length) {  // one column at a time
      const tab = tabs[tabs.findIndex(el => el.hasAttribute("aria-current")) + by];
      if (!tab) return false;
      tab.click();
      return go(root.querySelector(".card .open") || root.querySelector(`[data-key="${tab.dataset.key}"]`));
    }
    const all = [...root.querySelectorAll(".columns > *")];
    for (let at = all.indexOf(column) + by; all[at]; at += by) {
      if (all[at].matches(".rail")) return go(all[at]);
      const list = stops(all[at]);
      if (list.length) return go(level(list, from));
    }
    return false;
  }
  root.addEventListener("keydown", event => {
    const [way, by] = {ArrowUp: [along, -1], ArrowDown: [along, 1], ArrowLeft: [across, -1], ArrowRight: [across, 1]}[event.key] || [], at = event.target;
    if (!way || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.defaultPrevented || at.matches("input, textarea, select, code")) return;
    const column = at.closest(".columns > *, .tabs"), from = at.closest("[data-card]")?.querySelector(".open") || at;
    if (!column || !way(column, from, by)) return;  // with nowhere to go, the page scrolls as always
    event.preventDefault();
    learn();
  });

  // The keys are named when the keyboard first comes to a card, until an arrow was used once, and for "?". Nothing in the board moves for it.
  const hint = document.getElementById("board-keys"), KNOWN = "stoner-top-board-keys";
  let known = false;
  try {
    known = localStorage.getItem(KNOWN) === "1";
  } catch {
    // Then it is named again after a reload.
  }
  function learn() {
    if (known) return;
    known = true;
    try {
      localStorage.setItem(KNOWN, "1");
    } catch { /* as above */ }
  }
  const tell = () => { hint.textContent = boardWords[language].keys(writable); }, hush = () => { hint.textContent = ""; };
  root.addEventListener("focusin", event => { if (!known && event.target.matches(":is(.open, .ask):focus-visible")) tell(); });
  document.addEventListener("focusin", event => { if (!event.target.closest?.("#board .card")) hush(); });
  document.addEventListener("pointerdown", hush, true);
  document.addEventListener("keydown", event => {
    if (event.key !== "?" || event.metaKey || event.ctrlKey || event.altKey || event.isComposing || event.defaultPrevented || root.hidden || root.closest("[inert]") || root.inert ||
      event.target.closest?.("input, textarea, select, [contenteditable]") || document.querySelector("dialog[open]")) return;
    event.preventDefault();
    if (hint.textContent) hush();
    else tell();
  });
})();
