"use strict";

// The history in the head of the board: what was answered and written, which cards moved, and words that were not sent.
const boardLog = (() => {
  const {make, button} = boardParts, answers = boardAnswers;
  const root = document.getElementById("board"), history = document.getElementById("board-log");
  const text = () => boardWords[language], log = [];
  let hooks = null;  // cards: those on the board. known: the answers that the server knows. chats, show: whether and how a card opens its chat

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
  function answersGiven() {
    const known = hooks.known();
    const mine = log.filter(([at, , kind, card, said]) => kind !== "answer" || !known.some(item => item.card === card && item.said.slice(0, 60) === said.slice(0, 60) && Math.abs(item.at - at) < 120));
    return [...mine, ...known.map(({at, card, title, asked, said, kind}) => kind === "said" ? [at, `${title}: ${answers.wrote(said)}`, "said", card] :
      [at, text().gave(title, asked, answers.saidText({said})), "answer", card, said, [asked, answers.saidText({said}), said, at]])].sort((a, b) => b[0] - a[0]);
  }
  function paintLog() {
    const lines = answersGiven();
    history.hidden = root.hidden || !lines.length;
    if (!lines.length) return;
    const [summary, list] = history.children;
    const sign = JSON.stringify([language, lines.map(([at, line, , id]) => [Math.round(at / 60), line, Boolean(id && hooks.cards().some(card => card.id === id && hooks.chats(card)))])]);
    if (list.dataset.sign === sign) return;
    list.dataset.sign = sign;
    const on = list.contains(document.activeElement) && document.activeElement.textContent;
    summary.replaceChildren(make("span", {}, lines[0][1]), make("b", {}, text().log));
    list.replaceChildren(...lines.map(([at, line, , id, , answer]) => {
      const card = id && hooks.cards().find(card => card.id === id);
      return make("li", {}, make("time", {}, new Date(at * 1000).toLocaleTimeString(language, {hour: "2-digit", minute: "2-digit"})),
        card && hooks.chats(card) ? button("log:" + id + at, line, () => {
          history.open = false;
          hooks.show(id, answer);
        }) : line);
    }));
    placeLog();
    if (on) ([...list.querySelectorAll("button")].find(el => el.textContent === on) || summary).focus({preventScroll: true});
  }
  return {start: given => { hooks = given; }, note, lost, relog, placeLog, paintLog, hide: () => { history.hidden = true; }};
})();
