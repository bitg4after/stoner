"use strict";
/* The pane at the right of a board or a list, with what was picked there. The rest stays in view, and where the window is narrow the pane
   covers it (side-pane.css). This file knows how a pane covers, closes and gives the focus back. The page that uses it fills it.

   const side = sidePane(document.getElementById("my-pane"), {
     state: "row",                // its key in history.state: Back closes a pane that covers the page. Leave it out when the page
                                  // puts what is open into the history itself
     shown: () => id or null,     // what is open now; null as well while another page is shown
     behind: () => [list],        // what takes no press or focus under it, beside the parts of the page that are always there
     home: id => element or null, // where the focus goes when it closes: the row that was picked
     close: () => {...},          // Escape or a press beside it: the page closes it as its own × does
     pick: element => true        // may be left out: a press beside it landed on this. True: the page has shown that instead
   });
   To open, or to show another row in the open pane: fill it, then side.open(true).
   To close: empty it, then side.closed(id); side.closed() leaves the focus alone, for a change of page.
   In the page's render: side.fit() when the size may have changed, and if (side.left()) close it: the user went Back. */
function sidePane(pane, {state, shown, behind, home, close, pick}) {
  const scrim = document.createElement("div");
  scrim.className = "side-scrim";
  scrim.hidden = true;
  pane.classList.add("side-pane");
  pane.before(scrim);
  let stacked = false;  // whether Back closes it
  const covers = () => !pane.hidden && getComputedStyle(pane).position === "fixed";
  const always = () => [".shell", "main > header", "#views", "#desk"].map(part => document.querySelector(part));
  function fit() {
    const on = covers(), id = shown();
    scrim.hidden = !on;
    for (const el of [...always(), ...behind()]) if (el) el.inert = on && !pane.contains(el);  // a page may move the desk into the pane
    if (id == null || !state) return;
    // The window may also become narrow while the pane is open.
    const was = window.history.state?.[state];
    if (on && was !== id) window.history[was ? "replaceState" : "pushState"]({...window.history.state, [state]: id}, "");
    stacked = Boolean(window.history.state?.[state]);
  }
  // fresh: the pane shows something else than before, from its beginning. The focus stays on the row that was pressed.
  function open(fresh = false) {
    pane.hidden = false;
    if (fresh) for (const el of [pane, ...pane.querySelectorAll(":scope > .content")]) el.scrollTop = 0;
    fit();
  }
  // here: the page is still shown, so its entry in the history goes as well.
  function closed(id = null, here = true) {
    pane.hidden = true;
    fit();
    if (stacked && here && window.history.state?.[state]) window.history.back();
    stacked = false;
    if (id == null) return;
    const at = home(id);
    at?.focus({preventScroll: true});
    at?.scrollIntoView({block: "nearest"});  // the list may have moved on below the pane
  }
  // Another row can be seen beside the pane. A press on it shows that row, and does not only close the pane.
  function under({clientX, clientY}) {
    scrim.hidden = true;
    for (const el of [...always(), ...behind()]) if (el) el.inert = false;  // what is inert is not found, but what lies below it is
    const el = document.elementFromPoint(clientX, clientY);
    fit();
    return el;
  }
  scrim.addEventListener("click", event => {
    const el = pick && under(event);
    if (!el || !pick(el)) close();
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || shown() == null || event.isComposing || event.defaultPrevented || document.querySelector("dialog[open]")) return;
    if (document.getElementById("desk").contains(event.target) || event.target.matches?.('input[type="search"]')) return;  // there it clears the field
    event.preventDefault();
    close();
  });
  return {open, closed, covers, fit, left: () => stacked && shown() != null && !window.history.state?.[state]};
}
