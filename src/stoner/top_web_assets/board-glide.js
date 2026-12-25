"use strict";

const boardGlide = (() => {
  const root = document.getElementById("board");
  // A card that changes its column travels there, so that the eye can follow it. Only a copy moves: nothing in the board shifts for it.
  const plain = matchMedia("(prefers-reduced-motion: reduce)");
  function movers(to) {  // to: the column of each card from now on
    const from = [];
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
  return {movers, glide};
})();
