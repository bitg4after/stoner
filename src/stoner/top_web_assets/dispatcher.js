"use strict";

// One short command line, independent of the open worker. Only explicit actions
// attach a task or a quoted question. The browser never reconstructs a recipient from a URL.
const dispatcher = (() => {
  const get = id => document.getElementById("desk-" + id);
  const panel = document.getElementById("desk");
  const field = get("input"), feed = get("feed"), quickButton = get("quick");
  const direct = document.getElementById("task-direct");
  const inline = () => panel.parentElement.id === "detail";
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
  function reserveSpace() {
    document.documentElement.style.setProperty("--desk-space", (inline() ? 0 : panel.offsetHeight) + "px");
  }
  new ResizeObserver(reserveSpace).observe(panel);
  // One index per snapshot. A long conversation can contain many replies for one task.
  let indexedTopics, byTask = new Map();
  function assignments() {
    if (indexedTopics !== data()?.topics) {
      indexedTopics = data()?.topics;
      byTask = new Map(workers().map(w => [w.task, w]));
    }
    return byTask;
  }
  // The tasks that were handed out for a question, as the handoff recorded it. Another question of the same topic has its own.
  function followed(q) {
    const found = q.focus ? [] : (topicBy(q.topic)?.workers || []).filter(w => w.question === q.id).map(w => "#" + w.task);
    return found.length ? tr("이어진 할 일 ", "Task ") + found.slice(0, 3).join(", ") + (found.length > 3 ? " +" + (found.length - 3) : "") : "";
  }
  function worker(focus) {
    const w = focus?.task && assignments().get(focus.task);
    if (w && w.owner === focus.owner) return w;
  }
  const keyFor = item => item.quote ? "quote:" + item.quote.id : item.focus?.task ? "task:" + item.focus.task : item.id;
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const clock = ts => new Date(ts * 1000).toLocaleTimeString(language, {hour:"2-digit", minute:"2-digit"});
  const statesKo = {
    pending:"전달 대기", delivered:"전달됨", acknowledged:"확인함", answered:"회신 도착", expired:"기한 만료",
    submitted:"배정 · 수락 대기", accepted:"수락", working:"작업 중", review:"검토 중", idle:"멈춤",
    "waiting-user":"내 답 필요", "waiting-session":"세션 대기", "owner-ended":"세션 종료",
    completed:"완료", done:"완료", failed:"실패", declined:"거절", permission:"승인 필요", question:"질문 도착"
  };
  const statesEn = {
    pending:"Queued", delivered:"Delivered", acknowledged:"Seen", answered:"Answered", expired:"Expired",
    submitted:"Awaiting acceptance", accepted:"Accepted", working:"Working", review:"Review", idle:"Stopped",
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
  const activity = new Map();
  const taskActivity = id => activity.get(id) || {};
  function refreshRecipientMarks() {
    const id = String(source?.task);
    direct.classList.toggle("new-reply", dispatchInbox.workerUnread.has(states.tasks.data?.previews?.[id]?.id));
    quickButton.classList.toggle("new-reply", Boolean(activity.get(id)?.unread));
  }
  function refreshMarks() {
    if (!personal) return;
    activity.clear();
    for (const m of data()?.messages || []) {
      if (!m.focus?.task || m.unverified) continue;
      const id = String(m.focus.task);
      activity.set(id, {last:m, unread:activity.get(id)?.unread || (unread.has(m.id) ? m.id : null)});
    }
    for (const draft of drafts.values()) {
      if (!draft.address.focus?.task || !draft.body.trim()) continue;
      const id = String(draft.address.focus.task);
      activity.set(id, {...activity.get(id), draft:true});
    }
    refreshTaskSummaries();
    refreshRecipientMarks();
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
  const taskDepth = 10;
  let feedKey, earlier;
  // Only the open conversation can fetch an older page. Keep it separate from
  // the live snapshot so past answers never generate new arrival notifications.
  async function recall(task) {
    const page = {task, controller:new AbortController()};
    earlier = page;
    try {
      const {rows} = await dispatchHistory.read({task}, page.controller.signal);
      page.messages = rows.reverse().flatMap(({answers, ...q}) => [q, ...answers])
        .filter(m => m.focus?.task === task).sort((a, b) => a.time - b.time).slice(-taskDepth);
    } catch {
      page.failed = true;
    }
    if (earlier !== page) return;
    recent();
    if (field === document.activeElement) get("form").scrollIntoView({block:"nearest"});
  }
  function recent() {
    const messages = (data()?.messages || []).filter(m => {
      if (selection.focus?.task) return m.focus?.task === selection.focus.task;
      if (selection.focus?.owner) return m.focus?.owner === selection.focus.owner;
      return !selection.id || m.topic === selection.id;
    });
    const task = inline() && data()?.hasEarlier && valid() ? selection.focus?.task : null;
    if (earlier && earlier.task !== task) {
      earlier.controller.abort();
      earlier = null;
    }
    if (task && expanded() && !earlier && messages.length < taskDepth) recall(task);
    if (earlier?.messages?.length && messages.length < taskDepth) {
      const live = new Set(messages.map(m => m.id));
      messages.unshift(...earlier.messages.filter(m => !live.has(m.id)));
      messages.sort((a, b) => a.time - b.time);
    }
    const visible = messages.slice(inline() ? -taskDepth : -3);
    const loading = Boolean(earlier && !earlier.messages && !earlier.failed);
    feed.setAttribute("aria-busy", String(loading));
    const empty = visible.length ? "" : loading ? words().loading :
      earlier?.failed ? tr("이전 대화를 불러오지 못했습니다. 이 일 문답에서 다시 확인하세요.", "Could not load earlier messages. Try Task Q&A.") :
      selection.id ? tr("이 일에 관해 물어보세요.", "Ask about this task.") :
      tr("짧은 지시와 답변이 여기에 표시됩니다.", "Your recent messages will appear here.");
    const key = JSON.stringify([language, inline(), contextKey(), visible, empty]);
    if (feedKey === key) return refreshMarks();
    feedKey = key;
    const bottom = !feed.clientHeight || feed.scrollHeight - feed.clientHeight - feed.scrollTop < 24;
    const position = feed.scrollTop;
    const rows = visible.map(m => {
      const row = node("div");
      row.setAttribute("role", "listitem");
      row.dataset.id = m.id;
      row.dataset.mine = String(m.mine);
      const view = button("", () => dispatchHistory.open({id:m.id}));
      const who = m.mine ? tr("나", "You") : m.unverified ? tr("미검증", "Unverified") : label();
      const name = m.focus?.task ? who + " #" + m.focus.task : who;
      view.append(node("strong", name), node("span", m.text), node("time", clock(m.time)));
      view.title = tr("문답 열기", "Open Q&A");
      row.append(view);
      return row;
    });
    if (!rows.length) rows.push(node("small", empty));
    feed.replaceChildren(...rows);
    feed.scrollTop = bottom ? feed.scrollHeight : position;
    if (inline()) dispatchInbox.watch();
    refreshMarks();
  }
  function syncRecipient() {
    const on = expanded();
    direct.setAttribute("aria-pressed", String(!on));
    if (inline()) quickButton.setAttribute("aria-pressed", String(on));
    else quickButton.removeAttribute("aria-pressed");
  }
  function focus() {
    field.focus({preventScroll:true});
    if (inline()) get("form").scrollIntoView({block:"nearest"});
    return true;
  }
  function toggle(value, autoFocus = false) {
    if (!personal) return;
    const opening = value && !expanded();
    get("recent").hidden = !value;
    get("toggle").setAttribute("aria-expanded", String(value));
    document.body.classList.toggle("desk-open", value);
    syncRecipient();
    if (opening) {
      if (inline() && data()?.hasEarlier) recent();
      feed.scrollTop = feed.scrollHeight;
    }
    if (inline()) dispatchInbox.watch();
    if (autoFocus && value) focus();
  }
  function show() {
    if (inline()) setDetailInfo(false);
    else if (paneList() && listPane.covers()) closeDetail();  // it would open behind the pane
    toggle(true, true);
    topNav.save();
  }
  function close() {
    if (inline()) setDetailInfo(false);
    toggle(false);
    if (!quickButton.getClientRects().length) get("toggle").focus({preventScroll:true});
    else if (matchMedia("(pointer: coarse)").matches || !conversation.focus()) {
      (inline() ? direct : quickButton).focus({preventScroll:true});
    }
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
    // The archive can also open a question outside the expanded task.
    if (inline() && (!source?.task || q.focus?.task !== source.task)) selectRow(null);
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
    get("send").dataset.label = current.sending ? words().saving : tr("보내기", "Send");
    get("send").title = get("send").getAttribute("aria-label");
    get("move").hidden = !(stale && current.body && !offline && !current.sending);
    get("move").textContent = valid() ? tr("새 대상 확인 후 초안 옮기기", "Move draft to this recipient") :
      tr("작업 연결을 풀고 새 요청에 옮기기", "Move to a new request");
    const sent = current.sent && data()?.messages.find(m => m.id === current.sent);
    if (sent && !current.body && !current.error) {
      current.feedback = [statusText(sent.stage), sent.stage === "answered" && (followed(sent) || (sent.focus || workers().length >= 100 ? "" :  // the server names 100 tasks
        tr("이어진 할 일은 없음", "no task came of it")))].filter(Boolean).join(" · ");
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
      const unquote = inline() && selection.quote && selection.focus?.task;
      const cancel = button("×", () => {
        if (unquote) select(selection.id, selection.focus);
        else if (inline()) selectRow(null);
        else select(null);
        show();
      });
      cancel.setAttribute("aria-label", unquote ? tr("질문 인용 해제", "Remove quoted question") : tr("연결 해제", "Detach context"));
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
    field.placeholder = selection.id ? tr("이어서 묻기", "Follow up") :
      inline() ? tr("일반 질문 · 할 일 연결 없음", "General question · no task linked") : tr("짧은 지시나 질문", "Ask a question");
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
      if (inline()) {
        selectRow(null);
        show();
      } else {
        select(null);
        topNav.syncContext();
      }
    }
    drafts.set(keyFor(selection), {address:address(selection), body:draft.body});
    render();
    field.focus();
    saveDrafts();
  };
  get("form").onsubmit = async event => {
    event.preventDefault();
    if (field.readOnly || get("send").disabled || composing || current.sending || (inline() && !field.getClientRects().length)) return;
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
        draft.feedback = tr("보냄 · 아직 확인 안 됨", "Sent · not confirmed yet");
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
    // Keep the same dispatcher editor and request lifecycle. Move it only when
    // entering or leaving a task, never while polling or composing a message.
    const dock = taskList() && document.body.classList.contains("task-open") && Boolean(row);
    if (dock !== inline()) {
      if (dock) ui.detail.querySelector("#conversation").after(panel);
      else ui.results.before(panel);
      reserveSpace();
      recent();
    }
    const sid = row?.message?.to;
    const task = row?.binding?.task;
    source = row && sid && !row.managed && ["tasks","sessions","responses"].includes(active) ?
      {sid, task, epoch:row.binding?.epoch, handoff:row.message.replyTo} : null;
    direct.hidden = !dock || !source;
    quickButton.hidden = !source;
    refreshRecipientMarks();
    if (!direct.hidden) {
      const name = row.recipient || row.cells[3] || shortSessionId(sid);  // the head of the pane shows it
      direct.textContent = tr("맡은 세션", "Session");
      direct.title = tr(name + "에게 직접 보내기", "Message " + name + " directly");
      quickButton.replaceChildren(stone(), node("b", label()));
    } else quickButton.textContent = label();
    syncRecipient();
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
    if (inline() && !source) selectRow(null);
    openContext(source);
  }
  function askAbout(row) {
    openContext({sid: row.message.to, task: row.binding.task, epoch: row.binding.epoch, handoff: row.message.replyTo});
  }
  function openContext(context) {
    if (context) {
      pending = context;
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
    if (!w?.focus || w.owner !== ctx.sid || w.focus.epoch !== ctx.epoch || w.focus.handoff !== (ctx.handoff || null)) {
      return select("missing:" + ctx.task, {task:ctx.task, owner:ctx.sid});
    }
    // A quoted follow-up has its own draft. Resume it only for the exact
    // assignment, keeping any ordinary question for that task separate.
    const previous = inline() && (selection.id ? selection : [...contexts.values()].reverse().find(item =>
      item.focus?.task === ctx.task && drafts.get(keyFor(item))?.body.trim()));
    const quote = previous?.id === w.topic && same(previous.focus, w.focus) ? previous.quote : null;
    select(w.topic, w.focus, quote);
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
      const plans = JSON.stringify(data()?.goals);
      if (snapshot) states.dispatcher.data = snapshot;
      if (active === "sessions" && states.sessions.data && JSON.stringify(data()?.goals) !== plans) renderRows(states.sessions);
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
  direct.onclick = close;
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
  const unsent = () => [...drafts.values()].some(draft => draft.sending || draft.body.trim());
  return {bind, render, key, pull, catchingUp, follow, worker, followed, statusText, refreshMarks, expanded, contextKey, leave, resume, show,
    focus, taskActivity, ask, askAbout, unsent};
})();
