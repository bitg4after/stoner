"use strict";

// Finding cards by the words on them. It only decides which cards board.js draws: nothing is moved, answered or sent from here.
// A question that the words hide is still counted, in sight, and what was found stays until the words change: a card must not leave
// from under the hand because its agent has just gone on. The words are never stored: a reload shows the whole board again.
const boardFind = (() => {
  const {make} = boardParts;
  const labels = {
    ko: {name: "카드 찾기", close: "닫기", found: n => n ? `카드 ${n}장을 찾았습니다.` : "맞는 카드가 없습니다."},
    en: {name: "Find a card", close: "Close", found: n => n ? `${n} card${n > 1 ? "s" : ""} found.` : "No card matches."},
  };

  /* A Korean syllable is compared by the keys that make it. While it is typed it passes through other syllables: "카드" is "칻" for one
     key. So every key narrows what was found, and nothing leaves and comes back. */
  const FIRST = [..."ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"], VOWEL = "ㅏ ㅐ ㅑ ㅒ ㅓ ㅔ ㅕ ㅖ ㅗ ㅗㅏ ㅗㅐ ㅗㅣ ㅛ ㅜ ㅜㅓ ㅜㅔ ㅜㅣ ㅠ ㅡ ㅡㅣ ㅣ".split(" "),
    LAST = ["", ..."ㄱ ㄲ ㄱㅅ ㄴ ㄴㅈ ㄴㅎ ㄷ ㄹ ㄹㄱ ㄹㅁ ㄹㅂ ㄹㅅ ㄹㅌ ㄹㅍ ㄹㅎ ㅁ ㅂ ㅂㅅ ㅅ ㅆ ㅇ ㅈ ㅊ ㅋ ㅌ ㅍ ㅎ".split(" ")];
  function keys(letter) {
    const code = letter.charCodeAt(0), at = code - 0xac00;
    if (at >= 0 && at < 11172) return FIRST[Math.floor(at / 588)] + VOWEL[Math.floor(at % 588 / 28)] + LAST[at % 28];
    // The same syllable in parts, as macOS writes it in the names of files.
    return FIRST[code - 0x1100] || VOWEL[code - 0x1161] || code > 0x11a7 && LAST[code - 0x11a7] || letter.toLowerCase();
  }
  // Where the word is in the text: [first letter, the one after the last]. whole: it is typed to its end, so its last syllable is no other.
  function spots(text, {word, whole}) {
    const at = [], found = [];
    let all = "";
    for (let i = 0; i < text.length; i++) {
      for (const key of keys(text[i])) {
        all += key;
        at.push(i);
      }
    }
    for (let from = all.indexOf(word); from >= 0; from = all.indexOf(word, from + 1)) {
      const to = from + word.length;
      if (at[from] !== at[from - 1] && !(whole && at[to] === at[to - 1])) found.push([at[from], at[to - 1] + 1]);
    }
    return found;
  }
  const split = says => says.split(/\s+/).filter(Boolean).map((part, i, all) => ({word: [...part].map(keys).join(""), whole: i < all.length - 1 || /\s$/.test(says)}));

  let words = [], found = new Set(), hooks, heard, unfolded = false;
  const box = document.getElementById("board-find"), field = document.getElementById("find-words"), opener = document.getElementById("find-open"),
    closer = document.getElementById("find-close"), news = document.getElementById("find-heard");
  const on = () => words.length > 0;
  // texts: all that a card can be found by. What was found by the same words stays.
  function sift(cards, texts) {
    if (on()) for (const card of cards) if (!found.has(card.id) && words.every(word => texts(card).some(text => spots(text, word).length))) found.add(card.id);
  }
  // Of the texts that are not on the card, those that it was found by.
  const because = (seen, unseen) => unseen.filter(([, text]) => words.some(word => spots(text, word).length && !seen.some(text => spots(text, word).length)));

  const within = text => words.some(word => spots(text, word).length > 0);

  // The letters that were found are marked without a change of the page: a mark of its own would draw every column again.
  function mark(root) {
    if (!window.CSS?.highlights) return;
    CSS.highlights.delete("board-found");
    if (!on()) return;
    const texts = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, node => node.nodeType === Node.TEXT_NODE ? NodeFilter.FILTER_ACCEPT :
      node.matches(".name, .group, .veiled, .rail, .tabs, .answer, .row, .handle, .moving, .said, time, .ghost") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP), ranges = [];
    while (texts.nextNode()) {
      const node = texts.currentNode;
      if (!node.parentElement.closest("[data-card]")) continue;
      for (const [from, to] of words.flatMap(word => spots(node.data, word))) {
        const range = new Range();
        range.setStart(node, from);
        range.setEnd(node, to);
        ranges.push(range);
      }
    }
    if (ranges.length) CSS.highlights.set("board-found", new Highlight(...ranges));
  }

  function look() {
    const next = split(field.value);
    if (JSON.stringify(next) === JSON.stringify(words)) return;
    words = next;
    found = new Set();
    line();
    hooks.changed();
    clearTimeout(heard);  // read out when the hand rests, not at every key
    if (!on()) news.textContent = "";
    else heard = setTimeout(() => { news.textContent = labels[language].found(hooks.count()); }, 700);
  }
  function clear() {
    field.value = "";
    look();
  }
  // On a phone the field takes the place of the line with the title, and stays while it hides cards.
  const line = () => document.body.classList.toggle("finding", unfolded || on());
  function unfold(open) {
    unfolded = open;
    line();
    if (open) field.focus();
    else if (box.contains(document.activeElement) || document.activeElement === document.body) (opener.getClientRects().length ? opener : field).focus({preventScroll: true});
  }
  // without the focus: the button that was pressed for it is elsewhere on the board
  function drop() {
    unfolded = false;
    clear();
    line();
  }
  function render(here, keep) {
    const say = labels[language];
    box.hidden = !here;
    if (!here && !keep) {  // another page was opened: whoever comes back later sees all questions
      unfolded = false;
      field.value = "";
      words = [];
      line();
    }
    for (const el of [opener, field]) el.setAttribute("aria-label", say.name);
    if (field.placeholder !== say.name) field.placeholder = say.name;
    closer.textContent = say.close;
  }
  function start(given) {
    hooks = given;
    field.value = "";  // a browser may fill it in again after a reload
    opener.append(make("span", {class: "lens", "aria-hidden": "true"}));
    opener.addEventListener("click", () => unfold(true));
    closer.addEventListener("click", () => {
      clear();
      unfold(false);
    });
    field.addEventListener("input", look);
    field.addEventListener("compositionend", look);
    field.addEventListener("keydown", event => {
      if (event.isComposing || event.keyCode === 229 || !["Enter", "ArrowDown"].includes(event.key)) return;
      event.preventDefault();
      if (!event.repeat) hooks.first()?.focus({focusVisible: true});  // the title of a card, never a button that answers
    });
    document.addEventListener("keydown", event => {
      if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey || event.isComposing || event.defaultPrevented || !hooks.here() || box.closest("[inert]") ||
        event.target.closest?.("input, textarea, select, [contenteditable]") || document.querySelector("dialog[open]")) return;
      event.preventDefault();
      if (!field.getClientRects().length) unfold(true);
      field.focus();
      field.select();
    });
    // After all others that Escape closes, such as a menu: they are told on the document. The pane beside the board goes first, too.
    window.addEventListener("keydown", event => {
      if (event.key !== "Escape" || event.isComposing || event.keyCode === 229 || event.defaultPrevented || !hooks.here() || document.querySelector("dialog[open]")) return;
      const own = event.target === field;
      if (!own && (!on() || event.target.closest?.("input, textarea, select, [contenteditable]"))) return;
      event.preventDefault();
      if (own && hooks.closePane()) return field.focus({preventScroll: true});
      if (field.value) clear();
      else if (own) unfold(false);
    });
  }
  return {start, render, sift, because, within, mark, clear: drop, on, has: id => !on() || found.has(id), add: id => { found.add(id); }, spots, split};
})();
