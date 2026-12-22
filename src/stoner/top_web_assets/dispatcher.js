"use strict";

// One short command line, independent of the open worker. Only explicit actions
// attach a task or a quoted question. The browser never reconstructs a recipient from a URL.
const dispatcher = (() => {
  const get = id => document.getElementById("desk-" + id);
  const panel = document.getElementById("desk");
  const field = get("input"), feed = get("feed"), quickButton = get("quick");
  const drafts = new Map(), contexts = new Map();
  const {unread, pinned, later} = dispatchInbox;
  const tr = (ko, en) => language === "ko" ? ko : en;
  const label = () => words().dispatcherRole;
  const data = () => states.dispatcher?.data;
  const topics = () => data()?.topics || [];
  const topicBy = id => topics().find(item => item.id === id);
  const workers = () => topics().flatMap(topic => topic.workers.map(worker => ({...worker, topic:topic.id})));
  const globalThread = () => ({id:null, focus:null});
  let selection = globalThread(), source, pulling, current, pending;
  let lost = false, composing = false, draftSaved = true;
  const expanded = () => !get("recent").hidden;
  new ResizeObserver(() => {
    document.documentElement.style.setProperty("--desk-space", panel.offsetHeight + "px");
  }).observe(panel);
  // One index per snapshot. A long conversation can contain many replies for one task.
  let indexedTopics, byTask = new Map();
  function assignments() {
    if (indexedTopics !== data()?.topics) {
      indexedTopics = data()?.topics;
      byTask = new Map(workers().map(w => [w.task, w]));
    }
    return byTask;
  }
  function worker(focus) {
    const w = focus?.task && assignments().get(focus.task);
    if (w && w.owner === focus.owner) return w;
  }
  const keyFor = item => item.quote ? "quote:" + item.quote.id : item.focus?.task ? "task:" + item.focus.task : item.id;
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const clock = ts => new Date(ts * 1000).toLocaleTimeString(language, {hour:"2-digit", minute:"2-digit"});
  const statesKo = {
    pending:"전달 대기", delivered:"전달됨", acknowledged:"수신 확인", answered:"회신 도착", expired:"기한 만료",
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
  function button(value, onClick) {
    const el = node("button", value);
    el.type = "button";
    el.onclick = onClick;
    return el;
  }
  function stone() {
    const svg = ui.stone.querySelector("svg").cloneNode(true);
    svg.classList.add("desk-avatar");
    return svg;
  }
  function refreshMarks() {
    if (!personal) return;
    const n = unread.size;
    get("inbox").hidden = get("first").hidden = !n;
    get("inbox").firstElementChild.textContent = n;
    get("inbox").setAttribute("aria-label", tr("미확인 답변 " + n + "건", n + " unread replies"));
    get("inbox").title = get("inbox").getAttribute("aria-label");
    get("first").textContent = tr("첫 미확인", "First unread");
    get("later").hidden = !later.size;
    get("later-count").textContent = later.size;
    for (const entry of feed.children) {
      entry.classList.toggle("unread", unread.has(entry.dataset.id));
    }
  }
  function recent() {
    const messages = (data()?.messages || []).filter(m => {
      if (selection.focus?.task) return m.focus?.task === selection.focus.task;
      if (selection.focus?.owner) return m.focus?.owner === selection.focus.owner;
      return !selection.id || m.topic === selection.id;
    });
    const rows = messages.slice(-3).map(m => {
      const row = node("div");
      row.setAttribute("role", "listitem");
      row.dataset.id = m.id;
      const view = button("", () => dispatchHistory.open({id:m.id}));
      const who = m.mine ? tr("나", "You") : m.unverified ? tr("미검증", "Unverified") : label();
      const name = m.focus?.task ? who + " #" + m.focus.task : who;
      view.append(node("strong", name), node("span", m.text), node("time", clock(m.time)));
      view.title = tr("문답 열기", "Open Q&A");
      row.append(view);
      return row;
    });
    if (!rows.length) rows.push(node("small", selection.id ? tr("이 일에 관한 첫 질문을 보내세요.", "Ask about this task.") :
      tr("짧은 지시와 답변이 여기에 표시됩니다.", "Your recent messages will appear here.")));
    feed.replaceChildren(...rows);
    refreshMarks();
  }
  function toggle(value, focus = false) {
    if (!personal) return;
    get("recent").hidden = !value;
    get("toggle").setAttribute("aria-expanded", String(value));
    document.body.classList.toggle("desk-open", value);
    if (focus && value) field.focus({preventScroll:true});
  }
  function show() {
    toggle(true, true);
    topNav.save();
  }
  function close() {
    toggle(false);
    if (!quickButton.getClientRects().length) get("toggle").focus({preventScroll:true});
    else if (matchMedia("(pointer: coarse)").matches || !conversation.focus()) quickButton.focus({preventScroll:true});
    topNav.save();
  }
  // Only use contexts that were explicitly selected in this browser. A pasted link
  // may reopen the bar, but cannot assign a message to an arbitrary recipient.
  const contextKey = () => selection.id ? keyFor(selection) : null;
  function leave() {
    toggle(false);
    if (pending || selection.id) select(null);
  }
  function resume(value, key) {
    toggle(value);
    if (!personal || !data()) return;
    selection = contexts.get(key) || globalThread();
    pending = null;
    saveDrafts();
  }
  function select(id, focus = null, quote = null) {
    selection = {id, focus, quote};
    pending = null;
    render();
    saveDrafts();
  }
  function follow(q) {
    select(q.topic, q.focus, q);
    show();
  }
  function address(item) {
    return {target:data()?.target || null, topic:item.id, focus:item.focus, ...(item.quote ? {quote:item.quote.id} : {})};
  }
  function saveDrafts() {
    if (!data()) return;
    // Back after a reload needs each selected route, without message text or credentials.
    if (selection.id) {
      contexts.delete(contextKey());
      contexts.set(contextKey(), selection);
    }
    const items = [];
    for (const [key, draft] of drafts) {
      if (!draft.body) continue;
      const {address, body, rejected} = draft;
      const request = draft.signature === JSON.stringify({...address, body:body.trim()}) ? draft.request : null;
      items.push({key, address, body, rejected, request});
    }
    const threads = [...contexts.values()].slice(-20).map(({id, focus, quote}) => ({
      id, focus, quote:quote && {id:quote.id, to:quote.to, assignedAt:quote.assignedAt}
    }));
    draftSaved = dispatchInbox.compose({items, threads});
  }
  function restore(saved) {
    if (!saved || !Array.isArray(saved.items)) return;
    for (const item of saved.items) {
      if (typeof item?.address?.target?.to !== "string" || typeof item.body !== "string" || !item.body || item.body.length > field.maxLength) continue;
      const {key, address, body, request, rejected} = item;
      const draft = {address, body, rejected:Boolean(rejected)};
      if (typeof request === "string") {
        draft.request = request;
        draft.signature = JSON.stringify({...address, body:body.trim()});
        draft.feedback = tr("저장 여부 미확인 · 같은 글로 다시 시도하세요.", "Save not confirmed. Retry the same text.");
        draft.error = true;
      }
      drafts.set(key, draft);
    }
    if (!Array.isArray(saved.threads)) return;
    for (const thread of saved.threads) {
      const {id, focus, quote} = thread || {};
      if (typeof id !== "string" || !/^[drts]:[\w-]{1,128}$/.test(id)) continue;
      if (focus && (typeof focus.owner !== "string" || (focus.task != null && !Number.isSafeInteger(focus.task)))) continue;
      const item = {id, focus:focus || null};
      if (typeof quote?.id === "string") {
        item.quote = data().messages.find(m => m.mine && m.id === quote.id) ||
          {id:quote.id, to:quote.to, assignedAt:quote.assignedAt, topic:id, focus, mine:true,
            text:tr("인용한 질문 보기", "View quoted question")};
      }
      contexts.set(keyFor(item), item);
    }
    if (!selection.id) selection = contexts.get(history.state?.context) || globalThread();
  }
  function valid() {
    if (selection.quote && (selection.quote.to !== data()?.target?.to ||
        selection.quote.assignedAt !== data()?.target?.assignedAt)) return false;
    if (selection.focus?.task) {
      return topicBy(selection.id)?.workers.some(w => same(w.focus, selection.focus));
    }
    if (selection.id?.startsWith("s:") && current?.rejected && same(current.address, address(selection))) return false;
    return !selection.id || selection.id.startsWith("s:") || Boolean(topicBy(selection.id)) || Boolean(selection.quote && selection.id.startsWith("d:"));
  }
  function update() {
    if (!current) return;
    const target = data()?.target;
    const stale = current.rejected || !valid() || !same(current.address, address(selection));
    const offline = lost || !target;
    const disabled = offline || stale || current.sending || pending;
    field.readOnly = Boolean(disabled);
    get("send").disabled = Boolean(disabled || !field.value.trim());
    get("send").setAttribute("aria-label", current.sending ? words().saving : tr("디스패처에게 보내기", "Send to dispatcher"));
    get("send").title = get("send").getAttribute("aria-label");
    get("move").hidden = !(stale && current.body && !offline && !current.sending);
    get("move").textContent = valid() ? tr("새 대상 확인 후 초안 옮기기", "Move draft to this recipient") :
      tr("작업 연결을 풀고 새 요청에 옮기기", "Move to a new request");
    const sent = current.sent && data()?.messages.find(m => m.id === current.sent);
    if (sent && !current.body && !current.error) {
      current.feedback = statusText(sent.stage);
      if (["answered","expired"].includes(sent.stage)) current.until = 0;
    }
    const notice = get("notice");
    const temporary = current.body && !draftSaved;
    notice.dataset.warn = String(Boolean(lost || stale || current.error || temporary));
    notice.textContent = lost ? tr("연결이 끊겼습니다. 초안은 자동으로 전송되지 않습니다.", "Disconnected. Drafts are never sent automatically.") :
      !data() || pending ? words().loading :
      !target ? tr("현재 디스패처를 찾을 수 없습니다. 연결되면 다시 입력할 수 있어요.", "No active dispatcher. Check the assigned session.") :
      stale && current.address.target && current.address.target.to !== target.to ?
        tr("디스패처 변경", "Dispatcher changed") + "  " + shortSessionId(current.address.target.to) + " → " + shortSessionId(target.to) :
      stale && !current.body ? tr("이전 배정에는 보낼 수 없습니다. 새 요청을 열어 주세요.", "This assignment is no longer available. Start a new request.") :
      stale ? tr("담당자나 요청이 바뀌었습니다. 초안은 보관했습니다.", "The recipient or task changed. Your draft is safe.") :
      temporary && !current.error ? tr("탭 저장소를 쓸 수 없어 새로고침하면 초안이 사라집니다.", "Tab storage is unavailable. Reloading will discard this draft.") :
      current.feedback || "";
    get("connection").dataset.online = String(!offline);
    get("connection").textContent = lost ? tr("연결 끊김", "Offline") : !data() ? words().loading :
      target ? tr("연결됨", "Connected") : tr("미연결", "Unavailable");
    get("connection").title = target?.to || "";
    field.setAttribute("aria-label", tr("디스패처에게", "To dispatcher") + (selection.focus?.task ? " · #" + selection.focus.task : ""));
  }
  function render() {
    if (!personal) return;
    panel.hidden = false;
    restore(dispatchInbox.observe(data()));
    if (!get("toggle").querySelector("svg")) get("toggle").prepend(stone());
    get("name").textContent = label();
    get("toggle").title = tr("최근 대화와 문답 기록", "Recent messages and Q&A");
    get("close").setAttribute("aria-label", words().close);
    get("feed").setAttribute("aria-label", tr("최근 대화", "Recent messages"));
    get("history").textContent = selection.focus?.task ? tr("이 일 문답", "Task Q&A") : tr("문답 기록", "Q&A history");
    const waiting = data()?.awaitingCount;
    get("pending").hidden = !waiting;
    get("pending").textContent = tr("답변 대기 ", "Awaiting ") + (waiting || 0);
    get("later-label").textContent = tr("나중에 보기", "Read later");
    const quote = get("quote");
    quote.hidden = !selection.id;
    if (!quote.hidden) {
      const w = worker(selection.focus);
      const topic = selection.focus?.task ? "#" + selection.focus.task + " · " + (w?.title || words().noOwner) :
        shortSessionId(selection.focus?.owner) || topicBy(selection.id)?.title || tr("이전 요청", "Earlier request");
      const ref = button("↳ " + (selection.quote?.text || topic), () => {
        if (selection.quote) dispatchHistory.open({id:selection.quote.id});
        else dispatchHistory.open({context:{...selection.focus, topic:selection.id}});
      });
      const cancel = button("×", () => {select(null); topNav.save(); field.focus();});
      cancel.setAttribute("aria-label", tr("연결 해제", "Detach context"));
      quote.replaceChildren(ref, cancel);
    }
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
    field.placeholder = selection.id ? tr("이어서 묻기", "Follow up") : tr("짧은 지시나 질문", "Ask a question");
    recent();
    update();
  }
  function change() {
    current.body = field.value;
    current.feedback = "";
    current.error = false;
    saveDrafts();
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
      if (drafts.get(null)?.body) {
        get("notice").textContent = tr("새 요청에 기존 초안이 있습니다. 먼저 확인해 주세요.", "There is already a draft for a new request.");
        return;
      }
      drafts.delete(keyFor(selection));
      select(null);
      topNav.syncContext();
    }
    drafts.set(keyFor(selection), {address:address(selection), body:draft.body});
    render();
    field.focus();
    saveDrafts();
  };
  get("form").onsubmit = async event => {
    event.preventDefault();
    if (field.readOnly || get("send").disabled || composing || current.sending) return;
    if (!valid() || current.rejected || !same(current.address, address(selection))) return update();
    const draft = current;
    const payload = {...draft.address, body:field.value.trim()};
    const signature = JSON.stringify(payload);
    if (signature !== draft.signature) {
      draft.signature = signature;
      draft.request = crypto.randomUUID();
    }
    draft.sending = true;
    saveDrafts();
    update();
    try {
      const {ok, result} = await postWrite("/api/dispatcher", payload, draft.request);
      if (!ok) {
        draft.rejected = result.error === "targetChanged";
        draft.error = true;
        draft.feedback = words()[result.error] || words().saveFailed;
      } else {
        draft.body = "";
        draft.request = draft.signature = null;
        draft.feedback = tr("저장됨 · 수신 대기", "Saved · awaiting receipt");
        draft.error = false;
        draft.sent = result.id;
        draft.until = Date.now() + 45000;
        if (current === draft && selection.quote) {
          drafts.delete(keyFor(selection));
          select(selection.focus ? selection.id : null, selection.focus);
          topNav.syncContext();
        }
      }
    } catch {
      draft.error = true;
      draft.feedback = tr("저장 여부 미확인 · 같은 글로 다시 시도하세요.", "Save not confirmed. Retry the same text.");
    } finally {
      draft.sending = false;
      saveDrafts();
      if (current === draft) {
        field.value = draft.body;
        update();
      }
      stopPolling();
      poll();
    }
  };
  function bind(row) {
    if (!personal) return;
    const sid = row?.message?.to;
    const task = row?.binding?.task;
    source = row && sid && !row.managed && ["tasks","sessions","responses"].includes(active) ?
      {sid, task, epoch:row.binding?.epoch, handoff:row.message.replyTo} : null;
    quickButton.hidden = !source;
    quickButton.textContent = label();
    quickButton.title = tr("이 일에 관해 디스패처에게 묻기", "Ask the dispatcher about this work") + " · ⌘ J / Ctrl J";
    const pin = get("pin");
    pin.hidden = active !== "tasks" || !row;
    if (pin.hidden) return;
    const id = "task:" + row.id, saved = pinned.has(id);
    pin.setAttribute("aria-pressed", String(saved));
    pin.textContent = saved ? tr("고정 해제", "Unpin") : tr("고정", "Pin");
    pin.onclick = () => {
      dispatchInbox.toggle(pinned, id);
      renderRows(states.tasks);
      bind(row);
      revealTask(row.id);
    };
  }
  function ask() {
    if (expanded() && field === document.activeElement) return close();
    if (source) {
      pending = source;
      if (data()) resolveContext();
      else update();
    }
    show();
  }
  function resolveContext() {
    const ctx = pending;
    if (!ctx.task) {
      if (ctx.sid === data().target?.to) select(null);
      else select("s:" + ctx.sid, {owner:ctx.sid});
      return;
    }
    const w = assignments().get(ctx.task);
    if (w?.focus && w.owner === ctx.sid && w.focus.epoch === ctx.epoch && w.focus.handoff === (ctx.handoff || null)) select(w.topic, w.focus);
    else select("missing:" + ctx.task, {task:ctx.task, owner:ctx.sid});
  }
  async function pull() {
    if (!personal || pulling || document.hidden) return;
    pulling = true;
    try {
      const res = await fetch("/api/dispatcher?since=" + (data()?.revision || ""),
        {headers:apiHeaders(true), cache:"no-store"});
      if (!res.ok) throw new Error();
      const snapshot = res.status === 204 ? null : await res.json();
      const first = !data();
      if (snapshot) states.dispatcher.data = snapshot;
      const changed = lost || snapshot;
      lost = false;
      if (pending) {
        resolveContext();
        topNav.syncContext();
      } else if (changed) render();
      if (first && data()) {
        if (active === "tasks" && pinned.size) {
          renderRows(states.tasks);
          bind(chosen(states.tasks));
        }
        topNav.ready();
      }
    } catch {
      lost = true;
      update();
    } finally {
      pulling = false;
    }
  }
  function key(event) {
    if (event.key === "Escape" && expanded()) close();
    else if (event.key.toLowerCase() === "j" && (event.metaKey || event.ctrlKey) && !event.altKey) {
      if (!event.repeat) ask();
    } else return false;
    event.preventDefault();
    return true;
  }
  quickButton.onclick = ask;
  field.onclick = () => {if (!expanded()) show();};
  get("toggle").onclick = () => expanded() ? close() : show();
  get("close").onclick = close;
  get("first").onclick = () => dispatchHistory.open({id:unread.values().next().value});
  get("pending").onclick = () => dispatchHistory.open({filter:"waiting"});
  get("inbox").onclick = () => dispatchHistory.open({filter:"unread"});
  get("later").onclick = () => dispatchHistory.open({filter:"later"});
  get("history").onclick = () => dispatchHistory.open({context:selection.focus || undefined});
  const catchingUp = () => current?.until > Date.now();
  return {bind, render, key, pull, catchingUp, follow, worker, statusText, refreshMarks, expanded, contextKey, leave, resume, show};
})();
