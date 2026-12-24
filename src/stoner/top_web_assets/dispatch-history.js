"use strict";

// The rolling chat is intentionally bounded. Look up older questions on demand,
// only in an operator window, and never put search text in a URL or browser storage.
const dispatchHistory = (() => {
  const dialog = document.getElementById("desk-archive");
  const el = key => document.getElementById("qa-" + key);
  const list = el("list"), query = el("search"), scope = el("scope");
  const tr = (ko, en) => language === "ko" ? ko : en;
  const date = time => new Date(time * 1000).toLocaleString(language, {
    month:"short", day:"numeric", hour:"2-digit", minute:"2-digit"
  });
  let context, filter, selected, next, pending, delay, results;
  const local = () => filter === "unread" || filter === "later";
  const previews = new Map();
  function button(label, action, cls) {
    const b = node("button", label);
    b.type = "button";
    if (cls) b.className = cls;
    b.onclick = action;
    return b;
  }
  function stop() {
    clearTimeout(delay);
    pending?.abort();
    pending = null;
  }
  function chooseScope(value) {
    context = value;
    scope.hidden = !context;
    scope.setAttribute("aria-label", tr("문답 검색 범위", "Scope of search"));
    scope.replaceChildren();
    if (context?.task) scope.add(new Option(tr("할 일 #", "Task #") + context.task, "task"));
    if (context?.owner) scope.add(new Option(tr("작업자 · ", "Worker · ") + (context.name || dispatcher.worker(context)?.name || context.owner), "owner"));
    if (context?.topic) scope.add(new Option(tr("현재 요청 전체", "Whole request"), "topic"));
    scope.add(new Option(tr("모든 문답", "All questions"), ""));
  }
  function open(options = {}) {
    if (!personal) return;
    selected = options.id || null;
    filter = options.filter || "all";
    query.value = options.query || "";
    chooseScope(options.context);
    if (options.scope != null) scope.value = options.scope;
    el("close").setAttribute("aria-label", words().close);
    el("back").textContent = tr("문답 목록으로", "Back to questions");
    query.placeholder = tr("질문, 답변, 작업자 이름, 할 일 제목 또는 #번호 검색", "Search questions, answers, workers, tasks or #ID");
    query.setAttribute("aria-label", query.placeholder);
    el("filters").setAttribute("aria-label", tr("문답 필터", "Question filters"));
    const tabs = {all:tr("전체", "All"), waiting:tr("답변 대기", "Awaiting reply"),
      answered:tr("답변 도착", "Answered"), saved:tr("메모한 답변", "Saved")};
    el("filters").replaceChildren(...Object.entries(tabs).map(([key, label]) => {
      const tab = button(label, () => {filter = key; topNav.save(); load();});
      tab.dataset.filter = key;
      return tab;
    }));
    if (!dialog.open) dialog.showModal();
    topNav.save();
    load();
    (selected || matchMedia("(pointer: coarse)").matches ? el("close") : query).focus();
  }
  function note(q, a) {
    const prefix = q.focus?.task ? "#" + q.focus.task + " · " : "";
    const title = prefix + Array.from(q.text.split("\n")[0]).slice(0, 130).join("");
    const body = tr("내 질문", "My question") + "\n" + q.text + "\n\n" +
      tr("디스패처 답변", "Dispatcher reply") + "\n" + a.text;
    openEditor("memos", {edit:{title, body, dispatch:{question:q.id, answer:a.id}}});
  }
  function openNote(id) {
    if (dialog.open) dialog.close();
    states.memos.search = states.memos.filter = "";
    states.memos.linked = null;
    openView("memos", id);
  }
  function noteButton(q, a) {
    if (a.memo) return button(tr("메모 #", "Memo #") + a.memo, () => openNote(a.memo), "qa-saved");
    return button(tr("메모로 저장", "Save to memo"), () => note(q, a), "qa-memo");
  }
  function toggleLater(id) {
    dispatchInbox.toggle(dispatchInbox.later, id);
    for (const other of document.querySelectorAll('[data-later="' + CSS.escape(id) + '"]')) {
      other.setAttribute("aria-pressed", String(dispatchInbox.later.has(id)));
    }
    dispatcher.refreshMarks();
  }
  function laterButton(id) {
    const b = button(tr("나중에 보기", "Read later"), () => toggleLater(id), "qa-later");
    b.dataset.later = id;
    b.setAttribute("aria-pressed", String(dispatchInbox.later.has(id)));
    return b;
  }
  function answer(q, a, expanded) {
    const row = node("section");
    row.className = "qa-answer";
    if (expanded) row.dataset.reply = a.id;
    const head = node("div");
    head.append(node("strong", words().dispatcherRole), node("time", date(a.time)));
    if (a.unverified) head.append(node("span", tr("발신 세션 미검증", "Unverified sender")));
    else head.append(noteButton(q, a));
    head.append(laterButton(a.id));
    row.append(head, node("p", a.text));
    return row;
  }
  function card(q, expand = false) {
    const item = node("article");
    item.className = "qa-item";
    item.dataset.question = q.id;
    const head = node("div");
    const w = dispatcher.worker(q.focus);
    const who = q.workerName || w?.name || shortSessionId(q.focus?.owner);
    const name = q.focus?.task ? ["#" + q.focus.task, who, q.taskTitle].filter(Boolean).join(" · ") :
      [who || tr("요청 전체", "Whole request"), dispatcher.followed(q)].filter(Boolean).join(" · ");
    const status = node("small", dispatcher.statusText(q.stage));
    status.dataset.wait = String(q.stage !== "answered" && q.stage !== "expired");
    head.append(node("strong", name), node("time", date(q.time)), status);
    const question = node("p", q.text);
    question.className = "qa-question";
    item.append(head, question);
    const answers = q.answers;
    const current = q.hit || answers.at(-1);
    if (expand && q.hit && !answers.some(a => a.id === q.hit.id)) {
      const hit = answer(q, q.hit, true);
      hit.classList.add("qa-hit");
      item.append(hit);
    }
    if (expand && q.moreAnswers) {
      item.append(button(tr("이전 답변 더 보기", "Earlier replies"), () => load({earlier:q}), "qa-earlier"));
    }
    if (current && !expand) item.append(answer(q, current));
    if (expand) for (const a of answers) {
      const row = answer(q, a, true);
      if (q.hit?.id === a.id) row.classList.add("qa-hit");
      item.append(row);
    }
    const footer = node("footer");
    if (selected) {
      const related = q.focus?.task ? tr("이 할 일 문답", "Task Q&A") : tr("같은 요청 문답", "Related Q&A");
      footer.append(button(related, () => {
        chooseScope({...q.focus, topic:q.topic, name:q.workerName});
        query.value = "";
        filter = "all";
        openOne(null);
      }, "qa-related"));
    }
    if (q.quote) footer.append(button(tr("이전 질문", "Original question"), () => openOne(q.quote)));
    if (answers.length > 1 || q.moreAnswers) {
      footer.append(button(expand ? tr("답변 접기", "Collapse replies") :
        tr("답변 펼치기 ", "Show replies ") + answers.length + (q.moreAnswers ? "+" : ""),
        () => {item.replaceWith(card(q, !expand)); dispatchInbox.watch();}, "qa-expand"));
    }
    const follow = button(tr("이어서 묻기", "Follow up"), () => {
      dialog.close();
      dispatcher.follow(q);
    }, "qa-follow");
    footer.append(follow);
    item.append(footer);
    return item;
  }
  function openOne(id) {
    selected = id;
    topNav.save();
    load();
  }
  // These are previews only. Open the exact answer before starting the reading timer.
  function showReplies(messages, ids, position) {
    const later = filter === "later";
    const term = query.value.trim().toLocaleLowerCase(language);
    // Search every loaded answer, but keep the initial DOM small even for a full chat.
    const limit = list.childElementCount + 100;
    let remaining = 0;
    list.replaceChildren();
    for (const id of [...ids].reverse()) {
      if (!messages.has(id) && !previews.has(id)) continue;
      const m = messages.get(id) || previews.get(id);
      const question = messages.get(m?.parent)?.text || m?.question;
      const w = dispatcher.worker(m?.focus);
      const name = [w?.name || m?.workerName || shortSessionId(m?.focus?.owner), m?.focus?.task && "#" + m.focus.task, w?.title || m?.taskTitle]
        .filter(Boolean).join(" · ") || words().dispatcherRole;
      if (term && ![name, m?.text, question, id].some(value => value?.toLocaleLowerCase(language).includes(term))) continue;
      if (list.childElementCount >= limit) {
        remaining++;
        continue;
      }
      const row = node("div");
      row.className = "qa-preview";
      const open = button("", () => openOne(id), "qa-reveal");
      open.dataset.answer = id;
      const details = node("small", name);
      if (m) details.append(node("time", "  ·  " + date(m.time)));
      open.append(details);
      if (m?.unverified) open.append(node("b", tr("발신 세션 미검증", "Unverified sender")));
      open.append(node("strong", question || tr("이전 답변 보기", "Open earlier reply") + " · #" + id));
      if (m) open.append(node("span", m.text));
      const remove = button(later ? tr("해제", "Remove") : tr("읽음 표시", "Mark read"), () => {
        if (later) toggleLater(id);
        else dispatchInbox.markRead([id]);
        const next = row.nextElementSibling || row.previousElementSibling;
        row.remove();
        (next?.querySelector("button") || el("close")).focus({preventScroll:true});
        count();
      });
      row.append(open, remove);
      list.append(row);
    }
    function count() {
      const n = list.childElementCount;
      el("status").textContent = remaining ? tr((n + remaining) + "건 중 " + n + "건 표시", "Showing " + n + " of " + (n + remaining)) :
        n ? tr(n + "건 · 답변을 선택하면 원문으로 이동합니다.", n + " replies · Select one to open the original.") :
        next ? tr("이전 답변을 더 불러올 수 있습니다.", "Load earlier replies to see more.") :
        term ? tr("검색 결과가 없습니다.", "No matches.") : later ? tr("보관한 답변이 없습니다.", "No replies saved for later.") :
          tr("모든 답변을 확인했습니다.", "All caught up.");
    }
    if (remaining) next = true;
    el("next").hidden = !next;
    count();
    list.scrollTop = position;
    list.setAttribute("aria-busy", "false");
  }
  async function read(params, signal) {
    const response = await fetch("/api/dispatcher/history", {
      method:"POST", headers:{...apiHeaders(true), "Content-Type":"application/json"}, body:JSON.stringify(params),
      signal, cache:"no-store"
    });
    if (!response.ok) throw new Error();
    return response.json();
  }
  async function load({more = false, earlier = null} = {}) {
    stop();
    const position = more ? list.scrollTop : 0;
    el("title").textContent = selected || !local() ? tr("디스패처 문답 기록", "Dispatcher Q&A") :
      filter === "later" ? tr("나중에 보기", "Read later") : tr("미확인 답변", "Unread replies");
    el("filters").hidden = local();
    el("controls").hidden = Boolean(selected);
    el("back").hidden = !selected;
    el("next").hidden = true;
    el("status").textContent = words().loading;
    el("refresh").textContent = tr("새로 읽기", "Refresh");
    el("refresh").classList.remove("qa-new");
    list.setAttribute("aria-busy", "true");
    for (const tab of el("filters").children) tab.setAttribute("aria-pressed", String(tab.dataset.filter === filter));
    if (!more && !earlier) {
      list.replaceChildren();
      results = [];
      next = null;
      list.scrollTop = 0;
    }
    let replyIds, messages, ids;
    if (!selected && local()) {
      ids = filter === "later" ? dispatchInbox.later : dispatchInbox.unread;
      messages = new Map(states.dispatcher.data.messages.map(m => [m.id, m]));
      const missing = [...ids].reverse().filter(id => !messages.has(id) && !previews.has(id));
      replyIds = more || !previews.size ? missing.slice(0, 25) : [];
      el("next").textContent = tr("이전 답변 더 보기", "Load earlier replies");
      next = missing.length > replyIds.length;
      if (!replyIds.length) return showReplies(messages, ids, position);
    } else el("next").textContent = tr("이전 질문 더 보기", "Load earlier questions");
    const controller = new AbortController();
    pending = controller;
    const params = replyIds ? {replyIds} : earlier ? {id:earlier.id, beforeAnswer:earlier.answers[0].id} : selected ? {id:selected} :
      {query:query.value.trim(), status:filter, ...(scope.value ? {[scope.value]:context[scope.value]} : {}), ...(more ? {before:next} : {})};
    try {
      const page = await read(params, controller.signal);
      if (pending !== controller) return;
      if (replyIds) {
        for (const id of replyIds) previews.set(id, null);
        for (const reply of page.rows) previews.set(reply.id, reply);
        return showReplies(messages, ids, position);
      } else if (earlier) {
        const row = page.rows[0];
        if (!row || !row.answers.length) return load();
        earlier.answers.unshift(...row.answers);
        earlier.moreAnswers = row.moreAnswers;
        const item = list.querySelector('[data-question="' + CSS.escape(earlier.id) + '"]');
        item?.replaceWith(card(earlier, true));
      } else {
        results.push(...page.rows);
        list.append(...page.rows.map(q => card(q, Boolean(selected))));
        if (selected) list.querySelector(".qa-hit")?.scrollIntoView({block:"nearest"});
        next = page.next;
      }
      dispatchInbox.watch();
      el("status").textContent = results.length ? "" : selected ?
        tr("이 문답을 찾을 수 없습니다.", "This question was not found.") : query.value.trim() || filter !== "all" || scope.value ?
        tr("조건에 맞는 문답이 없습니다.", "No matching questions.") :
        tr("아직 나눈 문답이 없습니다. 디스패처에게 물으면 여기에 쌓입니다.", "No questions yet. What you ask the dispatcher is kept here.");
    } catch {
      if (pending === controller && replyIds) {
        for (const id of replyIds) previews.set(id, null);
        showReplies(messages, ids, position);
      }
      if (pending === controller) el("status").textContent = words().unavailable;
    } finally {
      if (pending === controller) {
        pending = null;
        list.setAttribute("aria-busy", "false");
        el("next").hidden = !next;
      }
    }
  }
  function saved(ref, id) {
    if (!dialog.open) return;
    const q = results.find(item => item.id === ref.question);
    if (!q) return;
    for (const a of [...q.answers, q.hit]) if (a?.id === ref.answer) a.memo = id;
    const item = list.querySelector('[data-question="' + CSS.escape(q.id) + '"]');
    if (item) item.replaceWith(card(q, item.querySelectorAll(".qa-answer").length > 1));
    el("status").textContent = tr("메모 #" + id + "에 저장했습니다.", "Saved to memo #" + id);
  }
  query.oninput = () => {
    stop();
    topNav.save("archive");
    delay = setTimeout(load, 180);
  };
  scope.onchange = () => {topNav.save(); load();};
  el("back").onclick = () => openOne(null);
  el("next").onclick = () => load({more:true});
  function arrived(m) {
    if (!dialog.open || selected && selected !== m.parent && !results?.some(q => q.id === m.parent)) return;
    if (!selected && scope.value && (scope.value === "topic" ? m.topic : m.focus?.[scope.value]) !== context[scope.value]) return;
    el("refresh").textContent = tr("새 답변 보기", "New reply");
    el("refresh").classList.add("qa-new");
  }
  el("refresh").onclick = () => {
    previews.clear();
    load();
  };
  el("close").onclick = () => dialog.close();
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    stop();
    previews.clear();
    list.replaceChildren();
    results = [];
    query.value = "";
    if (new URLSearchParams(location.search).has("qa")) topNav.save();
  });
  function route() {
    return dialog.open ? {id:selected, filter, query:query.value, context, scope:scope.value} : null;
  }
  return {open, route, saved, arrived, read};
})();
