"use strict";

// Moving a card by hand or with its "Move" menu. A move is a wish: it finishes a task, puts finished work back, or asks the dispatcher.
// It never allows a command and never merges. For the first seconds nothing is sent, so that a move can be taken back: a task that is
// finished and opened again gets a new assignment, and a request to the dispatcher cannot be unsent.
// The table of the moves is in docs/spec/agent-board.md, "끌어서 옮기기".
const boardMoves = (() => {
  const {make, button} = boardParts;
  const WAIT = 8000, LATE = 5000, FAR = 6, SHOWN = 10000, COLUMNS = ["backlog", "work", "mine", "review", "done"];
  const labels = {
    ko: {
      move: "옮기기", of: title => `${title} 옮기기`, where: "어느 칸으로 옮길까요?", undo: "되돌리기", cancel: "취소", retry: "다시 하기", close: "닫기",
      can: {undo: "되돌리기", finish: "할 일 끝내기", again: "다시 맡길 일로 두기", merge: "머지 요청하기", assign: "배정 요청하기"},
      no: {here: "지금 있는 칸입니다.", mine: "답하면 옮겨집니다.", own: "직접 할 일은 끝 칸으로만 옮깁니다.", asks: "에이전트가 물으면 들어옵니다.", pr: "에이전트가 PR을 열면 들어옵니다.",
        goal: "목표는 담당을 정하면 시작됩니다.", given: "맡긴 일은 되돌릴 수 없습니다. 대화에서 멈추라고 해 주세요.", first: "백로그로 먼저 옮겨 주세요.",
        nothing: "끝낼 할 일이 없습니다. 맡은 일은 이미 끝났습니다.", connect: "연결한 브라우저에서 할 수 있습니다.", dispatcher: "디스패처는 옮길 수 없습니다.", busy: "앞서 옮긴 것을 처리하는 중입니다.", free: "맡은 일이 없어 옮길 것이 없습니다. 새로 맡길 일은 대화에 써 주세요.",
        menu: "끌어서는 안 됩니다. 카드의 ⋯를 써 주세요.", drag: "백로그 카드만 끌 수 있습니다. 카드의 ⋯를 써 주세요."},
      wait: {finish: "곧 할 일을 끝냅니다. 에이전트는 멈추지 않습니다.", leaves: "곧 할 일을 끝냅니다. 에이전트는 멈추지 않고 끝 칸 아래에 남습니다.", again: "곧 맡은 에이전트 없이 백로그에 둡니다.",
        merge: "곧 디스패처에게 머지를 요청합니다.", assign: "곧 디스패처에게 배정을 요청합니다."},
      sending: "보내는 중입니다.", asked: {merge: "디스패처에게 머지를 요청했습니다. 승인은 지금처럼 따로 합니다.", assign: "디스패처에게 배정을 요청했습니다."},
      failed: {closed: "보내기 전에 창이 닫혀 옮기지 않았습니다.", asleep: "창이 쉬는 동안 시간이 지나 옮기지 않았습니다.", changed: "그사이 카드가 바뀌어 옮기지 않았습니다.", conflict: "그사이 할 일이 바뀌어 옮기지 않았습니다.", offline: "연결이 끊겨 갔는지 알 수 없습니다.", dispatcher: "디스패처를 찾을 수 없어 요청하지 못했습니다.", other: "옮기지 못했습니다."},
      tooLong: "배정 요청이 인용 표시를 포함해 4000자를 넘습니다. 메모나 줄바꿈을 줄여 주세요.",
      noteLabel: "추가 메모", model: "모델", effort: "추론 강도", auto: "디스패처에게 맡기기",
      ask: {finish: "무엇을 끝낼까요?", merge: "어느 PR을 머지해 달라고 할까요?", assign: "더 전할 말이 있나요? (선택)"},
      note: {finish: "할 일만 끝냅니다. 에이전트는 멈추지 않습니다.", merge: "디스패처에게 요청만 보냅니다. 머지 승인은 지금처럼 승인 대화에서 합니다.",
        assign: "배정 요청만 보냅니다. 기본 모델 외에는 원래 채널에서 모델 확인이 필요할 수 있습니다. push, PR, 머지 승인은 들어 있지 않습니다."},
      partly: n => `할 일 ${n}개는 끝냈습니다.`, left: {changed: title => `${title}: 그사이 카드가 바뀌어 옮기지 않음`, asleep: title => `${title}: 창이 쉬는 동안이라 옮기지 않음`}, changed: "보고 있던 사이에 이 카드가 바뀌었습니다. 아무것도 하지 않았습니다.",
      order: (n, all) => `이 묶음 ${all}개 중 ${n}번째입니다.`, to: {top: "맨 위로", up: "위로", down: "아래로", bottom: "맨 아래로"}, follows: "디스패처가 보는 할 일 목록과 정기 보고도 이 순서를 따릅니다. 자동으로 맡기지는 않습니다.", place: n => `${n}번째로 옮기기`,
      placed: (n, all) => `${all}개 중 ${n}번째로 옮겼습니다.`, unplaced: "순서를 바꾸지 못했습니다.",
      did: {finish: title => `${title}: 할 일을 끝냄`, again: title => `${title}: 백로그에 다시 둠`, merge: title => `${title}: 머지를 요청함`, assign: title => `${title}: 배정을 요청함`},
      merge: list => `[보드] PR 머지 요청\n${list}\n\n이 메시지는 머지 승인이 아닙니다. 지금 절차대로 승인 대화를 열어 주세요.`,
      assign: (task, more) => `[보드] 배정 요청: 할 일 #${task}번을 에이전트에게 맡겨 주세요.${more && `\n\n${more}`}\n\n이 메시지에는 push, PR, 머지 승인이 들어 있지 않습니다.`,
    },
    en: {
      move: "Move", of: title => `Move ${title}`, where: "Where should it go?", undo: "Undo", cancel: "Cancel", retry: "Try again", close: "Close",
      can: {undo: "Undo", finish: "Finish the task", again: "Hand out again later", merge: "Ask for the merge", assign: "Ask for an agent"},
      no: {here: "It is here now.", mine: "It moves when you answer.", own: "What you do yourself only goes to Finished.", asks: "A card comes here when its agent asks.", pr: "A card comes here when its agent opens a pull request.",
        goal: "A goal starts when it has a lead.", given: "Work that was handed out cannot be taken back. Tell the agent to stop in the chat.", first: "Move it to the backlog first.",
        nothing: "It has no task to finish. Its work is done.", connect: "Only in a connected browser.", dispatcher: "The dispatcher cannot be moved.", busy: "Its last move is still on the way.", free: "It has no work to move. Write new work in its chat.",
        menu: "Not by dragging. Use ⋯ on the card.", drag: "Only cards of the backlog can be dragged. Use ⋯ on the card."},
      wait: {finish: "Finishing the task. The agent is not stopped.", leaves: "Finishing the task. The agent is not stopped and stays under Finished.", again: "Going back to the backlog without an agent.",
        merge: "Asking the dispatcher for the merge.", assign: "Asking the dispatcher for an agent."},
      sending: "Sending…", asked: {merge: "The dispatcher was asked for the merge. The approval is separate, as always.", assign: "The dispatcher was asked for an agent."},
      failed: {closed: "The page was closed first, so it was not moved.", asleep: "The page was asleep meanwhile, so it was not moved.", changed: "The card changed meanwhile, so it was not moved.", conflict: "The task changed meanwhile, so it was not moved.", offline: "The connection broke. It is unknown whether this arrived.", dispatcher: "There is no dispatcher to ask.", other: "It could not be moved."},
      tooLong: "The request exceeds 4000 characters including quote marks. Shorten the note or remove line breaks.",
      noteLabel: "Additional note", model: "Model", effort: "Effort", auto: "Let the dispatcher choose",
      ask: {finish: "What is finished?", merge: "Which pull requests?", assign: "Anything to add? (optional)"},
      note: {finish: "Only the task is finished. The agent is not stopped.", merge: "This only asks the dispatcher. The merge is approved separately, as always.",
        assign: "An alternate model may need confirmation in the original channel. This does not approve a push, a pull request or a merge."},
      partly: n => `${n} task${n > 1 ? "s were" : " was"} finished.`, left: {changed: title => `${title}: the card changed meanwhile, so it was not moved`, asleep: title => `${title}: the page was asleep, so it was not moved`}, changed: "This card changed while you were looking at it. Nothing was done.",
      order: (n, all) => `It is number ${n} of ${all} in its group.`, to: {top: "To the top", up: "Up", down: "Down", bottom: "To the bottom"}, follows: "The task list and the reports of the dispatcher follow this order. Nothing is handed out by itself.", place: n => `Make it number ${n}`,
      placed: (n, all) => `Now number ${n} of ${all}.`, unplaced: "The order could not be changed.",
      did: {finish: title => `${title}: task finished`, again: title => `${title}: back in the backlog`, merge: title => `${title}: merge requested`, assign: title => `${title}: agent requested`},
      merge: list => `[Board] Merge request\n${list}\n\nThis message does not approve the merge. Please open the usual approval.`,
      assign: (task, more) => `[Board] Please hand out task #${task} to an agent.${more && `\n\n${more}`}\n\nThis message does not approve a push, a pull request or a merge.`,
    },
  };
  const text = () => labels[language];
  const plain = matchMedia("(prefers-reduced-motion: reduce)");
  const moves = new Map();  // by card: what was wished, and how far it got: wait, sending, sent, asked or failed
  let hooks = null, stage = null, box = null, going = 0;  // going: when the page was last asked to go

  const held = card => card.past ? [] : [card.task, ...(card.more || []).map(item => item.task)].filter(Boolean);
  const links = card => (card.prs || []).map(([, href]) => href);
  // What was picked: the same card can hold other work a moment later.
  const sign = card => JSON.stringify([card.column, held(card), links(card)]);
  // Whether the card still has what a move is about. A card that asks, or that went elsewhere, is not what was moved.
  // Of what was sent already, a part may have arrived: then the rest counts.
  const has = ({kind, tasks, prs, tried}, card) => kind === "merge" ? prs.every(([, href]) => links(card).includes(href)) : tasks[tried ? "some" : "every"](task => held(card).includes(task));
  const still = (move, card) => card?.column === move.from && has(move, card);
  // Something that only the user can do, for an agent that is gone: nobody is there to be told, so the user finishes it here.
  const own = card => card.column === "mine" && !card.session && !card.requests?.length && Boolean(card.task);
  // What a move means, or why it cannot be. "mine" has questions, and nothing here answers one.
  function rule(card, to) {
    const {no} = text(), move = moves.get(card.id), can = kind => personal ? {kind} : {why: no.connect};
    if (card.column === to) return {why: no.here};
    if (move?.state === "wait" && move.lands && to === move.from) return {kind: "undo"};
    if (card.dispatcher) return {why: no.dispatcher};
    if (card.status === "free") return {why: no.free};
    if (own(card) ? to !== "done" : card.column === "mine") return {why: own(card) ? no.own : no.mine};
    if (to === "mine") return {why: no.asks};
    if (to === "review") return {why: no.pr};
    if (move && ["wait", "sending", "sent"].includes(move.state)) return {why: no.busy};
    if (card.status === "goal") return {why: no.goal};
    if (to === "done") return card.column === "review" && card.prs?.length ? can("merge") : held(card).length ? can("finish") : {why: no.nothing};
    if (to === "backlog") return card.column === "done" ? can("again") : {why: no.given};
    return card.column === "backlog" ? can("assign") : {why: card.column === "done" ? no.first : no.given};
  }
  const movable = card => writable && !card.managed && !card.dispatcher && (card.column !== "mine" || own(card)) && card.status !== "free";
  // A hand puts the backlog in order and hands out, and nothing else. The server holds to that too (top_web_write._dropped).
  const lifts = card => movable(card) && card.column === "backlog" && !["wait", "sending", "sent", "left"].includes(moves.get(card.id)?.state);
  function drop(card, to) {
    const {kind, why} = rule(card, to);
    return kind && kind !== "assign" ? {why: text().no.menu} : {kind, why};
  }

  /* Sending. */
  const read = async path => {
    const response = await fetch(path, {headers: apiHeaders(true), cache: "no-store"});
    if (!response.ok) throw response.status === 404 ? "conflict" : "offline";
    return response.json();
  };
  // Asked for at once: what is moved is the task as it was when the card was dropped.
  async function prepare(move) {
    const {kind, card} = move, by = move.drag && {drag: card.id};
    if (kind === "finish" || kind === "again") {
      const change = kind === "again" ? {state: "working", release: true} : {state: "done"};
      return Promise.all(move.tasks.map(async task => {
        const {stateEdit} = await read(`/api/linked/tasks/${task}`);
        if (!stateEdit || (kind === "finish") === ["done", "failed", "declined"].includes(stateEdit.state)) throw "conflict";
        return [`/api/tasks/${task}/state`, {version: stateEdit.version, ...change, ...by}, crypto.randomUUID()];
      }));
    }
    const {target} = await read("/api/dispatcher");
    if (!target) throw "dispatcher";
    // A reload can restore this move before the first poll sets the dashboard language.
    const say = labels[move.lang] || text();
    const body = kind === "merge" ? say.merge(move.prs.map(([pr, href]) => `- ${pr} ${href}`).join("\n")) : say.assign(move.tasks[0], move.more);  // no title: an agent wrote it, and this is the word of the user
    return [["/api/dispatcher", {target, topic: null, focus: null, body, ...by}, crypto.randomUUID()]];
  }
  const ready = move => {
    Object.assign(move, {posts: null, tried: false});
    move.prepared = prepare(move).then(posts => { move.posts = posts; }, why => { move.why = typeof why === "string" ? why : "offline"; });
  };
  // The card is being taken back, or may be: "Undo" is held down, or its menu is open, which offers "Undo" too.
  const inHand = id => Boolean(document.querySelector(`[data-key="${CSS.escape("undo:" + id)}"]:active`)) || box?.open && box.dataset.of === id;
  async function deliver(move) {
    clearTimeout(move.timer);
    move.state = "sending";
    hooks.changed();
    await move.prepared;
    let why = move.why;
    try {
      // The page may be on another view, or have heard nothing for some seconds: a question may have come.
      // Not when it was sent before: then the card may have changed because it arrived.
      if (!why && !move.tried && !still(move, (await read("/api/board")).cards.find(card => card.id === move.card.id))) {
        leave(move);
        return hooks.changed(null, true);
      }
      move.tried = true;
      while (!why && move.posts.length) {
        const {ok, status, result} = await postWrite(...move.posts[0]);
        if (ok) {
          move.posts.shift();
          if (move.kind === "finish") move.done.push(move.tasks.shift());
        }
        else move.detail = result.error, why = result.error === "writeBusy" ? "other" : status >= 500 ? "offline" : result.error === "conflict" || result.error === "missingRow" ? "conflict" : result.error === "targetChanged" ? "dispatcher" : "other";
      }
    } catch {
      // WebKit breaks a request off when the page is about to go. It goes as a page that was sending, and the next one asks again.
      if (Date.now() - going < LATE) await new Promise(done => setTimeout(done, LATE));
      why = "offline";
    }
    Object.assign(move, why ? {state: "failed", why} : {state: ["merge", "assign"].includes(move.kind) ? "asked" : "sent", at: Date.now()});
    if (!why) hooks.note(text().did[move.kind](move.card.title));
    hooks.changed(null, true);
  }
  // Not sent: the card is not any more what was moved, or nobody could take it back. It says so where it is now, and the log says it too.
  function leave(move, why = "changed") {
    clearTimeout(move.timer);
    Object.assign(move, {state: "failed", why, lands: false});
    hooks.note(text().left[why](move.card.title), "lost");
  }
  function hold(card, kind, to, more = {}) {
    const move = {card, kind, to, from: card.column, tasks: [card.task], done: [], more: "", ...more};
    // It lands where it was dropped when nothing else keeps it: no other work, no goal to lead, no pull request.
    move.lands = kind === "again" || kind === "finish" && move.tasks.length === held(card).length && !card.lead && !card.prs?.length;
    ready(move);
    moves.set(card.id, move);
    wait(move);
    hooks.changed(card.id);
  }
  function wait(move) {
    Object.assign(move, {state: "wait", at: Date.now()});
    tick(move);
  }
  // In steps: a timer stands still while the computer sleeps, but the time of day goes on. After a step that took much too long nobody
  // has seen "Undo" for its whole time. Then nothing is sent, as after a reload.
  function tick(move) {
    clearTimeout(move.timer);
    const step = inHand(move.card.id) ? 200 : Math.min(move.at + WAIT - Date.now(), 1000), due = Date.now() + step;
    if (step <= 0) return deliver(move);
    move.timer = setTimeout(() => {
      if (Math.abs(Date.now() - due) < LATE) return tick(move);
      leave(move, "asleep");
      hooks.changed();
    }, step);
  }
  function undo(id) {
    clearTimeout(moves.get(id)?.timer);
    moves.delete(id);
    hooks.changed(id);
  }
  // After a broken connection the same request goes again, which the server takes only once.
  function retry(id) {
    const move = moves.get(id);
    const again = move.why === "offline" && move.posts;
    move.card = hooks.find(id) || move.card;
    move.why = "";
    if (!again) ready(move);
    deliver(move);
  }
  // Nothing is sent because a page closes: someone may reload it to take a move back. After a reload the card waits again, with "Undo".
  // When the tab is gone, the next page says that the card was not moved. That note is without a title: it outlives the tab.
  const NOTE = "stoner-board-moves";
  addEventListener("beforeunload", () => { going = Date.now(); });
  addEventListener("pagehide", () => {
    const left = [...moves].filter(([, {state}]) => state === "wait").map(([id, {kind, from, to, tasks, prs, more, lang, drag}]) => [id, {kind, from, to, tasks, prs, more, lang, drag, at: Date.now()}]);
    try { if (left.length) localStorage.setItem(NOTE, JSON.stringify([...JSON.parse(localStorage.getItem(NOTE) || "[]"), ...left])); } catch { /* no storage: the card is where it was */ }
  });
  addEventListener("pageshow", event => {  // "Back" can bring the same page again
    if (!event.persisted) return;
    for (const move of moves.values()) if (move.state === "wait") wait(move);
    hooks.changed();
  });
  function resume() {
    for (const move of moves.values()) {
      if (move.state !== "left") continue;
      move.state = "sending";
      if (!move.posts) ready(move);
      setTimeout(() => deliver(move));
    }
  }

  // What the ledger says goes first.
  function follow(cards) {
    const now = new Map(cards.map(card => [card.id, card]));
    if (wish?.state === "kept") wish.ids = [];
    for (const [id, move] of moves) {
      const card = now.get(id), here = still(move, card);
      if (here && move.state === "wait" && !move.timer) wait(move);  // after a reload: its time begins when the card can be seen
      if (!here && (move.state === "wait" || move.state === "left" && move.kind === "finish" && card && has(move, card))) leave(move);
      if (!now.has(id) || !here && ["closed", "asleep"].includes(move.why) ? move.state !== "sending" : !here && !["sending", "failed"].includes(move.state) || move.state === "sent" && Date.now() - move.at > SHOWN) moves.delete(id);
    }
    resume();
  }
  function shown(card, wide) {
    const move = moves.get(card.id);
    if (!wide || !move?.lands || move.state === "failed" || card.column !== move.from) return card;
    return {...card, note: "", column: move.to, status: move.kind === "finish" ? "done" : "unassigned", since: move.at / 1000};
  }

  /* The order of the backlog: what to do first is at the top. It is an order only, and nothing is handed out. So it is sent at once:
     taking it back is just another order. */
  let wish = null, busy = false;  // wish: the card that was put somewhere, the order that the page shows until the server has it, and the one before
  const orders = card => personal && lifts(card);
  async function put(id, ids, was, drag = false) {
    clearTimeout(wish?.timer);
    wish = {id, ids, was, drag, state: "sending"};
    hooks.changed(id, false, ["card:"]);
    if (busy) return;  // one at a time: the newest order goes when the last one has arrived
    busy = true;
    let ok, sent;
    do {
      sent = wish;
      try {
        ({ok} = await postWrite("/api/board/order", {order: sent.ids, ...sent.drag && {drag: sent.id}}, crypto.randomUUID()));
      } catch { ok = false; }
    } while (sent !== wish);
    busy = false;
    wish.state = ok ? "kept" : "failed";
    if (ok) sent.timer = setTimeout(() => {
      wish = null;
      hooks.changed();
    }, SHOWN);
    else wish.ids = [];
    hooks.changed(null, true);
  }
  function place(id, at, drag) {
    const all = hooks.group(id), ids = all.filter(other => other !== id);
    if (at < 0 || at > ids.length || all[at] === id) return;
    ids.splice(at, 0, id);
    put(id, ids, wish?.id === id && wish.state !== "failed" && wish.was || all, drag);  // several steps are taken back at once
  }
  // Up and down go past the next card that is in sight, and past those that a search hides on the way.
  const step = (id, key) => {
    const all = hooks.group(id), seen = hooks.group(id, true), by = key === "up" ? -1 : 1, next = seen[seen.indexOf(id) + by];
    place(id, {top: 0, bottom: all.length - 1}[key] ?? (next ? all.indexOf(next) : all.indexOf(id) + by));
  };
  // As the user put it, until the server says the same.
  function lined(cards) {
    const at = new Map((wish?.ids || []).map((id, i) => [id, i])), here = card => card.column === "backlog" && at.has(card.id);
    const row = cards.filter(here).sort((a, b) => at.get(a.id) - at.get(b.id));
    return cards.map(card => here(card) ? row.shift() : card);
  }
  function placed(id) {
    const say = text(), all = hooks.group(id);
    if (wish.state === "failed") return make("div", {class: "moving failed"}, make("span", {role: "status"}, say.unplaced), button("drop:" + id, say.close, () => {
      wish = null;
      hooks.changed(id);
    }));
    return wish.was && all.includes(id) && make("div", {class: "moving"}, make("span", {role: "status"}, say.placed(all.indexOf(id) + 1, all.length)), button("undo:" + id, say.undo, () => put(id, wish.was, null)));
  }

  // The line on the card.
  function line(id) {
    const move = moves.get(id), say = text();
    if (!move && wish?.id === id) return placed(id);
    if (!move || move.state === "sent") return null;
    const says = {wait: say.wait[move.kind === "finish" && move.lands && move.from === "work" ? "leaves" : move.kind], sending: say.sending, asked: say.asked[move.kind], failed: [move.done.length > 0 && say.partly(move.done.length), say.failed[move.why], move.why === "other" && words()[move.detail]].filter(part => typeof part === "string").join(" ")}[move.state];
    // How long it can still be taken back. The board may draw the card again meanwhile: the line goes on from where it was.
    const left = move.state === "wait" && make("i", {"aria-hidden": "true"});
    if (left) left.animate([{transform: "scaleX(1)"}, {transform: "scaleX(0)"}], {duration: WAIT, fill: "forwards", easing: plain.matches ? "steps(8)" : "linear"}).currentTime = Date.now() - move.at;
    return make("div", {class: "moving " + move.state}, left, make("span", {role: "status"}, says,
      move.state === "asked" && " " + new Date(move.at).toLocaleTimeString(language, {hour: "2-digit", minute: "2-digit"})),
      move.state === "wait" && button("undo:" + id, say.undo, () => undo(id)),
      move.state === "failed" && move.why !== "changed" && button("retry:" + id, say.retry, () => retry(id)),
      ["failed", "asked"].includes(move.state) && button("drop:" + id, say.close, () => undo(id)));
  }
  const handle = (card, where = "") => movable(card) && button(`move:${where}${card.id}`, where ? text().move : "⋯", () => menu(card.id),
    {class: where ? "" : "handle", "aria-haspopup": "dialog", "aria-label": text().of(card.title)});

  // What usually comes next for a card, as a button in its pane. It does the same as a drop there.
  const NEXT = {backlog: "work", mine: "done", review: "done", done: "backlog"};
  function next(card) {
    const to = NEXT[card.column], {kind} = to && movable(card) ? rule(card, to) : {};
    return kind && kind !== "undo" && button("next:" + card.id, text().can[kind], () => go(card, to));
  }

  /* The menu, for a finger, for the keyboard, and for whoever cannot drag. It says why a column is closed, too. */
  function dialog(id, ...content) {
    box?.remove();
    const el = box = make("dialog", {class: "board-move", "aria-labelledby": "board-move-title", "data-of": id}, ...content);
    el.addEventListener("click", event => { if (event.target === el) el.close(); });
    el.addEventListener("close", () => el.remove());  // told later, when the next one may be open
    stage.append(el);
    el.showModal();
  }
  const title = says => make("h2", {id: "board-move-title"}, says);
  function menu(id) {
    const card = hooks.find(id), say = text();
    if (!card) return;
    const all = orders(card) ? hooks.group(id) : [], at = all.indexOf(id);
    dialog(id, title(say.of(card.title)), all.length > 1 && make("div", {class: "order", role: "group", "aria-labelledby": "board-order"}, make("p", {id: "board-order"}, say.order(at + 1, all.length)),
      make("div", {class: "row"}, Object.entries(say.to).map(([key, name]) => {
        const off = ["top", "up"].includes(key) ? !at : at === all.length - 1;
        return button("order:" + key, name, () => {
          if (off) return;
          box.close();
          step(id, key);
        }, {"aria-disabled": off && "true"});
      })), card.task && make("p", {class: "note"}, say.follows)), make("p", {}, say.where), make("ul", {}, COLUMNS.map(column => {
      const {kind, why} = rule(card, column);
      return make("li", {}, button("to:" + column, hooks.name(column), () => { if (kind) go(card, column); }, {"aria-disabled": why && "true", "aria-describedby": "board-to-" + column}),
        make("span", {id: "board-to-" + column}, why || say.can[kind]));
    })), button("cancel", say.cancel, () => box.close(), {class: "link"}));
  }
  // seen: the card as it was when it was picked up, or when its menu opened.
  function now(seen) {
    const card = hooks.find(seen.id);
    if (card && sign(card) === sign(seen)) return card;
    dialog("", title(text().of(seen.title)), make("p", {role: "status"}, text().changed), button("cancel", text().close, () => box.close()));
    return null;
  }
  function preferences(say) {
    const {models, efforts} = hooks.options();
    const option = value => make("option", {value}, value);
    const field = (name, choices) => {
      const id = "board-move-" + name;
      return make("div", {class: "row"}, make("label", {for: id}, say[name]),
        make("select", {id, name}, make("option", {value: ""}, say.auto), choices));
    };
    return [
      field("model", Object.entries(models).map(([label, ids]) => make("optgroup", {label}, ids.map(option)))),
      field("effort", efforts.map(option)),
    ];
  }
  // Keep the choices with the user's note so undo, retry and reload share the same request.
  function assignmentNote(form, say) {
    const {model, effort, more} = form.elements;
    const lines = [];
    if (model.value) lines.push(`${say.model}: ${model.value}`);
    if (effort.value) lines.push(`${say.effort}: ${effort.value}`);
    const note = more.value.trim();
    if (note) lines.push(say.noteLabel + ":", ...note.split(/\r\n?|\n|\u2028|\u2029/).map(line => "> " + line));
    return lines.join("\n");
  }
  function go(seen, to, drag = false) {
    box?.close();
    const card = now(seen), {kind} = card ? rule(card, to) : {};
    if (!kind) return;
    if (kind === "undo") return undo(card.id);
    const several = kind === "finish" && held(card).length > 1;
    if (kind === "again" || kind === "finish" && !several) return hold(card, kind, to, {drag});
    const lang = language, say = labels[lang], check = (name, value, on, ...label) => make("label", {}, make("input", {type: "checkbox", name, value, checked: on}), ...label);
    const choice = kind === "merge" ? card.prs.map(([pr, href], i) => check("pr", String(i), card.prs.length === 1, pr, make("a", {href, target: "_blank", rel: "noopener noreferrer"}, "GitHub ↗"))) :
      kind === "finish" ? [{task: card.task, title: card.title}, ...card.more].map(item => check("task", String(item.task), false, `#${item.task} ${item.title}`)) :
      make("textarea", {name: "more", rows: "3", maxlength: "2000", "aria-labelledby": "board-move-ask"});
    const ok = make("button", {type: "submit", class: "main"}, say.can[kind]);
    const warning = kind === "assign" && make("div", {role: "alert"});
    const form = make("form", {method: "dialog"}, make("p", {id: "board-move-ask"}, say.ask[kind]), choice,
      kind === "assign" && preferences(say), make("p", {class: "note"}, say.note[kind]), warning,
      make("div", {class: "row"}, ok, button("cancel", say.cancel, () => box.close())));
    const picked = name => [...form.querySelectorAll(`[name="${name}"]:checked`)].map(el => Number(el.value));
    const check1 = () => { ok.disabled = kind !== "assign" && !form.querySelector(":checked"); };
    if (warning) form.addEventListener("input", () => { warning.textContent = ""; });
    form.addEventListener("change", check1);
    check1();
    form.addEventListener("submit", event => {
      event.preventDefault();
      const more = kind === "merge" ? {prs: picked("pr").map(i => card.prs[i])} : kind === "finish" ? {tasks: picked("task")} : {more: assignmentNote(form, say)};
      // Match Python len(body) and mailbox.BODY_LIMIT after quoting and adding the request text.
      if (kind === "assign" && [...say.assign(card.task, more.more)].length > 4000) {
        warning.textContent = say.tooLong;
        return;
      }
      box.close();
      if (now(card)) hold(card, kind, to, {...more, lang, drag});
    });
    dialog(card.id, title(say.of(card.title)), form);
  }

  /* The hand. Only a mouse or a pen drags: a finger scrolls, and has the menu. A card that has nowhere to go does not come along:
     one that asks moves by its answer, and every column would only refuse it. Other cards say beside the pointer that they have the menu. */
  let grip = null;
  function begin(root) {
    if (!lifts(grip.card)) {
      Object.assign(grip, {copy: make("p", {class: "says-no"}, text().no.drag), dx: -14, dy: -18});
      return root.append(grip.copy);
    }
    const {card, el} = grip, rect = el.getBoundingClientRect(), copy = el.cloneNode(true);
    for (const part of [copy, ...copy.querySelectorAll("*")]) for (const name of ["id", "data-card", "data-key", "data-scroll", "aria-describedby"]) part.removeAttribute(name);
    copy.classList.add("ghost", "lifted");
    copy.style.width = rect.width + "px";
    copy.inert = true;
    const says = make("p", {class: "says-drop"});
    copy.append(says);
    root.append(copy);
    Object.assign(grip, {copy, says, dx: grip.x - rect.left, dy: grip.y - rect.top});
    el.classList.add("leaving");
    root.classList.add("dragging");
    getSelection().removeAllRanges();
    for (const at of root.querySelectorAll("[data-column], .rail")) {
      const column = at.dataset.column || at.dataset.key.slice(5), {kind, why} = drop(card, column);
      at.classList.add(kind ? "can" : column === card.column ? "home" : "cannot");
      if (column !== card.column && at.dataset.column) at.append(make("p", {class: "drop"}, kind ? text().can[kind] : why));
    }
  }
  // Between which cards of its own group it would go.
  function between(y) {
    for (const el of document.querySelectorAll("#board :is(.before, .after)")) el.classList.remove("before", "after");
    grip.near = null;
    if (y === null) return;
    const others = [...grip.el.parentElement.children].filter(el => el !== grip.el), ids = others.map(el => el.dataset.card);
    const next = others.findIndex(el => y < el.getBoundingClientRect().top + el.offsetHeight / 2), at = next < 0 ? others.length : next;
    if (!others.length) return;
    others[Math.min(at, others.length - 1)].classList.add(next < 0 ? "after" : "before");
    grip.near = {before: ids.slice(0, at), next: ids.slice(at)};
  }
  // The board may have heard of other cards while this one was in the hand. Those behind "Show more" or hidden by a search were not in sight.
  function spot(id, {before, next}) {
    const ids = hooks.group(id).filter(other => other !== id), here = other => ids.includes(other);
    return next.some(here) ? ids.indexOf(next.find(here)) : ids.indexOf(before.findLast(here)) + 1;
  }
  function over(event) {
    const at = document.elementFromPoint(event.clientX, event.clientY)?.closest("#board :is([data-column], .rail)");
    const column = at && (at.dataset.column || at.dataset.key.slice(5)), {kind, why} = column ? drop(grip.card, column) : {};
    for (const el of document.querySelectorAll("#board .aim")) if (el !== at) el.classList.remove("aim");
    if (kind) at.classList.add("aim");
    grip.to = kind ? column : null;
    between(column === "backlog" && orders(grip.card) ? event.clientY : null);
    const says = column === "backlog" && grip.card.column === column && !personal ? text().no.connect : grip.near ? text().place(spot(grip.card.id, grip.near) + 1) : column === grip.card.column ? "" : kind ? text().can[kind] : why || "";
    if (grip.says.textContent !== says) grip.says.textContent = says;
  }
  function carry(event) {
    // All of it stays in the window, with the line that says what a drop does.
    const {offsetWidth: width, offsetHeight: height} = grip.copy, within = (at, most) => Math.max(8, Math.min(at, most - 8)) + "px";
    grip.copy.style.left = within(event.clientX - grip.dx, innerWidth - width);
    grip.copy.style.top = within(event.clientY - grip.dy, innerHeight - height);
  }
  function end(root) {
    const {copy, el} = grip;
    grip = null;
    if (!copy) return;
    copy.remove();
    el.classList.remove("leaving");
    root.classList.remove("dragging");
    for (const part of root.querySelectorAll(".drop")) part.remove();
    for (const part of root.querySelectorAll(".can, .cannot, .home, .aim, .before, .after")) part.classList.remove("can", "cannot", "home", "aim", "before", "after");
    hooks.changed();
  }
  function start(root, given) {
    hooks = given;
    stage = root.parentElement;
    root.addEventListener("pointerdown", event => {
      const el = event.target.closest("[data-card]"), card = el && hooks.find(el.dataset.card);
      if (event.button || event.pointerType === "touch" || !card || !movable(card) || el.classList.contains("ghost")) return;
      if (event.target.closest("a, input, textarea, .answer, .row, .moving, .handle")) return;
      if (!lifts(card) && !event.target.closest(".open")) return;  // its text can be selected
      grip = {card, el, x: event.clientX, y: event.clientY, id: event.pointerId};
    });
    document.addEventListener("pointermove", event => {
      if (!grip || event.pointerId !== grip.id) return;
      if (!event.buttons) return end(root);  // it was released outside the window
      if (!grip.copy) {
        if (Math.hypot(event.clientX - grip.x, event.clientY - grip.y) < FAR) return;
        root.setPointerCapture(event.pointerId);
        begin(root);
      }
      if (grip.says) over(event);
      carry(event);
    });
    document.addEventListener("pointerup", event => {
      if (!grip || event.pointerId !== grip.id) return;
      const {copy, to, card, near} = grip;
      end(root);
      if (!copy) return;
      // The press began on the title of the card: it was no click. Chromium gives the click to the board, which has the pointer.
      // Not every browser does.
      const stop = click => { click.preventDefault(); click.stopPropagation(); };
      document.addEventListener("click", stop, {capture: true, once: true});
      setTimeout(() => document.removeEventListener("click", stop, true));
      if (to) go(card, to, true);
      else if (near) place(card.id, spot(card.id, near), true);
    });
    for (const what of ["pointercancel", "contextmenu"]) document.addEventListener(what, () => { if (grip) end(root); }, true);
    window.addEventListener("blur", () => { if (grip) end(root); });
    // "Back" leaves the board. A dialog that stayed open there, out of sight, would keep every click from the page.
    window.addEventListener("popstate", () => {
      box?.close();
      if (grip) end(root);
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && grip?.copy) {
        event.preventDefault();
        event.stopPropagation();
        end(root);
      }
    }, true);
    root.addEventListener("keydown", event => {
      const key = event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.isComposing && {ArrowUp: "up", ArrowDown: "down"}[event.key], at = key && hooks.find(event.target.closest("[data-card]")?.dataset.card);
      if (at && orders(at)) {
        event.preventDefault();
        return step(at.id, key);
      }
      if (!(event.key.toLowerCase() === "m" || event.code === "KeyM" && !/^[a-z]$/i.test(event.key)) || event.ctrlKey || event.metaKey || event.altKey || event.isComposing || event.target.matches("input, textarea, select")) return;
      const card = hooks.find(event.target.closest("[data-card]")?.dataset.card);
      if (!card || !movable(card)) return;
      event.preventDefault();
      menu(card.id);
    });
  }
  // After a reload the card says what it said before. What was on its way goes out once more: nobody heard whether it arrived.
  const store = () => [...moves].filter(([, {state, why}]) => state !== "sent" && (state !== "failed" || ["offline", "asleep"].includes(why)))
    .map(([id, {kind, from, to, at, card, tasks, done, prs, more, lang, drag, posts, tried, why, lands, state}]) => [id, {kind, from, to, at, tasks, done, prs, more, lang, drag, posts, tried, why: state === "failed" ? why : "",
      lands, state: state === "sending" ? "left" : state, card: {id, title: card.title}}]);
  function restore(list) {
    for (const [id, move] of list) if (Date.now() - move.at < 864e5) moves.set(id, move);
    let closed = [];
    try {
      closed = JSON.parse(localStorage.getItem(NOTE) || "[]");
      localStorage.removeItem(NOTE);
    } catch { /* written by another version */ }
    // A tab that is opened again hours later still has its moves. Nobody expects them any more.
    for (const [id, move] of closed) {
      const kept = moves.get(id);
      if (kept?.state === "wait" && Date.now() - move.at < 60000) continue;
      if (Date.now() - move.at < 864e5) moves.set(id, {...move, done: [], card: {id, title: ""}, state: "failed", why: "closed"});
    }
    for (const move of moves.values()) {
      if (move.state !== "wait") continue;
      if (Date.now() - move.at > 60000) Object.assign(move, {state: "failed", why: "asleep"});  // a browser that dropped the page in the background
      else if (!move.posts) ready(move);
    }
  }
  return {start, follow, shown, lined, line, handle, next, store, restore, pending: id => moves.has(id) || wish?.id === id, dragging: () => Boolean(grip?.copy)};
})();
