"use strict";

// One conversation, displayed either as the first tab or alongside the selected worker.
// Keep drafts local to (request, task), and pin the recipient before the first keystroke.
const dispatcher = (() => {
  const get = id => document.getElementById("desk-" + id);
  const panel = document.getElementById("desk");
  const field = get("input"), feed = get("feed"), quickButton = get("quick");
  const drafts = new Map();
  const {unread, pinned, later} = dispatchInbox;
  const tr = (ko, en) => language === "ko" ? ko : en;
  const label = () => words().dispatcherRole;
  const data = () => states.dispatcher?.data;
  const topics = () => data()?.topics || [];
  const topicBy = id => topics().find(item => item.id === id);
  const workers = () => topics().flatMap(topic => topic.workers.map(worker => ({...worker, topic:topic.id})));
  const globalThread = () => ({id:null, focus:null});
  let selection = globalThread(), general = selection, drawer, before, source, pulling;
  let current, lastFeed, pending, lost = false, composing = false, awaitingFocus = true;
  let draftSaved = true;
  const quick = () => Boolean(drawer);
  const open = () => personal && (quick() || active === "dispatcher");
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
  const keyFor = item => item.quote ? "quote:" + item.quote.id : item.focus?.task ? "task:" + item.focus.task : item.isNew ? "new" : item.id;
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
      if (selection.overview && w.owner) {
        const discussion = (data()?.messages || []).filter(m => m.focus?.task === w.task && m.focus.owner === w.owner);
        const recent = discussion.findLast(m => !m.mine && !m.unverified);
        const waiting = discussion.findLast(m => m.mine && !["answered","expired"].includes(m.stage));
        for (const m of [recent, waiting]) {
          if (!m) continue;
          const preview = button("", () => dispatchHistory.open({id:m.id}), "desk-progress");
          preview.dataset.pending = String(m.mine);
          preview.append(node("span", m.mine ? tr("답변 대기", "Waiting") : tr("최근 답변", "Last reply")), node("span", m.text));
          info.append(preview);
        }
      }
      if (w.focus && !selection.focus && !drawer) {
        const focus = button(tr("이 일로 대화", "Discuss this task"), () => select(w.topic || selection.id || topics().find(t => t.workers.includes(w))?.id, w.focus), "desk-focus");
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
  function select(id, focus = null, isNew = false, quote = null, overview = false) {
    selection = {id, focus, isNew, quote, overview};
    if (!drawer) general = selection;
    pending = null;
    lastFeed = null;
    showList(false);
    awaitingFocus = true;
    render();
    saveDrafts();
  }
  function follow(q) {
    if (active !== "dispatcher") openView("dispatcher");
    select(q.topic, q.focus, false, q);
  }
  function matchesSelection(m) {
    if (selection.isNew || selection.overview || (selection.id && m.topic !== selection.id)) return false;
    return !selection.focus || same(m.focus, selection.focus);
  }
  function showList(value) {
    const inList = get("list").contains(document.activeElement);
    panel.classList.toggle("show-list", value);
    get("menu").setAttribute("aria-expanded", String(value));
    if (value) (get("list").querySelector('[aria-current="true"]') || get("all")).focus();
    else if (inList && get("menu").getClientRects().length) get("menu").focus();
  }
  function refreshMarks() {
    if (!open()) return;
    if (!drawer) listTopics();
    badges();
  }
  function jump(id) {
    const article = feed.querySelector('[data-reply="' + CSS.escape(id) + '"]');
    if (!article) return;
    const body = article.querySelector("p");
    const top = article.getBoundingClientRect().top;
    const offset = body.getBoundingClientRect().top - top;
    feed.scrollTop += top - feed.getBoundingClientRect().top + Math.max(-12, offset - feed.clientHeight * .35);
    article.focus({preventScroll:true});
    get("latest").hidden = feed.scrollHeight - feed.clientHeight - feed.scrollTop < 32;
    dispatchInbox.watch();
  }
  function reveal(message) {
    select(message.topic, message.focus);
    jump(message.id);
  }
  function badges() {
    if (!open()) return;
    for (const article of feed.querySelectorAll("[data-unread]")) {
      if (!unread.has(article.dataset.reply)) article.removeAttribute("data-unread");
    }
    const n = feed.querySelectorAll("[data-unread]").length;
    get("first").hidden = !n;
    get("first").textContent = tr("첫 미확인 답변 · " + n, "First unread · " + n);
    dispatchInbox.watch();
    if (drawer) return;
    get("inbox").hidden = !unread.size;
    const menu = tr("요청 목록", "Request list");
    get("menu").setAttribute("aria-label", unread.size ? menu + tr(" · 미확인 답변 " + unread.size + "건", " · " + unread.size + " unread replies") : menu);
    get("later").hidden = !later.size;
    get("later-count").textContent = later.size;
    const byWorker = get("group").value === "worker";
    const count = new Map(), assigned = assignments();
    for (const m of data()?.messages || []) {
      if (!unread.has(m.id)) continue;
      const w = assigned.get(m.focus?.task);
      const key = byWorker && w && w.owner === m.focus.owner && w.topic === m.topic ? "task:" + m.focus.task : m.topic;
      count.set(key, (count.get(key) || 0) + 1);
    }
    for (const b of [get("inbox"), get("menu"), ...get("topics").querySelectorAll(".desk-topic")]) {
      b.querySelector(".desk-unread")?.remove();
      const n = b.dataset.topic ? count.get(b.dataset.task ? "task:" + b.dataset.task : b.dataset.topic) : unread.size;
      if (!n) continue;
      const badge = node("small", n);
      badge.className = "desk-unread";
      badge.setAttribute("aria-label", tr("미확인 답변 " + n + "건", n + " unread replies"));
      (b.querySelector(".desk-topic-title") || b).append(badge);
    }
  }
  function listTopics() {
    const box = get("topics");
    const previous = box.contains(document.activeElement) && document.activeElement.dataset.key;
    const term = get("find").value.trim().toLocaleLowerCase(language);
    const match = s => s?.toLocaleLowerCase(language).includes(term);
    const messages = data()?.messages || [];
    const byWorker = get("group").value === "worker";
    const entries = [];
    const group = new Map();
    for (const message of messages) {
      if (!group.has(message.topic)) group.set(message.topic, []);
      group.get(message.topic).push(message);
    }
    function add(topic, w, history) {
      const shared = byWorker && !w && topic.workers.length > 0;
      const task = shared ? null : w || topic.workers.find(w => w.state === "waiting-user") || topic.workers[0];
      if (term && !match(topic.title) && !history.some(m => match(m.text)) &&
          !(w ? [w] : topic.workers).some(t => match(t.title) || match(t.name) || match("#" + t.task))) return;
      const latest = history.at(-1);
      const key = w ? "task:" + w.task : topic.id;
      const fixed = pinned.has(key) || (!byWorker && topic.workers.some(w => pinned.has("task:" + w.task)));
      const b = button("", () => {
        if (!w || w.focus) select(topic.id, w?.focus);
        else if (fixed) select(topic.id, latest?.focus || {task:w.task, owner:w.owner});
        else if (history.length) dispatchHistory.open({context:w});
        else openView("tasks", String(w.task));
      }, "desk-topic");
      b.dataset.topic = topic.id;
      if (w) {
        b.dataset.task = w.task;
        b.dataset.owner = w.owner || "";
      }
      b.dataset.key = key;
      const current = topic.id === selection.id && (!byWorker || (w ? w.task === selection.focus?.task : !selection.focus));
      b.setAttribute("aria-current", String(current));
      const extra = !w && topic.workers.length > 1 ? "  +" + (topic.workers.length - 1) : "";
      const owner = task?.name && task.name !== task.title ? task.name + "  ·  " : "";
      const info = node("span", task ? owner + "#" + task.task + extra :
        shared ? tr("요청 전체", "Whole request") : tr("디스패처", "Dispatcher"));
      const waiting = history.filter(m => m.mine && !["answered","expired"].includes(m.stage)).length;
      const state = task ? shownWorker(task) : latest?.stage || (latest && "answered");
      const status = node("small", state ? statusText(state) : clock(topic.updated));
      status.dataset.wait = String(task?.state === "waiting-user");
      info.append(status);
      const title = node("span");
      title.className = "desk-topic-title";
      if (fixed) title.append(node("small", pinned.has(key) ? tr("고정", "Pinned") : tr("고정된 할 일", "Pinned task")));
      title.append(node("strong", w ? w.title : topic.title));
      b.append(title, info);
      if (latest) {
        const preview = node("span");
        preview.className = "desk-snippet";
        if (waiting) preview.append(node("b", tr("답변 대기 " + waiting, "Waiting " + waiting)));
        preview.append(node("span", (latest.mine ? tr("나 · ", "You · ") : "↳ ") + latest.text));
        b.append(preview);
      }
      const fresh = history.some(m => unread.has(m.id));
      const inactive = w && !w.focus && !waiting && !fresh;
      entries.push({button:b, worker:w, fixed, rank:inactive ? 3 : task?.state === "waiting-user" ? 0 : waiting || fresh ? 1 : 2});
    }
    for (const topic of topics()) {
      const history = group.get(topic.id) || [];
      if (!byWorker || !topic.workers.length) {
        add(topic, null, history);
        continue;
      }
      // A reply about the whole request must remain reachable without crediting it to any one worker.
      const common = history.filter(m => !topic.workers.some(w => m.focus?.task === w.task && m.focus.owner === w.owner));
      if (pinned.has(topic.id) || common.some(m => unread.has(m.id) || (term && match(m.text)) || (m.mine && !["answered","expired"].includes(m.stage))) ||
          (selection.id === topic.id && !selection.focus)) add(topic, null, common);
      for (const w of topic.workers) {
        add(topic, w, history.filter(m => m.focus?.task === w.task && m.focus.owner === w.owner));
      }
    }
    // Keep assignments distinct even when one session handles more than one request.
    if (byWorker) entries.sort((a,b) => a.rank - b.rank);
    const groups = new Map(), closed = [], children = [];
    for (const entry of entries) {
      if (entry.fixed) {
        children.push(entry.button);
        continue;
      }
      if (!term && entry.rank === 3) {
        closed.push(entry.button);
        continue;
      }
      const key = entry.worker?.owner || entry.button;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(entry);
    }
    for (const group of groups.values()) {
      if (group.length === 1) children.push(group[0].button);
      else {
        const w = group[0].worker;
        const block = node("section");
        block.className = "desk-worker-group";
        const browse = button((w.name || w.owner) + tr(" · 문답 보기", " · View Q&A"),
          () => dispatchHistory.open({context:{owner:w.owner, name:w.name}}), "desk-ref");
        block.append(browse, ...group.map(e => e.button));
        children.push(block);
      }
    }
    if (closed.length) {
      const fold = node("details");
      fold.open = box.querySelector("details")?.open || closed.some(b => b.getAttribute("aria-current") === "true");
      fold.append(node("summary", tr("종료 및 미배정 ", "Closed and unassigned ") + closed.length), ...closed);
      children.push(fold);
    }
    box.replaceChildren(...children);
    if (!term && data() && !entries.length) box.append(node("p", tr("새 요청을 보내면 여기에 대화가 표시됩니다.", "Send a new request to start a conversation.")));
    if (term && !entries.length) box.append(node("p", tr("최근 결과가 없습니다.", "No recent matches.")));
    if (term) box.append(button(tr("과거 문답도 검색", "Search older Q&A"), () => dispatchHistory.open({query:get("find").value}), "desk-ref"));
    if (previous) entries.find(e => e.button.dataset.key === previous)?.button.focus({preventScroll:true});
    get("all").setAttribute("aria-current", String(!selection.id && !selection.isNew && !selection.overview));
    get("overview").setAttribute("aria-current", String(Boolean(selection.overview)));
  }
  function entry(m, question) {
    const article = node("article");
    article.dataset.mine = String(m.mine);
    const head = node("div");
    if (!m.mine) {
      article.dataset.reply = m.id;
      article.tabIndex = -1;
      if (unread.has(m.id)) article.dataset.unread = "";
      head.append(stone());
    }
    const former = data()?.target && m.to !== data().target.to;
    const author = m.mine ? tr("나", "You") : former ? tr("이전 디스패처", "Previous dispatcher") : label();
    head.append(node("strong", author));
    if (former) head.append(node("span", shortSessionId(m.to)));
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
        select(m.topic, m.focus);
        if (current.body || field.readOnly) return;
        field.value = m.text;
        change();
        field.focus({preventScroll:true});
      }, "desk-ref");
      head.append(retry);
    }
    if (m.unverified) head.append(node("span", tr("발신 세션 미검증", "Unverified sender")));
    if (m.focus?.task) {
      const name = worker(m.focus)?.name;
      head.append(button((name ? name + " · " : "") + "#" + m.focus.task, () => select(m.topic, m.focus), "desk-ref"));
    }
    article.append(head);
    const prior = m.mine ? m.quote : m.parent;
    if (prior) {
      const ref = button("↳ " + (question?.text || tr("이전 질문 보기", "View original question")),
        () => dispatchHistory.open({id:prior}), "desk-parent");
      ref.title = question?.text || ref.textContent;
      article.append(ref);
    }
    article.append(node("p", m.text));
    if (!m.mine && question) {
      const actions = node("div");
      actions.className = "desk-answer-actions";
      actions.append(button(tr("이어서 묻기", "Follow up"), () => follow(question), "desk-ref"));
      if (!m.unverified) actions.append(dispatchHistory.noteButton(question, m));
      actions.append(dispatchHistory.laterButton(m.id));
      article.append(actions);
    } else if (m.mine && (m.moreAnswers || !["answered","expired"].includes(m.stage))) {
      head.append(button(tr("문답 보기", "Open Q&A"), () => dispatchHistory.open({id:m.id}), "desk-ref"));
    }
    return article;
  }
  function latest() {
    feed.scrollTop = feed.scrollHeight;
    get("latest").hidden = true;
  }
  feed.onscroll = () => {
    if (feed.scrollHeight - feed.scrollTop < feed.clientHeight + 32) get("latest").hidden = true;
  };
  get("first").onclick = () => jump(feed.querySelector("[data-unread]")?.dataset.reply);
  get("latest").onclick = latest;
  function log(thread) {
    const all = data()?.messages || [];
    const questions = new Map(all.filter(m => m.mine).map(m => [m.id,m]));
    let items = all.filter(matchesSelection);
    if (selection.quote?.time && !questions.has(selection.quote.id)) {
      const {answers, ...q} = selection.quote;
      questions.set(q.id, q);
      items = [q, ...(answers || []), ...items];
    }
    const work = selection.id ? (thread?.workers || []).filter(w => !selection.focus || w.task === selection.focus.task) : workers();
    const signature = JSON.stringify([language, Boolean(data()), data()?.target, quick(), selection,
      selection.overview ? all : items, work]);
    if (lastFeed === signature) return;
    const initial = !lastFeed;
    lastFeed = signature;
    const atBottom = initial || feed.scrollHeight - feed.clientHeight - feed.scrollTop < 32;
    const position = feed.scrollTop;
    const content = node("div");
    content.className = "desk-flow";
    if (selection.overview) {
      const live = work.filter(w => w.focus);
      const finished = work.filter(w => !w.focus);
      const title = node("h3", tr("워커 현황", "Worker overview"));
      const heading = node("div");
      heading.className = "desk-overview-title";
      heading.append(title, node("span", tr("진행 중인 할 일 " + live.length + "건", live.length + " open tasks")));
      content.append(heading);
      if (live.length) content.append(workerList(live));
      else content.append(node("p", tr("현재 진행 중인 할 일이 없습니다.", "No active tasks.")));
      if (finished.length) {
        const fold = node("details");
        fold.className = "desk-summary";
        fold.open = feed.querySelector(".desk-summary")?.open || false;
        fold.append(node("summary", tr("종료 및 미배정 ", "Closed and unassigned ") + finished.length), workerList(finished));
        content.append(fold);
      }
    } else if (data() && !items.length) {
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
    if (!selection.isNew && !selection.overview && other.length) {
      const summary = node("details");
      const waiting = other.filter(w => w.state === "waiting-user").length;
      summary.className = "desk-summary";
      summary.open = feed.querySelector(".desk-summary")?.open ?? (!items.length && other.length <= 2 && Boolean(data()?.target));
      summary.append(node("summary", tr((items.length ? "다른 할 일 " : "현재 할 일 ") + other.length + "건", other.length + " tasks") +
        (waiting ? tr("  ·  내 응답 " + waiting, "  ·  Needs you " + waiting) : "")), workerList(other));
      content.append(summary);
    }
    const dayFormat = new Intl.DateTimeFormat(language, {month:"short", day:"numeric", weekday:"short"});
    let date = "";
    for (const message of items) {
      const day = dayFormat.format(message.time * 1000);
      if (day !== date) {
        const divider = node("div", day);
        divider.className = "desk-date";
        content.append(divider);
        date = day;
      }
      content.append(entry(message, questions.get(message.mine ? message.quote : message.parent)));
      if (message.id === last.get(message.topic)) {
        const assigned = selection.focus ? work : topicBy(message.topic)?.workers;
        if (assigned?.length) content.append(workerList(assigned));
      }
    }
    if (!items.length && selection.id && work.length) content.append(workerList(work));
    feed.replaceChildren(content);
    if (selection.overview) feed.scrollTop = initial ? 0 : position;
    else if (atBottom) latest();
    else {
      feed.scrollTop = position;
      get("latest").hidden = false;
    }
  }
  function address(item) {
    return {target:data()?.target || null, topic:item.id, focus:item.focus, ...(item.quote ? {quote:item.quote.id} : {})};
  }
  function saveDrafts() {
    if (!data()) return;
    // Save only user-entered text and routing fields. Never copy chat history, credentials or search text.
    const {id, focus, isNew, quote, overview} = general;
    const items = [];
    for (const [key, draft] of drafts) {
      if (!draft.body) continue;
      const {address, body, rejected} = draft;
      const request = draft.signature === JSON.stringify({...address, body:body.trim()}) ? draft.request : null;
      items.push({key, address, body, rejected, request});
    }
    draftSaved = dispatchInbox.compose({group:get("group").value, items, thread:{id, focus, isNew, overview,
      quote:quote && {id:quote.id, to:quote.to, assignedAt:quote.assignedAt}}});
  }
  function restore(saved) {
    if (!saved || !Array.isArray(saved.items)) return;
    if (saved.group === "request") get("group").value = saved.group;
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
    if (general.id || general.isNew || general.overview || !saved.thread) return;
    const {id, focus, isNew, overview, quote} = saved.thread;
    if (id !== null && (typeof id !== "string" || !/^[drts]:[\w-]{1,128}$/.test(id))) return;
    if (focus && (typeof focus.owner !== "string" || (focus.task != null && !Number.isSafeInteger(focus.task)))) return;
    general = {id, focus:focus || null, isNew:Boolean(isNew), overview:Boolean(overview)};
    if (typeof quote?.id === "string") {
      general.quote = data().messages.find(m => m.mine && m.id === quote.id) ||
        {id:quote.id, to:quote.to, assignedAt:quote.assignedAt, topic:id, focus, mine:true,
          text:tr("인용한 질문 보기", "View quoted question")};
    }
    if (!drawer) selection = general;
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
    const temporary = current.body && !draftSaved;
    notice.dataset.warn = String(Boolean(lost || stale || current.error || temporary));
    notice.textContent = lost ? tr("연결이 끊겼습니다. 초안은 자동으로 전송되지 않습니다.", "Disconnected. Drafts are never sent automatically.") :
      !data() || pending && !pending.choices ? words().loading :
      !target ? tr("현재 디스패처를 찾을 수 없습니다. 연결되면 다시 입력할 수 있어요.", "No active dispatcher. Check the assigned session.") :
      pending ? tr("연결할 할 일을 선택하세요.", "Choose a task to continue.") :
      stale && current.address.target && current.address.target.to !== target.to ?
        tr("디스패처 변경", "Dispatcher changed") + "  " + shortSessionId(current.address.target.to) + " → " + shortSessionId(target.to) :
      stale && !current.body ? tr("이전 배정에는 보낼 수 없습니다. 새 요청을 열어 주세요.", "This assignment is no longer available. Start a new request.") :
      stale ? tr("담당자나 요청이 바뀌었습니다. 초안은 보관했습니다.", "The recipient or task changed. Your draft is safe.") :
      temporary && !current.error ? tr("탭 저장소를 쓸 수 없어 새로고침하면 초안이 사라집니다.", "Tab storage is unavailable. Reloading will discard this draft.") :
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
    restore(dispatchInbox.observe(data()));
    panel.classList.toggle("is-quick", quick());
    get("close").hidden = get("expand").hidden = !quick();
    get("expand").disabled = Boolean(pending);
    get("menu").hidden = get("responses").hidden = quick();
    get("hide").setAttribute("aria-label", words().close);
    get("close").setAttribute("aria-label", words().close);
    get("expand").setAttribute("aria-label", tr("디스패처 탭에서 열기", "Open dispatcher tab"));
    get("name").textContent = label();
    get("nav").setAttribute("aria-label", label());
    get("all-label").textContent = tr("전체 대화", "All conversations");
    get("overview-label").textContent = tr("진행 현황", "Overview");
    get("inbox-label").textContent = tr("미확인 답변", "Unread replies");
    get("later-label").textContent = tr("나중에 보기", "Read later");
    const live = workers().filter(w => w.focus).length;
    get("open-count").hidden = !live;
    get("open-count").textContent = live;
    get("open-count").title = tr("진행 중인 할 일 " + live + "건", live + " open tasks");
    get("history").textContent = tr("문답 기록", "Q&A history");
    const waiting = data()?.awaitingCount;
    get("pending").hidden = !waiting;
    get("pending-label").textContent = tr("답변 대기", "Awaiting reply");
    get("wait-count").textContent = waiting || 0;
    get("group").title = tr("대화 목록 묶기", "Group conversations");
    get("group").setAttribute("aria-label", get("group").title);
    get("by-worker").textContent = tr("워커별", "By worker");
    get("by-request").textContent = tr("요청별", "By request");
    get("find").placeholder = tr("대화 검색", "Search chats");
    get("find").setAttribute("aria-label", tr("대화, 워커, 할 일 검색", "Search chats, workers, tasks"));
    get("new").textContent = tr("＋ 새 요청 쓰기", "＋ New request");
    get("responses").textContent = tr("내 응답", "Needs you") + (responseCount ? "  " + responseCount : "");
    get("latest").textContent = tr("최신으로 ↓", "Latest ↓");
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
        if (thread) {
          const key = keyFor({id:selection.id, focus:selection.focus});
          const pin = button(pinned.has(key) ? tr("고정 해제", "Unpin") : tr("고정", "Pin"), () => {
            dispatchInbox.toggle(pinned, key);
            render();
            get("pin")?.focus({preventScroll:true});
          });
          pin.id = "desk-pin";
          pin.setAttribute("aria-pressed", String(pinned.has(key)));
          area.append(pin);
        }
        if (selection.focus?.task) area.append(button(tr("요청 전체", "Whole request"), () => select(selection.id)));
        else area.append(button(tr("전체 대화", "All conversations"), () => select(null)));
      }
    }
    if (!drawer) listTopics();
    const quote = get("quote");
    quote.hidden = !selection.quote;
    if (selection.quote) {
      const ref = button("↳ " + selection.quote.text, () => dispatchHistory.open({id:selection.quote.id}));
      ref.title = selection.quote.text;
      const cancel = button("×", () => select(selection.id, selection.focus));
      cancel.setAttribute("aria-label", tr("질문 인용 닫기", "Close question quote"));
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
        draft.request = draft.signature = draft.prompt = null;
        draft.feedback = tr("저장됨 · 수신 대기", "Saved · awaiting receipt");
        draft.error = false;
        draft.sent = result.id;
        draft.until = Date.now() + 45000;
        if (open() && current === draft && selection.quote) {
          drafts.delete(keyFor(selection));
          select(selection.id, selection.focus);
          if (!current.body) {
            current.feedback = draft.feedback;
            current.sent = draft.sent;
            current.until = draft.until;
            update();
          }
        } else if (open() && current === draft && !selection.id) {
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
      saveDrafts();
      // The same textarea is reused when returning from Tasks, even if the POST finished there.
      if (current === draft) field.value = draft.body;
      if (current === draft && open()) {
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
    quickButton.replaceChildren(label(), node("span", "  ⌘ J"));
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
    } else if (choices.length === 1 && choices[0].focus && (!ctx.sid || choices[0].owner === ctx.sid)) {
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
    if (event.isComposing || event.keyCode === 229 || event.target === get("group") || !get("list").contains(event.target)) return;
    const entries = [...get("topics").querySelectorAll("button")].filter(el => el.getClientRects().length);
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
  get("overview").onclick = () => select(null, null, false, null, true);
  get("pending").onclick = () => dispatchHistory.open({filter:"waiting"});
  get("inbox").onclick = () => dispatchHistory.open({filter:"unread"});
  get("later").onclick = () => dispatchHistory.open({filter:"later"});
  get("group").onchange = () => {listTopics(); badges(); saveDrafts();};
  get("history").onclick = () => {
    const topic = topicBy(selection.id);
    const context = topic ? {...selection.focus, topic:topic.id} : selection.focus;
    dispatchHistory.open({context});
  };
  get("new").onclick = () => select(null, null, true);
  get("responses").onclick = () => openView("responses");
  get("menu").onclick = () => showList(!panel.classList.contains("show-list"));
  get("hide").onclick = () => showList(false);
  get("close").onclick = () => close();
  get("expand").onclick = () => {
    general = selection;
    saveDrafts();
    openView("dispatcher");
  };
  function offline() { lost = true; render(); }
  function online() { if (lost) { lost = false; render(); } }
  const catchingUp = () => open() && current?.until > Date.now();
  return {bind, render, leave, key, online, offline, quick, pull, catchingUp, follow, worker, statusText, refreshMarks, reveal};
})();
