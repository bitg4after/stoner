"use strict";

// One conversation, displayed either as the first tab or alongside the selected worker.
// Keep drafts local to (request, task), and pin the recipient before the first keystroke.
const dispatcher = (() => {
  const get = id => document.getElementById("desk-" + id);
  const panel = document.getElementById("desk");
  const field = get("input"), feed = get("feed"), quickButton = get("quick");
  const drafts = new Map(), unread = new Map();
  let seen, observed;
  const tr = (ko, en) => language === "ko" ? ko : en;
  const label = () => words().dispatcherRole;
  const data = () => states.dispatcher?.data;
  const topics = () => data()?.topics || [];
  const topicBy = id => topics().find(item => item.id === id);
  const workers = () => topics().flatMap(topic => topic.workers.map(worker => ({...worker, topic:topic.id})));
  const globalThread = () => ({id:null, focus:null});
  let selection = globalThread(), general = selection, drawer, before, source, pulling;
  let current, lastFeed, pending, lost = false, composing = false, awaitingFocus = true;
  const quick = () => Boolean(drawer);
  const open = () => personal && (quick() || active === "dispatcher");
  const keyFor = item => item.focus?.task ? "task:" + item.focus.task : item.isNew ? "new" : item.id;
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const clock = ts => new Date(ts * 1000).toLocaleTimeString(language, {hour:"2-digit", minute:"2-digit"});
  const statesKo = {
    pending:"전달 대기", delivered:"전달 기록 있음", acknowledged:"수신 확인", answered:"회신 도착", expired:"기한 만료",
    submitted:"배정 · 수락 대기", accepted:"수락", working:"작업 중", review:"검토 중", idle:"유휴",
    "waiting-user":"내 응답 필요", "waiting-session":"세션 대기", "owner-ended":"세션 종료",
    completed:"완료", done:"완료", failed:"실패", declined:"거절", permission:"승인 필요", question:"질문 도착"
  };
  const statesEn = {
    pending:"Queued", delivered:"Delivery recorded", acknowledged:"Acknowledged", answered:"Answered", expired:"Expired",
    submitted:"Awaiting acceptance", accepted:"Accepted", working:"Working", review:"Review", idle:"Idle",
    "waiting-user":"Needs you", "waiting-session":"Waiting", "owner-ended":"Session ended",
    completed:"Completed", done:"Done", failed:"Failed", declined:"Declined", permission:"Approval needed", question:"Question"
  };
  const statusText = state => (language === "ko" ? statesKo : statesEn)[state] || state;
  function button(value, onClick, cls) {
    const el = node("button", value);
    el.type = "button";
    el.onclick = onClick;
    if (cls) el.className = cls;
    return el;
  }
  function stone() {
    const svg = ui.stone.querySelector("svg").cloneNode(true);
    svg.classList.add("desk-avatar");
    return svg;
  }
  function shownWorker(w) {
    return (w.wait === "permission" || w.wait === "question") && w.state === "waiting-user" ? w.wait : w.state;
  }
  function workerList(entries) {
    const group = node("div");
    group.className = "desk-work";
    for (const w of entries) {
      const line = node("div");
      line.dataset.state = w.state;
      const details = button("", () => openView("tasks", String(w.task)), "desk-task");
      details.append(node("strong", w.title), node("small", " #" + w.task));
      const hint = node("span", w.name || words().noOwner);
      hint.append(node("b", "  ·  " + statusText(shownWorker(w))));
      if (w.replies) hint.append(node("span", tr("회신 " + w.replies + "건", "Replies " + w.replies)));
      details.append(hint);
      const info = node("div");
      info.className = "desk-task-info";
      info.append(details);
      if (selection.id && w.focus && !selection.focus && !drawer) {
        const focus = button(tr("이 일로 대화", "Discuss this task"), () => select(selection.id, w.focus), "desk-focus");
        focus.setAttribute("aria-label", "#" + w.task + " " + focus.textContent);
        info.append(focus);
      }
      line.append(info);
      if (w.owner) {
        const action = w.wait === "permission" || w.wait === "question";
        const jump = button(action ? tr("요청 보기", "Review") : tr("워커 대화", "Worker chat"), () => {
          if (action) openView("tasks", String(w.task));
          else openView("sessions", w.owner);
        }, "desk-jump");
        jump.setAttribute("aria-label", w.title + " " + jump.textContent);
        line.append(jump);
      }
      group.append(line);
    }
    return group;
  }
  function select(id, focus = null, isNew = false) {
    selection = {id, focus, isNew};
    if (!drawer) general = selection;
    pending = null;
    lastFeed = null;
    showList(false);
    awaitingFocus = true;
    render();
  }
  function showList(value) {
    panel.classList.toggle("show-list", value);
    get("menu").setAttribute("aria-expanded", String(value));
    if (value) get("all").focus();
  }
  // Only track replies that arrive after this tab first loaded. No read receipts or extra polling.
  function observeReplies() {
    if (!data() || observed === data()) return;
    observed = data();
    const ids = new Set();
    for (const m of observed.messages) {
      if (m.mine) continue;
      ids.add(m.id);
      if (seen && !seen.has(m.id)) unread.set(m.id, m.topic);
    }
    for (const id of unread.keys()) if (!ids.has(id)) unread.delete(id);
    seen = ids;
  }
  function badges() {
    if (!open()) return;
    if (!pending && !selection.isNew && !panel.classList.contains("show-list") &&
        feed.scrollHeight - feed.scrollTop < feed.clientHeight + 32) {
      for (const [id, topic] of unread) if (!selection.id || selection.id === topic) unread.delete(id);
    }
    if (drawer) return;
    const count = new Map();
    for (const topic of unread.values()) count.set(topic, (count.get(topic) || 0) + 1);
    for (const b of [get("all"), get("menu"), ...get("topics").querySelectorAll("button")]) {
      b.querySelector(".desk-unread")?.remove();
      const n = b.dataset.topic ? count.get(b.dataset.topic) : unread.size;
      if (!n) continue;
      const badge = node("small", n);
      badge.className = "desk-unread";
      badge.setAttribute("aria-label", tr("새 회신 " + n + "건", n + " new replies"));
      (b.querySelector("strong") || b).append(badge);
    }
  }
  function listTopics() {
    const box = get("topics");
    const previous = document.activeElement?.dataset.topic;
    const term = get("find").value.trim().toLocaleLowerCase(language);
    const matches = value => value?.toLocaleLowerCase(language).includes(term);
    const found = new Set();
    const recent = new Map();
    for (const m of data()?.messages || []) {
      if (term && matches(m.text)) found.add(m.topic);
      recent.set(m.topic, m);
    }
    const entries = topics().filter(topic => !term || matches(topic.title) || found.has(topic.id) ||
      topic.workers.some(w => matches(w.title) || matches(w.name) || matches("#" + w.task))).map(topic => {
      const b = button("", () => select(topic.id), "desk-topic");
      b.dataset.topic = topic.id;
      b.setAttribute("aria-current", String(topic.id === selection.id));
      b.append(node("strong", topic.title));
      const active = topic.workers.find(w => w.state === "waiting-user") || topic.workers[0];
      const extra = topic.workers.length - 1;
      const info = node("span", active ? "#" + active.task + "  " + (active.name || words().noOwner) +
        (extra > 0 ? "  +" + extra : "") : tr("대화", "Chat"));
      const latest = recent.get(topic.id);
      const state = active ? shownWorker(active) : latest?.stage || (latest && "answered");
      const status = node("small", state ? statusText(state) : clock(topic.updated));
      status.dataset.wait = String(active?.state === "waiting-user");
      info.append(status);
      b.append(info);
      return b;
    });
    box.replaceChildren(...entries);
    if (term && !entries.length) box.append(node("p", tr("검색 결과가 없습니다.", "No matching requests.")));
    if (previous) entries.find(b => b.dataset.topic === previous)?.focus({preventScroll:true});
    get("all").setAttribute("aria-current", String(!selection.id && !selection.isNew));
  }
  function entry(m) {
    const article = node("article");
    article.dataset.mine = String(m.mine);
    const head = node("div");
    if (!m.mine) head.append(stone());
    const former = data()?.target && m.to !== data().target.to;
    const author = m.mine ? tr("나", "You") : former ? tr("이전 디스패처", "Previous dispatcher") : label();
    head.append(node("strong", author));
    if (former) head.append(node("span", m.to.slice(-8)));
    const time = node("time", clock(m.time));
    time.title = new Date(m.time * 1000).toLocaleString(language);
    head.append(time);
    if (m.stage) head.append(node("span", statusText(m.stage)));
    if (m.mine && m.stage === "expired") {
      const retry = button(tr("내용 다시 쓰기", "Copy to draft"), () => {
        if (current.body || field.readOnly) {
          get("notice").textContent = tr("기존 초안과 수신 대상을 먼저 확인하세요.", "Check your current draft and recipient first.");
          return;
        }
        select(m.topic);
        field.value = m.text;
        change();
        field.focus({preventScroll:true});
      }, "desk-ref");
      head.append(retry);
    }
    if (m.unverified) head.append(node("span", tr("발신 세션 미검증", "Unverified sender")));
    const thread = topicBy(m.topic);
    if (!selection.id && thread && !m.mine) {
      const link = button(tr("↩ 이어서 대화", "↩ Continue"), () => select(thread.id), "desk-ref");
      link.title = thread.title;
      head.append(link);
    }
    if (m.focus?.task) head.append(node("span", "#" + m.focus.task));
    article.append(head, node("p", m.text));
    return article;
  }
  function latest() {
    feed.scrollTop = feed.scrollHeight;
    get("latest").hidden = true;
  }
  feed.onscroll = () => {
    if (feed.scrollHeight - feed.scrollTop < feed.clientHeight + 32) {
      get("latest").hidden = true;
      if (unread.size) badges();
    }
  };
  get("latest").onclick = latest;
  function log(thread) {
    const items = selection.isNew ? [] : (data()?.messages || []).filter(m => !selection.id || m.topic === selection.id);
    const work = selection.id ? thread?.workers || [] : workers();
    const signature = JSON.stringify([language, Boolean(data()), data()?.target, quick(), selection, items, work]);
    if (lastFeed === signature) return;
    const initial = !lastFeed;
    lastFeed = signature;
    const atBottom = initial || feed.scrollHeight - feed.clientHeight - feed.scrollTop < 32;
    const position = feed.scrollTop;
    const content = node("div");
    content.className = "desk-flow";
    if (data() && !items.length) {
      const welcome = node("div");
      welcome.className = "desk-welcome";
      welcome.append(stone(), node("h3", !data().target ? tr("연결된 디스패처가 없습니다", "No active dispatcher") :
        selection.isNew ? tr("새 요청", "New request") :
        selection.id ? tr("이 일에 대해 이야기해 보세요", "Discuss this request") :
          tr("어떤 일을 맡길까요?", "What should we work on?")));
      welcome.append(node("p", !data().target ?
        tr("세션 탭에서 워커와 직접 대화할 수 있습니다. 디스패처가 연결되면 이 화면이 자동으로 갱신됩니다.", "Talk to workers in Sessions. This view refreshes when a dispatcher connects.") :
        selection.id ? tr("이 요청에 연결해 디스패처에게 보냅니다.", "The dispatcher will receive the request context.") :
        tr("진행 상황을 묻거나 새 일을 맡기세요. 답변은 여기로 돌아옵니다.", "Ask for an update or assign work. Replies come back here.")));
      if (!data().target) welcome.append(button(tr("세션 열기", "View sessions"), () => openView("sessions"), "desk-jump"));
      content.append(welcome);
    }
    // Show one live worker summary per request, after its last exchange. Never rewrite an older reply.
    const last = new Map(items.map(m => [m.topic, m.id]));
    const other = work.filter(w => !last.has(w.topic) && !selection.id);
    if (!selection.isNew && other.length) {
      const summary = node("details");
      const waiting = other.filter(w => w.state === "waiting-user").length;
      summary.className = "desk-summary";
      summary.open = feed.querySelector(".desk-summary")?.open ?? (!items.length && other.length <= 2 && Boolean(data()?.target));
      summary.append(node("summary", tr((items.length ? "다른 할 일 " : "현재 할 일 ") + other.length + "건", other.length + " tasks") +
        (waiting ? tr("  ·  내 응답 " + waiting, "  ·  Needs you " + waiting) : "")), workerList(other));
      content.append(summary);
    }
    let date = "";
    for (const message of items) {
      const day = new Date(message.time * 1000).toLocaleDateString(language, {month:"short",day:"numeric",weekday:"short"});
      if (day !== date) {
        const divider = node("div", day);
        divider.className = "desk-date";
        content.append(divider);
        date = day;
      }
      content.append(entry(message));
      if (message.id === last.get(message.topic)) {
        const assigned = topicBy(message.topic)?.workers;
        if (assigned?.length) content.append(workerList(assigned));
      }
    }
    if (!items.length && selection.id && work.length) content.append(workerList(work));
    feed.replaceChildren(content);
    if (atBottom) latest();
    else {
      feed.scrollTop = position;
      get("latest").hidden = false;
    }
  }
  function address(item) {
    return {target:data()?.target || null, topic:item.id, focus:item.focus};
  }
  function valid() {
    if (selection.focus?.task) {
      return topicBy(selection.id)?.workers.some(w => same(w.focus, selection.focus));
    }
    if (selection.id?.startsWith("s:") && current?.rejected && same(current.address, address(selection))) return false;
    return !selection.id || selection.id.startsWith("s:") || Boolean(topicBy(selection.id));
  }
  function update() {
    if (!open() || !current) return;
    const target = data()?.target;
    const stale = current.rejected || !valid() || !same(current.address, address(selection));
    const offline = lost || !target;
    const disabled = offline || stale || current.sending || pending;
    field.readOnly = Boolean(disabled);
    get("send").disabled = Boolean(disabled || !field.value.trim());
    get("send").textContent = current.sending ? words().saving : words().send + " ↑";
    get("move").hidden = !(stale && current.body && !offline && !current.sending);
    get("move").textContent = valid() ? tr("새 대상 확인 후 초안 옮기기", "Move draft to this recipient") :
      tr("작업 연결을 풀고 새 요청에 옮기기", "Move to a new request");
    const sent = current.sent && data()?.messages.find(m => m.id === current.sent);
    if (sent && !current.body && !current.error) {
      current.feedback = statusText(sent.stage);
      if (["answered","expired"].includes(sent.stage)) current.until = 0;
    }
    const notice = get("notice");
    notice.dataset.warn = String(Boolean(lost || stale || current.error));
    notice.textContent = lost ? tr("연결이 끊겼습니다. 초안은 자동으로 전송되지 않습니다.", "Disconnected. Drafts are never sent automatically.") :
      !data() || pending && !pending.choices ? words().loading :
      !target ? tr("현재 디스패처를 찾을 수 없습니다. 연결되면 다시 입력할 수 있어요.", "No active dispatcher. Check the assigned session.") :
      pending ? tr("연결할 할 일을 선택하세요.", "Choose a task to continue.") :
      stale && current.address.target && current.address.target.to !== target.to ?
        tr("디스패처 변경", "Dispatcher changed") + "  " + current.address.target.to.slice(-8) + " → " + target.to.slice(-8) :
      stale ? tr("담당자나 요청이 바뀌었습니다. 초안은 보관했습니다.", "The recipient or task changed. Your draft is safe.") :
      current.feedback || tr("Enter 전송   ·   Shift+Enter 줄바꿈   ·   권한은 내 응답에서 결정", "Enter to send   ·   Shift+Enter for a new line   ·   Permissions in Needs you");
    get("connection").dataset.online = String(!offline);
    get("connection").textContent = lost ? tr("연결 끊김", "Offline") : !data() ? words().loading :
      target ? tr("연결됨", "Connected") : tr("미연결", "Unavailable");
    get("connection").title = target?.to || "";
    get("recipient").textContent = tr("디스패처에게", "To dispatcher") + (selection.focus?.task ? "  ·  #" + selection.focus.task : "");
  }
  function render() {
    panel.hidden = !open();
    if (panel.hidden) return;
    panel.classList.toggle("is-quick", quick());
    get("close").hidden = get("expand").hidden = !quick();
    get("expand").disabled = Boolean(pending);
    get("menu").hidden = get("responses").hidden = quick();
    get("menu").setAttribute("aria-label", tr("요청 목록", "Request list"));
    get("hide").setAttribute("aria-label", words().close);
    get("close").setAttribute("aria-label", words().close);
    get("expand").setAttribute("aria-label", tr("디스패처 탭에서 열기", "Open dispatcher tab"));
    get("name").textContent = label();
    get("all").textContent = tr("전체 대화", "All conversations");
    get("by-request").textContent = tr("요청별로 보기", "By request");
    get("find").placeholder = tr("대화, 워커, 할 일 검색", "Search chats, workers, tasks");
    get("find").setAttribute("aria-label", get("find").placeholder);
    get("new").textContent = tr("＋ 새 요청 쓰기", "＋ New request");
    get("responses").textContent = tr("내 응답", "Needs you") + (responseCount ? "  " + responseCount : "");
    get("latest").textContent = tr("새 소식 ↓", "New activity ↓");
    const thread = topicBy(selection.id);
    const area = get("context");
    area.hidden = !(selection.id || selection.isNew || pending?.choices);
    area.replaceChildren();
    if (pending?.choices) {
      for (const worker of pending.choices) {
        area.append(button("#" + worker.task + " " + worker.title, () => select(worker.topic, worker.focus)));
      }
    } else if (selection.id || selection.isNew) {
      const w = thread?.workers.find(item => item.task === selection.focus?.task);
      const title = selection.isNew ? tr("새 요청", "New request") :
        w ? "#" + w.task + "  " + w.title + "  ·  " + w.name : thread?.title || drawer?.name || selection.id;
      area.append(node("strong", title));
      if (!drawer) {
        if (selection.focus?.task) area.append(button(tr("요청 전체", "Whole request"), () => select(selection.id)));
        else area.append(button(tr("전체 대화", "All conversations"), () => select(null)));
      }
    }
    observeReplies();
    if (!drawer) listTopics();
    const k = keyFor(selection);
    let draft = drafts.get(k);
    if (!draft || (!draft.body && !draft.sending && !same(draft.address, address(selection)))) {
      draft = {address:address(selection), body:""};
      drafts.set(k, draft);
    }
    if (current !== draft) {
      current = draft;
      field.value = draft.body;
      composing = false;
    }
    field.placeholder = selection.id ? tr("이 일에 관해 물어보거나 지시하세요…", "Ask about this work or give instructions…") :
      tr("디스패처에게 물어보거나 일을 맡기세요…", "Ask the dispatcher or assign work…");
    field.setAttribute("aria-label", field.placeholder);
    update();
    const options = get("prompts");
    options.replaceChildren();
    if (!field.readOnly) {
      const choices = selection.id ? [tr("이 일은 어디까지 됐어?", "How far along is this?"), tr("이 일 먼저 확인해줘", "Check this first")] :
        [tr("지금 어디까지 됐어?", "What’s the current progress?"), tr("내가 결정할 일만 알려줘", "What needs my decision?")];
      for (const prompt of choices) options.append(button(prompt, () => {
        if (!current.body || current.body === current.prompt) {
          current.prompt = prompt;
          field.value = prompt;
          change();
        }
        field.focus();
      }));
    }
    options.hidden = Boolean(draft.body && draft.body !== draft.prompt);
    log(thread);
    badges();
    if (awaitingFocus && !field.readOnly && !matchMedia("(pointer: coarse)").matches) {
      awaitingFocus = false;
      field.focus({preventScroll:true});
    }
  }
  function change() {
    current.body = field.value;
    current.feedback = "";
    current.error = false;
    get("prompts").hidden = Boolean(current.body && current.body !== current.prompt);
    update();
  }
  field.oninput = change;
  field.addEventListener("compositionstart", () => {composing = true;});
  field.addEventListener("compositionend", () => {composing = false;});
  field.onkeydown = event => {
    if (composing || event.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (!event.repeat && !get("send").disabled) get("form").requestSubmit();
    }
  };
  get("move").onclick = () => {
    if (!current || current.sending) return;
    const draft = current;
    if (!valid()) {
      if (drafts.get(keyFor({id:null, isNew:true}))?.body) {
        get("notice").textContent = tr("새 요청에 기존 초안이 있습니다. 먼저 확인해 주세요.", "There is already a draft for a new request.");
        return;
      }
      drafts.delete(keyFor(selection));
      select(null, null, true);
    }
    drafts.set(keyFor(selection), {address:address(selection), body:draft.body});
    awaitingFocus = true;
    render();
  };
  get("form").onsubmit = async event => {
    event.preventDefault();
    if (field.readOnly || get("send").disabled || composing || current.sending) return;
    const draft = current;
    const payload = {...draft.address, body:field.value.trim()};
    const signature = JSON.stringify(payload);
    if (signature !== draft.signature) {
      draft.signature = signature;
      draft.request = crypto.randomUUID();
    }
    draft.sending = true;
    update();
    try {
      const {ok, result} = await postWrite("/api/dispatcher", payload, draft.request);
      if (!ok) {
        draft.rejected = result.error === "targetChanged";
        draft.error = true;
        draft.feedback = words()[result.error] || words().saveFailed;
      } else {
        draft.body = "";
        draft.request = draft.signature = draft.prompt = null;
        draft.feedback = tr("저장됨 · 수신 대기", "Saved · awaiting receipt");
        draft.error = false;
        draft.sent = result.id;
        draft.until = Date.now() + 45000;
        if (open() && current === draft && !selection.id) {
          // A lost POST response may already have created this topic. Preserve any draft there.
          const key = keyFor({id:result.topic});
          if (!drafts.has(key)) drafts.set(key, draft);
          drafts.delete(keyFor(selection));
          selection = {id:result.topic, focus:null};
          draft.address = address(selection);
          if (!drawer) general = selection;
        }
      }
    } catch {
      draft.error = true;
      draft.feedback = tr("저장 여부 미확인 · 같은 글로 다시 시도하세요.", "Save not confirmed. Retry the same text.");
    } finally {
      draft.sending = false;
      if (current === draft && open()) {
        field.value = draft.body;
        awaitingFocus = true;
        lastFeed = null;
        render();
      }
      if (open()) {
        stopPolling();
        poll();
      }
    }
  };
  function bind(row) {
    const sid = row?.message?.to;
    const task = row?.binding?.task || (active === "tasks" && row?.stateEdit && Number(row.id));
    const context = personal && row && !row.managed && ["sessions","tasks","responses"].includes(active) && (sid || task)
      ? {sid, task, name:row.recipient || row.cells[keyColumn[active]]} : null;
    if (drawer && (!context || context.sid !== source?.sid || context.task !== source?.task)) close(false);
    source = context;
    quickButton.hidden = !source;
    quickButton.textContent = label() + "  ⌘ J";
    quickButton.title = label() + "  ·  ⌘ J / Ctrl J";
  }
  function resolveContext() {
    if (!pending) return;
    const ctx = pending;
    if (ctx.sid && ctx.sid === data()?.target?.to) {
      select(null);
      return;
    }
    const choices = workers().filter(w => ctx.task ? w.task === ctx.task : w.owner === ctx.sid && w.focus);
    if (choices.length > 1) {
      pending.choices = choices;
      render();
    } else if (choices.length === 1 && (!ctx.sid || choices[0].owner === ctx.sid)) {
      select(choices[0].topic, choices[0].focus);
    } else if (!ctx.task && ctx.sid) {
      select("s:" + ctx.sid, {owner:ctx.sid});
    } else {
      // A pinned task disappeared or moved. Never silently turn the text into a global request.
      select("missing:" + ctx.task);
    }
  }
  async function pull() {
    if (!drawer || pulling || document.hidden) return;
    const request = new AbortController();
    pulling = request;
    try {
      const res = await fetch("/api/dispatcher?since=" + (states.dispatcher.data?.revision || ""),
        {headers:apiHeaders(true), signal:request.signal, cache:"no-store"});
      if (!res.ok) throw new Error();
      const snapshot = res.status === 204 ? null : await res.json();
      if (pulling !== request) return;
      if (snapshot) {
        states.dispatcher.data = snapshot;
        responseCount = snapshot.responseCount ?? responseCount;
      }
      lost = false;
      if (pending) resolveContext();
      else render();
    } catch {
      if (pulling === request) offline();
    } finally {
      if (pulling === request) pulling = null;
    }
  }
  function toggle() {
    if (drawer) return close();
    if (!source) return openView("dispatcher");
    before = document.activeElement;
    pending = drawer = source;
    selection = {id:"loading"};
    lastFeed = null;
    render();
    pull();
  }
  function close(restore = true) {
    pulling?.abort();
    pulling = drawer = pending = null;
    panel.hidden = true;
    panel.classList.remove("is-quick");
    lastFeed = null;
    selection = general;
    if (restore) (before?.isConnected ? before : quickButton).focus({preventScroll:true});
  }
  function leave(view) {
    if (drawer) close(false);
    if (view === "dispatcher") awaitingFocus = true;
    showList(false);
    source = null;
    lastFeed = null;
  }
  function key(event) {
    if (event.key === "Escape" && open()) {
      if (event.target === get("find") && get("find").value) {
        get("find").value = "";
        listTopics();
        badges();
      } else if (panel.classList.contains("show-list")) showList(false);
      else if (drawer) close();
      else if (selection.id || selection.isNew) select(null);
      else field.blur();
    } else if (event.key.toLowerCase() === "j" && (event.metaKey || event.ctrlKey) && !event.altKey) {
      if (active === "dispatcher") field.focus();
      else if (!event.repeat) toggle();
    } else return false;
    event.preventDefault();
    return true;
  }
  get("find").oninput = () => {listTopics(); badges();};
  panel.addEventListener("keydown", event => {
    if (event.isComposing || event.keyCode === 229 || !get("list").contains(event.target)) return;
    const entries = [...get("topics").querySelectorAll("button")];
    if (event.key === "Enter" && event.target === get("find")) {
      event.preventDefault();
      entries[0]?.click();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const i = entries.indexOf(event.target) + (event.key === "ArrowDown" ? 1 : -1);
      (i < 0 ? get("find") : entries[i])?.focus();
    }
  });
  quickButton.onclick = toggle;
  get("all").onclick = () => select(null);
  get("new").onclick = () => select(null, null, true);
  get("responses").onclick = () => openView("responses");
  get("menu").onclick = () => showList(!panel.classList.contains("show-list"));
  get("hide").onclick = () => showList(false);
  get("close").onclick = () => close();
  get("expand").onclick = () => {
    general = selection;
    openView("dispatcher");
  };
  function offline() { lost = true; render(); }
  function online() { if (lost) { lost = false; render(); } }
  const catchingUp = () => open() && current?.until > Date.now();
  return {bind, render, leave, key, online, offline, quick, pull, catchingUp};
})();
