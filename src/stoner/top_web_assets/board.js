"use strict";

// The board shows /api/board: one card per agent, in the column the ledger puts it in. It never decides where a
// card belongs and never moves one by itself. Answers are sent by board-answer.js. Spec: docs/spec/agent-board.md
const board = (() => {
  const {add, make, button} = boardParts, answers = boardAnswers, moves = boardMoves, find = boardFind;
  const root = document.getElementById("board"), stage = document.getElementById("board-stage");
  const pane = document.getElementById("board-pane");
  const skip = document.getElementById("board-skip"), news = document.getElementById("board-new"), heard = document.getElementById("board-heard"), history = document.getElementById("board-log");
  const talk = document.getElementById("conversation"), talkHome = talk.previousElementSibling;
  const layout = document.getElementById("task-layout");
  const columns = ["backlog", "work", "mine", "review", "done"];
  const wide = {backlog: 1, work: 1.15, mine: 1.75, review: 1, done: .85};
  const layoutKey = "stoner-top-task-layout";
  const LIMIT = 8, STALE = 3 * 86400, COPYING = 10000, SETTLE = 4000, ROLLS = 200;
  const labels = {
    ko: {
      list: "목록", board: "보드", layout: "보는 방법", loading: "불러오는 중입니다.",
      columns: {backlog: "백로그", work: "진행 중", mine: "내 답 필요", review: "검토·머지 대기", done: "끝"},
      empty: {backlog: "맡길 일이 없습니다.", work: "맡은 일을 하는 에이전트가 없습니다.", mine: "나를 기다리는 에이전트가 없습니다.",
        review: "검토를 기다리는 PR이 없습니다.", done: "하루 안에 끝난 일이 없습니다."},
      now: "방금", unit: ["일", "시간", "분"], during: span => span + "째", ago: span => span + " 전",
      status: {running: "일하는 중", starting: "시작하는 중", stopped: "멈춤", unread: "멈춤: 보낸 말을 읽기 전", waiting: "기다리는 중", crew: "기다리는 중",
        review: "검토 기다리는 중", ended: "맡았던 에이전트가 끝남", dispatcher: "디스패처가 맡고 있음", unassigned: "맡은 에이전트 없음",
        goal: "담당 없음", done: "끝냄", failed: "실패", declined: "하지 않음", free: "쉬는 중", busy: "할 일 없이 일하는 중"},
      back: "다시 일하는 중", clear: "다 답했습니다.", busy: n => `에이전트 ${n}명이 일하고 있습니다.`, skip: n => `내 답 필요 ${n}건으로 가기`,
      groups: {elsewhere: "다른 곳에서 답할 것", chores: "직접 할 일", stopped: "멈춤", going: "일하는 중", waits: "기다리는 중", stale: "3일 넘게 멈춤",
        again: "다시 맡길 일", goals: "담당 없는 목표", free: "맡은 일 없이 열려 있는 에이전트"},
      open: n => n > 1 ? `열린 PR ${n}개` : "열린 PR", chores: n => `직접 할 일 ${n}`, risky: n => `위험한 명령 ${n}`, halted: n => `멈춤 ${n}`, more: n => `${n}개 더 보기`, show: n => `${n}개 보기`, less: "줄이기",
      rail: (name, n) => `${name} ${n}건, 펴기`, others: n => `다른 일 ${n}개`, asks: n => `질문 ${n}개 중 1`, another: n => `이 에이전트의 다음 질문 보기 (${n})`, lead: "목표 담당",
      crew: ({total, asking}) => asking ? `맡긴 일 ${total}개 중 ${asking}개가 내 답을 기다립니다.` : `맡긴 일 ${total}개의 결과를 기다립니다.`,
      results: ([done, total]) => `핵심 결과 ${done}/${total}`, left: n => n < 0 ? `${-n}일 지남` : n ? `${n}일 남음` : "오늘까지",
      workers: (n, still) => `맡은 에이전트 ${n}명` + (still ? `(멈춤 ${still})` : ""), dispatcher: "디스패처",
      ask: {permission: "명령 실행을 허용할까요?", tool: name => `${name} 사용을 허용할까요?`, danger: "위험한 명령을 허용할까요?",
        codex: "Codex가 확인을 기다립니다.", tab: "터미널 탭에서 확인을 기다립니다.", reply: "답을 기다립니다. 질문은 대화에 있습니다.",
        run: via => via ? `${via}에서 실행 승인을 기다립니다.` : "실행 승인을 기다립니다.", decisions: n => `정할 것이 ${n}개 있습니다.`, chore: "무엇을 해야 하는지 적혀 있지 않습니다."},
      close: "대화 닫기", next: title => `다음 질문: ${title}`, fresh: n => `새 질문 ${n}개 보기`, few: n => `새 질문 ${n}개`, gone: "이 카드는 보드에서 내려갔습니다.",
      noTalk: "이 세션의 대화는 여기서 열 수 없습니다.", unsaid: (title, body) => `${title}: 에이전트가 보드에서 사라져 쓰던 말을 보내지 않음. "${body}"`, unsure: (title, body) => `${title}: 에이전트가 보드에서 사라져, 마지막 말이 갔는지 알 수 없음. "${body}"`, nudge: "이어서 하라고 쓰기", nudgeText: "하던 일을 이어서 해 주세요.",
      other: "다르게 하라고 쓰기", otherText: "그 명령은 실행하지 말고 다른 방법으로 이어서 해 주세요.",
      after: "그 뒤에 말을 더 보냈습니다.", unread: "보낸 말을 아직 읽지 않았습니다.", sent: {true: "보낸 말을 읽었습니다.", false: "보낸 말을 아직 읽지 않았습니다. 오래 걸리면 터미널 탭을 확인해 주세요."},
      why: {said: "말을 마침", limit: "사용 한도", login: "로그인 만료", error: "오류", cut: "터미널에서 Esc", unknown: "까닭 모름", refused: "내가 거부함"},
      merged: n => `PR #${n}은 머지됐는데 완료 표시가 없습니다.`, finish: "마무리하라고 쓰기", finishText: "PR이 머지됐습니다. 남은 일이 없으면 이 일을 완료로 표시해 주세요.",
      result: {given: "답을 받은 일을 하는 중입니다.", refused: "거부해서 멈췄습니다. 이어서 할 일을 써 주세요.",
        silent: "답한 뒤 소식이 없습니다. 오래 걸리는 명령이거나, 터미널에 확인 창이 남아 있을 수 있습니다."},
      log: "기록", gave: (title, asked, line) => `${title}: ${asked && `"${asked}" `}${line}`,
      change: "답을 바꾸는 말 쓰기", changeText: (asked, line, said) => `${asked && `"${asked}"에 `}"${said}"라고 답했는데, 이 답을 바꿉니다. `,
      did: "했다고 쓰기", didText: title => `"${title}" 일은 제가 했습니다. 이어서 해 주세요.`, task: n => `할 일 #${n} 보기`,
      veiled: (asks, chores) => asks || chores ? `찾기에 가려진 ${[asks && `질문 ${asks}개`, chores && `직접 할 일 ${chores}개`].filter(Boolean).join(", ")}` : "찾기에 가려진 질문이 없습니다.", unveil: "찾기 지우고 모두 보기", nothing: "맞는 카드가 없습니다.",
      there: (column, n) => `${column}에 ${n}장`, part: (n, all) => `${all}건 중 ${n}`, by: {task: "할 일", more: "다른 일", next: "다음 질문", repo: "저장소"},
      moved: (title, column) => `${title}: ${column} 칸으로 옮겨짐`, lost: (title, body) => `${title}: 질문이 닫혀 쓰던 답을 보내지 않음. "${body}"`,
    },
    en: {
      list: "List", board: "Board", layout: "Layout", loading: "Loading…",
      columns: {backlog: "Backlog", work: "Working", mine: "Needs you", review: "Review or merge", done: "Finished"},
      empty: {backlog: "Nothing to hand out.", work: "No agent is working on a task.", mine: "No agent is waiting for you.",
        review: "No pull request is waiting for review.", done: "Nothing finished in the last day."},
      now: "just now", unit: ["d", "h", "m"], during: span => "for " + span, ago: span => span + " ago",
      status: {running: "Working", starting: "Starting", stopped: "Stopped", unread: "Stopped: has not read your message", waiting: "Waiting", crew: "Waiting",
        review: "Waiting for review", ended: "Its agent ended", dispatcher: "With the dispatcher", unassigned: "No agent",
        goal: "No lead", done: "Done", failed: "Failed", declined: "Not done", free: "Resting", busy: "Working without a task"},
      back: "Working again", clear: "All answered.", busy: n => `${n} agent${n > 1 ? "s are" : " is"} working.`, skip: n => `Go to the ${n} that need${n > 1 ? "" : "s"} you`,
      groups: {elsewhere: "Answer elsewhere", chores: "For you to do", stopped: "Stopped", going: "Working", waits: "Waiting", stale: "Stopped for over 3 days",
        again: "Hand out again", goals: "Goals without a lead", free: "Open agents without work"},
      open: n => n > 1 ? `${n} open pull requests` : "Open pull request", chores: n => `${n} to do`, risky: n => `${n} risky`, halted: n => `${n} stopped`, more: n => `Show ${n} more`, show: n => `Show ${n}`, less: "Show fewer",
      rail: (name, n) => `Open ${name}, ${n}`, others: n => `${n} other task${n > 1 ? "s" : ""}`, asks: n => `Question 1 of ${n}`, another: n => `Show its next question (${n})`,
      lead: "goal lead",
      crew: ({total, asking}) => asking ? `${asking} of its ${total} agents need${asking > 1 ? "" : "s"} you.` :
        `Waiting for ${total} agent${total > 1 ? "s" : ""}.`,
      results: ([done, total]) => `Key results ${done}/${total}`,
      left: n => n < 0 ? `${-n} day${n < -1 ? "s" : ""} overdue` : n ? `${n} day${n > 1 ? "s" : ""} left` : "due today",
      workers: (n, still) => `${n} agent${n > 1 ? "s" : ""}` + (still ? ` (${still} stopped)` : ""), dispatcher: "Dispatcher",
      ask: {permission: "Allow this command?", tool: name => `Allow ${name}?`, danger: "Allow this risky command?",
        codex: "Codex is waiting for a confirmation.", tab: "Waiting for a confirmation in its terminal tab.",
        reply: "It is waiting for your answer. The question is in the chat.", run: via => `Waiting for run approval${via ? " in " + via : ""}.`,
        decisions: n => `${n} decision${n > 1 ? "s" : ""} to make.`, chore: "It did not say what you need to do."},
      close: "Close chat", next: title => `Next question: ${title}`, fresh: n => `Show ${n} new question${n > 1 ? "s" : ""}`, few: n => `${n} new question${n > 1 ? "s" : ""}`,
      gone: "This card has left the board.", noTalk: "The chat of this session cannot be opened here.",
      unsaid: (title, body) => `${title}: the agent left the board, so your message was not sent. "${body}"`, unsure: (title, body) => `${title}: the agent left the board, and it is unknown whether your last message arrived. "${body}"`, nudge: "Ask it to continue",
      nudgeText: "Please continue with your work.", other: "Ask for another way", otherText: "Do not run that command. Please go on in another way.",
      after: "You wrote to it after that.", unread: "It has not read your message yet.", sent: {true: "It has read your message.", false: "It has not read your message yet. If this takes long, check its terminal tab."},
      why: {said: "finished talking", limit: "usage limit", login: "login expired", error: "an error", cut: "Esc in its terminal", unknown: "reason unknown", refused: "you denied it"},
      merged: n => `PR #${n} is merged, but this is not marked done.`, finish: "Ask it to finish", finishText: "The pull request is merged. If nothing is left, please mark this work as done.",
      result: {given: "It is doing what you answered.", refused: "It stopped because you denied it. Write what it should do next.",
        silent: "Nothing has happened since your answer. The command may take long, or the prompt may still be open in the terminal."},
      log: "History", gave: (title, asked, line) => `${title}: ${asked && `"${asked}" `}${line}`,
      change: "Write to change the answer", changeText: (asked, line, said) => `I answered "${said}"${asked && ` to "${asked}"`}. I want to change this answer. `,
      did: "Write that you did this", didText: title => `I have done "${title}". Please continue.`,
      veiled: (asks, chores) => asks || chores ? `Hidden by your search: ${[asks && `${asks} question${asks > 1 ? "s" : ""}`, chores && `${chores} to do`].filter(Boolean).join(", ")}` : "Your search hides no question.", unveil: "Clear and show all", nothing: "No card matches.",
      there: (column, n) => `${n} in ${column}`, part: (n, all) => `${n} of ${all}`, by: {task: "Task", more: "Other task", next: "Next question", repo: "Repository"},
      task: n => `Show task #${n}`, moved: (title, column) => `${title}: moved to ${column}`,
      lost: (title, body) => `${title}: the question closed, so your answer was not sent. "${body}"`,
    },
  };
  const text = () => labels[language], howToConnect = () => words().askNotes.connect;
  let raw = null;  // as the server said it; data has the cards where they were just dropped
  let data = null, limit = 0, tab = "mine", rail = null, held = false, late = false, selected = 0, copied, rolled = -Infinity, rolling, left = null, from = null;
  let places = new Map(), arrived = new Set();
  const unfolded = new Set();
  // Answering. Every question shows its buttons at once: nothing unfolds, so nothing moves under the pointer. said: cards answered here,
  // kept in place, as tall as they were, until the pointer rests. rank: a card in "needs you" keeps its place while it is there.
  let composing = null, moved = 0;
  let pointer = null, touch = matchMedia("(hover: none)").matches;  // where the mouse is; a finger is nowhere after it lifts
  let answered = false;  // something was answered here since the page opened
  const said = new Map(), tall = new Map(), rank = new Map(), unseen = new Set(), log = [];
  const passed = new Set();  // the cards seen since the chat opened
  const gave = new Map(), RECENT = 3600;  // the last answer to each agent, which can still be corrected: [question, answer line, answer, when]
  function learn(id, asked, said, at) {  // the server may not know the newest one yet
    if (!(gave.get(id)?.[3] > at)) gave.set(id, [asked, answers.saidText({said}), said, at]);
  }
  let open = null, shown = null, told = "", picked = null, answeredIn = false, coming = null, asking = 0;  // the chat next to the board; told: what became of the last answer, coming: the card that "next question" opens
  let talking = null, missed = false;  // the session whose conversation is shown

  // A command keeps its own scroll position, like a column.
  const code = (key, command) => make("code", {"data-scroll": "code:" + key, id: "board-code-" + key}, command);
  // Too long for a card. Such a text is cut short there, so its answer is given in the chat, below the whole text.
  const twice = /[\u1100-\u11ff\u2e80-\u9fff\uac00-\ud7ff\uf900-\ufaff\uff00-\uff60]/g;
  const long = says => (says || "").split("\n").reduce((lines, line) => lines + Math.max(1, Math.ceil((line.length + (line.match(twice) || []).length) / 38)), 0) > 6;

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
  const tick = () => { for (const el of stage.querySelectorAll("time")) el.tick?.(); };
  setInterval(() => { if (!root.hidden && !document.hidden) tick(); }, 20000);
  const agents = {claude: "Claude", codex: "Codex"};
  const asked = card => card.requests?.length || 0;
  const waiting = card => (card.requests || []).filter(row => !answers.done(row));
  const first = card => waiting(card)[0] || card.requests?.[0];
  const isNow = card => data.cards.some(item => item === card);
  const holds = card => card.status !== "free";  // an open agent without work is on the board, but nothing that is finished
  // A card answered here still stands in "needs you", but it counts where its agent is now: the numbers move with each answer.
  const back = (column, all = true) => data.cards.filter(card => card.column === column && holds(card) && kept(card.id) && (all || find.has(card.id))).length;
  const tally = (column, cards, all) => column === "mine" ? cards.reduce((n, card) => n + (isNow(card) ? waiting(card).length : 0), 0) : cards.filter(holds).length - haltedIn(column, cards) + back(column, all);
  // [as it is written, as it is read out, the number]. While something is looked for: how many of all. What only the user can do, and
  // who stands still, count then as well, though it has a number of its own beside it: "1/6" over two cards looks wrong.
  function counts(column) {
    if (!find.on()) {
      const all = tally(column, cardsOf(column));
      return [String(all), String(all), all];
    }
    const [n, all] = [[inView(column), false], [cardsOf(column), true]].map(([cards, whole]) => tally(column, cards, whole) + choresIn(column, cards) + haltedIn(column, cards));
    return [`${n}/${all}`, text().part(n, all), n];
  }
  const name = card => card.dispatcher ? text().dispatcher : card.title;

  // shown: where the answer is given. A command that may hold a secret is not on the card, which stands open for everyone to see.
  function question(row, via, shown = false) {
    const ask = shown ? {...row.ask, listed: ""} : row.ask, say = text().ask;
    if (row.decisions) return [say.decisions(row.decisions.length)];
    if (ask.kind === "run") return [say.run(via), null, ask.summary];
    if (ask.kind === "permission") {
      if (!ask.summary) return [ask.note === "codex" ? say.codex : say.tab];
      return [ask.danger ? say.danger : !ask.tool || ask.tool === "Bash" ? say.permission : say.tool(ask.tool), ask.listed || ask.summary];
    }
    return [ask.listed || ask.summary || row.questionLine || (ask.kind === "reply" ? say.reply : ask.note === "codex" ? say.codex : say.tab)];
  }

  // The chat opens next to the board. Read-only and unpaired browsers go to the page that has the card's work.
  const chats = card => personal && writable && !card.managed && (["work", "mine", "review"].includes(card.column) || !holds(card)) && Boolean(card.session || asked(card));
  function visit(id) {
    const card = data.cards.find(item => item.id === id) || said.get(id)?.card;  // what it holds now, not when it was drawn
    if (!card) return paint(true);  // it left during the press
    if (chats(card)) return show(card.id);
    left = "card:" + id;
    if (card.status === "goal" && !asked(card)) return element("show-goals").click();
    from = asked(card) ? ["responses", card.requests[0].id] : card.task ? ["tasks", String(card.task)] : ["sessions", card.session || card.id];
    openView(...from);
    if (!card.session) arrive(from);
  }
  // Without a conversation nothing there takes the focus, and a keyboard would begin at the top of the page.
  function arrive(to, tries = 20) {
    const at = document.activeElement, close = element("close");
    if (from !== to || active !== to[0] || (at !== document.body && at.getClientRects().length)) return;
    close.focus({preventScroll: true});
    if (document.activeElement !== close && tries) setTimeout(() => arrive(to, tries - 1), 100);
  }
  // Closing what a card opened leads back to the card. After another choice on that page, closing stays there.
  function backFrom(view, id) {
    const here = from && from[0] === view && from[1] === id;
    from = null;
    if (!here) return false;
    states[view].selected = null;
    openView("board");
    return true;
  }

  function status(card) {
    const {status: names} = text();
    if (card.column === "review") return ["", card.prs ? text().open(card.prs.length) : names.review, clock(ago, card.since)];
    if (card.status === "goal") return ["", names.goal, card.due && clock(day => text().left(Math.round((new Date(day + "T00:00") - new Date().setHours(0, 0, 0, 0)) / 864e5)), card.due)];
    if (!holds(card)) return card.busy ? ["live", names.busy] : ["", names.free, clock(during, card.since)];
    if (card.column === "backlog") return ["", names[card.status], clock(ago, card.since)];
    // Why it stands still is the first thing one wants to know of it. Its last words follow on the card.
    return [{running: "live", stopped: "halt", unread: "halt"}[card.status] || "", names[card.status] + (card.why ? ": " + text().why[card.why] : ""), clock(during, card.since)];
  }

  const rested = card => Boolean(said.get(card.id)?.sent) && !(isNow(card) && waiting(card).length);
  const still = card => card.status === "stopped" || card.status === "unread";  // a message starts nothing until it is read
  const haltedIn = (column, cards) => column === "work" ? cards.filter(still).length : 0;
  // What a card can be found by: the words on it, and by name what is only behind it. A command that may hold a secret counts as the card shows it.
  function saysOf(card) {
    const words = text(), rows = waiting(card).map(row => [...question(row, card.via), ...(row.decisions || [])].filter(Boolean));
    return [[name(card), ...card.goals.map(goal => "#" + goal), agents[card.agent] || card.agent, card.lead && words.lead, card.column !== "mine" && status(card)[1], card.note, card.says,
      ...rows[0] || [], waiting(card)[0]?.says, card.chores?.[0].text, ...(card.prs || []).map(([pr]) => pr)].filter(Boolean),
    [card.task && ["task", "#" + card.task], ...(card.more || []).map(item => ["more", `#${item.task} ${item.title}`]), ...rows.slice(1).map(parts => ["next", parts.join(" ")]),
      ...(card.chores || []).slice(1).map(item => ["more", `${item.title} ${item.text}`]), card.repo && ["repo", card.repo]].filter(Boolean)];
  }
  function drawn(card) {
    const el = draw(card, 3);
    if (!find.on()) return el;
    if (isNow(card)) for (const [by, says] of find.because(...saysOf(card)).slice(0, 2)) el.append(make("p", {class: "now"}, `${text().by[by]}: ${says}`));
    // What was found must not be in the lines that are cut off. Safari marks nothing in a text that is cut to a number of lines.
    for (const part of el.querySelectorAll(".open > span, .now, .ask")) if (find.within(part.textContent)) part.classList.add("whole");
    return el;
  }
  function draw(card, level) {
    const id = "board-" + card.id, words = text();
    const title = make("h" + level, {}, button("card:" + card.id, make("span", {}, name(card)), () => visit(card.id), {class: "open", "aria-describedby": id}));
    const el = make("li", {class: ["card", card.column, arrived.has(card.id) && "arrived", open === card.id && "on", said.get(card.id)?.sent && "sent"].filter(Boolean).join(" "), "data-card": card.id});
    const foot = (...parts) => {
      const shown = parts.filter(Boolean);
      if (shown.length) el.append(make("div", {class: "foot"}, shown.map(part => part.nodeType ? part : make("span", {}, part))));
    };
    const about = [card.goals.map(name => "#" + name).join(" "), [agents[card.agent] || card.agent, card.lead && words.lead].filter(Boolean).join(", "),
      card.more && words.others(card.more.length)];
    if (card.column === "mine") {
      const last = said.get(card.id) || (!isNow(card) && flying.get(card.id)), more = isNow(card) ? waiting(card).length : 0;
      // The next question of the same agent does not take the place of the one just answered: the hand is still there.
      const row = more > 0 && !last?.sent && waiting(card)[0], shown = last?.sent ? last.row : row || first(card);
      const [says, command, detail] = shown ? question(shown, card.via) : [card.chores[0].text || words.ask.chore], cut = long(command || says);
      const left = answers.left(card.id), ended = left.length > 0 && !isNow(card) && !last;
      el.classList.toggle("long", cut);
      add(el, make("div", {class: "line"}, title, !ended && clock(during, card.since)), open !== card.id && left.map(state => answers.remains(state, carrier(card.id))));
      if (!ended) add(el, make("p", {class: "ask", id, tabindex: "-1", "data-key": "ask:" + card.id}, says),
        shown?.decisions ? make("ol", {}, shown.decisions.map(item => make("li", {}, item))) : command && code(card.id, command),
        detail && make("p", {class: "now"}, detail),
        shown?.says && make("p", {class: "says"}, shown.says),
        !shown && card.sent && make("p", {class: "now"}, words.sent[card.sent.read]),
        // The answer has done its work: the agent goes on, and the card says so before it leaves. It stays as tall as it was.
        last && make("p", {class: last.sent ? "said ok" : "said", role: "status", tabindex: "-1", "data-key": "state:" + card.id}, last.text,
          rested(card) && {running: make("span", {class: "live"}, words.back), stopped: make("span", {class: "halt"}, words.status.stopped)}[data.cards.find(({id}) => id === card.id)?.status]));
      if (tall.has(card.id)) el.style.minHeight = tall.get(card.id) + "px";
      if (row && open !== card.id && !answers.unconnected(row)) {
        const box = answers.controls(row, card, {cut, asked: says, open: () => visit(card.id)});
        box.setAttribute("aria-describedby", command ? `${id} board-code-${card.id}` : id);  // what an "Allow" allows
        el.append(box);
      }
      if (last?.sent && more) {
        el.append(make("div", {class: "row"}, button("another:" + card.id, words.another(more), () => {
          said.delete(card.id);
          paint(true, "ask:" + card.id);
        })));
      }
      // Right below the buttons, where it is seen before the first answer. It comes and goes there, so no button moves.
      foot(row && more > 1 && make("span", {class: "count"}, words.asks(more)), ...about);
      add(el, moves.line(card.id));
      return el;
    }
    if (!holds(card)) {
      const [mark, label, time] = status(card);
      return add(el, title, make("div", {class: "foot", id}, make("span", {class: mark}, label, time && ", ", time), make("span", {}, agents[card.agent] || card.agent)));
    }
    if (card.column === "done") {
      add(el, title, make("div", {class: "foot", id}, make("span", {class: card.status === "failed" && "failed"},
        words.status[card.status] + ", ", clock(ago, card.since)), make("span", {}, agents[card.agent] || card.agent)), moves.line(card.id), moves.handle(card));
      return el;
    }
    const [mark, label, time] = status(card);
    const says = card.crew ? words.crew(card.crew) : card.note || (card.results && [words.results(card.results),
      card.workers && words.workers(card.workers, card.halted)].filter(Boolean).join(", "));
    add(el, make("div", {class: "line", id}, make("span", {class: mark}, label), time), title,
      says && make("p", {class: "now"}, says), card.answered && !(card.answered === "refused" && card.sent) && make("p", {class: "now"}, words.result[card.answered]), card.status === "stopped" && card.sent && make("p", {class: "now"}, words.sent[card.sent.read]),
      card.merged && make("p", {class: "now"}, words.merged(card.merged)), card.says && make("p", {class: "says"}, card.says));
    if (card.status === "goal") about[0] = "";
    foot(...about, ...(card.prs || []).map(([name, href]) => make("a", {href, target: "_blank", rel: "noopener noreferrer", "data-key": `pr:${card.id}:${href}`}, name + " ↗")));
    add(el, moves.line(card.id), moves.handle(card));
    return el;
  }

  // [name, cards, how many to show at first]. Order inside a column comes from the server.
  function groups(column, cards) {
    const all = grouped(column, cards);  // what was looked for does not stay behind "Show 2"
    return find.on() ? all.map(([name, items, first]) => [name, items, Math.max(first, LIMIT)]) : all;
  }
  function grouped(column, cards) {
    const words = text().groups, is = (...names) => cards.filter(card => names.includes(card.status));
    if (column === "backlog") return [["", is("unassigned", "dispatcher"), LIMIT], [words.again, is("ended"), 5], [words.goals, is("goal"), 4]];
    if (column === "review") return [["", [...cards].reverse(), LIMIT]];
    if (column === "work") {
      const old = card => card.status === "stopped" && card.since != null && Date.now() / 1000 - card.since > STALE;
      const stopped = cards.filter(card => still(card) && !old(card)).sort((a, b) => (a.since ?? 0) - (b.since ?? 0)), waits = is("waiting", "crew");
      return [[words.stopped, stopped, 6], [stopped.length || waits.length ? words.going : "", is("running", "starting"), LIMIT],
        [words.waits, waits, 5], [words.stale, cards.filter(old), 0]];
    }
    if (column === "mine") {
      const here = card => !writable || answers.kind(first(card)) !== "elsewhere";
      return [["", cards.filter(card => asked(card) && here(card)), Infinity],
        [words.elsewhere, cards.filter(card => asked(card) && !here(card)), Infinity], [words.chores, cards.filter(card => !asked(card)), Infinity]];
    }
    return [["", cards.filter(holds), LIMIT], [text().groups.free, cards.filter(card => !holds(card)), 3]];
  }

  function body(column, cards) {
    const words = text(), el = make("div", {class: "body", "data-scroll": column});
    // How many questions are out of sight is said all the time that something is looked for: a line that comes and goes would move the buttons.
    if (column === "mine" && find.on()) {
      const all = cardsOf(column), asks = tally(column, all) - tally(column, cards), chores = choresIn(column, all) - choresIn(column, cards);
      el.append(make("p", {class: "veiled"}, words.veiled(asks, chores), " ", (asks > 0 || chores > 0) && button("unveil", words.unveil, find.clear, {class: "link"})));
    }
    groups(column, cards).forEach(([name, items, first], index) => {
      if (!items.length) return;
      const key = `fold:${column}:${index}`, all = unfolded.has(key), shown = all ? items : items.slice(0, first);
      if (name) el.append(make("p", {class: "group", id: "board-" + key}, `${name} ${items.length}`));
      if (shown.length) el.append(make("ul", {"aria-labelledby": name ? "board-" + key : "board-name-" + column}, shown.map(drawn)));
      if (items.length > first) {
        el.append(button(key, all ? words.less : first ? words.more(items.length - first) : words.show(items.length), () => {
          if (!unfolded.delete(key)) unfolded.add(key);
          paint(true);
        }, {class: "link", "aria-expanded": String(all)}));
      }
    });
    if (find.on() && !cards.length) {
      el.append(make("p", {class: "none"}, words.nothing));
      // A phone shows one column.
      for (const other of limit === 1 ? ["mine", "work", "review", "backlog", "done"] : []) {
        const n = other !== column && inView(other).length;
        if (n) el.append(button("there:" + other, words.there(words.columns[other], n), () => {
          tab = other;
          paint(true, "tab:" + other);
        }, {class: "link"}));
      }
    } else if (column === "mine" && calm(cardsOf(column))) {
      const n = data.cards.filter(card => card.status === "running").length;
      el.append(make("p", {class: answered ? "clear" : "none"}, answered ? words.clear : words.empty.mine, n > 0 && make("span", {}, " " + words.busy(n))));
    } else if (!find.on() && !cards.some(holds) && !(column !== "mine" && back(column))) el.append(make("p", {class: "none"}, words.empty[column]));
    return el;
  }

  const calm = cards => cards.every(card => rested(card));  // nothing in the column waits for the user any more
  const choresIn = (column, cards) => column === "mine" ? cards.reduce((n, card) => n + (card.chores?.length || 0), 0) : 0;
  const riskyIn = (column, cards) => column === "mine" ? cards.reduce((n, card) => n + (isNow(card) ? waiting(card).filter(row => row.ask.danger).length : 0), 0) : 0;

  // A card answered here stays where it was, also while the answer is on its way. It is counted out at once, and leaves when the pointer rests.
  const flying = new Map(), kept = id => said.has(id) || flying.has(id) || answers.left(id).length > 0;
  function cardsOf(column) {
    const cards = data.cards.filter(card => card.column === column && (column === "mine" || !kept(card.id)));
    if (column !== "mine") return cards;
    for (const {id, since} of cards) if (!rank.has(id)) rank.set(id, since || 0);
    const here = new Set(cards.map(card => card.id));
    for (const {card} of answers.left()) if (!rank.has(card.id)) rank.set(card.id, card.since || 0);
    const others = new Map([...answers.left().map(({card}) => [card.id, card]), ...[...flying].map(([id, {card}]) => [id, card]), ...[...said].map(([id, {card}]) => [id, card])]);
    return [...cards, ...[...others.values()].filter(card => !here.has(card.id))]
      .sort((a, b) => rank.get(a.id) - rank.get(b.id) || (a.id < b.id ? -1 : 1));
  }

  // What the words that are looked for leave of a column. A card in the hand stays: one that was answered or moved here, or has text left.
  const inView = column => cardsOf(column).filter(card => find.has(card.id) || kept(card.id) || moves.pending(card.id));

  function section(column, cards) {
    const words = text(), chores = choresIn(column, cards), halted = haltedIn(column, cards), risky = riskyIn(column, cards), all = cardsOf(column);
    // A count alone does not say where: this may be the ninth card, out of sight.
    const lead = (key, label, wanted) => button("find:" + key, label, () => {
      const card = inView("mine").find(card => isNow(card) && wanted(card));
      const el = card && root.querySelector(`[data-key="${CSS.escape("ask:" + card.id)}"]`);
      el?.closest(".card").scrollIntoView({block: "center"});
      el?.focus({preventScroll: true});
    }, {class: "find"});
    return make("section", {class: "column " + column + (column === "mine" && all.length ? calm(all) ? " full calm" : " full" : ""), "data-column": column,
      "aria-labelledby": "board-name-" + column},
      make("div", {class: "name"}, make("h2", {id: "board-name-" + column, tabindex: "-1"}, words.columns[column]),
        make("span", {}, counts(column)[0]),
        halted > 0 && make("small", {}, words.halted(halted)),
        risky > 0 && lead("risky", words.risky(risky), card => waiting(card).some(row => row.ask.danger)),
        chores > 0 && lead("chores", words.chores(chores), card => card.chores?.length)),
      column === "mine" && all.some(card => waiting(card).some(answers.unconnected)) && make("p", {class: "connect"}, howToConnect()),
      body(column, cards));
  }

  // Columns that do not fit fold to their name and count, the less urgent ones first. Nothing scrolls sideways.
  const unfoldedColumns = () => limit === 1 ? [tab] : [...new Set([rail, "mine", "work", "review", "backlog", "done"].filter(Boolean))].slice(0, limit);
  function fit() {
    const style = getComputedStyle(root), width = root.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    return innerWidth <= 700 ? 1 : width >= 1060 ? 5 : width >= 600 ? 3 : 2;
  }

  function build() {
    const words = text(), open = unfoldedColumns(), of = inView;
    const grid = make("div", {class: "columns"}, (limit === 1 ? open : columns).map(column => open.includes(column) ? section(column, of(column)) :
      button("rail:" + column, "", () => {
        rail = column;
        paint(true);
        root.querySelector(`[data-column="${column}"] h2`).focus();
      }, {class: "rail", "aria-label": words.rail(words.columns[column], counts(column)[1])})));
    for (const el of grid.querySelectorAll(".rail")) {
      const column = el.dataset.key.slice(5), [count, , n] = counts(column);
      el.classList.toggle("hit", find.on() && n > 0);
      el.append(make("span", {}, count), make("b", {}, words.columns[column]));
    }
    grid.style.gridTemplateColumns = limit === 1 ? "minmax(0, 1fr)" : columns.map(column => open.includes(column) ? `minmax(0, ${wide[column]}fr)` : "2.7rem").join(" ");
    const need = tally("mine", cardsOf("mine"));
    skip.hidden = !need;
    skip.textContent = words.skip(need);
    const tabs = limit === 1 && make("div", {class: "tabs", role: "group"}, ["mine", "work", "review", "backlog", "done"].map(column => {
      const [count, aloud] = counts(column), chores = choresIn(column, of(column));
      const halted = haltedIn(column, of(column)), hint = chores ? words.chores(chores) : halted ? words.halted(halted) : "";
      return add(button("tab:" + column, words.columns[column], () => {
        tab = column;
        paint(true);
      }, {class: column, "aria-current": tab === column && "true", "aria-label": [words.columns[column], aloud, hint].filter(value => value !== "").join(" ")}),
      make("span", {}, count), make("small", {}, hint));
    }));
    return [tabs, grid].filter(Boolean);
  }

  const parts = els => els.filter(el => !el.classList.contains("ghost")).flatMap(el => el.className === "columns" ? [...el.children] : [el]);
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

  // A card that changes its column travels there, so that the eye can follow it. Only a copy moves: nothing in the board shifts for it.
  const plain = matchMedia("(prefers-reduced-motion: reduce)");
  function movers() {
    const to = new Map(data.cards.map(card => [card.id, kept(card.id) ? "mine" : card.column])), from = [];
    if (plain.matches || document.hidden) return from;
    for (const el of root.querySelectorAll("[data-card]")) {
      const column = to.get(el.dataset.card);
      if (!column || el.classList.contains(column) || from.length === 6) continue;
      const box = el.getBoundingClientRect();
      if (box.bottom > 0 && box.top < innerHeight) from.push([el, box, column]);
    }
    return from;
  }
  function glide(from) {
    for (const [old, box, column] of from) {
      const el = root.querySelector(`[data-card="${CSS.escape(old.dataset.card)}"]`), list = el?.closest(".body").getBoundingClientRect();
      const at = el?.getBoundingClientRect(), shown = at && at.top < list.bottom - 20 && at.bottom > list.top + 20;
      const to = shown ? at : root.querySelector(`[data-key="rail:${column}"], [data-key="tab:${column}"], [data-column="${column}"] .name`)?.getBoundingClientRect();
      if (!to) continue;
      const copy = old.cloneNode(true);
      for (const part of [copy, ...copy.querySelectorAll("*")]) {
        for (const name of ["id", "data-card", "data-key", "data-scroll", "aria-describedby"]) part.removeAttribute(name);
      }
      for (const part of copy.querySelectorAll(".answer, .moving, .handle")) part.remove();
      copy.classList.add("ghost");
      copy.inert = true;
      root.append(copy);
      const px = value => value + "px", timing = {duration: 520, easing: "cubic-bezier(.3, .7, .2, 1)"};
      copy.animate([{left: px(box.left), top: px(box.top), width: px(box.width), height: px(box.height), opacity: 1}, {opacity: 1, offset: .7},
        {left: px(to.left), top: px(to.top), width: px(to.width), height: px(to.height), opacity: 0}], timing).onfinish = () => copy.remove();
      if (shown) el.animate([{opacity: 0}, {opacity: 0, offset: .6}, {opacity: 1}], timing);
    }
  }

  // A redraw must not take the button from under a press or break up a Korean syllable. The column with text being copied waits a little as well,
  // but not for as long as the text stays selected: the rest of the column would no longer be true.
  function copying(el) {
    const selection = getSelection();
    return Date.now() - selected < COPYING && !selection.isCollapsed && el.contains(selection.anchorNode);
  }
  // While a button is held down or a syllable is being composed, nothing is drawn. A field that left the page never ends its composition.
  const ours = new WeakMap();  // where this page put each list: only another place was the user's doing
  const busy = () => held || Boolean(composing?.isConnected) || performance.now() - rolled < ROLLS;
  // What the user looks at stays where it is on the screen when cards above it come, go or grow: the card with the
  // focus, or else under the mouse, or else the first visible one that is still there. A mouse that rests on a card without
  // buttons must not make the ones with buttons move. Other columns that show their top go on showing it.
  function anchors(at) {
    const under = pointer && document.elementFromPoint(...pointer);
    const aimed = under?.closest(".mine .body") && !under.closest("[data-card]")?.querySelector(".answer :is(button, textarea, input)") ? null : under;
    return [...root.querySelectorAll(".body")].filter(body => body.scrollTop > 0 || body.dataset.scroll === "mine").map(body => {
      const box = body.getBoundingClientRect(), top = Math.max(box.top, 0), bottom = Math.min(box.bottom, innerHeight);
      const cards = [...body.querySelectorAll("[data-card]")].map(el => [el.dataset.card, el.getBoundingClientRect(), 2 * el.contains(at) + el.contains(aimed)])
        .filter(([, card]) => card.bottom > top && card.top < bottom).sort((a, b) => b[2] - a[2]);
      return [body.dataset.scroll, cards.map(([id, card]) => [id, card.top])];
    });
  }
  function hold(steady) {
    for (const [column, cards] of steady) {
      const body = root.querySelector(`[data-scroll="${column}"]`);
      const [el, top] = cards.map(([id, top]) => [body?.querySelector(`[data-card="${CSS.escape(id)}"]`), top]).find(([el]) => el) || [];
      const by = el ? el.getBoundingClientRect().top - top : 0;
      if (Math.abs(by) >= 1) (getComputedStyle(body).overflowY === "visible" ? document.scrollingElement : body).scrollTop += by;
    }
  }
  // force: the user has just clicked something here. wanted: the element that takes the focus afterwards, if the focus was on the board
  // or nowhere: Safari gives none to a button that is clicked.
  let looked = false;  // other words were typed: what they find begins at the top of each column
  function paint(force = false, wanted = null) {
    if (!data || root.hidden) return;
    late = !force && busy();
    if (late) return;
    if (force) selected = 0;
    limit = fit();
    find.sift(data.cards, card => {
      const [seen, behind] = saysOf(card);
      return [...seen, ...behind.map(([, says]) => says)];
    });
    const at = document.activeElement, inside = root.contains(at) && at !== root, key = wanted || at?.dataset?.key;
    const caret = inside && at.matches("textarea, input") && [at.selectionStart, at.selectionEnd, at.scrollTop];
    const column = inside && at.closest("[data-column]")?.dataset.column;
    const typing = inside && at.closest(".answer") && at.closest("[data-card]")?.dataset.card;
    const index = column ? [...at.closest("[data-column]").querySelectorAll(".open")].indexOf(at) : -1;
    const steady = anchors(at);
    const scrolled = new Map([...root.querySelectorAll("[data-scroll]")].map(el => [el.dataset.scroll, el.scrollTop]));
    tick();
    const from = movers();
    place(build());
    glide(from);
    arrived = new Set();
    if (!looked) {
      for (const el of root.querySelectorAll("[data-scroll]")) if (scrolled.get(el.dataset.scroll)) el.scrollTop = scrolled.get(el.dataset.scroll);
      hold(steady);
    }
    looked = false;
    find.mark(root);
    for (const el of root.querySelectorAll("[data-scroll]")) ours.set(el, el.scrollTop);
    paintPane();
    seen();
    if (!(inside || wanted && at === document.body) || (!wanted && root.contains(document.activeElement))) return;
    const home = column && root.querySelector(`[data-column="${column}"]`), others = home ? [...home.querySelectorAll(".open")] : [];
    const same = key && root.querySelector(`[data-key="${CSS.escape(key)}"]`);
    // A card that left takes its button along. Stay in the column instead of following the card.
    // Someone who was answering must not type into the next card.
    const next = same && (!column || home?.contains(same)) ? same : typing ? root.querySelector(`[data-key="${CSS.escape("ask:" + typing)}"]`) || home?.querySelector("h2") : others[Math.min(Math.max(index, 0), others.length - 1)] || home?.querySelector("h2") ||
      root.querySelector("h2, .tabs button");
    next?.focus({preventScroll: true});
    if (caret && next === same) {
      same.setSelectionRange?.(caret[0], caret[1]);
      same.scrollTop = caret[2];
    }
  }

  const resume = () => { if (late) setTimeout(() => paint()); };  // after the click that this release completes
  stage.addEventListener("pointerdown", () => { held = true; });
  const release = () => {
    held = false;
    resume();
  };
  document.addEventListener("contextmenu", release, true);
  for (const end of ["pointerup", "pointercancel"]) document.addEventListener(end, event => { if (event.pointerType !== "touch") release(); }, true);
  // A finger that scrolls ends its "pointer" at once, but it is still there until touchend. That event goes to the element where the
  // finger began, and not to the document when a new message has replaced that element.
  const lifted = event => { if (!event.touches.length) release(); };
  stage.addEventListener("touchstart", event => {
    for (const end of ["touchend", "touchcancel"]) event.target.addEventListener(end, lifted);
  }, {capture: true, passive: true});
  // A list that is drawn again stops under the finger, or while it still rolls.
  root.addEventListener("scroll", event => {
    if (ours.get(event.target) === event.target.scrollTop) return;
    ours.delete(event.target);
    rolled = performance.now();
    clearTimeout(rolling);
    rolling = setTimeout(resume, ROLLS + 20);
  }, {capture: true, passive: true});
  window.addEventListener("blur", release);  // not captured: a press moves the focus, which blurs an element
  document.addEventListener("selectionchange", () => {
    if (root.hidden) return;
    selected = Date.now();
    clearTimeout(copied);
    copied = setTimeout(resume, COPYING + 100);
    if (getSelection().isCollapsed) resume();
  });
  stage.addEventListener("compositionstart", event => { composing = event.target; });
  for (const end of ["compositionend", "focusout"]) {
    stage.addEventListener(end, () => {
      composing = null;
      resume();
    });
  }
  // For the keyboard, first on the page: the questions, however many buttons and cards come before them.
  skip.addEventListener("click", () => {
    find.clear();  // it names the number of all questions
    if (limit === 1) tab = "mine";
    paint(true);
    root.querySelector(".column.mine .answer:not(.left)")?.closest(".card").querySelector(".ask")?.focus();
  });
  answers.protect(root);
  answers.protect(pane);

  // The card stays where it was answered, with a line that says what became of the answer.
  function keep(card, line, sent = false, row = null) {
    if (!rank.has(card.id)) rank.set(card.id, card.since || 0);
    said.set(card.id, {card, text: line, sent, row});
    answered ||= sent;
    if (open === card.id) told = line;
    moved = Date.now();
  }
  // The question closed before the answer arrived. Say so on the card and in the log; nothing is sent anywhere else.
  function miss(state) {
    const line = answers.missed(state);
    answered = false;
    note(`${state.title}: ${line}`);
    if (state.body.trim()) strand(state, line);
    else keep(state.card, line);
    state.error = "";
  }
  // Text for a question that closed stays on the card, where it was being written, until it is sent in the chat or thrown away.
  function strand(state, why = "") {
    if (!state.card) return note(text().lost(state.title, state.body.trim()));
    const given = !why && knownAnswers().find(item => item.card === state.card.id && item.asked && item.kind !== "said" && item.at > state.born && Date.now() / 1000 - item.at < 60 && (item.asked.length < 200 ? state.asked === item.asked : state.asked.startsWith(item.asked.slice(0, 200))));
    Object.assign(state, {closed: Date.now(), why: given ? answers.answeredElsewhere(state.asked, given.said) : why});
    if (!rank.has(state.card.id)) rank.set(state.card.id, state.card.since || 0);
    answered = false;
  }
  let carried = null;  // [card, words, text that was left]: on the way to the field of the chat
  const carrier = id => data.cards.some(card => card.id === id && chats(card)) && ((state, words) => {
    if (open !== id) show(id);
    carried = [id, words, state];
    handOver();
  });
  function handOver() {
    if (!carried || !talking || carried[0] !== open) return;
    // The chat opened late, and meanwhile the user writes elsewhere or has thrown the text away: no key goes into another field.
    const at = document.activeElement;
    if (!answers.left(open).includes(carried[2]) || at.matches("textarea, input") && at.id !== "reply-body") carried = null;
    if (!carried || !conversation.suggest(carried[1](), true)) return;
    answers.drop(carried[2]);
    carried = null;
    paint(true);
  }
  answers.onchange((card, state) => {
    const el = root.querySelector(`[data-card="${CSS.escape(card.id)}"]`), here = el?.contains(document.activeElement);
    if (state.sending) {
      tall.set(card.id, el?.getBoundingClientRect().height || 0);
      flying.set(card.id, {card, text: answers.sendingText(state)});
    } else flying.delete(card.id);
    if (state.done) {
      const row = (card.requests || []).find(row => answers.key(row) === state.key), [asked, command] = row ? question(row) : [state.title];
      picked = null;
      learn(card.id, row?.ask.kind === "reply" && !row.questionLine && !row.ask.summary ? "" : command || asked, state.said, Date.now() / 1000);
      note(text().gave(name(card), ...gave.get(card.id)), "answer", card.id, state.said, gave.get(card.id));
      keep(card, answers.saidText(state), true, row);
      answeredIn ||= open === card.id;
    }
    if (state.error && !requestsOf(data.cards).some(([key]) => key === state.key)) miss(state);
    selected = 0;
    paint(false, here ? "state:" + card.id : null);  // not in the middle of what the user is doing on another card
    paintLog();
    if (!state.sending && active === "board") {
      stopPolling();
      poll();
    }
  });
  for (const what of ["pointermove", "pointerdown"]) {
    document.addEventListener(what, event => {
      touch = event.pointerType !== "mouse";
      pointer = touch ? null : [event.clientX, event.clientY];
    }, {capture: true, passive: true});
  }
  document.documentElement.addEventListener("pointerleave", () => { pointer = null; });
  root.addEventListener("scroll", event => { if (event.target.dataset?.scroll === "mine") moved = Date.now(); }, {capture: true, passive: true});
  // Answered cards that may go now. While the user is in the column, a card goes only from where nobody sees it: after 20 seconds of
  // reading with the mouse at rest, another agent's button came under it.
  function leaving() {
    const idle = Date.now() - moved, ids = [...said.keys()], body = root.querySelector(".column.mine .body");
    if (calm(cardsOf("mine"))) return idle >= 1500 ? ids : [];
    const at = document.activeElement, typing = at.matches("textarea, input") && at.value && at.closest(".column.mine");
    const aims = pointer && document.elementFromPoint(...pointer)?.closest(".column.mine") || at.matches(":focus-visible") && at.closest(".column.mine");
    const stays = body && !side.covers() && (touch || typing || aims);  // a finger does not show where it aims
    if (!stays && idle >= SETTLE) return ids;
    if (!body || idle < 1000) return [];
    const box = body.getBoundingClientRect(), top = Math.max(box.top, 0), bottom = Math.min(box.bottom, innerHeight);
    return ids.filter(id => {
      const at = body.querySelector(`[data-card="${CSS.escape(id)}"]`)?.getBoundingClientRect();
      return !at || at.bottom <= top || at.top >= bottom;
    });
  }
  for (const what of ["pointermove", "input", "wheel"]) {
    root.addEventListener(what, event => { if (said.size && event.target.closest(".column.mine")) moved = Date.now(); }, {passive: true});
  }
  setInterval(() => {
    if (!data || root.hidden || busy()) return;
    const overdue = data.cards.filter(card => answers.overdue(card.requests || []));
    for (const card of overdue) said.delete(card.id);
    const gone = said.size ? leaving() : [];
    for (const id of gone) {
      said.delete(id);
      tall.delete(id);
    }
    if (overdue.length || gone.length) paint();
  }, 500);

  /* The chat next to the board: the card's requests, and the conversation that the other pages use (conversation.js). */
  const side = sidePane(pane, {state: "chat", shown: () => active === "board" ? open : null, behind: () => [root, skip], close: () => hide(),
    home: id => root.querySelector(`[data-key="${CSS.escape("card:" + id)}"]`) || root.querySelector("h2, .tabs button")});
  const head = make("header"), asks = make("div", {class: "requests"});
  pane.append(head, asks);
  const last = id => picked || gave.get(id);
  // What was written to the agent after that answer may have taken it back.
  const wroteAfter = id => last(id) && (data?.given || []).some(item => item.kind === "said" && item.card === id && item.at > last(id)[3]);
  function show(id, answer = null) {  // answer: an earlier one from the history, which can be corrected too
    if (open !== id || answer) {
      open = id;
      shown = carried = null;
      picked = answer;
      told = last(id)?.slice(0, 2).filter(Boolean).join(" ") || "";
      answeredIn = false;
      coming = null;
      asks.replaceChildren();
      answers.forget();
    }
    passed.add(id);
    find.add(id);  // from the history, or the next question: its card is on the board as well
    if (talk.parentElement !== pane) {
      pane.append(talk);
      document.getElementById("reply-latest").after(asks);  // the keyboard goes through the chat in the order that it is seen
    }
    side.open();
    paint(true);
    load();
    (asks.querySelector(".ask") || head.querySelector("h2")).focus({preventScroll: true});
  }
  function hide(back = true) {
    if (!open) return;
    const id = open;
    passed.clear();
    open = shown = talking = picked = carried = null;
    asking++;
    answers.forget();
    pane.hidden = true;
    conversation.render();
    head.after(asks);
    talkHome.after(talk);
    if (back) paint(true);
    side.closed(back ? id : null, active === "board");
    unsaid();
  }
  // What was written to an agent that has left the board, or has gone on under another ID, goes into the log: from there it can be copied.
  function unsaid(gone = null) {
    if (!data) return;
    const here = new Set([...data.cards.filter(chats).map(card => card.session), talking]);
    here.delete(gone);
    const lines = conversation.strays(here).map(([title, body, unsure]) => text()[unsure ? "unsure" : "unsaid"](title, body));
    for (const line of lines) note(line);
    if (lines.length) paintLog();
  }
  // The same row as on the session page, without its question: what is typed here is a message, never an answer.
  async function load() {
    const id = open, turn = ++asking, sid = !shown?.dispatcher && shown?.session || null;
    if (talking !== sid || !sid) {
      talking = null;
      conversation.render();  // what is typed next must not reach the agent of the card before
    }
    pane.classList.toggle("loading", Boolean(sid && !talking));  // keeps the room of the chat, so that the answers stay where they are
    missed = false;
    if (!sid) return;
    let row;
    try {
      const response = await fetch(`/api/linked/sessions/${encodeURIComponent(sid)}`, {headers: apiHeaders(true), cache: "no-store"});
      if (response.status >= 500) throw response;  // busy, which says nothing about the session
      row = response.ok && await response.json();
    } catch {
      missed = true;  // the next refresh tries again
      return;
    }
    if (open !== id || turn !== asking) return;
    if (row) conversation.render({...row, recipient: agents[shown.agent] || shown.agent, message: row.message && {...row.message, quote: undefined}, ask: undefined, pending: 0, apart: name(shown), aside: waiting(shown).length > 0,
      permission: waiting(shown).some(row => row.ask?.kind === "permission")});
    else conversation.render();
    talking = row ? sid : null;
    pane.classList.remove("loading");
    if (!row) unsaid(sid);
    pane.querySelector(".no-talk").hidden = Boolean(row);
    for (const el of pane.querySelectorAll(".quick")) el.hidden = !row?.message?.to;
    handOver();
  }

  let serial = 0;
  function paintPane() {
    if (!open) return;
    const words = text(), now = data.cards.find(card => card.id === open);
    shown = now || shown || said.get(open)?.card;
    if (!shown) return hide();
    const at = document.activeElement, key = pane.contains(at) && (asks.contains(at) || !talk.contains(at)) && at.dataset.key;
    const caret = key && at.matches("textarea, input") && [at.selectionStart, at.selectionEnd];
    const [mark, label, time] = !now ? ["", words.gone] : now.column === "mine" ? ["", words.columns.mine, clock(during, now.since)] : status(now);
    // On from this card in the order of the board, and each card once before one that was skipped comes back.
    const seen = new Set(inView("mine").map(card => card.id)), line = groups("mine", cardsOf("mine")).flatMap(([, cards]) => cards);
    const all = [...line.filter(card => seen.has(card.id)), ...line.filter(card => !seen.has(card.id))], here = all.findIndex(card => card.id === open) + 1;
    const others = [...all.slice(here), ...all.slice(0, here)].filter(card => card.id !== open && isNow(card) && waiting(card).length && chats(card));
    // What the button said stays true: the answered card leaves the column, and with it the place to go on from.
    if (!others.some(card => card.id === coming)) coming = (others.find(card => !passed.has(card.id)) || others[0])?.id;
    const next = (answeredIn || now?.column === "mine") && others.find(card => card.id === coming), rest = answeredIn && !(now && waiting(now).length);
    const quick = (key, label, says) => button("quick:" + key, label, () => conversation.suggest(typeof says === "string" ? says : says()), {class: "quick", hidden: true});
    const task = shown.task && button("task", words.task(shown.task), () => openView("tasks", String(shown.task)), {class: "link"});
    const view = [make("div", {class: "top"}, make("h2", {id: "board-pane-title", tabindex: "-1"}, name(shown)),
      side.covers() && button("fresh", words.few(Math.max(unseen.size, 1)), reveal, {class: unseen.size ? "news" : "news idle"}),  // its place is kept: nothing moves when one comes
      button("close", "×", () => hide(), {class: "x", "aria-label": words.close})),
    make("div", {class: "line"}, make("span", {class: mark}, label), time),
    shown.crew ? make("p", {class: "now"}, words.crew(shown.crew)) : shown.note && make("p", {class: "now"}, shown.note),
    make("div", {class: "foot"}, [...shown.goals.map(goal => make("span", {}, "#" + goal)), shown.agent && make("span", {}, agents[shown.agent] || shown.agent),
      shown.repo && make("span", {}, shown.repo), ...(shown.prs || []).map(([pr, href]) => make("a", {href, target: "_blank", rel: "noopener noreferrer", "data-key": "pane:" + href}, pr + " ↗")), task]),
    (shown.chores || []).map(item => make("p", {class: "chore"}, item.text || words.ask.chore)),
    now?.merged && make("p", {class: "now"}, words.merged(now.merged)),
    now?.answered && !shown.sent && make("p", {class: "now"}, words.result[now.answered]),
    shown.sent && make("p", {class: "now"}, now?.status === "running" && !shown.sent.read ? words.unread : words.sent[shown.sent.read]),
    make("div", {class: "row"}, now?.status === "stopped" && (now.answered === "refused" ? quick("other", words.other, words.otherText) : now.merged ? quick("finish", words.finish, words.finishText) : quick("nudge", words.nudge, words.nudgeText)),
      shown.chores?.length && quick("did", words.did, () => words.didText(shown.chores[0].title)),
      last(open) && quick("change", words.change, () => words.changeText(...last(open))), now && moves.handle(now, "pane:")),
    moves.line(open),
    make("p", {class: "no-talk", hidden: true}, words.noTalk)].flat().filter(Boolean);
    const loaded = [...head.querySelectorAll(".quick")].some(el => !el.hidden), without = head.querySelector(".no-talk")?.hidden === false;
    if (loaded) for (const el of view.flatMap(part => [...part.querySelectorAll(".quick")])) el.hidden = false;
    if (without) view.at(-1).hidden = false;
    const fresh = make("header", {}, view);
    if (fresh.innerHTML !== head.innerHTML) head.replaceChildren(...view);
    Object.assign(pane.dataset, {chat: open, to: shown.session || ""});  // whose name is on the screen

    // The line about the last answer stays until the chat closes; the question itself leaves with its answer.
    const rows = now ? waiting(now) : [], was = [...asks.children];
    const blocks = rows.map(row => {
      const sign = JSON.stringify([language, answers.look(row), row.ask, row.question, row.message, row.binding]);
      const old = was.find(el => el.dataset.sign === sign);
      if (old) return old;
      const [says, given, detail] = question(row, shown.via, true);
      const command = row.ask.note === "codex" && answers.kind(row) === "screen" ? "" : given;  // its own panel below shows it, as the screen has it
      const full = row.question || says, box = answers.controls(row, shown, {pane: true, asked: says}), about = "board-asked-" + ++serial;
      box.setAttribute("aria-describedby", command ? `${about} ${about}-code` : about);
      return make("section", {class: "request", "data-sign": sign}, make("p", {class: "ask", id: about, tabindex: "-1", "data-key": "ask:" + answers.key(row)}, full),
        row.decisions && !row.decisions.every(item => full.includes(item)) && make("ol", {}, row.decisions.map(item => make("li", {}, item))), command && make("code", {id: about + "-code"}, command),
        detail && make("p", {class: "now"}, detail), !row.question && row.says && make("p", {class: "says"}, row.says),
        box);
    });
    blocks.unshift(...answers.left(shown.id).map(state => {
      const sign = JSON.stringify([language, "left", state.key, state.why, Boolean(now)]);
      return was.find(el => el.dataset.sign === sign) || make("section", {class: "request", "data-sign": sign}, answers.remains(state, carrier(shown.id)));
    }));
    if (told) {
      const line = told + (wroteAfter(open) ? " " + words.after : "");
      blocks.unshift(was.find(el => el.dataset.sign === line) ||
        make("p", {class: "said", role: "status", tabindex: "-1", "data-key": "state:" + shown.id, "data-sign": line}, line));
    }
    // Where the answer was: the hand is there. It takes a press like an answer does, so a double click does not go on.
    if (next) {
      const sign = JSON.stringify(["next", next.id, name(next), rest]);
      blocks.push(was.find(el => el.dataset.sign === sign) || make("div", {class: "answer next", "data-sign": sign},
        button("next", words.next(name(next)), () => show(next.id), {class: rest ? "main" : "link"})));
    } else if (rows.length) {  // the place of the line, so that the answers stay where they are when it comes
      blocks.push(was.find(el => el.dataset.sign === "next") || make("div", {class: "answer next idle", "data-sign": "next"}, make("button", {class: "link", type: "button", disabled: true}, "\u00a0")));
    }
    if (blocks.length !== was.length || blocks.some((el, i) => el !== was[i])) {
      asks.replaceChildren(...blocks);
      // Opening the chat reads the screen that has the prompt, as on the page that lists the requests.
      for (const el of blocks) if (!was.includes(el)) el.querySelector(".screen-refresh, .tab-screen > button")?.click();
    }
    asks.hidden = !blocks.length;
    if (!key || (pane.contains(document.activeElement) && document.activeElement !== pane)) return;
    const same = pane.querySelector(`[data-key="${CSS.escape(key)}"]`);
    (same || pane.querySelector(`[data-key="${CSS.escape("state:" + shown.id)}"]`) || asks.querySelector(".ask") || head.querySelector("h2")).focus({preventScroll: true});
    if (same && caret) same.setSelectionRange?.(...caret);
  }

  /* New questions and moves are listed in the page header. Nothing pops up over an answer. */
  const requestsOf = cards => cards.flatMap(card => (card.requests || []).map(row => [answers.key(row), card]));
  function seen() {
    const list = root.querySelector(".column.mine .body");
    if (unseen.size && list && !document.hidden && !side.covers()) {
      const box = list.getBoundingClientRect(), bottom = Math.min(box.bottom, innerHeight);
      for (const [key, card] of requestsOf(data.cards)) {
        const at = unseen.has(key) && list.querySelector(`[data-card="${CSS.escape(card.id)}"]`)?.getBoundingClientRect();
        if (at && at.top >= box.top - 1 && at.top + Math.min(at.height, 60) <= bottom) unseen.delete(key);
      }
    }
    news.hidden = !unseen.size;
    heard.textContent = unseen.size ? text().few(unseen.size) : "";
    news.textContent = unseen.size ? (limit === 1 ? text().few : text().fresh)(unseen.size) : "";
    placeLog();
  }
  function reveal() {
    const [key, card] = requestsOf(data.cards).find(([key]) => unseen.has(key)) || [];
    if (side.covers()) hide(false);
    if (!card) return paint(true);
    unseen.delete(key);
    find.add(card.id);
    if (limit === 1) tab = "mine";
    paint(true);
    const at = root.querySelector(`[data-key="${CSS.escape("ask:" + card.id)}"]`);
    at?.closest(".card").scrollIntoView({block: "nearest"});
    at?.focus({preventScroll: true});
  }
  news.addEventListener("click", reveal);
  root.addEventListener("scroll", () => { if (unseen.size) seen(); }, {capture: true, passive: true});
  document.addEventListener("visibilitychange", () => { if (data && !root.hidden) seen(); });
  // Moves are many and soon old. What the user answered or wrote stays for the day. Text that was not sent is marked until read:
  // a phone shows only the name of this list.
  function note(line, kind = "lost", card, said, answer) {
    log.unshift([Date.now() / 1000, line, kind, card, said, answer]);
    const old = log.filter(entry => entry[2] === "move")[30] || log[200];
    if (old) log.splice(log.indexOf(old), 1);
    if (kind === "lost") history.classList.add("lost");
  }
  // Unsent words that are only in the log stay in this tab like those in a field.
  const lost = () => log.filter(([at, , kind]) => kind === "lost" && Date.now() / 1000 - at < 86400).slice(0, 30);
  function relog(entries) {
    log.push(...entries);
    if (entries.length) history.classList.add("lost");
  }
  history.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !history.open) return;
    event.preventDefault();
    history.open = false;
    history.querySelector("summary").focus();
  });
  // It opens under its name, or as far to the left as it must to fit. What stands before it in the line changes while it is open.
  function placeLog() {
    if (!history.open) return;
    const list = history.lastElementChild;
    list.style.translate = "";
    list.style.translate = Math.min(0, document.documentElement.clientWidth - 8 - list.getBoundingClientRect().right) + "px";
  }
  history.addEventListener("toggle", () => {
    if (history.open) history.classList.remove("lost");
    placeLog();
  });
  document.addEventListener("click", event => {  // a press beside the open list closes it, and does nothing else
    if (!history.open || history.contains(event.target) || !event.detail) return;  // no detail: a key pressed this button
    history.open = false;
    event.preventDefault();
    event.stopPropagation();
  }, true);
  // The server knows what was answered here in the last day: after a reload and from another window too. An answer that it has not
  // told of yet comes from this page.
  const knownAnswers = () => (data?.given || []).map(item => ({...item, said: answers.label(item)}));
  function answersGiven() {
    const known = knownAnswers();
    const mine = log.filter(([at, , kind, card, said]) => kind !== "answer" || !known.some(item => item.card === card && item.said.slice(0, 60) === said.slice(0, 60) && Math.abs(item.at - at) < 120));
    return [...mine, ...known.map(({at, card, title, asked, said, kind}) => kind === "said" ? [at, `${title}: ${answers.wrote(said)}`, "said", card] :
      [at, text().gave(title, asked, answers.saidText({said})), "answer", card, said, [asked, answers.saidText({said}), said, at]])].sort((a, b) => b[0] - a[0]);
  }
  function paintLog() {
    const lines = answersGiven();
    history.hidden = root.hidden || !lines.length;
    if (!lines.length) return;
    const [summary, list] = history.children;
    const sign = JSON.stringify([language, lines.map(([at, line, , id]) => [Math.round(at / 60), line, Boolean(id && data.cards.some(card => card.id === id && chats(card)))])]);
    if (list.dataset.sign === sign) return;
    list.dataset.sign = sign;
    const on = list.contains(document.activeElement) && document.activeElement.textContent;
    summary.replaceChildren(make("span", {}, lines[0][1]), make("b", {}, text().log));
    list.replaceChildren(...lines.map(([at, line, , id, , answer]) => {
      const card = id && data.cards.find(card => card.id === id);
      return make("li", {}, make("time", {}, new Date(at * 1000).toLocaleTimeString(language, {hour: "2-digit", minute: "2-digit"})),
        card && chats(card) ? button("log:" + id + at, line, () => {
          history.open = false;
          show(id, answer);
        }) : line);
    }));
    placeLog();
    if (on) ([...list.querySelectorAll("button")].find(el => el.textContent === on) || summary).focus({preventScroll: true});
  }

  function update(next) {
    raw = next;
    moves.follow(next.cards);
    next = {...next, cards: moves.lined(next.cards).map(card => moves.shown(card, fit() > 1))};
    const now = new Map(next.cards.map(card => [card.id, card.column])), before = data && new Set(requestsOf(data.cards).map(([key]) => key));
    const requests = requestsOf(next.cards), keys = new Set(requests.map(([key]) => key));
    // A question that closed without an answer from here: "all answered" would not be true.
    if (data && data.cards.some(card => waiting(card).some(row => !answers.sending(row) && !keys.has(answers.key(row))))) answered = false;
    arrived = new Set(data ? next.cards.filter(card => places.get(card.id) !== card.column).map(card => card.id) : []);
    // The answer itself is already in the log, and says more than the move that it caused.
    for (const card of next.cards) if (data && arrived.has(card.id) && places.has(card.id) && holds(card) && !kept(card.id)) note(text().moved(name(card), text().columns[card.column]), "move");
    places = now;
    data = next;
    for (const {card, asked, said, at, kind} of knownAnswers()) if (kind !== "said" && Date.now() / 1000 - at < RECENT) learn(card, asked, said, at);
    if (before) for (const key of keys) if (!before.has(key)) unseen.add(key);
    for (const key of unseen) if (!keys.has(key)) unseen.delete(key);
    answers.reconcile(next.cards.flatMap(card => card.requests || []), state => state.error ? miss(state) : strand(state));
    for (const id of rank.keys()) if (now.get(id) !== "mine" && !kept(id)) rank.delete(id);
    for (const id of tall.keys()) if (now.get(id) !== "mine" && !kept(id)) tall.delete(id);
  }
  moves.start(root, {
    find: id => data?.cards.find(card => card.id === id), name: column => text().columns[column],
    note: (line, kind = "move") => {
      note(line, kind);
      paintLog();
    },
    // The cards that a card of the backlog is put in order with.
    // seen: without those that a search hides.
    group: (id, seen = false) => groups("backlog", (seen ? inView : cardsOf)("backlog")).map(([, cards]) => cards.map(card => card.id)).find(ids => ids.includes(id)) || [],
    // id: a card that was just moved here, or taken back. What hides it opens, and a keyboard goes on from the card.
    changed(id = null, sent = false, keys = ["undo:", "card:"]) {
      if (!raw) return;
      data = {...raw, cards: moves.lined(raw.cards).map(card => moves.shown(card, fit() > 1))};
      places = new Map(data.cards.map(card => [card.id, card.column]));
      const card = id && data.cards.find(card => card.id === id);
      if (moves.dragging()) {  // a card is in the hand: the columns say where it can go
        late = true;
        return;
      }
      if (card && limit > 1 && !unfoldedColumns().includes(card.column)) rail = card.column;
      if (card) groups(card.column, inView(card.column)).forEach(([, items, first], index) => { if (items.indexOf(card) >= first) unfolded.add(`fold:${card.column}:${index}`); });
      paint(Boolean(id));  // what happens by itself waits for a button that is held down and for a syllable that is being typed
      if (card) root.querySelector(`[data-card="${CSS.escape(id)}"]`)?.scrollIntoView({block: "nearest"});
      if (card && !pane.contains(document.activeElement)) root.querySelector(keys.map(key => `[data-key="${CSS.escape(key + id)}"]`).find(at => root.querySelector(at)))?.focus({preventScroll: true});
      if (sent && active === "board") {
        stopPolling();
        poll();
      }
    },
  });
  find.start({here: () => active === "board" && !root.hidden,
    changed() {
      looked = find.on();  // with none, the card that was found stays in its place among the others
      if (moves.dragging()) late = true;
      else paint(true);
    },
    count: () => columns.reduce((n, column) => n + inView(column).length, 0),
    first: () => root.querySelector(".card .open"),
    closePane() {
      if (!open) return false;
      hide();
      return true;
    }});
  new ResizeObserver(() => {
    if (!data || root.hidden) return;
    side.fit();
    if (fit() !== limit) requestAnimationFrame(() => paint());
  }).observe(root);

  const remembered = () => {
    try {
      return localStorage.getItem(layoutKey) === "board" ? "board" : "tasks";
    } catch {
      return "tasks";
    }
  };
  function remember(view) {
    try {
      localStorage.setItem(layoutKey, view);
    } catch {
      // The choice then lasts until the page closes.
    }
  }
  for (const choice of layout.children) {
    choice.addEventListener("click", () => {
      remember(choice.dataset.layout);
      if (active !== choice.dataset.layout) openView(choice.dataset.layout);
    });
  }

  function render(next) {
    const here = active === "board", back = here && root.hidden, words = text();
    layout.hidden = !here && active !== "tasks";
    layout.setAttribute("aria-label", words.layout);
    for (const choice of layout.children) {
      choice.textContent = choice.dataset.layout === "board" ? words.board : words.list;
      choice.setAttribute("aria-pressed", String(choice.dataset.layout === active));
    }
    stage.hidden = root.hidden = !here;
    find.render(here, from?.[0] === active);  // a card opened that page, and Escape leads back here
    if (!here) {
      hide(false);
      news.hidden = history.hidden = skip.hidden = true;
      return;
    }
    if (remembered() !== "board") remember("board");  // opened from a link: "Tasks" comes back here as well
    root.setAttribute("aria-label", words.board);
    pane.setAttribute("aria-labelledby", "board-pane-title");
    if (!next) {
      if (!data) root.replaceChildren(make("p", {class: "none"}, words.loading));
      return;
    }
    if (next !== raw) update(next);
    unsaid();
    paint(back);
    paintLog();
    // On a phone the chat covers the board, and Back closes it.
    const chat = window.history.state?.chat, there = back && !open && chat && data.cards.find(card => card.id === chat);
    if (side.left()) hide();
    else if (there && chats(there)) show(chat);
    else if (open) load();
    if (!back || !left) return;
    // Coming back from the page that a card opened: go on from that card.
    const at = document.activeElement;
    if (at === document.body || !at.getClientRects().length) root.querySelector(`[data-key="${CSS.escape(left)}"]`)?.focus({preventScroll: true});
    left = null;
  }
  return {render, backFrom, home: remembered, unsent: answers.unsent, store: answers.store, restore: answers.restore, lost, relog, chatting: () => Boolean(open), chatWith: () => !pane.hidden && pane.dataset.to, refresh: () => missed && open ? load() : conversation.refresh()};
})();
