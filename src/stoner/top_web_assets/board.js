"use strict";

// The board shows /api/board: one card per agent, in the column the ledger puts it in. It never decides where a
// card belongs and never moves one by itself. Spec: docs/spec/agent-board.md
const board = (() => {
  const root = document.getElementById("board");
  const layout = document.getElementById("task-layout");
  const columns = ["backlog", "work", "mine", "review", "done"];
  const wide = {backlog: 1, work: 1.15, mine: 1.75, review: 1, done: .85};
  const layoutKey = "stoner-top-task-layout";
  const LIMIT = 8, STALE = 3 * 86400, COPYING = 10000;
  const labels = {
    ko: {
      list: "목록", board: "보드", layout: "보는 방법", loading: "불러오는 중입니다.",
      columns: {backlog: "백로그", work: "진행 중", mine: "내 답 필요", review: "검토·머지 대기", done: "끝"},
      empty: {backlog: "맡길 일이 없습니다.", work: "일하는 에이전트가 없습니다.", mine: "나를 기다리는 에이전트가 없습니다.",
        review: "열린 PR이 없습니다.", done: "하루 안에 끝난 일이 없습니다."},
      now: "방금", unit: ["일", "시간", "분"], during: span => span + "째", ago: span => span + " 전",
      status: {running: "일하는 중", starting: "시작하는 중", stopped: "멈춤", waiting: "기다리는 중", crew: "기다리는 중",
        review: "검토 기다리는 중", ended: "맡았던 에이전트가 끝남", dispatcher: "디스패처가 맡고 있음", unassigned: "맡은 에이전트 없음",
        goal: "담당 없음", done: "끝냄", failed: "실패", declined: "하지 않음"},
      groups: {elsewhere: "다른 곳에서 답할 것", chores: "직접 해 줘야 하는 일", stopped: "멈춤", going: "일하는 중", stale: "3일 넘게 멈춤",
        again: "다시 맡길 일", goals: "담당 없는 목표"},
      open: n => n > 1 ? `열린 PR ${n}개` : "열린 PR", chores: n => `직접 할 일 ${n}`, more: n => `${n}개 더 보기`, show: n => `${n}개 보기`, less: "줄이기",
      rail: (name, n) => `${name} ${n}건, 펴기`, others: n => `다른 일 ${n}개`, asks: n => `질문 ${n}개 더`, lead: "목표 담당",
      crew: ({total, asking}) => asking ? `맡긴 일 ${total}개 중 ${asking}개가 내 답을 기다립니다.` : `맡긴 일 ${total}개의 결과를 기다립니다.`,
      results: ([done, total]) => `핵심 결과 ${done}/${total}`, left: n => n < 0 ? `${-n}일 지남` : n ? `${n}일 남음` : "오늘까지",
      workers: n => `일하는 에이전트 ${n}명`, resting: n => `일을 마치고 열려 있는 세션 ${n}개`, dispatcher: "디스패처",
      ask: {permission: "명령 실행을 허용할까요?", tool: name => `${name} 사용을 허용할까요?`, danger: "위험한 명령을 허용할까요?",
        codex: "Codex가 확인을 기다립니다.", tab: "터미널 탭에서 확인을 기다립니다.", reply: "회신으로 물었습니다. 내용은 대화에서 볼 수 있습니다.",
        run: "실행 승인을 기다립니다.", decisions: n => `정할 것이 ${n}개 있습니다.`, chore: "무엇을 해야 하는지 적혀 있지 않습니다."},
    },
    en: {
      list: "List", board: "Board", layout: "Layout", loading: "Loading…",
      columns: {backlog: "Backlog", work: "Working", mine: "Needs you", review: "Review or merge", done: "Finished"},
      empty: {backlog: "Nothing to hand out.", work: "No agent is working.", mine: "No agent is waiting for you.",
        review: "No open pull requests.", done: "Nothing finished in the last day."},
      now: "just now", unit: ["d", "h", "m"], during: span => "for " + span, ago: span => span + " ago",
      status: {running: "Working", starting: "Starting", stopped: "Stopped", waiting: "Waiting", crew: "Waiting",
        review: "Waiting for review", ended: "Its agent ended", dispatcher: "With the dispatcher", unassigned: "No agent",
        goal: "No lead", done: "Done", failed: "Failed", declined: "Not done"},
      groups: {elsewhere: "Answer elsewhere", chores: "For you to do", stopped: "Stopped", going: "Working", stale: "Stopped for over 3 days",
        again: "Hand out again", goals: "Goals without a lead"},
      open: n => n > 1 ? `${n} open pull requests` : "Open pull request", chores: n => `${n} to do`, more: n => `Show ${n} more`, show: n => `Show ${n}`, less: "Show fewer",
      rail: (name, n) => `Open ${name}, ${n}`, others: n => `${n} other task${n > 1 ? "s" : ""}`, asks: n => `${n} more question${n > 1 ? "s" : ""}`,
      lead: "goal lead",
      crew: ({total, asking}) => asking ? `${asking} of its ${total} agents need${asking > 1 ? "" : "s"} you.` :
        `Waiting for ${total} agent${total > 1 ? "s" : ""}.`,
      results: ([done, total]) => `Key results ${done}/${total}`,
      left: n => n < 0 ? `${-n} day${n < -1 ? "s" : ""} overdue` : n ? `${n} day${n > 1 ? "s" : ""} left` : "due today",
      workers: n => `${n} agent${n > 1 ? "s" : ""} working`, resting: n => `${n} open session${n > 1 ? "s" : ""} without work`, dispatcher: "Dispatcher",
      ask: {permission: "Allow this command?", tool: name => `Allow ${name}?`, danger: "Allow this risky command?",
        codex: "Codex is waiting for a confirmation.", tab: "Waiting for a confirmation in its terminal tab.",
        reply: "It asked in a reply. Open the chat to read it.", run: "Waiting for run approval.",
        decisions: n => `${n} decision${n > 1 ? "s" : ""} to make.`, chore: "It did not say what you need to do."},
    },
  };
  const text = () => labels[language];
  let data = null, limit = 0, tab = "mine", rail = null, held = false, late = false, selected = 0, copied, left = null;
  let places = new Map(), arrived = new Set();
  const unfolded = new Set();

  function make(tag, props = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value == null || value === false) continue;
      if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
      else el.setAttribute(key === "class" ? "class" : key, value === true ? "" : value);
    }
    return add(el, ...children);
  }
  function add(el, ...children) {
    el.append(...children.flat().filter(child => child != null && child !== false && child !== ""));
    return el;
  }
  // A command keeps its own scroll position, like a column.
  const code = (key, command) => make("code", {"data-scroll": "code:" + key}, command);
  const button = (key, label, onclick, props = {}) => make("button", {type: "button", "data-key": key, onclick, ...props}, label);

  function span(since) {
    const minutes = Math.max(0, Date.now() / 1000 - since) / 60, [day, hour, minute] = text().unit;
    return minutes < 1 ? "" : minutes < 60 ? Math.floor(minutes) + minute : minutes < 1440 ? Math.floor(minutes / 60) + hour :
      Math.floor(minutes / 1440) + day;
  }
  const during = since => since == null ? "" : span(since) ? text().during(span(since)) : text().now;
  const ago = since => since == null ? "" : span(since) ? text().ago(span(since)) : text().now;
  // The server sends when, not how long. The page keeps the wording current between two changes.
  function clock(say, since) {
    const el = make("time");
    el.tick = () => {
      const now = say(since);
      if (el.textContent !== now) el.textContent = now;
    };
    el.tick();
    return el;
  }
  const tick = () => { for (const el of root.querySelectorAll("time")) el.tick(); };
  setInterval(() => { if (!root.hidden && !document.hidden) tick(); }, 20000);
  const agents = {claude: "Claude", codex: "Codex"};
  const asked = card => card.requests?.length || 0;
  const tally = (column, cards) => column === "mine" ? cards.reduce((n, card) => n + asked(card), 0) : cards.length;

  // The page can answer this request itself. Otherwise the card says where to answer it.
  function answerable({ask, message}) {
    if (!writable || !ask || ask.kind === "run") return false;
    return Boolean(ask.token || ask.screen || (ask.kind === "reply" && message?.waitSince != null));
  }

  function question(row) {
    const {ask} = row, say = text().ask;
    if (row.decisions) return [say.decisions(row.decisions.length)];
    if (ask.kind === "run") return [say.run, null, ask.summary];
    if (ask.kind === "permission") {
      if (!ask.summary) return [ask.note === "codex" ? say.codex : say.tab];
      return [ask.danger ? say.danger : !ask.tool || ask.tool === "Bash" ? say.permission : say.tool(ask.tool), ask.listed || ask.summary];
    }
    return [ask.listed || ask.summary || row.questionLine || (ask.kind === "reply" ? say.reply : ask.note === "codex" ? say.codex : say.tab)];
  }

  function visit(id) {
    const card = data.cards.find(item => item.id === id);  // what it holds now, not when it was drawn
    if (!card) return paint(true);  // it left during the press
    left = "card:" + id;
    if (asked(card)) openView("responses", card.requests[0].id);
    else if (card.status === "goal") element("show-goals").click();
    else if (card.task) openView("tasks", String(card.task));
    else openView("sessions", card.session || card.id);
  }

  function status(card) {
    const {status: names} = text();
    if (card.column === "review") return ["", card.prs ? text().open(card.prs.length) : names.review, clock(ago, card.since)];
    if (card.status === "goal") return ["", names.goal, card.due && clock(day => text().left(Math.round((new Date(day + "T00:00") - new Date().setHours(0, 0, 0, 0)) / 864e5)), card.due)];
    if (card.column === "backlog") return ["", names[card.status], clock(ago, card.since)];
    return [{running: "live", stopped: "halt"}[card.status] || "", names[card.status], clock(during, card.since)];
  }

  function draw(card, level) {
    const id = "board-" + card.id, words = text();
    const title = make("h" + level, {}, button("card:" + card.id, card.dispatcher ? words.dispatcher : card.title, () => visit(card.id),
      {class: "open", "aria-describedby": id}));
    const el = make("li", {class: ["card", card.column, arrived.has(card.id) && "arrived"].filter(Boolean).join(" "), "data-card": card.id});
    const foot = (...parts) => {
      const shown = parts.filter(Boolean);
      if (shown.length) el.append(make("div", {class: "foot"}, shown.map(part => part.nodeType ? part : make("span", {}, part))));
    };
    const about = [card.goals.map(name => "#" + name).join(" "), [agents[card.agent] || card.agent, card.lead && words.lead].filter(Boolean).join(", "),
      card.more && words.others(card.more.length)];
    if (card.column === "mine") {
      const [says, command, detail] = asked(card) ? question(card.requests[0]) : [card.chores[0].text || words.ask.chore];
      add(el, make("div", {class: "line"}, title, clock(during, card.since)),
        make("p", {class: "ask", id}, says), command && code(card.id, command), detail && make("p", {class: "now"}, detail));
      foot(...about, asked(card) > 1 && words.asks(asked(card) - 1));
      return el;
    }
    if (card.column === "done") {
      el.append(title, make("div", {class: "foot", id}, make("span", {class: card.status === "failed" && "failed"},
        words.status[card.status] + ", ", clock(ago, card.since)), make("span", {}, agents[card.agent] || card.agent)));
      return el;
    }
    const [mark, label, time] = status(card);
    const says = card.crew ? words.crew(card.crew) : card.note || (card.results && [words.results(card.results),
      card.workers && words.workers(card.workers)].filter(Boolean).join(", "));
    add(el, make("div", {class: "line", id}, make("span", {class: mark}, label), time), title,
      says && make("p", {class: "now"}, says));
    if (card.status === "goal") about[0] = "";
    foot(...about, ...(card.prs || []).map(([name, href]) => make("a", {href, target: "_blank", rel: "noopener noreferrer", "data-key": `pr:${card.id}:${href}`}, name + " ↗")));
    return el;
  }

  // [name, cards, how many to show at first]. Order inside a column comes from the server.
  function groups(column, cards) {
    const words = text().groups, is = (...names) => cards.filter(card => names.includes(card.status));
    if (column === "backlog") return [["", is("unassigned", "dispatcher"), LIMIT], [words.again, is("ended"), 5], [words.goals, is("goal"), 4]];
    if (column === "review") return [["", [...cards].reverse(), LIMIT]];
    if (column === "work") {
      const old = card => card.status === "stopped" && card.since != null && Date.now() / 1000 - card.since > STALE;
      const stopped = is("stopped").filter(card => !old(card));
      return [[words.stopped, stopped, 6], [stopped.length ? words.going : "", cards.filter(card => card.status !== "stopped"), LIMIT],
        [words.stale, cards.filter(old), 0]];
    }
    if (column === "mine") {
      const here = card => !writable || answerable(card.requests[0]);
      return [["", cards.filter(card => asked(card) && here(card)), Infinity],
        [words.elsewhere, cards.filter(card => asked(card) && !here(card)), Infinity], [words.chores, cards.filter(card => !asked(card)), Infinity]];
    }
    return [["", cards, LIMIT]];
  }

  function body(column, cards) {
    const words = text(), el = make("div", {class: "body", "data-scroll": column});
    groups(column, cards).forEach(([name, items, first], index) => {
      if (!items.length) return;
      const key = `fold:${column}:${index}`, all = unfolded.has(key), shown = all ? items : items.slice(0, first);
      if (name) el.append(make("p", {class: "group", id: "board-" + key}, `${name} ${items.length}`));
      if (shown.length) el.append(make("ul", {"aria-labelledby": name ? "board-" + key : "board-name-" + column}, shown.map(card => draw(card, 3))));
      if (items.length > first) {
        el.append(button(key, all ? words.less : first ? words.more(items.length - first) : words.show(items.length), () => {
          if (!unfolded.delete(key)) unfolded.add(key);
          paint(true);
        }, {class: "link", "aria-expanded": String(all)}));
      }
    });
    if (!cards.length) el.append(make("p", {class: "none"}, words.empty[column]));
    if (column === "done" && data.resting) el.append(button("resting", words.resting(data.resting), () => openView("sessions"), {class: "link"}));
    return el;
  }

  const choresIn = (column, cards) => column === "mine" ? cards.reduce((n, card) => n + (card.chores?.length || 0), 0) : 0;
  function section(column, cards) {
    const words = text(), chores = choresIn(column, cards);
    return make("section", {class: "column " + column + (column === "mine" && cards.length ? " full" : ""), "data-column": column,
      "aria-labelledby": "board-name-" + column},
      make("div", {class: "name"}, make("h2", {id: "board-name-" + column, tabindex: "-1"}, words.columns[column]),
        make("span", {}, String(tally(column, cards))), chores > 0 && make("small", {}, words.chores(chores))),
      body(column, cards));
  }

  // Columns that do not fit fold to their name and count, the less urgent ones first. Nothing scrolls sideways.
  const opened = () => limit === 1 ? [tab] : [...new Set([rail, "mine", "work", "review", "backlog", "done"].filter(Boolean))].slice(0, limit);
  function fit() {
    const style = getComputedStyle(root), width = root.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    return innerWidth <= 700 ? 1 : width >= 1060 ? 5 : width >= 600 ? 3 : 2;
  }

  function build() {
    const words = text(), open = opened(), of = column => data.cards.filter(card => card.column === column);
    const grid = make("div", {class: "columns"}, (limit === 1 ? open : columns).map(column => open.includes(column) ? section(column, of(column)) :
      button("rail:" + column, "", () => {
        rail = column;
        paint(true);
        root.querySelector(`[data-column="${column}"] h2`).focus();
      }, {class: "rail", "aria-label": words.rail(words.columns[column], tally(column, of(column)))})));
    for (const el of grid.querySelectorAll(".rail")) {
      const column = el.dataset.key.slice(5);
      el.append(make("span", {}, String(tally(column, of(column)))), make("b", {}, words.columns[column]));
    }
    grid.style.gridTemplateColumns = limit === 1 ? "minmax(0, 1fr)" : columns.map(column => open.includes(column) ? `minmax(0, ${wide[column]}fr)` : "2.7rem").join(" ");
    const tabs = limit === 1 && make("div", {class: "tabs", role: "group"}, ["mine", "work", "review", "backlog", "done"].map(column => {
      const count = tally(column, of(column)), chores = choresIn(column, of(column));
      return add(button("tab:" + column, words.columns[column], () => {
        tab = column;
        paint(true);
      }, {class: column, "aria-current": tab === column && "true", "aria-label": [words.columns[column], count, chores > 0 && words.chores(chores)].filter(value => value !== false).join(" ")}),
      make("span", {}, count + (chores ? "+" + chores : "")));
    }));
    return [tabs, grid].filter(Boolean);
  }

  const parts = els => els.flatMap(el => el.className === "columns" ? [...el.children] : [el]);
  // Only what changed is drawn again: a part that reads the same stays, with its focus and its scroll position.
  function place(next) {
    const was = parts([...root.children]), now = parts(next), grid = next.at(-1).style.gridTemplateColumns;
    if (was.length !== now.length || root.querySelector(".columns")?.style.gridTemplateColumns !== grid) return root.replaceChildren(...next);
    now.forEach((el, i) => {
      if (el.outerHTML === was[i].outerHTML) return;
      if (copying(was[i])) late = true;
      else was[i].replaceWith(el);
    });
  }

  // A redraw must not take the button from under a press. The column with text being copied waits a little as well,
  // but not for as long as the text stays selected: the rest of the column would no longer be true.
  function copying(el) {
    const selection = getSelection();
    return Date.now() - selected < COPYING && !selection.isCollapsed && el.contains(selection.anchorNode);
  }
  function paint(force = false) {
    if (!data || root.hidden) return;
    late = !force && held;
    if (late) return;
    if (force) selected = 0;
    limit = fit();
    const at = document.activeElement, inside = root.contains(at) && at !== root, key = at?.dataset?.key;
    const column = inside && at.closest("[data-column]")?.dataset.column;
    const index = column ? [...at.closest("[data-column]").querySelectorAll(".open")].indexOf(at) : -1;
    const scrolled = new Map([...root.querySelectorAll("[data-scroll]")].map(el => [el.dataset.scroll, el.scrollTop]));
    tick();
    place(build());
    arrived = new Set();
    for (const el of root.querySelectorAll("[data-scroll]")) if (scrolled.get(el.dataset.scroll)) el.scrollTop = scrolled.get(el.dataset.scroll);
    if (!inside || root.contains(document.activeElement)) return;
    const home = column && root.querySelector(`[data-column="${column}"]`), others = home ? [...home.querySelectorAll(".open")] : [];
    const same = key && root.querySelector(`[data-key="${CSS.escape(key)}"]`);
    // A card that left takes its button along. Stay in the column instead of following the card.
    const next = same && (!column || home?.contains(same)) ? same : others[Math.min(Math.max(index, 0), others.length - 1)] || home?.querySelector("h2") ||
      root.querySelector("h2, .tabs button");
    next?.focus({preventScroll: true});
  }

  const resume = () => { if (late) setTimeout(() => paint()); };  // after the click that this release completes
  root.addEventListener("pointerdown", () => { held = true; });
  const release = () => {
    held = false;
    resume();
  };
  for (const end of ["pointerup", "pointercancel", "contextmenu"]) document.addEventListener(end, release, true);
  window.addEventListener("blur", release);  // not captured: a press moves the focus, which blurs an element
  document.addEventListener("selectionchange", () => {
    if (root.hidden) return;
    selected = Date.now();
    clearTimeout(copied);
    copied = setTimeout(resume, COPYING + 100);
    if (getSelection().isCollapsed) resume();
  });
  new ResizeObserver(() => { if (data && !root.hidden && fit() !== limit) requestAnimationFrame(() => paint()); }).observe(root);

  const remembered = () => {
    try {
      return localStorage.getItem(layoutKey) === "board" ? "board" : "tasks";
    } catch {
      return "tasks";
    }
  };
  for (const choice of layout.children) {
    choice.addEventListener("click", () => {
      const view = choice.dataset.layout;
      try {
        localStorage.setItem(layoutKey, view);
      } catch {
        // The choice then lasts until the page closes.
      }
      if (active !== view) openView(view);
    });
  }

  function render(next) {
    const shown = active === "board", back = shown && root.hidden, words = text();
    layout.hidden = !shown && active !== "tasks";
    layout.setAttribute("aria-label", words.layout);
    for (const choice of layout.children) {
      choice.textContent = choice.dataset.layout === "board" ? words.board : words.list;
      choice.setAttribute("aria-pressed", String(choice.dataset.layout === active));
    }
    root.hidden = !shown;
    if (!shown) return;
    root.setAttribute("aria-label", words.board);
    if (!next) {
      if (!data) root.replaceChildren(make("p", {class: "none"}, words.loading));
      return;
    }
    if (next !== data) {
      const now = new Map(next.cards.map(card => [card.id, card.column]));
      arrived = new Set(data ? next.cards.filter(card => places.get(card.id) !== card.column).map(card => card.id) : []);
      places = now;
      data = next;
    }
    paint(back);
    if (!back || !left) return;
    // Coming back from the page that a card opened: go on from that card.
    const at = document.activeElement;
    if (at === document.body || !at.getClientRects().length) root.querySelector(`[data-key="${CSS.escape(left)}"]`)?.focus({preventScroll: true});
    left = null;
  }
  return {render, home: remembered};
})();
