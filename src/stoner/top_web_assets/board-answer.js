"use strict";

const boardParts = (() => {
  function add(el, ...children) {
    el.append(...children.flat(Infinity).filter(child => child != null && child !== false && child !== ""));
    return el;
  }
  function make(tag, props = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value == null || value === false) continue;
      if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
      else el.setAttribute(key === "class" ? "class" : key, value === true ? "" : value);
    }
    return add(el, ...children);
  }
  const button = (key, label, onclick, props = {}) => make("button", {type: "button", "data-key": key, onclick, ...props}, label);
  return {add, make, button};
})();

// Answers to the requests on the board. What was typed, sent or refused is kept here per question, so a card can be
// drawn again at any time without losing text, sending twice, or moving an answer to another question.
// The rules are in docs/spec/agent-board.md, "답하는 동안 지킬 것".
const boardAnswers = (() => {
  const {add, make, button} = boardParts;
  const QUIET = 500, AFTER = 800, STILL_OPEN = 30000, OPENS = ".open, .opens", PRESSED = ".answer button, " + OPENS;
  const labels = {
    ko: {hint: "답을 입력하세요", to: name => `${name}의 질문에 답하기`, send: "답 보내기", sending: said => `보내는 중입니다: ${said}`,
      said: said => `보낸 답: ${said}`, allow: "허용", deny: "거부", openToAllow: "대화에서 허용하기", openWhole: "전체 보고 허용하기", openToSee: "대화에서 보고 답하기", screen: "화면 읽고 답하기",
      elsewhere: "이 요청이 있는 화면 열기", retry: "전달됐는지 알 수 없습니다. 같은 답을 다시 보내도 두 번 전달되지 않습니다.",
      check: "이미 전달됐을 수 있습니다. 대화를 확인한 뒤 다시 답해 주세요.",
      still: "답을 보냈지만 에이전트가 아직 기다리고 있습니다.", closed: "질문이 그사이 닫히거나 바뀌었습니다.",
      begin: "아직 보내지 않았습니다. 처음부터 읽고 다시 눌러 주세요.",
      astray: "보내지 않았습니다. 화면에 보이는 에이전트와 받을 에이전트가 다릅니다. 카드를 다시 열어 주세요.",
      unsent: asked => `보내기 전에 닫힌 질문: "${asked}"`, elsewhereSaid: (asked, said) => `다른 창에서 이미 답한 질문: "${asked}" 보낸 답: ${said}`, wrote: said => `보낸 말: ${said}`, inChat: "대화에서 보내기", discard: "지우기", about: (asked, body) => asked ? `"${asked}" 질문에 대한 내 답입니다: ${body}` : body,
      missed: (said, why) => `전달되지 않은 답: ${said}. ${why}`,
      unsure: said => `전달됐는지 확인하지 못한 답: ${said}. 대화에서 확인해 주세요.`},
    en: {hint: "Type your answer", to: name => `Answer ${name}`, send: "Send answer", sending: said => `Sending: ${said}`,
      said: said => `You answered: ${said}`, allow: "Allow", deny: "Deny", openToAllow: "Allow in the chat", openWhole: "See all of it to allow", openToSee: "See it and answer in the chat", screen: "Read the screen and answer",
      elsewhere: "Open the page with this request", retry: "It is unknown whether this arrived. Sending the same answer again delivers it only once.",
      check: "It may have arrived. Check the chat before you answer again.",
      still: "Your answer was sent, but the agent is still waiting.", closed: "The question closed or changed in the meantime.",
      begin: "Not sent yet. Read it from its beginning, then press again.",
      astray: "Not sent: it would have gone to another agent than the one on the screen. Open the card again.",
      unsent: asked => `The question closed before you sent this: "${asked}"`, elsewhereSaid: (asked, said) => `You answered this question in another window: "${asked}" You answered: ${said}`, wrote: said => `You wrote: ${said}`, inChat: "Send in the chat", discard: "Discard", about: (asked, body) => asked ? `My answer to "${asked}": ${body}` : body,
      missed: (said, why) => `Not delivered: ${said}. ${why}`,
      unsure: said => `It is unknown whether this arrived: ${said}. Check the chat.`},
  };
  const text = () => labels[language];
  const entries = new Map();
  let changed = () => {};

  // One question. The next one from the same agent has another key, so it starts with an empty field.
  const key = row => JSON.stringify([row.id, row.ask?.token || null, row.message?.waitSince ?? null]);
  function entry(row) {
    const id = key(row);
    if (!entries.has(id)) entries.set(id, {key: id, body: "", confirm: "", title: row.cells[1], born: Date.now() / 1000});
    return entries.get(id);
  }

  // How this page can answer: with a button, with text, by reading the terminal screen, or not at all.
  function kind({ask, message, managed}) {
    if (!writable || !ask || ask.kind === "run" || managed) return "elsewhere";
    if (ask.token && !ask.note) {
      if (ask.kind === "permission") return ask.danger ? "danger" : "permission";
      return !ask.danger && ["choice", "question"].includes(ask.kind) ? ask.kind : "elsewhere";
    }
    if (ask.kind === "reply" && message?.waitSince != null) return "question";
    return ask.screen && ask.note !== "cut" ? "screen" : "elsewhere";
  }

  // A browser without a key of its own only reads. The board says once how to connect, not on every card.
  const unconnected = ({ask}) => ask?.note === "connect" || writable && !personal && Boolean(ask) && (["reply", "codex"].includes(ask.note) || !ask.note);

  // The last check, whatever went wrong before: the card or chat on the screen, and the address, are the same agent.
  function astray(row, card, box) {
    const at = box.closest("[data-card], [data-chat]")?.dataset, to = row.ask.token ? row.ask.path.split("/")[3] : row.message?.to;
    return (at?.card ?? at?.chat) !== card.id || Boolean(card.session) && card.session !== to;
  }

  // The other last check: what is being answered was on the screen from its beginning. A second request of the same agent can bring its
  // "Allow" to where the first one was, with only the end of its command in view.
  const begun = new Map();  // for how long the first line was in view, by place, question and text
  const asks = box => document.getElementById(box.getAttribute("aria-describedby")?.split(" ").at(-1));
  const place = box => [box.closest("#board, #board-pane")?.id, box.dataset.asks, asks(box)?.textContent].join("\n");
  function inView(el) {
    if (!el) return false;
    if (!el.textContent.trim() && !el.matches(".row, .write")) return true;  // nothing to read
    const {offsetTop: from, height} = visualViewport;  // what is left of the window when it is pinched larger, or under a keyboard
    const {top, bottom} = el.getBoundingClientRect(), line = Math.min(bottom, top + 16);
    if (line <= top || top < from - 1 || line > from + height + 1) return false;
    for (let up = el.parentElement; up && up !== document.body; up = up.parentElement) {
      if (up.scrollHeight <= up.clientHeight + 1 || getComputedStyle(up).overflowY === "visible") continue;
      const box = up.getBoundingClientRect();
      if (top < box.top - 1 || line > box.bottom + 1) return false;
    }
    return true;
  }
  function watch(area) {
    const here = new Set();
    for (const box of area.querySelectorAll(".answer[data-asks]")) {
      const key = place(box), so = begun.get(key) || 0;
      here.add(key);
      if (so < QUIET && inView(asks(box))) begun.set(key, so + 100);
    }
    for (const key of begun.keys()) if (key.startsWith(area.id + "\n") && !here.has(key)) begun.delete(key);
  }

  async function send(row, card, box, said, answer, more) {
    const state = entry(row), {ask} = row;
    if (state.sending || state.done) return;
    Object.assign(state, {said, card});  // what a refused press leaves is told like any other answer that did not go out
    if (astray(row, card, box)) {
      state.error = text().astray;
      return changed(card, state);
    }
    // The page has just gone back to the beginning. A second press of the same hand comes before anybody has read it.
    if (performance.now() - (state.refused ?? -Infinity) < QUIET) return;
    // In view together with a button, all of it is. The keyboard also reaches a button that is not in view: there the end was not read.
    if (!(begun.get(place(box)) >= QUIET || inView(asks(box))) || ![...box.querySelectorAll(".row, .option, .write")].some(inView)) {
      Object.assign(state, {error: text().begin, refused: performance.now()});
      changed(card, state);
      const again = [...document.querySelectorAll(".answer[data-asks]")].find(el => el.dataset.asks === state.key), says = again && asks(again);
      says?.scrollIntoView({block: "start"});
      says?.animate([{opacity: .35}, {opacity: 1}], {duration: QUIET, easing: "ease-in"});
      return;
    }
    // The token, or the time this wait began, names one question. The server refuses the answer if it is no longer open.
    const payload = ask.token ? {token: ask.token, answer, ...more} :
      {...row.message, mode: "send", body: answer, binding: row.binding, subject: ""};
    const signature = JSON.stringify(payload);
    if (state.signature !== signature) Object.assign(state, {signature, request: crypto.randomUUID()});
    Object.assign(state, {sending: true, error: "", said, card});  // unsure stays: a later refusal says nothing about the first answer
    changed(card, state);
    try {
      const {ok, status, result} = await postWrite(ask.token ? ask.path : "/api/messages", payload, state.request);
      if (ok && result.answered !== false) Object.assign(state, {done: Date.now(), body: "", confirm: "", reason: "", unsure: "", said: result.why === "missed" ? result.result : said});
      // A server error can follow the key that it could not record.
      else if (status >= 500) Object.assign(state, {error: text().check, unsure: state.unsure || said});
      else Object.assign(state, {signature: null, error: ok ? [result.result, result.unsure && text().check].filter(Boolean).join(". ") : ["conflict", "missingRow", "targetChanged", "maybeDecision"].includes(result.error) ?
        text().closed : words()[result.error] || words().saveFailed, unsure: state.unsure || (result.unsure ? said : "")});
    } catch {
      Object.assign(state, {error: text().retry, unsure: state.unsure || said});  // the same answer keeps its request ID
    }
    state.sending = false;
    changed(card, state);
  }

  // The line that says what happened to an answer. It takes the focus, so that a second Enter never answers anything.
  const report = (card, says, cls) => make("p", {class: cls, role: "status", tabindex: "-1", "data-key": "state:" + card.id}, says);

  function textField(row, card, box, state, asked) {
    const t = text(), id = key(row);
    Object.assign(state, {card, asked});
    const submit = button("send:" + id, t.send, () => send(row, card, box, field.value.trim(), field.value.trim()), {class: "main", disabled: !state.body.trim()});
    const field = make("textarea", {rows: "1", maxlength: row.ask.token ? "2000" : "4000", placeholder: t.hint,
      "aria-label": t.to(card.title), "data-key": "text:" + id, oninput: () => {
        state.body = field.value;
        // The question closed while the page waited to draw: these words stay as well.
        if (!entries.has(id)) entries.set(id, Object.assign(state, {closed: Date.now(), why: ""}));
        submit.disabled = !field.value.trim();
      }, onkeydown: event => {
        if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        if (!event.repeat) submit.click();
      }});
    field.value = state.body;
    const fill = label => {  // what was typed stays; another choice replaces the one before
      const own = state.filled && field.value.endsWith(state.filled) ? field.value.slice(0, -state.filled.length) : field.value.trim() && field.value + "\n";
      field.value = state.body = own + label;
      state.filled = label;
      submit.disabled = false;
      field.focus();
    };
    return [(row.ask.options || []).map((label, i) => button(`fill:${i}:${id}`, label + (row.hints?.[i]?.recommended ? ` · ${words().recommend}` : ""),
      () => fill(label), {class: "option"})), make("div", {class: "write"}, field, submit)];
  }

  // What was being written when its question closed. It stays where it was, and goes nowhere by itself: not to the next question either.
  const left = id => [...entries.values()].filter(state => state.closed && (!id || state.card.id === id));
  function remains(state, toChat) {
    const t = text();
    const field = make("textarea", {rows: "1", maxlength: "4000", "aria-label": t.unsent(state.asked), "data-key": "text:" + state.key, oninput: () => {
      state.body = field.value;
      if (send) send.disabled = !field.value.trim();
    }, onkeydown: event => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) event.preventDefault(); }});  // it was meant to send
    const send = toChat && button("carry:" + state.key, t.inChat, () => toChat(state, () => t.about(state.asked, state.body.trim())), {disabled: !state.body.trim()});
    field.value = state.body;
    return make("div", {class: "answer left", role: "group", "aria-label": t.to(state.card.title)}, make("p", {class: "refused", role: "alert"}, state.why || t.unsent(state.asked)),
      make("div", {class: "write"}, field), make("div", {class: "row"}, send, button("drop:" + state.key, t.discard, () => {
        drop(state);
        changed(state.card, state);
      })));
  }
  const drop = state => { entries.delete(state.key); };

  // pane: the chat is open, the only place where a risky command can be allowed. cut: the card shows only the beginning. open: shows the chat of this card.
  function controls(row, card, {pane = false, cut = false, open, asked = ""}) {
    const state = entry(row), {ask} = row, t = text(), id = key(row), what = kind(row);
    // A changed assignment draws the controls again, with the address that the server will accept.
    const box = make("div", {class: "answer", role: "group", "aria-label": t.to(card.title), "data-asks": id, "data-to": JSON.stringify([row.message?.replyTo, row.binding])});
    if (state.sending) return add(box, report(card, t.sending(state.said), "said"));
    if (state.error) box.append(report(card, state.error, "refused"));
    if (ask.listed && !pane) return add(box, button("open:" + id, t.openToSee, open, {class: "opens"}));
    const act = (name, label, answer, cls) => button(`${name}:${id}`, label, () => send(row, card, box, label, answer), {class: cls});
    if (cut && ["choice", "question"].includes(what)) return add(box, button("open:" + id, t.openToSee, open, {class: "opens"}));
    if (what === "permission" && ask.unknown) box.append(make("p", {class: "why"}, words().askUnknown));
    // Beside Deny in the chat: what to tell the agent with it. It goes out as a message after the prompt has closed.
    const refuse = () => {
      const deny = button("deny:" + id, t.deny, () => send(row, card, box, t.deny, "n", state.reason?.trim() ? {why: state.reason.trim()} : {}));
      const why = make("input", {class: "deny-why", maxlength: "1000", placeholder: words().denyWhy, "aria-label": words().denyWhy, "data-key": "why:" + id, autocomplete: "off",
        oninput: () => { state.reason = why.value; }, onkeydown: event => {
          if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
          event.preventDefault();
          if (!event.repeat) deny.click();
        }});
      why.value = state.reason || "";
      return make("div", {class: "row deny-row"}, why, deny);
    };
    if (what === "permission" && !cut && !ask.masked) {
      const allow = act("allow", t.allow, "y", "main");
      return pane ? add(box, make("div", {class: "row"}, allow, refuse())) : add(box, make("div", {class: "row"}, allow, act("deny", t.deny, "n")));
    }
    if (what === "danger" || what === "permission") {
      if (!pane) return add(box, make("div", {class: "row"}, button("open:" + id, cut && !ask.danger ? t.openWhole : t.openToAllow, open, {class: "opens"}), act("deny", t.deny, "n")));
      const allow = button("allow:" + id, t.allow, () => send(row, card, box, t.allow, "y", {confirm: typed.value.trim().toLowerCase()}));
      const typed = make("input", {placeholder: words().typeAllow, "aria-label": words().typeAllow, "data-key": "confirm:" + id, autocomplete: "off", autocapitalize: "none",
        oninput: () => {
          state.confirm = typed.value;
          allow.disabled = !["허용", "allow"].includes(typed.value.trim().toLowerCase());
        }, onkeydown: event => {
          if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
          event.preventDefault();
          if (!event.repeat) allow.click();
        }});
      typed.value = state.confirm;
      allow.disabled = !["허용", "allow"].includes(typed.value.trim().toLowerCase());
      return add(box, ask.danger && dangerOf(ask, true), ask.masked && make("p", {class: "risk"}, words().askMasked(ask.masked)), make("div", {class: "row"}, typed, allow, refuse()));
    }
    if (what === "choice") {
      return add(box, ask.options.map((label, i) => add(act("pick" + i, label, String(i + 1), "option"),
        ask.details?.[i] && make("small", {}, ask.details[i]))));
    }
    if (what === "question") return add(box, textField(row, card, box, state, asked));
    if (what === "screen") return add(box, pane ? askPanel(row) : button("open:" + id, ask.kind === "permission" && ask.summary ? t.openToAllow : t.screen, open, {class: "opens"}));
    if (row.managed) return add(box, button("open:" + id, t.elsewhere, () => openView("responses", row.id), {class: "opens"}));
    return add(box, make("p", {class: "why"}, ask.danger ? words().permissionAtTerminal : words().askNotes[ask.note] || words().askElsewhere));
  }

  // A button answers only after it could be pressed in the same place, for the same question, for a moment. A press just after
  // something moved, replaced or uncovered it was meant for what was there before: another card, a line above, the chat that
  // loaded or closed. The page looks at the buttons themselves, because any of these can move them.
  let byHand = -Infinity;  // when the user last scrolled
  for (const what of ["wheel", "touchmove"]) document.addEventListener(what, () => { byHand = performance.now(); }, {capture: true, passive: true});
  document.addEventListener("keydown", event => {
    if (["PageDown", "PageUp", "ArrowDown", "ArrowUp", "Home", "End", " "].includes(event.key)) byHand = performance.now();
  }, true);
  // The list of keys opened or closed, and the board moved with it. A press on its way, the second one of a double click, or the Enter that
  // closed the list was not meant for what is there now, and must not answer it.
  let paused = -Infinity;
  const pause = () => { paused = performance.now(); };
  function protect(area) {
    let known = new Map(), press = null, took = null;
    const id = el => el.dataset.key ? el.dataset.key + "\n" + el.textContent : el;
    function look(el) {
      const {x, y} = el.getBoundingClientRect(), at = {x, y, left: x, top: y};
      for (let up = el.parentElement; up; up = up.parentElement) {
        at.left += up.scrollLeft;
        at.top += up.scrollTop;
      }
      return at;
    }
    const far = (a, b) => Math.abs(a - b) > 3;
    // Scrolling moves a button too. When the user did that, only a change of its place in the content counts.
    // The page scrolls as well, for example to show a new message.
    const moved = (was, now, scrolls = true) => (far(was.x, now.x) || far(was.y, now.y)) &&
      (far(was.left, now.left) || far(was.top, now.top) || (scrolls && performance.now() - byHand > 250));
    setInterval(() => {
      // Hidden or under the chat: the time starts again when they can be pressed.
      if (document.hidden || area.closest("[inert]") || !area.getClientRects().length) return known.clear();
      watch(area);
      const now = performance.now(), next = new Map();
      let scrolled = false;
      for (const el of area.querySelectorAll(PRESSED)) {
        const at = look(el), was = known.get(id(el)), still = was && !moved(was, at, !el.matches(OPENS));
        scrolled ||= still && (far(was.x, at.x) || far(was.y, at.y));
        next.set(id(el), {...at, born: was ? was.born : now, still: still ? was.still : now});
      }
      if (scrolled) byHand = now;  // it goes on by itself for a moment after the last touch
      known = next;
    }, 100);
    const steady = (el, when, pointer) => {
      const was = known.get(id(el));
      return Boolean(was) && when - paused >= AFTER && when - (pointer ? was.still : was.born) >= QUIET && !(pointer && moved(was, look(el)));
    };
    // When the press was made, which is earlier than now on a busy page. A time that cannot be is not believed: one from another
    // clock would let every press through, or none.
    const pressed = event => {
      const now = performance.now();
      return event.timeStamp <= now && event.timeStamp > now - 5000 ? event.timeStamp : now;
    };
    const answer = event => event.target.closest(".answer button:not(.opens)");
    // Opening a card answers nothing, so it only waits when the card has just moved: then another one was meant.
    const slipped = (el, when) => {
      const was = known.get(id(el));
      return Boolean(was) && ((was.still > was.born && when - was.still < QUIET) || moved(was, look(el), false));
    };
    // A press counts from its beginning: the button may arrive while the finger is already down.
    area.addEventListener("pointerdown", event => {
      const el = answer(event);
      press = {el: el && id(el), steady: Boolean(el) && steady(el, pressed(event), true)};
    }, true);
    area.addEventListener("click", event => {
      const el = answer(event), at = pressed(event), pointer = event.detail > 0, began = pointer && press;  // the focus follows a button that moves
      press = null;
      if (!event.isTrusted) return;
      const opens = !el && pointer && event.target.closest(OPENS), card = event.target.closest("[data-card]")?.dataset.card;
      // The second tap of a double tap on an answer: the button is gone, and the card is under the finger.
      if (opens && (slipped(opens, at) || (took && took.card === card && at - took.at < QUIET))) return refuse(event, opens);
      if (!el) return;
      if (steady(el, at, pointer) && (!began || (began.el === id(el) && began.steady))) {
        took = {card, at};
        return;
      }
      refuse(event, el);
    }, true);
    function refuse(event, el) {
      event.preventDefault();
      event.stopImmediatePropagation();
      (el.closest(".card .open") ? el.closest(".card") : el).animate([{opacity: .35}, {opacity: 1}], {duration: QUIET, easing: "ease-in"});  // seen, but not taken
    }
    area.addEventListener("keydown", event => {
      if (event.repeat && event.key === "Enter" && event.target.closest(".answer button")) event.preventDefault();
    }, true);
  }

  // rows: every request that is open now. What was typed or refused for a question that closed goes to lost, never to
  // the next question. Text stays for a day.
  function reconcile(rows, lost) {
    if (rows.some(row => row.ask?.note === "connect")) return;  // the key of this browser was taken back: nothing is known to have closed
    const open = new Set(rows.map(key));
    for (const [id, state] of entries) {
      if (state.sending) continue;
      if (open.has(id)) {
        Object.assign(state, {seen: Date.now(), closed: 0, why: ""});
        continue;
      }
      if (!state.done && !state.closed && (state.error || state.body.trim())) lost(state);
      if (state.closed && state.body.trim() && Date.now() - state.closed < 864e5) continue;
      entries.delete(id);
    }
  }

  // An answer that arrived but did not end the wait must not look settled for good. Only news from the server counts: a page that was
  // hidden or offline still shows the question from before the answer.
  function overdue(rows) {
    const late = rows.map(row => entries.get(key(row))).filter(state => state?.done && state.seen - state.done > STILL_OPEN);
    for (const state of late) Object.assign(state, {done: 0, signature: null, error: text().still, unsure: state.said});
    return late.length > 0;
  }

  // What was typed survives a reload in this tab. "allow" is typed again. An answer on its way keeps its request ID: sent again, it counts once.
  // Safari breaks off a request before it says that the page goes, so an answer on its way is by then one that may have arrived.
  const store = () => [...entries.values()].filter(state => !state.done && (state.sending || state.unsure || state.body.trim()))
    .map(({key, body, title, error, unsure, signature, request, said, card, sending, asked, closed, why, born}) => ({key, body, title, born, signature, request, said, card, asked, closed, why, confirm: "",
      error: sending ? text().retry : error, unsure: sending ? unsure || said : unsure}));
  const restore = kept => { for (const state of kept) if (!entries.has(state.key)) entries.set(state.key, state); };

  const done = row => Boolean(entries.get(key(row))?.done), sending = row => Boolean(entries.get(key(row))?.sending);
  // Permission for a risky command is typed again each time the chat opens.
  const forget = () => { for (const state of entries.values()) state.confirm = ""; };
  const unsent = () => [...entries.values()].some(state => state.sending || state.body.trim());
  const look = row => {  // what the controls look like, without the text being typed
    const state = entries.get(key(row)) || {};
    return [key(row), kind(row), state.sending, state.done, state.error];
  };
  return {astray: () => text().astray, key, kind, unconnected, left, remains, drop, store, restore, done, sending, controls, protect, pause, reconcile, overdue, forget, unsent, look, saidText: state => text().said(state.said), wrote: said => text().wrote(said), answeredElsewhere: (asked, said) => text().elsewhereSaid(asked, said), label: ({kind, said}) => kind === "permission" ? {y: text().allow, n: text().deny}[said] || said : said, sendingText: state => text().sending(state.said),
    missed: state => state.unsure ? text().unsure(state.unsure) : text().missed(state.said, state.error),
    onchange(fn) { changed = fn; }};
})();
