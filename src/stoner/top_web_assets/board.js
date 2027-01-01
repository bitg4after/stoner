"use strict";

// The board shows /api/board: work grouped by agent and status, in the column the ledger puts it in. It never decides where a
// card belongs and never moves one by itself. Answers are sent by board-answer.js. Spec: docs/spec/agent-board.md
const board = (() => {
  const {add, make, button} = boardParts, answers = boardAnswers, moves = boardMoves, find = boardFind;
  const {movers, glide} = boardGlide, {note, lost, relog, placeLog, paintLog} = boardLog;
  const root = document.getElementById("board"), stage = document.getElementById("board-stage");
  const pane = document.getElementById("board-pane");
  const skip = document.getElementById("board-skip"), news = document.getElementById("board-new"), heard = document.getElementById("board-heard");
  const talk = document.getElementById("conversation"), talkHome = talk.previousElementSibling;
  const layout = document.getElementById("task-layout");
  const columns = ["backlog", "work", "mine", "review", "done"];
  const wide = {backlog: 1, work: 1.15, mine: 1.75, review: 1, done: .85};
  const layoutKey = "stoner-top-task-layout";
  const LIMIT = 8, STALE = 3 * 86400, COPYING = 10000, SETTLE = 4000, ROLLS = 200;
  const text = () => boardWords[language], howToConnect = () => words().askNotes.connect;
  let raw = null;  // as the server said it; data has the cards where they were just dropped
  let data = null, limit = 0, tab = "mine", rail = null, held = false, late = false, selected = 0, copied, rolled = -Infinity, rolling, left = null, from = null;
  let places = new Map(), arrived = new Set();
  const unfolded = new Set();
  // Answering. Every question shows its buttons at once: nothing unfolds, so nothing moves under the pointer. said: cards answered here,
  // kept in place, as tall as they were, until the pointer rests. rank: a card in "needs you" keeps its place while it is there.
  let composing = null, moved = 0;
  let pointer = null, touch = matchMedia("(hover: none)").matches;  // where the mouse is; a finger is nowhere after it lifts
  let answered = false;  // something was answered here since the page opened
  const said = new Map(), tall = new Map(), rank = new Map(), unseen = new Set();
  const passed = new Set();  // the cards seen since the chat opened
  const gave = new Map(), RECENT = 3600;  // the last answer to each agent, which can still be corrected: [question, answer line, answer, when]
  function learn(id, asked, said, at) {  // the server may not know the newest one yet
    if (!(gave.get(id)?.[3] > at)) gave.set(id, [asked, answers.saidText({said}), said, at]);
  }
  let open = null, shown = null, told = "", picked = null, answeredIn = false, coming = null, asking = 0;  // the chat next to the board; told: what became of the last answer, coming: the card that "next question" opens
  let talking = null, missed = false;  // the session whose conversation is shown
  let reading = null, record = null, more = false;  // reading: that session or "#task". record: the task without an agent to talk with. more: its facts are shown beside a chat
  let selectedTask = null;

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
      const counts = data.counts;
      const all = column === "mine" ? tally(column, cardsOf(column)) + choresIn(column, cardsOf(column)) :
        counts?.[column === "work" ? "working" : column] ?? tally(column, cardsOf(column));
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

  // Whether there is an agent to talk with. Every card opens next to the board: without one, the pane shows the chat of work that is over,
  // or what is known of work that nobody has (board-about.js).
  const chats = card => personal && writable && !card.managed && (["work", "mine", "review"].includes(card.column) || !holds(card)) && Boolean(card.session || asked(card));
  function visit(id) {
    const card = data.cards.find(item => item.id === id) || said.get(id)?.card;  // what it holds now, not when it was drawn
    if (!card) return paint(true);  // it left during the press
    show(card.id);
  }
  // A page has more of it than the pane. Closing it there leads back to this card. No id: the goals, which have one page.
  function leave(view, id) {
    left = "card:" + open;
    if (id == null) return element("show-goals").click();
    from = [view, id];
    openView(view, id);
    arrive(from);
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
    if (["backlog", "done"].includes(card.column)) return ["", names[card.status], clock(ago, card.since)];
    // Why it stands still is the first thing one wants to know of it. Its last words follow on the card.
    return [{running: "live", stopped: "halt", unread: "halt"}[card.status] || "", names[card.status] + (card.why ? ": " + text().why[card.why] : ""), clock(during, card.since)];
  }

  const rested = card => Boolean(said.get(card.id)?.sent) && !(isNow(card) && waiting(card).length);
  const still = card => card.status === "stopped" || card.status === "unread";  // a message starts nothing until it is read
  const haltedIn = (column, cards) => column !== "work" ? 0 : !find.on() && data.counts ? data.counts.idle : cards.filter(still).length;
  // What a card can be found by: the words on it, and by name what is only behind it. A command that may hold a secret counts as the card shows it.
  function saysOf(card) {
    const words = text(), rows = waiting(card).map(row => [...question(row, card.via), ...(row.decisions || [])].filter(Boolean));
    return [[name(card), ...card.goals.map(goal => "#" + goal), agents[card.agent] || card.agent, card.lead && words.lead, card.column !== "mine" && status(card)[1], card.note, card.says,
      ...rows[0] || [], waiting(card)[0]?.says, card.chores?.[0].text, card.preview, ...(card.prs || []).map(([pr]) => pr)].filter(Boolean),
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
    const about = [card.goals.map(name => "#" + name).join(" "), card.task && "#" + card.task, [agents[card.agent] || card.agent, card.lead && words.lead].filter(Boolean).join(", "),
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
        // Keep the receipt separate from the latest session status.
        last && make("p", {class: last.sent ? "said ok" : "said", role: "status", tabindex: "-1", "data-key": "state:" + card.id}, last.text,
          rested(card) && {waiting: make("span", {}, " · " + words.awaiting), running: make("span", {class: "live"}, words.back), stopped: make("span", {class: "halt"}, words.status.stopped)}[data.cards.find(({id}) => id === card.id)?.status]));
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
      add(el, moves.line(card.id), moves.handle(card));
      return el;
    }
    if (!holds(card)) {
      const [mark, label, time] = status(card);
      return add(el, title, make("div", {class: "foot", id}, make("span", {class: mark}, label, time && ", ", time), make("span", {}, agents[card.agent] || card.agent)));
    }
    if (card.column === "done") {
      add(el, title, card.preview && make("p", {class: "now"}, card.preview), make("div", {class: "foot", id}, make("span", {class: card.status === "failed" && "failed"},
        words.status[card.status] + ", ", clock(ago, card.since)), make("span", {}, "#" + card.task), make("span", {}, agents[card.agent] || card.agent)), moves.line(card.id), moves.handle(card));
      return el;
    }
    const [mark, label, time] = status(card);
    const says = card.crew ? words.crew(card.crew) : card.note || (card.results && [words.results(card.results),
      card.workers && words.workers(card.workers, card.halted)].filter(Boolean).join(", "));
    add(el, make("div", {class: "line", id}, make("span", {class: mark}, label), time), title,
      says && make("p", {class: "now"}, says), card.answered && !(card.answered === "refused" && card.sent) && make("p", {class: "now"}, words.result[card.answered]), card.status === "stopped" && card.sent && make("p", {class: "now"}, words.sent[card.sent.read]),
      card.merged && make("p", {class: "now"}, words.merged(card.merged)), card.says && make("p", {class: "says"}, card.says),
      !says && card.preview && make("p", {class: "now"}, card.preview));
    if (card.status === "goal") about[0] = "";
    foot(...about, ...(card.prs || []).map(([name, href]) => make("a", {href, target: "_blank", rel: "noopener noreferrer", "data-key": `pr:${card.id}:${href}`}, name + " ↗")));
    add(el, moves.line(card.id), moves.handle(card));
    return el;
  }

  // [name, cards, how many to show at first]. Order inside a column comes from the server.
  function backlogGroup(id, seen = false) {
    return groups("backlog", (seen ? inView : cardsOf)("backlog")).map(([, cards]) => cards.map(card => card.id)).find(ids => ids.includes(id)) || [];
  }
  function groups(column, cards) {
    const all = grouped(column, cards);  // what was looked for does not stay behind "Show 2"
    return find.on() ? all.map(([name, items, first]) => [name, items, Math.max(first, LIMIT)]) : all;
  }
  function grouped(column, cards) {
    const words = text().groups, is = (...names) => cards.filter(card => names.includes(card.status));
    if (column === "backlog") return [["", is("unassigned", "dispatcher"), LIMIT], [words.again, is("ended"), 5], [words.goals, is("goal"), 4]];
    if (column === "review") {
      const ordered = [...cards].reverse(), active = card => card.task && !card.past;
      return [["", ordered.filter(active), LIMIT], [words.openPRs, ordered.filter(card => !active(card)), 4]];
    }
    if (column === "work") {
      const agents = cards.filter(card => !card.task || card.past);
      cards = cards.filter(card => card.task && !card.past);
      const old = card => card.status === "stopped" && card.since != null && Date.now() / 1000 - card.since > STALE;
      const stopped = cards.filter(card => still(card) && !old(card)).sort((a, b) => (a.since ?? 0) - (b.since ?? 0)), waits = is("waiting", "crew");
      return [[words.stopped, stopped, 6], [stopped.length || waits.length ? words.going : "", is("running", "starting"), LIMIT],
        [words.waits, waits, 5], [words.stale, cards.filter(old), 0], [words.agents, agents, 4]];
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
    const linked = column === "done" && !find.on() ? data.cards.filter(card => card.completed) : [];
    if (linked.length) {
      el.append(make("p", {class: "group"}, words.groups.completed + " " + linked.length),
        make("ul", {}, linked.map(card => make("li", {}, button("completed:" + card.task,
          "#" + card.task + " " + card.title, () => visit(card.id), {class: "link"})))));
    }
    // How many questions are out of sight is said all the time that something is looked for: a line that comes and goes would move the buttons.
    if (column === "mine" && find.on()) {
      const all = cardsOf(column), asks = tally(column, all) - tally(column, cards), chores = choresIn(column, all) - choresIn(column, cards);
      el.append(make("p", {class: "veiled"}, words.veiled(asks, chores), " ", (asks > 0 || chores > 0) && button("unveil", words.unveil, find.clear, {class: "link"})));
    }
    groups(column, cards).forEach(([name, items, first], index) => {
      if (!items.length) return;
      const key = `fold:${column}:${index}`, all = unfolded.has(key), shown = all ? items : items.slice(0, first);
      const count = column === "work" && !find.on() ? items.reduce((n, card) => n + 1 + (card.more?.length || 0), 0) : items.length;
      if (name) el.append(make("p", {class: "group", id: "board-" + key}, `${name} ${count}`));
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
    } else if (!find.on() && !linked.length && !cards.some(holds) && !(column !== "mine" && back(column))) el.append(make("p", {class: "none"}, words.empty[column]));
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
  // The column of the card that is open beside them stays: the eye goes back and forth between the two.
  const unfoldedColumns = () => limit === 1 ? [tab] : [...new Set([...(open ? [data.cards.find(card => card.id === open)?.column, "mine"] : []), rail, "mine", "work", "review", "backlog", "done"].filter(Boolean))].slice(0, limit);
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
    const ring = inside && at.matches(":focus-visible");  // Safari forgets that a key brought it there
    const caret = inside && at.matches("textarea, input") && [at.selectionStart, at.selectionEnd, at.scrollTop];
    const column = inside && at.closest("[data-column]")?.dataset.column;
    const typing = inside && at.closest(".answer") && at.closest("[data-card]")?.dataset.card;
    const index = column ? [...at.closest("[data-column]").querySelectorAll(".open")].indexOf(at) : -1;
    const steady = anchors(at);
    const scrolled = new Map([...root.querySelectorAll("[data-scroll]")].map(el => [el.dataset.scroll, el.scrollTop]));
    tick();
    const from = movers(new Map(data.cards.map(card => [card.id, kept(card.id) ? "mine" : card.column])));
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
    next?.focus({preventScroll: true, ...(ring && {focusVisible: true})});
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
    root.querySelector(".column.mine .answer:not(.left)")?.closest(".card").querySelector(".ask")?.focus({focusVisible: true});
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
    if (calm(cardsOf("mine"))) return idle >= (touch ? 8000 : 1500) ? ids : [];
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

  // The server knows what was answered here in the last day: after a reload and from another window too. An answer that it has not
  // told of yet comes from this page.
  const knownAnswers = () => (data?.given || []).map(item => ({...item, said: answers.label(item)}));

  /* The chat next to the board: the card's requests, and the conversation that the other pages use (conversation.js). */
  const side = sidePane(pane, {state: "chat", shown: () => active === "board" ? open : null, behind: () => [root, skip], close: () => hide(),
    home: id => root.querySelector(`[data-key="${CSS.escape("card:" + id)}"]`) || root.querySelector("h2, .tabs button")});
  const head = make("header"), about = make("div", {class: "content about", hidden: true}), asks = make("div", {class: "requests"});
  pane.append(head, about, asks);
  const last = id => picked || gave.get(id);
  // What was written to the agent after that answer may have taken it back.
  const wroteAfter = id => last(id) && (data?.given || []).some(item => item.kind === "said" && item.card === id && item.at > last(id)[3]);
  function show(id, answer = null, task = null) {  // answer: an earlier one from the history, which can be corrected too
    if (open !== id || answer || selectedTask !== task) {
      if (open && (open !== id || selectedTask !== task)) {
        reading = talking = null;
        conversation.render();  // no input to the previous task while the next one loads
      }
      selectedTask = task;
      open = id;
      shown = carried = record = null;
      more = false;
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
    open = shown = talking = picked = carried = reading = record = selectedTask = null;
    asking++;
    answers.forget();
    pane.hidden = true;
    conversation.render();
    about.after(asks);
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
  // The same agent or assignment as on the list. Decisions stay in their own controls.
  // Without an agent to talk with: the row of the task, and the chat of its work if that was kept, only to read.
  async function load() {
    const id = open, turn = ++asking, sid = shown && chats(shown) && !shown.dispatcher && shown.session || null;
    const task = shown && !chats(shown) && shown.task || null, scoped = sid && (shown.more || shown.shared) && shown.task;
    const at = sid || (task ? "#" + task : null), sign = task && JSON.stringify(shown);
    if (reading !== at || !at) {
      talking = reading = null;
      conversation.render();  // what is typed next must not reach the agent of the card before
    }
    pane.classList.toggle("loading", Boolean(sid && !talking));  // keeps the room of the chat, so that the answers stay where they are
    missed = false;
    if (!at || (task && record?.sign === sign)) return;
    let row;
    try {
      const response = await fetch(scoped || task ? `/api/linked/tasks/${scoped || task}` : `/api/linked/sessions/${encodeURIComponent(sid)}`, {headers: apiHeaders(true), cache: "no-store"});
      if (response.status >= 500) throw response;  // busy, which says nothing about the session
      row = response.ok && await response.json();
    } catch {
      missed = true;  // the next refresh tries again
      return;
    }
    if (open !== id || turn !== asking) return;
    reading = at;
    if (task) {
      const owner = row && row.links.find(([view]) => view === "sessions")?.[1], over = ["taskEnded", "ownerEnded"].includes(row?.message?.reason);
      const past = personal && writable && shown.status !== "dispatcher" && (row?.message?.past || (over && owner && {session: owner})) || null;
      record = {task, sign, row: row || null, past, owner};
      if (past) conversation.render({...row, recipient: agents[shown.agent] || row.cells[3], apart: name(shown), message: {past}, ask: undefined, pending: 0});
      else conversation.render();
      return paintPane();
    }
    if (scoped && row?.message?.to !== sid) row = null;
    if (row) conversation.render({...row, id: sid, session: row.session || {}, scope: scoped || (row.input ? row.binding?.task : undefined),
      shared: Boolean(scoped), recipient: agents[shown.agent] || shown.agent, message: row.message && {...row.message, quote: undefined}, ask: undefined, pending: 0, apart: name(shown), aside: waiting(shown).length > 0,
      permission: waiting(shown).some(row => row.ask?.kind === "permission")});
    else conversation.render();
    talking = row ? sid : null;
    pane.classList.remove("loading");
    if (!row) unsaid(sid);
    pane.querySelector(".no-talk").hidden = Boolean(row);
    for (const el of pane.querySelectorAll(".quick")) el.hidden = !row?.message?.to;
    handOver();
  }

  // The facts of the task above a chat.
  async function unfold() {
    const {task} = shown;
    more = !more;
    paintPane();
    if (!more || record?.task === task) return;
    const response = await fetch("/api/linked/tasks/" + task, {headers: apiHeaders(true), cache: "no-store"}).catch(() => null);
    const row = response?.ok && await response.json();
    if (!row || shown?.task !== task || record?.task === task) return;
    record = {task, row};
    paintPane();
  }
  // Instead of a chat, or above it when the user asks for it.
  function paintAbout(talks) {
    const words = text(), row = record && record.task === shown.task && record.row;
    const alone = talks ? "" : shown.status === "goal" ? words.about.goal : !personal ? howToConnect() : shown.managed || (shown.task && !record) ? "" : record?.owner ? words.noTalk : words.about.none;
    about.hidden = talks && !more;
    about.classList.toggle("beside", talks);
    if (about.hidden) return about.replaceChildren();
    const key = about.contains(document.activeElement) && document.activeElement.dataset.key;
    const fresh = make("div", {}, boardAbout.view(shown, row, data.cards, {show, leave, name, alone, backlogGroup, place: card => words.columns[card.column]}));
    if (about.innerHTML === fresh.innerHTML) return;
    about.replaceChildren(...fresh.childNodes);
    if (key) about.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus({preventScroll: true});
  }

  let serial = 0;
  function switcher() {
    const others = data.cards.filter(card => card.id !== open && card.task && chats(card) && !card.past && !card.dispatcher);
    if (!others.length || !chats(shown)) return null;
    const words = text();
    return make("select", {class: "chat-switch", "data-key": "switch-chat", "aria-label": words.switchChat,
      onchange: event => visit(event.target.value)},
    make("option", {value: "", disabled: true, selected: true}, words.switchChat),
    others.map(card => make("option", {value: card.id}, (conversation.writing(card) ? words.draft : words.columns[card.column]) +
      " · #" + card.task + " " + name(card))));
  }

  function paintPane() {
    if (!open) return;
    const words = text(), now = data.cards.find(card => card.id === open);
    shown = now || shown || said.get(open)?.card;
    if (!shown) return hide();
    const jobs = shown.more && [{task: shown.task, title: shown.title}, ...shown.more];
    if (shown.task && (!jobs || !selectedTask || waiting(shown).length)) selectedTask = shown.task;
    if (jobs && selectedTask && jobs.some(job => job.task === selectedTask)) {
      shown = {...shown, ...jobs.find(job => job.task === selectedTask), more: jobs.filter(job => job.task !== selectedTask)};
    }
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
    const talks = chats(shown) || Boolean(record?.past), went = !now && shown.task && data.cards.find(card => card.id !== open && [card.task, ...(card.more || []).map(item => item.task)].includes(shown.task));
    const task = shown.task && (talks ? button("task", words.task(shown.task), unfold, {class: "link", "aria-expanded": String(more), "aria-controls": "board-about"}) : make("span", {}, "#" + shown.task));
    // The agent that did this work is on the board with its own card, where one can write to it.
    // It takes a press like an answer does (protect): the second press of a double click on the card is not meant for it.
    const step = now && moves.next(now);
    const agent = !chats(shown) && shown.session && data.cards.find(card => card.id === "session:" + shown.session && chats(card));
    const desk = record?.task === shown.task && record?.row?.message?.to && !record.row.canNote && record.row.binding && personal;
    const view = [make("div", {class: "top"}, make("h2", {id: "board-pane-title", tabindex: "-1"}, name(shown)),
      side.covers() && button("fresh", words.few(Math.max(unseen.size, 1)), reveal, {class: unseen.size ? "news" : "news idle"}),  // its place is kept: nothing moves when one comes
      button("close", "×", () => hide(), {class: "x", "aria-label": words.close})),
    make("div", {class: "line"}, make("span", {class: mark}, label), time),
    jobs && !waiting(shown).length && make("div", {class: "task-switch"}, jobs.map(job =>
      button("job:" + job.task, "#" + job.task + " " + job.title, () => show(open, null, job.task),
        {"aria-pressed": String(job.task === shown.task)}))),
    shown.crew ? make("p", {class: "now"}, words.crew(shown.crew)) : shown.note && make("p", {class: "now"}, shown.note),
    make("div", {class: "foot"}, [...shown.goals.map(goal => make("span", {}, "#" + goal)), shown.agent && make("span", {}, agents[shown.agent] || shown.agent),
      shown.repo && make("span", {}, shown.repo), ...(shown.prs || []).map(([pr, href]) => make("a", {href, target: "_blank", rel: "noopener noreferrer", "data-key": "pane:" + href}, pr + " ↗")), task, switcher()]),
    (shown.chores || []).map(item => make("p", {class: "chore"}, item.text || words.ask.chore)),
    now?.merged && make("p", {class: "now"}, words.merged(now.merged)),
    now?.answered && !shown.sent && make("p", {class: "now"}, words.result[now.answered]),
    shown.sent && make("p", {class: "now"}, now?.status === "running" && !shown.sent.read ? words.unread : words.sent[shown.sent.read]),
    went && make("p", {class: "now"}, words.about.went(words.columns[went.column]), " ", button("went", words.about.follow, () => show(went.id), {class: "link"})),
    record?.past && (record.past.mixed || !record.past.task) && make("p", {class: "now"}, record.past.task ? words.about.mixed : words.about.whole),
    make("div", {class: "row"}, step && make("div", {class: "answer step"}, step), agent && button("agent", words.about.agent, () => show(agent.id)), now?.status === "stopped" && (now.answered === "refused" ? quick("other", words.other, words.otherText) : now.merged ? quick("finish", words.finish, words.finishText) : quick("nudge", words.nudge, words.nudgeText)),
      desk && button("desk", words.askDesk, () => {
        const row = record.row;
        if (side.covers()) hide();
        dispatcher.askAbout(row);
      }),
      shown.chores?.length && quick("did", words.did, () => words.didText(shown.chores[0].title)),
      last(open) && quick("change", words.change, () => words.changeText(...last(open))), now && moves.handle(now, "pane:")),
    moves.line(open),
    make("p", {class: "no-talk", hidden: true}, words.noTalk)].flat().filter(Boolean);
    const loaded = [...head.querySelectorAll(".quick")].some(el => !el.hidden), without = head.querySelector(".no-talk")?.hidden === false;
    if (loaded) for (const el of view.flatMap(part => [...part.querySelectorAll(".quick")])) el.hidden = false;
    if (without) view.at(-1).hidden = false;
    const fresh = make("header", {}, view);
    if (fresh.innerHTML !== head.innerHTML) head.replaceChildren(...view);
    Object.assign(pane.dataset, {chat: open, to: chats(shown) && shown.session || ""});  // whose name is on the screen
    paintAbout(talks);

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
    options: () => data.assignmentOptions,
    find: id => data?.cards.find(card => card.id === id), name: column => text().columns[column],
    note: (line, kind = "move") => {
      note(line, kind);
      paintLog();
    },
    // The cards that a card of the backlog is put in order with.
    // seen: without those that a search hides.
    group: backlogGroup,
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
  boardLog.start({cards: () => data.cards, known: knownAnswers, chats, show});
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
      news.hidden = skip.hidden = true;
      boardLog.hide();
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
    else if (there) show(chat);
    else if (open) load();
    if (!back || !left) return;
    // Coming back from the page that a card opened: go on from that card.
    const at = document.activeElement;
    if (at === document.body || !at.getClientRects().length) root.querySelector(`[data-key="${CSS.escape(left)}"]`)?.focus({preventScroll: true});
    left = null;
  }
  return {render, backFrom, home: remembered, unsent: answers.unsent, store: answers.store, restore: answers.restore, lost, relog, chatting: () => Boolean(open), chatWith: () => !pane.hidden && pane.dataset.to, refresh: () => missed && open ? load() : conversation.refresh()};
})();
