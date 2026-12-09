"use strict";

const labels = {
  ko: {
    views: ["할 일", "세션", "작업", "이벤트", "메시지", "메모", "설정"],
    navigation: "현황 화면", search: "현재 목록 검색", filter: "필터", all: "전체",
    loading: "연결 중…", live: "갱신 중", empty: "항목 없음", close: "상세 닫기",
    auth: "터미널에 표시된 접속 URL을 다시 열어 주세요.",
    missing: "Stoner DB 없음. DB가 생기면 자동으로 다시 조회.",
    schema: "현재 Stoner와 DB 스키마가 맞지 않음.",
    unavailable: "갱신 실패. 이전 화면 표시 중.", noData: "조회 실패. 다시 연결 중.",
    outside: "현재 목록에 해당 항목이 없음."
  },
  en: {
    views: ["Tasks", "Sessions", "Work", "Events", "Messages", "Memos", "Settings"],
    navigation: "Dashboard views", search: "Search this list", filter: "Filter", all: "All",
    loading: "Connecting…", live: "Live", empty: "No items", close: "Close details",
    auth: "Reopen the dashboard URL printed in the terminal.",
    missing: "Stoner database missing. Waiting for it to appear.",
    schema: "This dashboard and the database schema are incompatible.",
    unavailable: "Refresh failed. Showing the last result.", noData: "Could not load data. Reconnecting.",
    outside: "This item is outside the current list."
  }
};
const views = ["tasks", "sessions", "work", "events", "messages", "memos", "settings"];
const keyColumn = {tasks: 2, sessions: 2, work: 6, events: 1, messages: 1, memos: 1, settings: 0};
const element = id => document.getElementById(id);
const ui = Object.fromEntries(["views", "status", "updated", "heading", "search", "filter", "headers", "rows",
  "empty", "detail", "detail-title", "close", "facts", "links"].map(id => [id, element(id)]));
const interval = Number(document.documentElement.dataset.interval);
const fragment = location.hash.slice(1);
if (fragment) {
  history.replaceState(null, "", "/");
  sessionStorage.setItem("stoner-top-token", fragment);
}
const token = sessionStorage.getItem("stoner-top-token");
const states = Object.fromEntries(views.map(view => [view, {search: "", filter: "", selected: null, data: null}]));
let active = "tasks";
let language = document.documentElement.lang;
let timer;
let inFlight;
let authFailed = !token;
const words = () => labels[language];

function node(tag, value) {
  const el = document.createElement(tag);
  if (value != null) el.textContent = value;
  return el;
}

function status(key, error = false) {
  const text = words()[key];
  if (ui.status.textContent !== text) ui.status.textContent = text;
  ui.status.dataset.error = error;
}

function chosen(state) {
  return state.data?.rows.find(row => row.id === state.selected);
}

function visibleRows(state) {
  const query = state.search.trim().toLocaleLowerCase(language);
  return (state.data?.rows || []).filter(row =>
    (!state.filter || row.filters.includes(state.filter)) &&
    (!query || [...row.cells, ...row.filters, ...row.facts.map(([, value]) => value)].some(
      text => text.toLocaleLowerCase(language).includes(query)
    ))
  );
}

function chooseRow(id) {
  states[active].selected = id;
  for (const row of ui.rows.children) row.dataset.selected = row.dataset.id === id;
  renderDetail();
}

function renderRows(state) {
  const focused = document.activeElement.closest("tr")?.dataset.id;
  const rows = visibleRows(state);
  ui.rows.replaceChildren(...rows.map(row => {
    const tr = node("tr");
    tr.dataset.id = row.id;
    tr.dataset.selected = row.id === state.selected;
    row.cells.forEach((text, index) => {
      const td = node("td");
      if (index === 0) td.dataset.tone = row.tone;
      if (index === keyColumn[active] && active !== "settings") {
        const button = node("button", text || row.id);
        button.type = "button";
        button.addEventListener("click", () => {
          chooseRow(row.id);
          ui.close.focus();
        });
        td.append(button);
      } else {
        td.textContent = text;
      }
      tr.append(td);
    });
    return tr;
  }));
  ui.empty.hidden = !state.data || rows.length > 0;
  if (focused) focusRow(focused);
}

function focusRow(id) {
  const row = [...ui.rows.children].find(el => el.dataset.id === id);
  (row?.querySelector("button") || ui.search).focus({preventScroll: true});
}

function renderDetail() {
  const row = chosen(states[active]);
  ui.detail.hidden = !row;
  if (!row) return;
  const focusedLink = [...ui.links.children].indexOf(document.activeElement);
  ui["detail-title"].textContent = row.cells[keyColumn[active]] || row.id;
  const fields = states[active].data.columns.map((label, i) => [label, row.cells[i]])
    .filter(([label, value], i) => label && value && i !== keyColumn[active]);
  ui.facts.replaceChildren(...[...fields, ...row.facts].filter(([, value]) => value)
    .flatMap(([label, value]) => [node("dt", label), node("dd", value)]));
  ui.links.replaceChildren(...row.links.map(([view, id, label]) => {
    const button = node("button", "↗ " + label);
    button.type = "button";
    button.addEventListener("click", () => openView(view, id));
    return button;
  }));
  if (focusedLink >= 0) (ui.links.children[focusedLink] || ui.close).focus({preventScroll: true});
}

function render() {
  const state = states[active];
  document.documentElement.lang = language;
  ui.heading.textContent = words().views[views.indexOf(active)];
  ui.views.setAttribute("aria-label", words().navigation);
  ui.search.placeholder = words().search;
  ui.search.setAttribute("aria-label", words().search);
  ui.filter.setAttribute("aria-label", words().filter);
  ui.close.setAttribute("aria-label", words().close);
  ui.empty.textContent = words().empty;
  [...ui.views.children].forEach((button, index) => {
    button.textContent = words().views[index];
    button.setAttribute("aria-current", String(views[index] === active));
  });

  const all = node("option", words().all);
  all.value = "";
  const options = [...new Set(state.data?.rows.flatMap(row => row.filters).filter(Boolean) || [])];
  if (state.filter && !options.includes(state.filter)) options.push(state.filter);
  ui.filter.replaceChildren(all, ...options.map(label => node("option", label)));
  ui.filter.value = state.filter;
  ui.filter.hidden = options.length === 0;
  const headers = node("tr");
  for (const label of state.data?.columns || []) {
    const th = node("th", label);
    th.scope = "col";
    headers.append(th);
  }
  ui.headers.replaceChildren(headers);
  renderRows(state);
  renderDetail();
}

async function poll() {
  if (document.hidden || authFailed || inFlight) return;
  const view = active;
  const state = states[view];
  const request = new AbortController();
  inFlight = request;
  try {
    const response = await fetch(`/api/${view}?since=${state.data?.revision || ""}`, {
      headers: {"X-Stoner-Token": token}, cache: "no-store", signal: request.signal
    });
    if (request.signal.aborted) return;
    if (response.status === 401) {
      authFailed = true;
      status("auth", true);
      return;
    }
    if (!response.ok) {
      const {error} = await response.json().catch(() => ({}));
      if (!request.signal.aborted) {
        status(["missing", "schema"].includes(error) ? error : state.data ? "unavailable" : "noData", true);
      }
      return;
    }
    if (response.status !== 204) {
      const data = await response.json();
      if (request.signal.aborted) return;
      state.data = data;
      language = data.lang;
      document.documentElement.dataset.palette = data.palette;
      render();
    }
    status(state.selected && !chosen(state) ? "outside" : "live");
    const checked = new Date();
    ui.updated.dateTime = checked.toISOString();
    ui.updated.textContent = checked.toLocaleTimeString(language);
  } catch (error) {
    if (!request.signal.aborted) status(state.data ? "unavailable" : "noData", true);
  } finally {
    if (inFlight === request) {
      inFlight = null;
      if (!document.hidden && !authFailed) timer = setTimeout(poll, Math.min(interval * 1000, 2 ** 31 - 1));
    }
  }
}

function stopPolling() {
  clearTimeout(timer);
  inFlight?.abort();
  inFlight = null;
}

function openView(view, id) {
  if (!states[view]) return;
  stopPolling();
  active = view;
  const state = states[view];
  if (id != null) state.selected = id;
  ui.search.value = state.search;
  render();
  if (id != null) (chosen(state) ? ui.close : ui.search).focus({preventScroll: true});
  if (!state.data && !authFailed) status("loading");
  poll();
}

views.forEach(view => {
  const button = node("button");
  button.type = "button";
  button.addEventListener("click", () => openView(view));
  ui.views.append(button);
});
ui.search.addEventListener("input", () => {
  states[active].search = ui.search.value;
  renderRows(states[active]);
});
ui.filter.addEventListener("change", () => {
  states[active].filter = ui.filter.value;
  renderRows(states[active]);
});
function closeDetail() {
  const id = states[active].selected;
  chooseRow(null);
  focusRow(id);
}
ui.close.addEventListener("click", closeDetail);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !ui.detail.hidden && event.target !== ui.search) closeDetail();
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) stopPolling();
  else poll();
});
render();
status("loading");
if (authFailed) status("auth", true);
else poll();
