"use strict";

// Private to the authenticated browser in this tab. Reading never writes a receipt to Stoner.
const dispatchInbox = (() => {
  const seen = new Set(), unread = new Set(), pinned = new Set(), later = new Set();
  const archive = document.getElementById("desk-archive");
  const history = document.getElementById("qa-list");
  let prefix, observed, frame, timer;

  function load(key) {
    if (!prefix) return;
    try { return JSON.parse(sessionStorage.getItem(prefix + key)); } catch { return null; }
  }
  function save(key, value) {
    if (!prefix) return false;
    try {
      sessionStorage.setItem(prefix + key, JSON.stringify(value));
      return true;
    } catch {
      // A full store must not bring back a draft that has since been sent or deleted.
      try { sessionStorage.removeItem(prefix + key); } catch {}
      return false;
    }
  }
  function remember() {
    save("marks", {seen:[...seen], unread:[...unread], pinned:[...pinned], later:[...later]});
  }
  // Look up a history entry only after the server has identified this browser.
  function searches() {
    const items = load("searches");
    return Array.isArray(items) ? items.slice(-20) : [];
  }
  function rememberSearch(key, terms) {
    if (!prefix) return;
    const recent = searches().filter(item => item?.key !== key);
    if (terms.list.length <= 1024) recent.push({key, ...terms});
    save("searches", recent.slice(-20));
  }
  function search(key) {
    return searches().find(item => item?.key === key && typeof item.list === "string" &&
      (item.qa == null || typeof item.qa === "string"));
  }
  function observe(snapshot) {
    if (!snapshot || snapshot === observed) return;
    const first = !observed;
    observed = snapshot;
    let baseline = first;
    if (first) {
      if (snapshot.browserId) prefix = "stoner-desk-v1-" + snapshot.browserId + "-";
      const marks = load("marks");
      baseline = !Array.isArray(marks?.seen);
      for (const [key, set] of Object.entries({seen, unread, pinned, later})) {
        if (!Array.isArray(marks?.[key])) continue;
        for (const id of marks[key]) if (typeof id === "string" && id && id.length <= 140) set.add(id);
      }
    }
    // Only arrivals since the first snapshot count. Keep IDs for replies that roll out
    // of the chat, so they can still be opened through the authenticated Q&A history.
    const live = new Set();
    let changed = first;
    for (const m of snapshot.messages) {
      if (m.mine) continue;
      live.add(m.id);
      if (seen.has(m.id)) continue;
      changed = true;
      if (!baseline) {
        unread.add(m.id);
        dispatchHistory.arrived(m);
      }
      seen.add(m.id);
    }
    if (seen.size > 5000) for (const id of seen) if (!live.has(id) && !unread.has(id)) seen.delete(id);
    if (changed) remember();
    if (first) return load("compose");
  }
  function toggle(set, id) {
    if (!set.delete(id)) set.add(id);
    remember();
  }
  function markRead(ids) {
    let changed = false;
    for (const id of ids) if (unread.delete(id)) changed = true;
    if (!changed) return;
    remember();
    dispatcher.refreshMarks();
  }

  // Count the answer text, never a timestamp, a preview or an obscured chat.
  function visible() {
    if (!archive.open || document.hidden || !document.hasFocus()) return [];
    const root = history;
    if (!root.clientHeight || document.querySelector("dialog[open]:not(#desk-archive)")) return [];
    const bounds = root.getBoundingClientRect(), ids = [];
    for (const article of root.querySelectorAll("[data-reply]")) {
      const id = article.dataset.reply;
      if (!unread.has(id)) continue;
      const body = article.querySelector("p");
      const rect = body.getBoundingClientRect();
      const top = Math.max(rect.top, bounds.top, 0), bottom = Math.min(rect.bottom, bounds.bottom, innerHeight);
      if (bottom - top < Math.min(rect.height * .6, bounds.height * .5, 96)) continue;
      if (document.elementFromPoint(rect.left + rect.width / 2, (top + bottom) / 2) === body) ids.push(id);
    }
    return ids;
  }
  function watch() {
    clearTimeout(timer);
    cancelAnimationFrame(frame);
    if (!unread.size || document.hidden) return;
    frame = requestAnimationFrame(() => {
      const start = new Set(visible());
      if (start.size) timer = setTimeout(() => markRead(visible().filter(id => start.has(id))), 500);
    });
  }
  for (const target of [history, window]) target.addEventListener("scroll", watch, {passive:true});
  for (const event of ["resize", "focus", "blur"]) window.addEventListener(event, watch);
  document.addEventListener("visibilitychange", watch);
  const resize = new ResizeObserver(watch);
  resize.observe(history);
  const overlays = new MutationObserver(watch);
  for (const modal of document.querySelectorAll("dialog")) overlays.observe(modal, {attributeFilter:["open"]});

  return {unread, pinned, later, observe, watch, toggle, markRead, rememberSearch, search,
    compose:value => save("compose", value)};
})();
