"use strict";

// One editor for the selected task, session, response or quoted message. Drafts never leave this tab, which keeps them over a reload.
const conversation = (() => {
  const labels = {
    ko: {
      input: "직접 입력", continue: "이 대화에 이어서 입력", submitted: "Codex 입력 대기열에 추가됨", relay: "작업에 전달",
      claudeInput: "Claude에 입력됨", privateInput: "민감한 값이 포함돼 직접 입력할 수 없음",
      unavailableInput: "직접 입력을 시작하지 못함. ‘작업에 전달’ 선택 가능", changedInput: "대화 대상이 바뀜. 작업과 초안 확인 필요",
      steps: n => "도구 사용 " + n + "건", shared: "여러 작업이 같은 세션을 사용 중. 터미널 대화에 다른 작업이 포함될 수 있음",
      replyLabel: name => name + "에게 답변", replyHint: "이 질문에 대한 답변을 입력하세요", chatHint: "세션에 보낼 메시지를 입력하세요", aside: "질문과 별개로 할 말", notAnswer: "위 질문의 답으로 가지 않습니다.", sentBeside: "말을 보냈습니다. 위 질문은 아직 답을 기다립니다.", keptQuiet: "기록만 했습니다. 일이 끝난 세션이라 깨우지 않았습니다.",
      closedQuestion: "요청이 닫히거나 교체됐습니다.", changes: n => "요청 이후 최근 활동 " + n + "건",
      checkDelivery: "전달 여부를 알 수 없습니다. 다시 보내기 전에 세션을 확인하세요.",
      answer: "질문에 글로 답장", choiceApart: "여기 쓴 글은 메시지로 갑니다. 답은 위 보기에서 고르세요.", choiceOnly: "위 보기에서 답을 골라 주세요.", start: "새 요청", plan: "계획부터 검토", steer: "현재 작업에 보완", queue: "지금 일 다음에 하기", queued: "지금 일이 끝나면 시작",
      denied: "거부 전송", started: "시작됨", steered: "보완 전달", held: "보류", decided: "결정 전달", resolved: "요청 해소", declined: "거부", scoped: "범위 내 허용",
      completed: "명령 완료", failed: "명령 실패", turnDone: "작업 완료", turnStopped: "작업 중단",
      unverified: "발신 세션 미검증", replyStage: "응답", waiting: "Codex 응답 대기", historyLive: "임시 대화 · 서버를 종료하면 사라집니다.",
      revoke: "허용 철회", cancel: "예약 취소", scope: (cmd, n, end) => `${cmd} · ${n}회 남음 · ${end}까지`,
      turnChanged: "진행 중인 작업이 바뀌었습니다. 초안을 옮길지 확인하세요.", turnMove: "지금 작업으로 초안 옮기기",
      disconnected: "Codex 연결 종료 · 전송할 수 없습니다.", queueHint: "지금 작업이 성공하면 이어서 시작합니다.",
      write: "바로 답장을 입력하세요", to: "받는 세션", message: "메시지", reply: "답장", send: "보내기",
      note: "다음 활동 때 메모", leave: "메모 남기기", shortcuts: "Enter 전송 · Shift+Enter 줄바꿈 · Esc 닫기",
      owner: "맡은 세션", noteHint: "세션을 깨우지 않고 다음 활동 때 전달합니다.", blocked: "메시지는 허락이나 거부가 되지 않습니다. 확인창에 따로 답하세요.",
      changed: "담당자나 질문이 바뀌었습니다. 이전 초안을 보관했습니다.", move: "새 대상에 초안 옮기기", tooLong: (now, most) => `지금 ${now}자입니다. ${most}자까지 보낼 수 있습니다.`,
      taskEnded: "종료된 할 일입니다. 새 요청은 세션에서 보낼 수 있습니다.", saved: "보냄 · 아직 확인 안 됨",
      history: "최근 대화 · 공개 제목, 이 탭에서 보낸 글과 Top에 온 회신", me: "나", quote: "인용 답장", unquote: "인용 해제",
      pending: "전달 대기", delivered: "전달됨", acknowledged: "확인함", answered: "회신 도착",
      expired: "전달 기한 만료", activity: "세션 소식", handoff: "작업 배정", other: "제목 없음",
      choose: "전송 방식을 선택하세요", retry: "저장 여부 미확인 · 같은 내용으로 재시도할 수 있습니다.",
      add: "기존 초안 아래에 보기 추가", more: n => `열린 요청 ${n}건 · 내 응답에서 모두 보기`,
      all: "전체 대화", top: "Top", terminal: "터미널", mail: "Stoner", tool: "도구", recent: "최근 대화", latest: "새 메시지 ↓",
      noHistory: "아직 이곳에 표시할 대화가 없습니다.", noLog: "표시할 터미널 대화가 없습니다.",
      preview: "세션 화면", question: "질문", protected: "이 대화의 내용은 원래 세션에서 확인하세요."
    },
    en: {
      input: "Direct input", continue: "Continue this conversation", submitted: "Queued in Codex", relay: "Send via Stoner",
      claudeInput: "Submitted to Claude", privateInput: "Direct input cannot include sensitive values.",
      unavailableInput: "Could not start direct input. You can choose Send via Stoner.", changedInput: "The target changed. Check the task and draft.",
      steps: n => n + (n === 1 ? " tool call" : " tool calls"), shared: "This session has several tasks. Terminal messages may include other work.",
      replyLabel: name => "Answer " + name, replyHint: "Type your answer to this question", chatHint: "Write a message to this session", aside: "Something else to tell it", notAnswer: "This does not answer the question above.", sentBeside: "Sent. The question above still waits for an answer.", keptQuiet: "Saved only. This session has finished its work, so it was not woken.",
      closedQuestion: "The request was closed or replaced.", changes: n => "Recent activity since this request (" + n + ")",
      checkDelivery: "Delivery is uncertain. Check the session before sending again.",
      answer: "Type an answer", choiceApart: "Text here goes as a message. Pick the answer above.", choiceOnly: "Choose an answer above.", start: "New request", plan: "Plan first", steer: "Add to the current work", queue: "Do after the current work", queued: "Starts after the current work",
      denied: "Denial sent", started: "Started", steered: "Added", held: "Held", decided: "Decision sent", resolved: "Request resolved", declined: "Declined", scoped: "In scope",
      completed: "Command completed", failed: "Command failed", turnDone: "Work completed", turnStopped: "Work stopped",
      unverified: "Unverified sender", replyStage: "Response", waiting: "Waiting for Codex", historyLive: "Temporary conversation · cleared when the server exits",
      revoke: "Revoke", cancel: "Cancel queued request", scope: (cmd, n, end) => `${cmd} · ${n} left until ${end}`,
      turnChanged: "The current work has changed. Review the draft before moving it.", turnMove: "Move draft to the current work",
      disconnected: "Codex disconnected. Sending is disabled.", queueHint: "Starts when the current work succeeds.",
      write: "Type a reply", to: "Recipient", message: "Message", reply: "Reply", send: "Send",
      note: "Note for later", leave: "Leave note", shortcuts: "Enter send · Shift+Enter new line · Esc close",
      owner: "Session", noteHint: "Available at the session’s next activity without waking it.", blocked: "Messages cannot grant permission. Use the controls above.",
      changed: "The assignment or question changed. Your draft is safe.", move: "Move draft to new target", tooLong: (now, most) => `${now} characters. At most ${most} can be sent.`,
      taskEnded: "This task has ended. Open the session for a new request.", saved: "Sent · not confirmed yet",
      history: "Recent conversation · public subjects, messages sent here and local replies", me: "Me", quote: "Quote", unquote: "Clear quote",
      pending: "Queued", delivered: "Delivered", acknowledged: "Seen", answered: "Reply received",
      expired: "Expired", activity: "Session update", handoff: "Assignment", other: "No subject",
      choose: "Delivery mode", retry: "Save not confirmed. Retry with the same content.",
      add: "Append to existing draft", more: n => `${n} open requests · View all responses`,
      all: "All messages", top: "Top", terminal: "Terminal", mail: "Stoner", tool: "Tool", recent: "Recent conversation", latest: "New messages ↓",
      noHistory: "No messages to show yet.", noLog: "No terminal conversation available.",
      preview: "Session screen", question: "Question", protected: "Read the full message in the original session."
    }
  };
  const get = id => document.getElementById(id);
  const box = get("conversation"), requests = get("reply-requests"), preview = get("reply-preview");
  const form = get("reply-compose"), field = get("reply-body"), mode = get("reply-mode"), submit = get("reply-send");
  const destination = get("reply-target"), quote = get("reply-quote"), history = get("reply-history");
  const info = get("reply-status"), move = get("reply-move"), hint = get("reply-help");
  const drafts = new Map(), originals = new Map(), answerModes = new Map(), queued = new Map();
  const text = () => labels[language];
  // The chat next to the board works as on the session page.
  const page = () => active === "board" ? "sessions" : active;
  let current, loading, composing = false;
  const webQuestion = row => !row.managed && row.ask?.kind === "question" && row.ask.token && !row.ask.note && !row.ask.danger;
  const canAnswer = row => webQuestion(row) || (row.managed && row.ask?.other && (row.pending === 1 || page() === "responses"));
  const picks = row => Boolean(row.ask?.token && !row.ask.note && ["choice", "permission"].includes(row.ask.kind));
  const answerKey = row => `answer:${page()}:${row.id}:${row.ask.token}`;
  function answeringQuestion(row) {
    if (!canAnswer(row)) return false;
    if (page() === "responses" || row.managed || !row.message?.to) return true;
    return answerModes.get(answerKey(row)) ?? (page() !== "sessions");
  }
  // Board drafts never follow a task to a different agent. Direct input and shared sessions also pin the assignment.
  const identity = row => row.apart ? JSON.stringify([row.message?.to, row.scope, row.scope && row.binding?.epoch, row.scope && row.message?.replyTo]) : JSON.stringify([row.message?.to, row.message?.replyTo, row.message?.quote, row.message?.waitSince, row.binding,
    row.message?.turn, row.message?.generation, answeringQuestion(row) ? [row.ask.token, row.ask.summary] : null]);
  const keyFor = row => row.apart ? `agent:${row.message?.to || row.id}` + (row.scope ? ":task:" + row.scope : "") : answeringQuestion(row) ? answerKey(row) :
    page() === "responses" ? `response:${row.id}` :
    row.managed ? `codex:${row.message.to}` : row.binding ? `task:${row.binding.task}` : row.message?.quote ? `quote:${row.message.quote}` :
    page() === "tasks" && row.stateEdit ? `task:${row.id}` : `session:${row.message?.to || row.id}`;
  const hasDraft = row => Boolean(drafts.get("task:" + row.id)?.body.trim() ||
    (canAnswer(row) && drafts.get(answerKey(row))?.body.trim()) || drafts.get(keyFor(row))?.body.trim());
  const writing = card => [null, card.task, ...(card.more || []).map(item => item.task)].some(scope =>
    drafts.get(keyFor({apart: true, id: card.session, scope}))?.body.trim());
  const canType = row => row.input && (row.apart || taskList()) && !row.aside && !row.ask && !row.message?.quote;
  function fresh(row) {
    const mode = answeringQuestion(row) ? "answer" : row.managed ? (row.message.turn ? "steer" : "start") : canType(row) ? "input" : "send";
    const response = page() === "responses" ? {id: row.id, title: rowTitle(row)} : null;
    return {address: identity(row), body: "", mode, direct: Boolean(canType(row)), quote: null, feedback: "", response, home: home(row), waits: row.message?.waitSince ?? null,
      agent: row.apart ? {id: row.message?.to || row.id, title: row.apart} : null};
  }
  // The work of an agent can change while the user writes to it. The text stays with the agent: without this the field was emptied,
  // and only the rest of the sentence was sent.
  const home = row => page() === "sessions" && !row.managed && !row.apart ? row.id : null;
  function follow(row, key) {
    const at = home(row), now = drafts.get(key);
    if (!at || now?.body || now?.sending) return;
    // What stands in the box of this chat belongs to it, also when it was begun on another page.
    const shown = current?.view === page() && current.row.id === row.id ? current.draft : null;
    for (const [old, draft] of drafts) {
      if (old === key || (draft.home !== at && draft !== shown) || !draft.body || draft.sending || draft.mode === "answer") continue;
      drafts.delete(old);
      drafts.set(key, draft);
      // The same agent reads it. When a question came or went in between, the text waits for the user to move it.
      if (row.message?.to && draft.waits === (row.message.waitSince ?? null)) draft.address = identity(row);
      return;
    }
  }
  function reconcileResponses(rows) {
    // Another question may be selected when this one disappears.
    const open = new Map(rows.map(row => [row.id, keyFor(row)]));
    for (const [key, draft] of drafts) {
      if (!draft.response || draft.sending || open.get(draft.response.id) === key) continue;
      if (draft.body) {
        const note = draft.uncertain ? text().checkDelivery : text().closedQuestion;
        responseNotice(draft.response.title + " · " + note, draft.body);
      }
      drafts.delete(key);
    }
  }
  // A choice has its own buttons. What is typed below it is another message, and the agent goes on waiting.
  const beside = ({row, draft}) => row.aside || (row.ask?.kind === "choice" && draft.mode !== "answer" && row.message?.waitSince == null);
  // Sent, and the question is still there: the line that is always there says so, and nothing moves.
  const sentBeside = ({row, draft}) => beside({row, draft}) && draft.savedId && !draft.error && !draft.body;
  function showQuote() {
    const {row, draft} = current;
    const label = draft.mode === "answer" || draft.response ? "" : row.apart ? draft.quote?.label : draft.quote?.label || (row.message?.quote && row.cells[1]) ||
      (row.binding?.question && (row.questionLine || row.question || row.ask?.summary || `${text().question} #${row.binding.question}`));
    quote.hidden = !label && !beside(current);
    quote.replaceChildren();
    if (beside(current)) quote.append(node("small", sentBeside(current) ? text().sentBeside : text().notAnswer));
    if (!label) return;
    quote.append(node("span", "↩ " + label));
    if (draft.quote) {
      const clear = node("button", "×");
      clear.type = "button";
      clear.setAttribute("aria-label", text().unquote);
      clear.onclick = () => {
        draft.quote = null;
        draft.rejected = false;
        update();
        field.focus();
      };
      quote.append(clear);
    }
  }
  function update() {
    const {draft, row, name} = current;
    const answering = draft.mode === "answer" || row.message?.waitSince != null;
    const lostInput = draft.mode === "input" && !canType(row);
    const stale = draft.address !== identity(row) || draft.rejected || lostInput;
    const live = row.managed;
    const enabled = (draft.mode === "answer" ? canAnswer(row) : Boolean(row.message?.to)) && !stale && !draft.sending && !draft.answered && !live?.closed;
    const blocked = live && (live.busy || (draft.mode === "steer" && row.pending) || (draft.mode === "queue" && live.queued));
    const note = draft.mode === "note";
    // The agent can end while the user writes to it on the board. The box takes the rest, which goes into the log with the beginning.
    field.readOnly = !enabled && !(row.apart && !row.message?.to && !draft.sending);
    mode.disabled = !enabled;
    field.maxLength = answering && webQuestion(row) ? 2000 : 4000;
    field.placeholder = answering ? text().replyHint : beside(current) ? text().aside : !note && (row.apart || taskList()) ? text().continue : webQuestion(row) && !note ? text().chatHint : text().write;
    field.setAttribute("aria-label", answering ? text().replyLabel(name) : field.placeholder);
    submit.disabled = !enabled || Boolean(blocked) || !field.value.trim() || field.value.length > field.maxLength;
    submit.textContent = draft.sending ? words().saving : answering ? words().answer :
      draft.mode === "queue" ? text().queue : note ? text().leave : text().send;
    move.hidden = answering || !stale || live?.closed || draft.sending || !row.message?.to ||
      (!lostInput && draft.address === identity(row) && !(draft.rejected && draft.quote));  // the message replied to belongs to work that has ended
    hint.textContent = draft.mode === "queue" ? text().queueHint :
      row.ask?.kind === "permission" ? text().blocked : !live && row.ask?.kind === "choice" && picks(row) ? text().choiceApart : live && row.pending && draft.mode !== "answer" ? text().choiceOnly :
        note ? text().noteHint : text().shortcuts;
    hint.dataset.shortcuts = String(hint.textContent === text().shortcuts);
    info.textContent = enabled && field.value.length > field.maxLength ? text().tooLong(field.value.length, field.maxLength) : !answering && row.message?.reason ? (text()[row.message.reason] || words()[row.message.reason]) :
      live?.closed ? text().disconnected : stale ? (live ? text().turnChanged : text().changed) :
        live?.busy ? text().waiting : sentBeside(current) || (row.apart && draft.mode !== "input" && draft.savedId && !draft.error) ? "" : draft.feedback;
    info.dataset.warn = String(Boolean(stale || draft.error));
    showQuote();
  }
  function change() {
    if (!current) return;
    const {draft} = current;
    draft.body = field.value;
    draft.closedAt = null;
    draft.sure = false;
    // A bare "yes" written in front of a permission prompt must not be sent as a message, even when the prompt closes first.
    draft.prompted = Boolean(draft.body.trim()) && (draft.prompted || current.row.ask?.kind === "permission" || Boolean(current.row.permission));
    if (draft.agent && !draft.body.trim()) draft.payload = draft.signature = null;  // thrown away: the same words written later are another message
    draft.mode = mode.value;
    draft.feedback = "";
    if (mode.value && draft.address === identity(current.row)) draft.rejected = false;
    draft.savedId = null;
    draft.error = false;
    update();
  }
  function selectMode(value) {
    const {row, draft} = current;
    if (value === "input") draft.quote = null;
    // A chat draft must survive both answering and closing an unrelated terminal question.
    if (webQuestion(row) && (value === "answer") !== (draft.mode === "answer")) {
      answerModes.set(answerKey(row), value === "answer");
      render(row);
      if (field.readOnly) return;
    }
    mode.value = value;
    change();
  }
  // own: words of the user. Another suggestion may take the place of a prepared text, never of these.
  function suggest(label, own = false) {
    if (!current || field.readOnly || form.hidden) return false;
    const value = field.value;
    field.value = (value && value !== current.draft.suggestion ? value + "\n" : "") + label;
    current.draft.suggestion = own ? null : label;
    change();
    field.focus({preventScroll:true});
    form.scrollIntoView({block:"nearest"});
    return true;
  }
  const filters = get("reply-filters"), latest = get("reply-latest");
  const sourceSelect = get("task-source");
  const taskScreen = get("task-screen");
  function setSource(id) {
    states[active].source = current.source = id;
    topNav.save();
    current.historyKey = null;
    render(current.row);  // another source may not have the question
    viewHistory(current.rows, true);
  }
  sourceSelect.onchange = () => {
    setSource(sourceSelect.value);
    if (taskMenu.open) {
      taskMenu.open = false;
      taskMenu.querySelector("summary").focus({preventScroll:true});
    }
  };
  const worker = row => personal && !row?.managed && (
    Boolean(row?.message?.past) ||  // work that is over, only to read: in the task list and on the board
    (page() === "sessions" && row?.session && row.session.role !== "dispatcher") ||
    (page() === "tasks" && row?.message?.to && row.canNote)
  );
  let atEnd = true, room = "";
  function jumpToEnd() {
    atEnd = true;
    latest.hidden = true;
    history.scrollTop = history.scrollHeight;
  }
  latest.onclick = jumpToEnd;
  history.onscroll = () => {
    if (!history.clientHeight) return;
    // The list or its room changed since the last look: that was not the user, who goes on seeing the end.
    const was = room;
    room = [history.clientHeight, history.scrollHeight].join();
    if (atEnd && room !== was) return jumpToEnd();
    atEnd = history.scrollHeight - history.clientHeight - history.scrollTop < 24;
    if (atEnd) latest.hidden = true;
  };
  // Keep the last answer visible when opening the keyboard or resizing a split view.
  new ResizeObserver(() => {
    if (atEnd && history.clientHeight) history.scrollTop = history.scrollHeight;
  }).observe(history);
  function showUpdates(rows) {
    const updates = requests.querySelector(".response-updates");
    if (!updates) return;
    // Outgoing dispatcher receipts only contain routing metadata here. Their text belongs to the private chat.
    const recent = rows.filter(m => m.time > current.row.openedAt &&
      (m.text || (m.subject && !(current.row.dispatcher && m.mine)))).reverse();
    const signature = JSON.stringify(recent);
    if (signature === current.historyKey) return;
    current.historyKey = signature;
    updates.hidden = !recent.length;
    const heading = updates.querySelector("summary") || node("summary");
    heading.textContent = text().changes(recent.length);
    const list = node("ul");
    for (const m of recent) {
      const at = new Date(m.time * 1000).toLocaleTimeString(language, {hour:"2-digit", minute:"2-digit"});
      const item = node("li");
      item.append(node("time", at), node("span", [m.unverified && text().unverified, m.text || m.subject].filter(Boolean).join(" · ")));
      list.append(item);
    }
    if (!updates.firstChild) updates.append(heading, list);
    else updates.lastElementChild.replaceWith(list);
  }
  function viewHistory(rows, timeline = false) {
    if (page() === "responses") return showUpdates(rows);
    const {row, draft, key} = current;
    // Show an accepted prompt immediately. Its transcript line replaces the local copy when the agent reads it.
    current.rows = rows;
    const echoes = rows.filter(m => m.mine && m.source === "terminal");
    for (const [id, item] of queued) {
      if (item.key !== key) continue;
      const i = echoes.findIndex(m => m.time >= item.time - 1 && m.text === item.text);
      if (i < 0) rows = [...rows, item];
      else {
        echoes.splice(i, 1);
        queued.delete(id);
      }
    }
    const root = row.message?.replyTo;
    const source = current.source || "all";
    // Terminal turns belong to the session. Stoner mail has explicit task links, so a
    // worker handling two assignments must not offer a reply to the other assignment.
    const related = m => !root || m.stage === "submitted" || m.id === root || m.parent === root || m.root === root ||
      originals.get(m.id)?.key === current.key;
    const recent = rows.filter(m => {
      if (!timeline) return related(m);
      if (row.message?.past && m.kind === "tool") return false;  // what came of it counts, not each step
      if (page() === "tasks" && m.source !== "terminal" && !related(m)) return false;
      if (source !== "all") return source === m.source;
      return page() !== "tasks" || !["tool","handoff"].includes(m.kind);
    });
    const saved = draft.savedId && rows.find(m => m.id === draft.savedId);
    if (saved && saved.stage !== "submitted" && !draft.error && !draft.sending) {
      if (["answered","expired"].includes(saved.stage)) draft.until = 0;
      draft.feedback = `#${saved.id} · ${text()[saved.stage] || text().saved}`;
      update();
    }
    const signature = JSON.stringify([language, current.name, timeline, source, row.shared, recent]);
    if (current.historyKey === signature) return;
    const initial = !current.historyKey;
    current.historyKey = signature;
    const position = history.scrollTop;
    const bottom = initial || atEnd;
    filters.hidden = !timeline || taskList();
    sourceSelect.hidden = !timeline || !taskList();
    if (timeline) {
      history.setAttribute("aria-label", text().recent);
      const sources = ["all","top","terminal","mail"];
      if (taskList()) {
        if (sourceSelect.dataset.lang !== language) {
          sourceSelect.dataset.lang = language;
          sourceSelect.setAttribute("aria-label", language === "ko" ? "대화 출처" : "Conversation source");
          sourceSelect.replaceChildren(...sources.map(id => new Option(text()[id], id)));
        }
        sourceSelect.value = source;
      } else filters.replaceChildren(...sources.map(id => {
        const b = node("button", text()[id]);
        b.type = "button";
        b.setAttribute("aria-pressed", String(source === id));
        b.onclick = () => setSource(id);
        return b;
      }));
    }
    const children = recent.map(m => {
      const item = node("article");
      item.dataset.mine = String(m.mine);
      if (taskList() && m.id && !m.mine) item.dataset.message = m.id;
      if (m.source) item.dataset.source = m.source;
      if (m.kind === "tool") {
        item.className = "reply-tool";
        item.append(node("span", text().tool + " · " + m.text));
        return item;
      }
      const at = new Date(m.time * 1000).toLocaleTimeString(language, {hour:"2-digit", minute:"2-digit"});
      const head = node("div");
      const author = m.mine ? text().me : m.kind === "handoff" ? text().handoff : paneList() ? text().owner : current.name;  // the head of the pane has the name
      head.append(node("strong", author), node("time", at));
      if (m.source) head.append(node("span", text()[m.source]));
      if (m.mine || row.managed) head.append(node("span", m.stage === "submitted" && m.agent === "claude" ? text().claudeInput :
        m.stage === "reply" ? text().replyStage : text()[m.stage] || ""));
      if (m.unverified) head.append(node("span", text().unverified));
      const label = m.kind === "answer" ? boardAnswers.label({kind: m.ask, said: m.text}) : originals.get(m.id)?.body || m.text || m.subject || `${text()[m.stage] || text().other} #${m.id}`;
      if (row.message?.to && m.canQuote && !row.message.quote && (!row.binding || root)) {
        const pick = node("button", "↩ " + text().reply);
        pick.type = "button";
        pick.title = text().quote;
        pick.onclick = () => {
          if (field.readOnly) return;
          if (webQuestion(row) || draft.mode === "input") selectMode("send");
          if (field.readOnly) return;
          current.draft.quote = {id: m.id, label: label.slice(0, 150)};
          update();
          field.focus({preventScroll:true});
          form.scrollIntoView({block:"nearest"});
        };
        head.append(pick);
      }
      item.append(head, ...(m.asked ? [node("blockquote", m.asked)] : []), node("p", label));
      return item;
    });
    if (timeline && (paneList() || row.apart) && source === "all") {
      const expanded = new Set([...history.querySelectorAll("details[open]")].map(el => el.dataset.first));
      for (let end = children.length; end > 0;) {
        let start = end - 1;
        if (recent[start].kind === "tool") {
          while (start && recent[start - 1].kind === "tool") --start;
          const steps = node("details");
          steps.dataset.first = recent[start].id;
          steps.open = expanded.has(steps.dataset.first);
          steps.append(node("summary", text().steps(end - start)), ...children.splice(start, end - start));
          children.splice(start, 0, steps);
        }
        end = start;
      }
    }
    if (row.shared) children.unshift(node("small", text().shared));
    if (timeline && !children.length) children.push(node("small", source === "terminal" ? text().noLog : text().noHistory));
    history.replaceChildren(...children);
    if (taskList()) dispatchInbox.watch();
    history.hidden = !children.length;
    if (bottom) jumpToEnd();
    else history.scrollTop = position;
    latest.hidden = !timeline || bottom;
    if (initial && taskList()) revealTask(row.id);
    // In the pane a new line moves nothing above it, and the field that is being written in must stay.
    else if (bottom && !composing && document.activeElement === field && !form.closest(".side-pane")) revealInput();
  }
  async function refresh() {
    if (!current || !writable || document.hidden) return;
    if (page() === "responses" && !requests.querySelector(".response-updates")) return;
    const timeline = worker(current.row);
    const past = timeline && current.row.message?.past;
    if (!timeline && !current.row.message?.to) return;
    if (current.row.managed) return viewHistory(current.row.managed.history);
    const selected = current;
    loading?.abort();
    const request = new AbortController();
    loading = request;
    try {
      const sid = past ? past.session : timeline && selected.view === "sessions" ? selected.row.id : selected.row.message.to;
      const scoped = past ? past.task : timeline && (selected.view === "tasks" || selected.row.apart) && selected.row.message.replyTo && selected.row.binding?.task;
      const path = timeline ? "timeline" + (scoped ? "?task=" + scoped : "") : "conversation";
      const response = await fetch(`/api/sessions/${encodeURIComponent(sid)}/${path}`, {
        headers: apiHeaders(timeline), cache: "no-store", signal: request.signal
      });
      if (!response.ok) {
        if (timeline && selected === current && !request.signal.aborted) {
          current.historyKey = null;
          history.hidden = false;
          history.replaceChildren(node("small", response.status === 403 ? text().protected : words().unavailable));
          latest.hidden = filters.hidden = sourceSelect.hidden = true;
        }
        return;
      }
      const {rows} = await response.json();
      if (request.signal.aborted || selected !== current) return;
      viewHistory(rows, Boolean(timeline));
    } catch {
      if (!request.signal.aborted && selected === current) history.title = words().unavailable;
    }
  }
  function liveControls(live) {
    const action = (label, payload) => {
      const button = node("button", label);
      button.type = "button";
      button.onclick = async () => {
        button.disabled = true;
        try {
          const {ok, result} = await postWrite("/api/codex", payload, crypto.randomUUID());
          if (!ok && button.isConnected) info.textContent = words()[result.error] || words().saveFailed;
        } catch {
          if (button.isConnected) info.textContent = words().offline;
        }
        button.disabled = false;
        stopPolling();
        poll();
      };
      preview.append(button);
    };
    if (live.scope) {
      const {command, left, until, id} = live.scope;
      const end = new Date(until * 1000).toLocaleTimeString(language);
      preview.append(node("span", text().scope(command, left, end)));
      action(text().revoke, {revoke:id});
    }
    if (live.queued) action(text().cancel, {cancelQueued:live.queued});
  }
  function clearRequests() {
    // An approval dialog belongs to the exact request still visible in this conversation.
    const review = document.getElementById("approval-review");
    if (review.open) review.close();
    requests.replaceChildren();
  }
  function render(row) {
    if (!row || (!row.ask && !row.message)) {
      taskScreen.hidden = true;
      filters.hidden = latest.hidden = sourceSelect.hidden = true;
      loading?.abort();
      current = null;
      box.hidden = true;
      history.replaceChildren();
      filters.replaceChildren();
      field.value = "";
      field.readOnly = submit.disabled = true;
      clearRequests();
      preview.replaceChildren();
      return;
    }
    box.hidden = false;
    const sid = row.message?.to;
    // A refresh can add another job or put a permission prompt in front of this draft.
    // Keep both the text and its original delivery mode until the operator chooses otherwise.
    const sameAgent = row.apart && current?.row.apart && sid && sid === current.row.message?.to;
    const sameJob = sameAgent && row.binding && row.binding.task === current.row.binding?.task;
    if (sameJob && current.row.scope) row.scope = current.row.scope;
    const key = keyFor(row);
    const pendingInput = sameAgent && current.draft.mode === "input" && current.draft.body.trim();
    if ((sameJob || pendingInput) && current.key !== key && !drafts.has(key)) {
      drafts.delete(current.key);
      // A new assignment on the same thread must wait for an explicit move.
      if (sameJob) current.draft.address = identity(row);
      drafts.set(key, current.draft);
    }
    follow(row, key);
    const stayed = current?.row.id === row.id && current.view === page();  // the key differs once a question becomes a permission
    const changed = current?.key !== key || identity(current.row) !== identity(row) || current.view !== page(), before = current?.draft;
    const name = row.dispatcher && language === "ko" ? "디스패처" :
      row.recipient || (page() === "sessions" ? row.cells[2] : row.cells[3]) || sid || "";
    let draft = drafts.get(key);
    if (!draft || (!draft.body && !draft.sending && (draft.address !== identity(row) ||
        draft.direct !== Boolean(canType(row)) && !draft.quote && draft.mode !== "note"))) {
      draft = fresh(row);
      drafts.set(key, draft);
    }
    current = {key, row, draft, name, view:page(), source:states[active].source || "all",
      rows: changed ? [] : current.rows, historyKey: changed ? null : current.historyKey};
    // A question asked in the conversation is right above the box that answers it.
    const inTalk = taskList() && row.ask?.kind === "reply" && !row.ask.options.length && ["all", "mail"].includes(current.source);
    const ask = row.ask && !inTalk && askPanel(row);
    if ((ask || null) !== requests.firstElementChild) {
      current.historyKey = null;
      clearRequests();
      if (ask) {
        requests.append(ask);
        requests.scrollTop = 0;
        if (stayed) ask.settle();  // it came while this was open
        // Only a selected row may read its permission screen, including a link from the dispatcher.
        if (row.ask.note === "codex" && row.ask.kind === "permission" && !document.hidden &&
            requests.getClientRects().length) {
          const read = ask.querySelector(".screen-refresh");
          if (read && !ask.querySelector("pre")?.textContent) read.click();
        }
      }
      if (row.pending > 1 && page() !== "responses") {
        const more = node("button", text().more(row.pending));
        more.onclick = () => openView("responses");
        requests.append(more);
      }
    }
    const previewKey = JSON.stringify([language, row.ask?.screen, row.managed?.scope, row.managed?.queued]);
    if (changed || preview.dataset.screen !== previewKey) {
      preview.replaceChildren();
      preview.dataset.screen = previewKey;
      taskScreen.hidden = true;
      if (row.managed) liveControls(row.managed);
      else if (page() !== "responses" && writable && sid && !row.ask?.screen) {
        const screen = screenPanel({screen: `/api/sessions/${encodeURIComponent(sid)}/screen`});
        preview.append(screen);
        // The optional terminal preview is secondary. A pending approval keeps
        // its own screen and keys in the request panel above the conversation.
        if (taskList()) {
          taskScreen.hidden = false;
          screen.hidden = true;
          taskScreen.textContent = words().showScreen;
          taskScreen.onclick = () => {
            screen.hidden = !screen.hidden;
            taskScreen.textContent = screen.hidden ? words().showScreen : (language === "ko" ? "탭 화면 닫기" : "Hide tab screen");
            if (!screen.hidden) screen.querySelector("button").click();
          };
        }
      }
    }
    const focused = page() === "responses";
    form.hidden = !writable || (!canAnswer(row) && (focused ? row.message?.waitSince == null : !sid && !draft.body));
    if (changed) {
      loading?.abort();
      history.replaceChildren();
      filters.replaceChildren();
      history.hidden = filters.hidden = latest.hidden = sourceSelect.hidden = true;
    }
    if ((changed || before !== draft) && field.value !== draft.body) {  // never write over words that are not on the screen
      field.value = draft.body;
      composing = false;
    }
    const recipient = focused ? text().replyLabel(name) : name;
    destination.textContent = [recipient, shortSessionId(sid), draft.mode !== "answer" && row.binding && `#${row.binding.task}`].filter(Boolean).join(" · ");
    destination.title = sid || "";
    history.setAttribute("aria-label", row.managed ? text().historyLive : worker(row) ? text().recent : text().history);
    mode.setAttribute("aria-label", text().choose);
    const options = row.managed ? (row.message.turn ? ["steer", "queue"] : ["start"]).map(k => new Option(text()[k], k)) :
      [new Option(canType(row) ? text().relay : !row.aside && (row.message?.quote || row.message?.replyTo) ? text().reply : text().message, "send")];
    if (canType(row) || draft.mode === "input") options.unshift(new Option(text().input, "input"));
    if (row.managed?.plan && !row.message.turn) options.push(new Option(text().plan, "plan"));
    if (canAnswer(row)) {
      if (focused || !sid) options.length = 0;
      else if (row.managed) options.shift();
      options.unshift(new Option(text().answer, "answer"));
    }
    for (const option of options) {
      option.disabled = Boolean(option.value === "queue" && row.managed?.queued);
    }
    if (row.canNote && !focused) options.push(new Option(text().note, "note"));
    mode.hidden = focused || options.length < 2;
    mode.replaceChildren(...options);
    mode.value = draft.address === identity(row) ? draft.mode : options[0].value;
    move.textContent = row.managed ? text().turnMove : text().move;
    update();
    refresh();
  }
  function revealInput() {
    if (!current || form.hidden) return;
    measureHead();
    const decision = current.row.ask && !["reply", "action"].includes(current.row.ask.kind);
    (decision ? requests : form).scrollIntoView({block:"nearest"});
  }
  // A phone keyboard can cover Send or separate a confirmation from its choices.
  const editors = [field, get("desk-input")];
  function keepReplyVisible() {
    if (!current || !taskList()) return;  // a phone can send resize before dashboard.js has run
    const active = document.activeElement;
    if (editors.includes(active)) active.form.scrollIntoView({block:"nearest"});
    else if (requests.contains(active)) active.closest(".task-ask-actions")?.scrollIntoView({block:"nearest"});
  }
  (window.visualViewport || window).addEventListener("resize", keepReplyVisible);
  const editorResize = new ResizeObserver(entries => {
    if (entries.some(({target}) => target === document.activeElement && target.value)) keepReplyVisible();
  });
  editors.forEach(editor => editorResize.observe(editor));
  function focus() {
    if (!current || !writable) return false;
    if (taskList() && dispatcher.expanded()) return dispatcher.focus();
    // A choice is made with its buttons. In the reply box, the same words leave as a message and the question stays open.
    // The cursor goes to the question and not to its first button, so a held Enter cannot answer it.
    const asked = !canAnswer(current.row) && !current.draft.body && picks(current.row) && requests.querySelector(".task-ask");
    const target = (!move.hidden && move) || asked || (!form.hidden && field);
    if (!target) return false;
    target.focus({preventScroll:true});
    if (current.row.ask?.note === "codex" && current.row.ask.kind !== "permission") {
      const screen = requests.querySelector(".tab-screen");
      if (screen && !screen.querySelector("pre").textContent) screen.querySelector("button")?.click();
    }
    revealInput();
    return true;
  }
  move.addEventListener("click", () => {
    const {row, draft, key} = current;
    if (draft.sending || !row.message?.to) return;
    drafts.set(key, {...fresh(row), body: draft.body, prompted: draft.prompted});
    render(row);
    focus();
  });
  field.addEventListener("input", change);
  mode.addEventListener("change", () => selectMode(mode.value));
  field.addEventListener("compositionstart", () => {composing = true;});
  field.addEventListener("compositionend", () => {composing = false;});
  field.addEventListener("keydown", event => {
    if (composing || event.isComposing || event.keyCode === 229) {
      event.stopPropagation();
      return;
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (!event.repeat && !submit.disabled) form.requestSubmit();
    }
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!current || composing || submit.disabled || field.readOnly || form.hidden || (taskList() && !form.getClientRects().length)) return;
    const {draft, row, key} = current;
    if (draft.address !== identity(row) || draft.sending || Date.now() - draft.closedAt < 1500) return;  // a double press is not a second thought
    // The last check, whatever went wrong before: the agent on the screen, the owner of these words and the address are the same.
    if (!row.managed && draft.mode !== "answer" && row.message.to !== (row.apart ? draft.agent?.id === board.chatWith() && draft.agent.id : destination.title)) {
      Object.assign(draft, {error: true, feedback: boardAnswers.astray()});
      return update();
    }
    const responding = current.view === "responses";
    const direct = draft.mode === "answer" && webQuestion(row);
    const typing = draft.mode === "input";
    if (typing && !canType(row)) return;
    let payload = typing ? {binding: row.binding, replyTo: row.message.replyTo || null, body: field.value.trim(), ...draft.prompted && {prompted: true}} :
      direct ? {token: row.ask.token, answer: field.value.trim()} :
      draft.mode === "answer" ? {token: row.ask.token, text: field.value.trim()} :
      {...row.message, mode: draft.mode, body:field.value.trim()};
    if (!row.managed && !direct && !typing) Object.assign(payload, {binding: row.binding, subject:""}, row.apart && {aside: true});
    if (!direct && draft.quote) payload.quote = draft.quote.id;
    // Nobody knows whether the last try arrived. The same words go out as the same message, whatever changed since, and count once.
    const again = !direct && Boolean(payload.body) && draft.uncertain && Boolean(draft.payload) &&
      ["to", "body", "quote", "mode"].every(part => draft.payload[part] === payload[part]);
    if (again) payload = draft.payload;
    else draft.payload = payload;
    const signature = JSON.stringify(payload);
    const retry = signature === draft.signature;
    if (!retry) {
      draft.request = crypto.randomUUID();
      draft.signature = signature;
    }
    draft.sending = true;
    update();
    try {
      const path = typing ? row.input : direct ? row.ask.path || `/api/tasks/${encodeURIComponent(row.id)}/answer` :
        row.managed ? "/api/codex" : "/api/messages";
      const at = Date.now() / 1000;
      let response = await postWrite(path, typing || direct || draft.mode === "answer" ? payload :
        {...payload, ...draft.prompted && {prompted: true}, ...draft.sure && {sure: true}}, draft.request);
      while (typing && response.status === 202) {
        await new Promise(done => setTimeout(done, 400));
        response = await postWrite(path, payload, draft.request);
      }
      const {ok, status, result} = response;
      if (!direct) draft.uncertain = status >= 500;
      draft.error = !ok || (direct && !result.answered);
      if (typing) {
        draft.error = !ok || result.input !== "ok";
        if (!draft.error) {
          queued.set(result.id, {key, id: result.id, source: "top", mine: true, kind: "user", agent: result.agent, stage: "submitted", text: payload.body, time: at});
          if (queued.size > 50) queued.delete(queued.keys().next().value);
          Object.assign(draft, {body: "", request: null, signature: null, payload: null, prompted: false, savedId: result.id, until: Date.now() + 45000, feedback: ""});
          atEnd = true;
          if (current?.draft === draft) viewHistory(current.rows, true);
        } else {
          draft.uncertain = result.input === "unknown" || status >= 500;
          if (result.input === "not_run") draft.signature = null;
          if (result.error === "promptClosed") Object.assign(draft, {prompted: false, closedAt: Date.now()});
          draft.feedback = draft.uncertain ? text().checkDelivery : result.input === "not_run" ? text().unavailableInput :
            result.error === "targetChanged" ? text().changedInput : result.error === "protected" ? text().privateInput : words()[result.error] || words().saveFailed;
        }
      } else if (direct) {
        draft.feedback = ok ? result.result : words()[result.error] || words().saveFailed;
        draft.rejected = ["conflict", "missingRow"].includes(result.error);
        // A confirmed non-delivery is cached under its request ID. Only uncertain retries reuse it.
        if (ok && result.answered === false) draft.signature = null;
        if (!draft.error) {
          draft.answered = true;
          draft.body = "";
        }
        if (responding && (!draft.error || current?.draft !== draft)) {
          responseNotice(draft.response.title + " · " + draft.feedback);
        }
      } else if (ok) {
        if (!row.managed) originals.set(result.id, {body:payload.body, key});
        if (originals.size > 100) originals.delete(originals.keys().next().value);
        draft.body = "";
        draft.prompted = draft.sure = false;
        draft.quote = draft.request = draft.signature = draft.suggestion = null;
        draft.savedId = result.resting ? null : result.id;  // its own line stays: nobody is about to read this
        atEnd = true;  // the next refresh shows what was just sent
        if (personal && !row.managed && draft.mode !== "note" && !result.resting) draft.until = Date.now() + 45000;
        draft.feedback = result.resting ? text().keptQuiet : row.managed ? text()[draft.mode === "answer" ? "decided" : draft.mode === "queue" ? "queued" : "waiting"] : `#${result.id} · ${text().saved}`;
        if (responding) {
          draft.answered = true;
          if (row.managed || payload.waitSince == null) responseNotice(draft.response.title + " · " + draft.feedback);
          else answerSent(result.id, draft.response.title, payload.body.slice(0, 200));
        }
        if (row.managed && draft.mode === "queue") draft.mode = "steer";
      } else {
        draft.rejected = !row.apart && !again && (result.error === "targetChanged" || result.error === "missingRow");  // the board sends it again to the same agent
        if (["decideInPrompt", "promptClosed"].includes(result.error)) {
          draft.prompted = result.error === "decideInPrompt";  // once it is closed, the same words again are a message
          draft.payload = draft.signature = null;
          if (!draft.prompted) Object.assign(draft, {closedAt: Date.now(), sure: true});
        }
        if (result.error === "maybeDecision") Object.assign(draft, {sure: true, payload: null, signature: null, closedAt: Date.now()});
        draft.feedback = words()[result.error] || words().saveFailed;
      }
    } catch {
      draft.error = true;
      draft.uncertain = true;
      draft.feedback = typing ? text().checkDelivery : text().retry;
    } finally {
      draft.sending = false;
      if (responding && page() === "responses" && current?.draft !== draft) reconcileResponses(states.responses.data.rows);
      if (current?.draft === draft) {
        field.value = draft.body;
        update();
        // Never onto the buttons of the prompt: a second Enter after "no" would press Allow.
        if (form.contains(document.activeElement)) field.focus({preventScroll:true});
        if (draft.feedback && info.closest(".side-pane")) info.scrollIntoView({block:"nearest"});  // a low pane ends right below the field
        // A lost response may have left a receipt placeholder in the history. A cached retry
        // has no new dashboard revision, so replace it with the original text from this tab.
        if (retry && !draft.error && !row.managed && !direct) {
          current.historyKey = null;
          refresh();
        }
        stopPolling();
        poll();
      }
    }
  });
  const catchingUp = () => current?.draft.until > Date.now() ||
    Boolean(current && worker(current.row) && current.row.message?.to && (taskList() || current.row.apart));
  const unsent = () => [...drafts.values()].some(draft => draft.sending || draft.body.trim());
  // A message on its way keeps its request ID: sent again, it counts once.
  const keep = () => [...drafts].filter(([key, draft]) => draft.body.trim() && !draft.answered && !key.startsWith("codex:"))
    .map(([key, draft]) => [key, draft.sending ? {...draft, sending: false, error: true, uncertain: true, feedback: text().retry} : draft]);
  const restore = kept => { for (const [key, draft] of kept) if (!drafts.has(key)) drafts.set(key, draft); };
  // Words for agents that are not here any more, which nobody can send. The caller shows them; here they would stay hidden.
  const strays = here => [...drafts].filter(([, draft]) => draft.agent && draft.body.trim() && !draft.sending && !here.has(draft.agent.id))
    .map(([key, draft]) => (drafts.delete(key), [draft.agent.title, draft.body.trim(), draft.uncertain && draft.payload?.body === draft.body.trim()]));
  return {render, focus, suggest, strays, refresh, catchingUp, reconcileResponses, hasDraft, writing, unsent, keep, restore};
})();
