"use strict";

// Private to the authenticated browser in this tab. Reading never writes a receipt to Stoner.
const dispatchInbox = (() => {
  const seen = new Set(), unread = new Set(), pinned = new Set(), later = new Set();
  const archive = document.getElementById("desk-archive");
  const history = document.getElementById("qa-list");
  const feed = document.getElementById("desk-feed"), chat = document.getElementById("reply-history");
  const workerUnread = new Set();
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
  // Unsent questions of this tab that no editor shows yet: the server has not identified this browser.
  function stranded() {
    if (prefix) return [];
    try {
      return Object.keys(sessionStorage).filter(key => /^stoner-desk-v1-.+-compose$/.test(key))
        .flatMap(key => JSON.parse(sessionStorage.getItem(key))?.items || [])
        .map(item => item?.body).filter(body => typeof body === "string" && body.trim());
    } catch { return []; }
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
  // Worker excerpts have no archive. Track only arrivals since this tab's
  // first list, and forget a reply once it is no longer the task's latest.
  function observeTasks(previous, previews = {}) {
    const prior = new Set(workerUnread);
    workerUnread.clear();
    if (!previous) return;
    for (const [task, item] of Object.entries(previews)) {
      if (!item.mine && (prior.has(item.id) || previous[task]?.id !== item.id)) workerUnread.add(item.id);
    }
    watch();
  }
  function markRead(ids) {
    let changed = false;
    for (const id of ids) if (unread.delete(id) || workerUnread.delete(id)) changed = true;
    if (!changed) return;
    remember();
    dispatcher.refreshMarks();
  }

  // Count the answer text, never a timestamp, a preview or an obscured chat.
  function visible() {
    if (document.hidden || !document.hasFocus()) return [];
    if (!archive.open && !document.body.classList.contains("task-open")) return [];
    const root = archive.open ? history : document.body.classList.contains("desk-open") ? feed : chat;
    if (root === feed && document.getElementById("desk-quote").hidden) return [];
    if (!root.clientHeight || document.querySelector("dialog[open]:not(#desk-archive)")) return [];
    const bounds = root.getBoundingClientRect(), ids = [];
    const selector = root === history ? "[data-reply]" : root === chat ? "[data-message]" : "[data-id]";
    for (const article of root.querySelectorAll(selector)) {
      const id = article.dataset.reply || article.dataset.message || article.dataset.id;
      if (!(root === chat ? workerUnread : unread).has(id)) continue;
      const body = article.querySelector(root === feed ? "span" : "p");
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
    if ((!unread.size && !workerUnread.size) || document.hidden) return;
    frame = requestAnimationFrame(() => {
      const start = new Set(visible());
      if (start.size) timer = setTimeout(() => markRead(visible().filter(id => start.has(id))), 500);
    });
  }
  for (const target of [history, window, chat, feed]) target.addEventListener("scroll", watch, {passive:true});
  for (const event of ["resize", "focus", "blur"]) window.addEventListener(event, watch);
  document.addEventListener("visibilitychange", watch);
  const resize = new ResizeObserver(watch);
  for (const target of [history, chat, feed]) resize.observe(target);
  const overlays = new MutationObserver(watch);
  for (const modal of document.querySelectorAll("dialog")) overlays.observe(modal, {attributeFilter:["open"]});

  return {unread, pinned, later, observe, observeTasks, workerUnread, watch, toggle, markRead, rememberSearch, search,
    stranded, compose:value => save("compose", value)};
})();
