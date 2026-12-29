"use strict";

/* What the pane of the board says about work that has no agent to talk with, and about the task of any other card on request:
   when it began, its links, the other work of the same agent, and the way to the page that has the rest.
   board.js decides when it is shown and reads the row; this file only draws it. */
const boardAbout = (() => {
  const {make, button} = boardParts;
  const text = () => boardWords[language].about;
  const DATE = /^\d{4}-\d\d-\d\d \d\d:\d\d(:\d\d)?$/;
  const has = value => value != null && value !== "";

  // card: what the board holds of it. row: its line in the task list, once it was read. cards: all of the board.
  // hooks: show(id) opens another card here, leave(view, id) goes to a page, name(card) and place(card) say what another card is.
  function view(card, row, cards, {show, leave, name, place, alone, backlogGroup}) {
    const say = text(), facts = [], parts = [];
    const list = (title, items) => items.length && parts.push(make("h3", {}, title), make("ul", {}, items));
    const link = (key, label, go) => button("about:" + key, label, go, {class: "link"});
    const open = other => make("li", {}, link("card:" + other.id, name(other), () => show(other.id)), make("small", {}, place(other)));
    if (alone) parts.push(make("p", {class: "none"}, alone));
    // The first time is when it was written down. A tag that is a goal is above already.
    let first = true;
    for (const [label, value] of row?.facts || []) {
      if (!has(value) || value === "-" || value.split(" ").every(tag => card.goals.includes(tag.replace(/^#/, "")))) continue;
      const at = DATE.test(value) && new Date(value.replace(" ", "T"));
      facts.push(make("dt", {}, at && first ? say.added : label), make("dd", {}, at ? at.toLocaleString(language, {month: "long", day: "numeric", hour: "numeric", minute: "2-digit"}) : value));
      if (at) first = false;
    }
    if (card.status === "unassigned") {
      const group = backlogGroup(card.id), index = group.indexOf(card.id);
      if (index >= 0) facts.push(make("dt", {}, say.order), make("dd", {}, say.position(index + 1, group.length)));
    }
    if (card.results) facts.push(make("dt", {}, say.results), make("dd", {}, say.count(card.results)));
    if (card.due) facts.push(make("dt", {}, say.due), make("dd", {}, card.due));
    if (facts.length) parts.push(make("dl", {}, facts));
    const links = (row?.references || []).filter(([, href]) => !(card.prs || []).some(([, pr]) => pr === href));
    list(say.links, links.map(([label, href]) => make("li", {}, make("a", {href, target: "_blank", rel: "noopener noreferrer", "data-key": "about:" + href}, label + " ↗"))));
    list(say.more, (card.more || []).map(item => make("li", {}, `#${item.task} ${item.title}`)));
    if (card.status === "goal") list(say.cards, cards.filter(other => other.id !== card.id && other.goals.includes(card.goals[0])).map(open));
    if (card.status === "unassigned" && card.goals.length) {
      list(say.related, cards.filter(other => other.id !== card.id && other.goals.some(goal => card.goals.includes(goal))).map(open));
    }
    // The one way out of the board, and it says where it leads.
    if (card.status === "goal") parts.push(link("page", say.goals, () => leave("sessions")));
    else if (card.task) parts.push(link("page", say.list, () => leave("tasks", String(card.task))));
    else if (card.managed) parts.push(link("page", say.session, () => leave("sessions", card.id)));
    return parts;
  }
  return {view};
})();
