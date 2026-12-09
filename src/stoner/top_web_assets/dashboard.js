"use strict";

const labels = {
  ko: {
    views: ["할 일", "세션", "작업", "이벤트", "메시지", "메모", "설정", "리포트"],
    navigation: "현황 화면", search: "현재 목록 검색", filter: "필터", all: "전체",
    taskStates: "할 일 상태", taskTag: "태그", allTags: "모든 태그",
    stateLabels: {"": "ALL", working: "진행 중", "waiting-user": "응답 대기", idle: "IDLE", review: "리뷰",
      "waiting-session": "세션 대기", "owner-ended": "세션 종료", done: "완료", failed: "실패", declined: "거절"},
    audience: "메시지 대상", everyone: "모든 대상", user: "사용자", agent: "에이전트",
    delivery: "전달 상태", everyStatus: "모든 상태", stone: "돌멩이 터뜨리기", references: "관련 링크",
    count: (visible, total) => `${visible} / ${total}개 표시`,
    loading: "연결 중…", live: "갱신 중", empty: "항목 없음", close: "상세 닫기",
    auth: "이 로컬 주소에 저장된 접속 토큰이 없음. 터미널에 나온 전체 주소를 한 번 열어 주세요.",
    offline: "로컬 서버에 연결할 수 없음. 서버를 다시 띄웠다면 새 주소를 열어 주세요.",
    missing: "Stoner DB 없음. DB가 생기면 자동으로 다시 조회.",
    schema: "현재 Stoner와 DB 스키마가 맞지 않음.",
    unavailable: "갱신 실패. 이전 화면 표시 중.", noData: "조회 실패. 다시 연결 중.",
    outside: "현재 목록에 해당 항목이 없음.", edit: "편집", newMemo: "메모 작성", compose: "메시지 전송",
    cancel: "취소", save: "저장", send: "보내기", nextStep: "다음 단계", subject: "제목", body: "내용", recipient: "받는 세션",
    saving: "저장 중…", stored: "저장됨", sent: "메시지를 전송 대기열에 넣음",
    selectSession: "세션 이름, 에이전트 또는 ID 검색", noSessions: "보낼 수 있는 세션이 없음.", noSessionMatch: "일치하는 세션 없음",
    editTags: "태그 편집", addTag: "붙일 태그 검색", removeTag: name => `#${name} 제거`, noTags: "붙은 태그 없음",
    availableTags: "추가할 수 있는 태그", noTagMatch: "일치하는 태그 없음",
    recommendedSessions: "추천 세션", recentActivity: "최근 활동 순", searchResults: "검색 결과",
    invalid: "입력값을 확인해 주세요.", conflict: "다른 곳에서 수정된 항목. 닫은 뒤 다시 열어 주세요.",
    missingRow: "해당 항목을 찾을 수 없음.", protected: "보호된 항목은 웹에서 편집할 수 없음.",
    writeDenied: "서버에 DB 쓰기 권한이 없어 저장하지 못함.",
    writeBusy: "DB를 다른 작업에서 사용 중. 잠시 후 다시 시도해 주세요.",
    saveFailed: "저장하지 못함. 입력 내용은 그대로 유지됨.",
    readonly: "읽기 전용 화면임. 쓰기 모드에서 다시 시도해 주세요.",
    origin: "현재 서버 주소에서 화면을 다시 열고 시도해 주세요.",
    moreWorktrees: n => `+${n}곳`,
    weeklyOpen: "주간 리포트 발행", weeklySummary: "요약 포함", weeklyGenerate: "미리보기 만들기", weeklyPublish: "Slack 발행",
    weeklyConfirm: "발행 확인", weeklyConfirmText: "위 내용을 설정된 Slack 채널에 보낼까요?",
    weeklyGenerating: "주간 리포트 생성 중…", weeklyReady: "발행할 내용을 확인해 주세요.",
    weeklySending: "Slack 발행 중…", weeklyPublished: "Slack에 발행됨.",
    reportSummaryFailed: "요약 생성에 실패해 요약 없이 미리보기를 만들었음.",
    reportSummaryUnapproved: "터미널에서 요약 명령을 먼저 승인해 주세요.",
    reportNoSummaryCommand: "설정된 요약 명령이 없음.", reportNoWebhook: "설정된 Slack 웹훅이 없음.",
    reportSlackFailed: "Slack 발행에 실패함.", reportGenerateFailed: "주간 리포트 생성에 실패함.",
    reportBusy: "이미 리포트를 처리 중임.", reportDisabled: "리포트 기능이 꺼져 있음.",
    reportMissing: "미리보기를 찾을 수 없음. 다시 만들어 주세요.", reportNotReady: "미리보기를 먼저 만들어 주세요."
  },
  en: {
    views: ["Tasks", "Sessions", "Work", "Events", "Messages", "Memos", "Settings", "Report"],
    navigation: "Dashboard views", search: "Search this list", filter: "Filter", all: "All",
    taskStates: "Task status", taskTag: "Tag", allTags: "All tags",
    stateLabels: {"": "ALL", working: "In progress", "waiting-user": "Waiting for reply", idle: "IDLE", review: "Review",
      "waiting-session": "Waiting for session", "owner-ended": "Session ended", done: "Done", failed: "Failed", declined: "Declined"},
    audience: "Message audience", everyone: "All audiences", user: "People", agent: "Agents",
    delivery: "Delivery status", everyStatus: "All statuses", stone: "Burst the stone", references: "Related links",
    count: (visible, total) => `Showing ${visible} of ${total}`,
    loading: "Connecting…", live: "Live", empty: "No items", close: "Close details",
    auth: "No valid token is saved for this local address. Open the full URL printed in the terminal once.",
    offline: "Cannot reach the local server. If it was restarted, open the new URL.",
    missing: "Stoner database missing. Waiting for it to appear.",
    schema: "This dashboard and the database schema are incompatible.",
    unavailable: "Refresh failed. Showing the last result.", noData: "Could not load data. Reconnecting.",
    outside: "This item is outside the current list.", edit: "Edit", newMemo: "New memo", compose: "Send message",
    cancel: "Cancel", save: "Save", send: "Send", nextStep: "Next step", subject: "Subject", body: "Body", recipient: "Recipient session",
    saving: "Saving…", stored: "Saved", sent: "Message queued",
    selectSession: "Search session name, agent or ID", noSessions: "No sessions available.", noSessionMatch: "No matching sessions",
    editTags: "Edit tags", addTag: "Search tags to add", removeTag: name => `Remove #${name}`, noTags: "No tags attached",
    availableTags: "Available tags", noTagMatch: "No matching tags",
    recommendedSessions: "Suggested sessions", recentActivity: "By recent activity", searchResults: "Search results",
    invalid: "Check the entered values.", conflict: "This item changed elsewhere. Close and reopen the editor.",
    missingRow: "This item is unavailable.", protected: "This item is protected from web edits.",
    writeDenied: "The server does not have permission to write to the database.",
    writeBusy: "The database is busy. Try again in a moment.",
    saveFailed: "Could not save. Your input is still here.",
    readonly: "This dashboard is read-only. Reopen it in write mode.",
    origin: "Reopen the dashboard at its current server address and try again.",
    moreWorktrees: n => `+${n} more`,
    weeklyOpen: "Publish weekly report", weeklySummary: "Include summary", weeklyGenerate: "Generate preview", weeklyPublish: "Publish to Slack",
    weeklyConfirm: "Confirm publish", weeklyConfirmText: "Send the text above to the configured Slack channel?",
    weeklyGenerating: "Generating weekly report…", weeklyReady: "Review the text before publishing.",
    weeklySending: "Publishing to Slack…", weeklyPublished: "Published to Slack.",
    reportSummaryFailed: "Summary generation failed. The preview is available without a summary.",
    reportSummaryUnapproved: "Approve the summary command in the terminal first.",
    reportNoSummaryCommand: "No summary command is configured.", reportNoWebhook: "No Slack webhook is configured.",
    reportSlackFailed: "Could not publish to Slack.", reportGenerateFailed: "Could not generate the weekly report.",
    reportBusy: "A report is already in progress.", reportDisabled: "Reports are disabled.",
    reportMissing: "The preview is unavailable. Generate a new preview.", reportNotReady: "Generate the preview first."
  }
};
const views = ["tasks", "sessions", "work", "events", "messages", "memos", "settings", "report"];
const primaryTaskStates = ["", "working", "waiting-user", "idle"];
const keyColumn = {tasks: 2, sessions: 2, work: 6, events: 1, messages: 1, memos: 1, settings: 0};
const element = id => document.getElementById(id);
const ui = Object.fromEntries(["views", "status", "updated", "heading", "controls", "search", "audience", "filter", "headers", "rows",
  "results", "count", "empty", "report", "stone", "task-states", "detail", "detail-title", "close", "facts", "links", "references", "new-item", "edit-item", "editor",
  "edit-form", "edit-title", "edit-fields", "edit-error", "cancel-edit", "save-edit", "weekly-open", "weekly-dialog", "weekly-title",
  "weekly-summary", "weekly-summary-label", "weekly-generate", "weekly-status", "weekly-warning", "weekly-text",
  "weekly-confirmation", "weekly-close", "weekly-publish"].map(id => [id, element(id)]));
const interval = Number(document.documentElement.dataset.interval);
const writable = document.documentElement.dataset.writable === "true";
const tokenKey = "stoner-top-token";
const fragment = location.hash.slice(1);

function savedToken() {
  for (const storage of ["localStorage", "sessionStorage"]) {
    try {
      const value = window[storage].getItem(tokenKey);
      if (value) return value;
    } catch {
      // Some browsers disable one or both stores.
    }
  }
  return null;
}

const token = fragment || savedToken();
let tokenSaved = false;

function rememberToken() {
  if (tokenSaved) return;
  for (const storage of ["localStorage", "sessionStorage"]) {
    try {
      window[storage].setItem(tokenKey, token);
      tokenSaved = true;
      if (fragment) history.replaceState(null, "", "/");
      return;
    } catch {
      // If both stores are unavailable, leave the URL intact for reload.
    }
  }
}
const states = Object.fromEntries(views.map(view => [view, {search: "", filter: "", audience: "", status: "", selected: null, data: null}]));
let active = "tasks";
let language = document.documentElement.lang;
let timer;
let inFlight;
let authFailed = !token;
const words = () => labels[language];
const settingFeedback = new Map();
const compact = matchMedia("(max-width: 1000px)");

function placeDetail() {
  const selected = compact.matches && !ui.detail.hidden
    ? [...ui.rows.children].find(row => row.dataset.id === states[active].selected)
    : null;
  const current = ui.detail.closest(".inline-detail");
  if (current && selected && current === selected.nextElementSibling) return;
  const focused = ui.detail.contains(document.activeElement) ? document.activeElement : null;
  if (current) {
    ui.results.append(ui.detail);
    current.remove();
  }
  if (selected) {
    const row = node("tr");
    row.className = "inline-detail";
    const cell = node("td");
    cell.colSpan = [...selected.cells].filter(td => getComputedStyle(td).display !== "none").length;
    cell.append(ui.detail);
    row.append(cell);
    selected.after(row);
  }
  focused?.focus({preventScroll: true});
}

compact.addEventListener("change", placeDetail);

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
  return state.data?.rows?.find(row => row.id === state.selected) || (state.linked?.id === state.selected ? state.linked : undefined);
}

function visibleRows(state) {
  const query = state.search.trim().toLocaleLowerCase(language);
  return (state.data?.rows || []).filter(row =>
    (!state.status || row.state === state.status) &&
    (!state.audience || row.audience === state.audience) &&
    (!state.filter || row.filters.includes(state.filter)) &&
    (!query || [...row.cells, ...row.filters, ...row.facts.map(([, value]) => value)].some(
      text => text.toLocaleLowerCase(language).includes(query)
    ))
  );
}

function chooseRow(id) {
  states[active].selected = id;
  for (const row of ui.rows.children) {
    if (!row.dataset.id) continue;
    row.dataset.selected = row.dataset.id === id;
    row.querySelector(".row-title")?.setAttribute("aria-expanded", row.dataset.selected);
  }
  renderDetail();
}

async function postWrite(path, payload, requestId) {
  const response = await fetch(path, {
    method: "POST",
    headers: {"X-Stoner-Token": token, "X-Stoner-Request": requestId, "Content-Type": "application/json"},
    body: JSON.stringify(payload)
  });
  return {ok: response.ok, result: await response.json()};
}

function settingControl(row) {
  const control = node("div");
  control.className = "setting-control";
  const select = editSelect(row.edit.options);
  select.className = "setting-select";
  select.dataset.version = row.edit.version;
  select.dataset.lang = language;
  select.setAttribute("aria-label", row.cells[0]);
  select.value = row.edit.version;
  if (select.selectedIndex < 0) {
    select.value = row.edit.options.find(([, label]) => label === row.cells[1])?.[0] || "";
  }
  const savedValue = select.value;
  const notice = node("span");
  notice.className = "setting-feedback";
  notice.setAttribute("role", "status");
  function showFeedback() {
    const progress = settingFeedback.get(row.id);
    select.disabled = progress?.code === "saving";
    if (select.disabled) select.value = progress.value;
    notice.textContent = progress ? words()[progress.code] || words().saveFailed : "";
    notice.dataset.error = String(Boolean(progress?.error));
  }
  select.addEventListener("change", async () => {
    if (select.disabled || select.value === savedValue) return;
    const value = select.value;
    settingFeedback.set(row.id, {code: "saving", value});
    showFeedback();
    try {
      const {ok, result} = await postWrite("/api/settings", {
        key: row.edit.key, version: row.edit.version, value
      }, crypto.randomUUID());
      if (ok) {
        const current = states.settings.data?.rows.find(item => item.id === row.id);
        if (current?.edit.version === row.edit.version) current.edit.version = value;
        if (active === "settings") stopPolling();
      }
      settingFeedback.set(row.id, ok ? {code: "stored"} : {code: result.error, error: true});
    } catch {
      settingFeedback.set(row.id, {code: "offline", error: true});
    }
    if (active === "settings") {
      showFeedback();
      renderRows(states.settings, false);
      poll();
    }
  });
  showFeedback();
  control.append(select, notice);
  return control;
}

function renderRows(state, preserveSelect = true) {
  const control = document.activeElement;
  const focused = control.closest("tr")?.dataset.id;
  const rows = visibleRows(state);
  if (preserveSelect && active === "settings" && control.matches(".setting-select") && control.dataset.lang === language
      && rows.find(row => row.id === focused)?.edit?.version === control.dataset.version
      && settingFeedback.get(focused)?.code !== "saving") {
    return;
  }
  const detailFocused = ui.detail.contains(control);
  if (ui.detail.closest(".inline-detail")) ui.results.append(ui.detail);
  ui.rows.replaceChildren(...rows.map(row => {
    const tr = node("tr");
    tr.dataset.id = row.id;
    tr.dataset.selected = row.id === state.selected;
    row.cells.forEach((text, index) => {
      const settingName = active === "settings" && index === 0;
      const td = node(settingName ? "th" : "td");
      if (settingName) {
        td.scope = "row";
        td.className = "setting-name";
      }
      if (index === 0) td.dataset.tone = row.tone;
      if (active === "settings" && index === 1 && writable && row.edit) {
        td.append(settingControl(row));
      } else if (active !== "settings" && index === keyColumn[active]) {
        const button = node("button", text || row.id);
        button.type = "button";
        button.className = "row-title";
        button.setAttribute("aria-expanded", String(row.id === state.selected));
        button.setAttribute("aria-controls", "detail");
        button.addEventListener("click", () => {
          chooseRow(row.id);
          ui.close.focus();
        });
        td.append(button);
        if (active === "sessions" && row.worktree) {
          const meta = node("div");
          meta.className = "row-worktree";
          meta.append(node("span", row.worktree.name));
          if (row.worktree.more) meta.append(node("small", words().moreWorktrees(row.worktree.more)));
          td.append(meta);
        }
      } else {
        td.textContent = text;
      }
      tr.append(td);
    });
    return tr;
  }));
  ui.empty.hidden = !state.data || rows.length > 0;
  ui.count.hidden = !state.data || rows.length === state.data.rows.length;
  if (!ui.count.hidden) ui.count.textContent = words().count(rows.length, state.data.rows.length);
  placeDetail();
  if (detailFocused) control.focus({preventScroll: true});
  else if (focused) focusRow(focused);
}

function focusRow(id) {
  const row = [...ui.rows.children].find(el => el.dataset.id === id);
  (row?.querySelector("button, select") || ui.search).focus({preventScroll: true});
}

function renderDetail() {
  const row = chosen(states[active]);
  ui.detail.hidden = !row;
  placeDetail();
  if (!row) return;
  const focusedLink = [...ui.links.children].indexOf(document.activeElement);
  const focusedReference = [...ui.references.children].indexOf(document.activeElement);
  ui["detail-title"].textContent = row.cells[keyColumn[active]] || row.id;
  const externalLinks = (row.references || []).map(([label, href]) => {
    const link = node("a", label + " ↗");
    link.href = href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  });
  const internalLinks = row.links.map(([view, id, label]) => {
    const button = node("button", "↗ " + label);
    button.type = "button";
    button.addEventListener("click", () => openView(view, id));
    return button;
  });
  const relatedView = ["sessions", "work", "events"].includes(active);
  ui.references.replaceChildren(...externalLinks, ...(relatedView ? internalLinks : []));
  ui.references.hidden = !ui.references.children.length;
  ui["edit-item"].hidden = !writable || !(row.edit || active === "sessions");
  ui["edit-item"].textContent = active === "sessions" ? words().compose : active === "tasks" ? words().editTags : words().edit;
  if (focusedReference >= 0) (ui.references.children[focusedReference] || ui.close).focus({preventScroll: true});
  const fields = states[active].data.columns.map((label, i) => [label, row.cells[i]])
    .filter(([label, value], i) => label && value && i !== keyColumn[active]);
  ui.facts.replaceChildren(...[...fields, ...row.facts].filter(([, value]) => value)
    .flatMap(([label, value]) => [node("dt", label), node("dd", value)]));
  ui.links.replaceChildren(...(relatedView ? [] : internalLinks));
  if (focusedLink >= 0) (ui.links.children[focusedLink] || ui.close).focus({preventScroll: true});
}

function renderTaskStates(state) {
  const group = ui["task-states"];
  group.hidden = active !== "tasks";
  if (group.hidden) return;
  group.setAttribute("aria-label", words().taskStates);
  const focused = document.activeElement?.dataset.taskState;
  const counts = new Map([["", state.data?.rows.length || 0]]);
  for (const row of state.data?.rows || []) {
    counts.set(row.state, (counts.get(row.state) || 0) + 1);
  }
  const options = Object.keys(words().stateLabels).filter(key =>
    primaryTaskStates.includes(key) || counts.has(key) || key === state.status
  );
  const buttons = options.map(key => {
    const button = node("button", words().stateLabels[key]);
    button.type = "button";
    button.dataset.taskState = key;
    button.setAttribute("aria-pressed", String(key === state.status));
    if (state.data) {
      button.append(node("span", (counts.get(key) || 0).toLocaleString(language)));
    }
    button.addEventListener("click", () => {
      state.status = key;
      const selected = chosen(state);
      if (key && selected && selected.state !== key) {
        state.selected = null;
        renderDetail();
      }
      for (const option of buttons) {
        option.setAttribute("aria-pressed", String(option === button));
      }
      renderRows(state);
    });
    return button;
  });
  group.replaceChildren(...buttons);
  if (focused != null) buttons.find(button => button.dataset.taskState === focused)?.focus({preventScroll: true});
}

function renderReport(periods) {
  ui.report.replaceChildren(...periods.map(({title, dates, metrics}) => {
    const period = node("section");
    const date = node("p", dates);
    date.className = "period-dates";
    const list = node("dl");
    for (const [label, value] of metrics) {
      const metric = node("div");
      metric.append(node("dt", label), node("dd", value.toLocaleString(language)));
      list.append(metric);
    }
    period.append(node("h2", title), date, list);
    return period;
  }));
}

function render() {
  const state = states[active];
  document.documentElement.lang = language;
  ui.heading.textContent = words().views[views.indexOf(active)];
  ui.views.setAttribute("aria-label", words().navigation);
  ui.search.placeholder = words().search;
  ui.search.setAttribute("aria-label", words().search);
  const isMessageView = active === "messages";
  const isTaskView = active === "tasks";
  ui.filter.setAttribute("aria-label", isMessageView ? words().delivery : isTaskView ? words().taskTag : words().filter);
  renderTaskStates(state);
  ui.audience.setAttribute("aria-label", words().audience);
  ui.stone.setAttribute("aria-label", words().stone);
  ui.references.setAttribute("aria-label", words().references);
  ui.close.setAttribute("aria-label", words().close);
  ui.empty.textContent = words().empty;
  [...ui.views.children].forEach((button, index) => {
    button.textContent = words().views[index];
    button.setAttribute("aria-current", String(views[index] === active));
    if (views[index] === "report") button.classList.add("report-nav");
  });

  ui["new-item"].hidden = !writable || !["memos", "messages"].includes(active);
  ui["new-item"].textContent = active === "memos" ? words().newMemo : words().compose;
  const isReport = active === "report";
  ui["weekly-open"].hidden = !writable || !isReport;
  ui["weekly-open"].textContent = words().weeklyOpen;
  ui.results.dataset.view = active;
  ui.results.hidden = isReport;
  ui.controls.hidden = isReport || active === "settings";
  ui.report.hidden = !isReport;
  if (isReport) {
    ui.detail.hidden = true;
    placeDetail();
    renderReport(state.data?.periods || []);
    return;
  }

  const audienceOptions = [["", words().everyone], ["user", words().user], ["agent", words().agent]];
  ui.audience.replaceChildren(...audienceOptions.map(([value, label]) => {
    const option = node("option", label);
    option.value = value;
    return option;
  }));
  ui.audience.value = state.audience;
  ui.audience.hidden = !isMessageView || !state.data;
  const all = node("option", isMessageView ? words().everyStatus : isTaskView ? words().allTags : words().all);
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
  let reachedServer = false;
  try {
    const response = await fetch(`/api/${view}?since=${state.data?.revision || ""}`, {
      headers: {"X-Stoner-Token": token}, cache: "no-store", signal: request.signal
    });
    reachedServer = true;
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
    if (state.selected && !chosen(state) && state.linkedRef !== state.selected && ["tasks", "sessions", "work"].includes(view)) {
      const selected = state.selected;
      const linked = await fetch(`/api/linked/${view}/${encodeURIComponent(selected)}`, {
        headers: {"X-Stoner-Token": token}, cache: "no-store", signal: request.signal
      });
      if (request.signal.aborted) return;
      if (linked.ok) {
        const row = await linked.json();
        if (request.signal.aborted) return;
        if (state.selected === selected) {
          state.linked = row;
          renderDetail();
        }
      } else if (linked.status === 404) {
        state.linkedRef = selected;
      }
    }
    rememberToken();
    status(state.selected && !chosen(state) ? "outside" : "live");
    const checked = new Date();
    ui.updated.dateTime = checked.toISOString();
    ui.updated.textContent = checked.toLocaleTimeString(language);
  } catch {
    if (!request.signal.aborted) status(!reachedServer ? "offline" : state.data ? "unavailable" : "noData", true);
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
  if (id != null) {
    state.selected = id;
    state.linked = null;
    state.linkedRef = null;
  }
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
ui.audience.addEventListener("change", () => {
  states[active].audience = ui.audience.value;
  renderRows(states[active]);
});
let burst;
let burstTimer;
ui.stone.addEventListener("click", () => {
  clearTimeout(burstTimer);
  burst?.remove();
  burst = node("span", "✦");
  burst.className = "stone-burst";
  burst.setAttribute("aria-hidden", "true");
  ui.stone.append(burst);
  burstTimer = setTimeout(() => burst.remove(), 580);
});
ui.filter.addEventListener("change", () => {
  states[active].filter = ui.filter.value;
  renderRows(states[active]);
});
let editContext;
let saving = false;

function editField(name, label, control, value = "") {
  const field = node("label", label);
  control.name = name;
  control.value = value;
  field.append(control);
  ui["edit-fields"].append(field);
  return control;
}

function editSelect(choices) {
  const select = node("select");
  for (const [value, label] of choices) {
    const option = node("option", label);
    option.value = value;
    select.append(option);
  }
  return select;
}

function editError(code) {
  ui["edit-error"].textContent = words()[code] || words().saveFailed;
  ui["edit-error"].hidden = false;
}

function suggestions(input, {id, heading, hint, empty, recentLimit, searchText, render, onSelect, onInput}) {
  const panel = node("div");
  panel.className = "suggestions";
  panel.hidden = true;
  const header = node("p");
  header.className = "suggestions-heading";
  const list = node("div");
  list.id = id;
  list.className = "suggestion-list";
  list.setAttribute("role", "listbox");
  const emptyMessage = node("p", empty);
  emptyMessage.className = "suggestions-empty";
  panel.append(header, list, emptyMessage);
  input.closest("label").after(panel);
  input.type = "search";
  input.setAttribute("autocomplete", "off");
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", id);
  input.setAttribute("aria-expanded", "false");
  let options = null, visible = [], cursor = -1;

  function close() {
    panel.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }

  function select(option) {
    close();
    onSelect(option);
  }

  function show() {
    if (!options) return;
    const terms = input.value.trim().toLocaleLowerCase(language).split(/\s+/).filter(Boolean);
    const searching = terms.length > 0;
    visible = options.filter(option => {
      const text = searchText(option).toLocaleLowerCase(language);
      return terms.every(term => text.includes(term));
    }).slice(0, searching ? 8 : recentLimit);
    cursor = -1;
    header.replaceChildren(node("strong", searching ? words().searchResults : heading));
    if (!searching && hint) header.append(node("span", hint));
    list.replaceChildren(...visible.map((option, index) => {
      const item = node("button");
      item.type = "button";
      item.tabIndex = -1;
      item.id = `${id}-${index}`;
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", "false");
      item.append(...render(option));
      item.addEventListener("mousedown", event => event.preventDefault());
      item.addEventListener("click", () => select(option));
      return item;
    }));
    emptyMessage.hidden = visible.length > 0;
    panel.hidden = false;
    input.setAttribute("aria-expanded", "true");
    input.removeAttribute("aria-activedescendant");
  }

  input.addEventListener("focus", show);
  input.addEventListener("click", show);
  input.addEventListener("blur", event => {
    if (!panel.contains(event.relatedTarget)) close();
  });
  input.addEventListener("input", () => {
    onInput?.();
    show();
  });
  input.addEventListener("keydown", event => {
    if (event.key === "Escape" && !panel.hidden) {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === "Enter" && !panel.hidden) {
      event.preventDefault();
      if (visible.length && (cursor >= 0 || input.value.trim())) select(visible[Math.max(cursor, 0)]);
    } else if (["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      if (panel.hidden) show();
      if (!visible.length) return;
      cursor = event.key === "ArrowDown" ? (cursor + 1) % visible.length : (cursor <= 0 ? visible.length - 1 : cursor - 1);
      [...list.children].forEach((option, index) => option.setAttribute("aria-selected", String(index === cursor)));
      const activeOption = list.children[cursor];
      input.setAttribute("aria-activedescendant", activeOption.id);
      activeOption.scrollIntoView({block: "nearest"});
    }
  });
  return {
    setOptions(items) {
      const initial = options === null;
      options = items;
      if (document.activeElement === input && (initial || !panel.hidden)) show();
    },
    close
  };
}

function editTags(context) {
  const current = node("div");
  current.className = "edit-tags";
  const input = editField("tag_query", words().taskTag, node("input"));
  input.placeholder = words().addTag;
  ui["edit-fields"].append(current);
  const selected = new Set(context.data.version);
  context.tags = selected;
  const picker = suggestions(input, {
    id: "tag-list", heading: words().availableTags, empty: words().noTagMatch, recentLimit: 4,
    searchText: name => "#" + name, render: name => [node("strong", "#" + name)],
    onSelect: name => {
      selected.add(name);
      input.value = "";
      renderTags();
    }
  });

  function renderTags() {
    picker.setOptions((states.tasks.data?.tagOptions || []).filter(name => !selected.has(name)));
    current.replaceChildren(...[...selected].sort().map(name => {
      const button = node("button", "#" + name + " ×");
      button.type = "button";
      button.setAttribute("aria-label", words().removeTag(name));
      button.addEventListener("click", () => {
        selected.delete(name);
        renderTags();
        input.focus();
      });
      return button;
    }));
    if (!selected.size) current.append(node("span", words().noTags));
  }
  renderTags();
}

function recipientPicker(context) {
  const input = editField("recipient_query", words().recipient, node("input"));
  input.placeholder = words().selectSession;
  const apply = row => {
    context.recipient = row.id;
    input.value = row.title;
    ui["save-edit"].disabled = false;
  };
  const picker = suggestions(input, {
    id: "recipient-list", heading: words().recommendedSessions, hint: words().recentActivity,
    empty: words().noSessionMatch, recentLimit: 4,
    searchText: row => [row.id, row.title, row.agent, row.role].join(" "),
    render: row => [
      node("strong", row.title),
      node("small", [row.agent, row.role, row.id.slice(0, 8)].filter(Boolean).join(" · "))
    ],
    onInput: () => {
      context.recipient = null;
      ui["save-edit"].disabled = true;
    },
    onSelect: apply
  });
  return (rows, recipient) => {
    const match = rows.find(row => row.id === recipient);
    if (match) apply(match);
    picker.setOptions(rows);
    if (match) picker.close();
  };
}

async function openEditor(view, row) {
  if (!writable || ui.editor.open) return;
  const send = view === "messages";
  const data = row?.edit;
  const context = {view, id: send ? null : row?.id, data, requestId: crypto.randomUUID()};
  editContext = context;
  ui["edit-fields"].replaceChildren();
  ui["edit-error"].hidden = true;
  ui["edit-title"].textContent = send ? words().compose : view === "tasks" ? words().editTags : !row ? words().newMemo : words().edit;
  ui["save-edit"].textContent = send ? words().send : words().save;
  ui["cancel-edit"].textContent = words().cancel;
  ui["save-edit"].disabled = send;
  let setRecipients;
  if (view === "tasks") {
    editTags(context);
  } else if (view === "memos") {
    const title = editField("title", words().subject, node("input"), data?.title);
    title.maxLength = 240;
    title.required = true;
    editField("body", words().body, node("textarea"), data?.body).maxLength = 4000;
  } else if (send) {
    setRecipients = recipientPicker(context);
    editField("subject", words().subject, node("input")).maxLength = 160;
    const body = editField("body", words().body, node("textarea"));
    body.maxLength = 4000;
    body.required = true;
  }
  ui.editor.showModal();
  if (send || view === "tasks") ui["edit-fields"].querySelector("input").focus();
  if (!send) return;
  try {
    const response = await fetch("/api/recipients", {headers: {"X-Stoner-Token": token}, cache: "no-store"});
    if (editContext !== context || !ui.editor.open) return;
    if (!response.ok) return editError(response.status === 401 ? "auth" : "unavailable");
    const {rows} = await response.json();
    if (editContext !== context || !ui.editor.open) return;
    setRecipients(rows, row?.id);
    if (!rows.length) editError("noSessions");
  } catch {
    if (editContext === context && ui.editor.open) editError("offline");
  }
}

ui["new-item"].addEventListener("click", () => openEditor(active));
ui["edit-item"].addEventListener("click", () => {
  const row = chosen(states[active]);
  if (row) openEditor(active === "sessions" ? "messages" : active, row);
});
ui["cancel-edit"].addEventListener("click", () => ui.editor.close());
ui.editor.addEventListener("cancel", event => { if (saving) event.preventDefault(); });
ui["edit-form"].addEventListener("submit", async event => {
  event.preventDefault();
  if (!editContext || saving || ui["save-edit"].disabled) return;
  const {view, id, data} = editContext;
  const values = Object.fromEntries(new FormData(ui["edit-form"]));
  let payload = values;
  if (view === "tasks") {
    const selected = [...editContext.tags].sort();
    if (JSON.stringify(selected) === JSON.stringify([...data.version].sort())) return ui.editor.close();
    payload = {version: data.version, tags: selected};
  } else if (view === "memos" && id) {
    if (values.title === data.title && values.body === data.body) return ui.editor.close();
    payload = {title: values.title, body: values.body, version: data.version};
  } else if (view === "messages") {
    if (!editContext.recipient) return editError("invalid");
    payload = {to: editContext.recipient, subject: values.subject, body: values.body};
  }
  saving = true;
  ui["save-edit"].disabled = true;
  ui["cancel-edit"].disabled = true;
  ui["edit-error"].hidden = true;
  try {
    const path = `/api/${view}${id ? "/" + encodeURIComponent(id) : ""}`;
    const {ok, result} = await postWrite(path, payload, editContext.requestId);
    if (!ok) return editError(result.error);
    ui.editor.close();
    status(view === "messages" ? "sent" : "stored");
    if (active === view) {
      states[active].selected = view === "messages" ? null : result.id;
      stopPolling();
      poll();
    }
  } catch {
    editError("offline");
  } finally {
    saving = false;
    ui["save-edit"].disabled = false;
    ui["cancel-edit"].disabled = false;
  }
});

let weeklyDraft;
let weeklyTimer;
let confirmingWeekly = false;
let changingWeekly = false;

function showWeekly() {
  const draft = weeklyDraft;
  const states = {generating: "weeklyGenerating", ready: "weeklyReady",
    sending: "weeklySending", published: "weeklyPublished"};
  const pending = changingWeekly || ["generating", "sending"].includes(draft?.state);
  const status = draft?.error || states[draft?.state];
  ui["weekly-title"].textContent = words().weeklyOpen;
  ui["weekly-summary-label"].textContent = words().weeklySummary;
  ui["weekly-generate"].textContent = words().weeklyGenerate;
  ui["weekly-generate"].disabled = pending;
  ui["weekly-summary"].disabled = pending;
  ui["weekly-status"].textContent = status ? words()[status] || words().unavailable : "";
  ui["weekly-status"].hidden = !status;
  ui["weekly-warning"].textContent = draft?.warning ? words()[draft.warning] : "";
  ui["weekly-warning"].hidden = !draft?.warning;
  ui["weekly-text"].textContent = draft?.text || "";
  ui["weekly-text"].hidden = !draft?.text;
  ui["weekly-confirmation"].textContent = words().weeklyConfirmText;
  ui["weekly-confirmation"].hidden = !confirmingWeekly;
  ui["weekly-publish"].textContent = confirmingWeekly ? words().weeklyConfirm : words().weeklyPublish;
  ui["weekly-publish"].hidden = draft?.state !== "ready";
  ui["weekly-publish"].disabled = pending;
  ui["weekly-close"].textContent = words().close;
}

function pollWeeklySoon() {
  clearTimeout(weeklyTimer);
  if (ui["weekly-dialog"].open && ["generating", "sending"].includes(weeklyDraft?.state)) {
    weeklyTimer = setTimeout(refreshWeekly, 850);
  }
}

async function refreshWeekly() {
  const previous = weeklyDraft;
  if (!previous?.id || changingWeekly) return;
  try {
    const response = await fetch(`/api/report/weekly/${previous.id}`, {headers: {"X-Stoner-Token": token}, cache: "no-store"});
    const result = await response.json();
    if (previous !== weeklyDraft) return;
    weeklyDraft = response.ok ? result : {...weeklyDraft, state: "failed", error: result.error || "unavailable"};
  } catch {
    if (previous !== weeklyDraft) return;
    weeklyDraft = {...weeklyDraft, state: "failed", error: "offline"};
  }
  showWeekly();
  pollWeeklySoon();
}

async function changeWeekly(path, payload, state) {
  if (changingWeekly) return;
  changingWeekly = true;
  const existing = weeklyDraft;
  weeklyDraft = {...existing, state, error: null};
  showWeekly();
  try {
    const {ok, result} = await postWrite(path, payload, crypto.randomUUID());
    weeklyDraft = ok ? result : {...existing, state: "failed", error: result.error || "unavailable"};
  } catch {
    weeklyDraft = {...existing, state: "failed", error: "offline"};
  } finally {
    changingWeekly = false;
    showWeekly();
    pollWeeklySoon();
  }
}

ui["weekly-open"].addEventListener("click", () => {
  confirmingWeekly = false;
  showWeekly();
  ui["weekly-dialog"].showModal();
  if (weeklyDraft?.id) refreshWeekly();
});
ui["weekly-close"].addEventListener("click", () => ui["weekly-dialog"].close());
ui["weekly-dialog"].addEventListener("close", () => clearTimeout(weeklyTimer));
ui["weekly-generate"].addEventListener("click", () => {
  confirmingWeekly = false;
  changeWeekly("/api/report/weekly/preview", {summarize: ui["weekly-summary"].checked}, "generating");
});
ui["weekly-publish"].addEventListener("click", () => {
  if (weeklyDraft?.state !== "ready") return;
  if (!confirmingWeekly) {
    confirmingWeekly = true;
    showWeekly();
    return;
  }
  confirmingWeekly = false;
  changeWeekly(`/api/report/weekly/${weeklyDraft.id}/publish`, {confirm: true}, "sending");
});

function closeDetail() {
  const id = states[active].selected;
  chooseRow(null);
  focusRow(id);
}
ui.close.addEventListener("click", closeDetail);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !ui.editor.open && !ui["weekly-dialog"].open
      && !ui.detail.hidden && event.target !== ui.search) closeDetail();
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) stopPolling();
  else poll();
});
render();
status("loading");
if (authFailed) status("auth", true);
else poll();
