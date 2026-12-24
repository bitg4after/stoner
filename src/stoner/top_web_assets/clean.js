"use strict";
// 정리(AI): stoner clean --ai 미리보기(백그라운드) → 판정 목록 → 고른 것만 적용 (확인 단계 필수).
// 버튼(작업·세션 화면 도구, 보이기는 dashboard.js)은 창만 열고, 창의 시작 버튼이 판정을 뒤에서 돌림 (창을 닫아도 계속).
// 진행은 머리줄 오른쪽 작은 표시(clean-chip), 끝나면 '정리 후보 n건' → 눌러서 결과 창. token·postWrite 는 dashboard.js 것.
(() => {
  const L = (ko, eng) => (document.documentElement.lang === "en" ? eng : ko);
  const $ = (id) => document.getElementById(id);
  const ui = {
    open: $("clean-open"), dialog: $("clean-dialog"), status: $("clean-status"), items: $("clean-items"),
    results: $("clean-results"), rerun: $("clean-rerun"), all: $("clean-all"), failed: $("clean-failed"), apply: $("clean-apply"),
    close: $("clean-close"), chip: $("clean-chip"), only: $("clean-only")
  };
  const STALE_SEC = 30 * 60;  // 이보다 오래된 판정은 '이전 판정 결과' 로 보임
  if (!ui.open || document.documentElement.dataset.writable !== "true") return;
  const seenKey = "stoner-top-clean-seen";
  const seen = () => { try { return sessionStorage.getItem(seenKey); } catch { return null; } };
  const markSeen = () => { try { sessionStorage.setItem(seenKey, String(state.finished_at || "")); } catch { /* disabled */ } };
  function label() {
    ui.open.textContent = $("clean-title").textContent = L("정리(AI)", "Cleanup (AI)");
    ui.all.textContent = L("추천 전부", "All suggested");
    ui.close.textContent = L("닫기", "Close");
    $("clean-only-label").textContent = L("고를 수 있는 것만", "Selectable only");
  }
  label();
  // The language can change while the page is open (dashboard.js).
  let shown = L("ko", "en");
  new MutationObserver(() => {
    if (shown === L("ko", "en")) return;  // every refresh of the page sets it again
    shown = L("ko", "en");
    label();
    render();
  }).observe(document.documentElement, {attributeFilter: ["lang"]});
  ui.only.addEventListener("change", () => render());
  let state = {};
  let picked = new Set();
  let confirming = false;
  let timer = null;

  const busy = () => state.state === "running" || state.state === "applying";
  const selectable = () => (state.items || []).filter((i) => i.selectable).map((i) => i.id);

  function el(tag, text, cls) {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }

  function statusText() {
    const secs = (at) => Math.max(0, Math.round(Date.now() / 1000 - (at || 0)));
    if (!state.state) return L("AI가 세션과 작업 폴더를 살펴보고 정리해도 되는 것을 골라 줍니다. 몇 분 걸리고 AI 사용량이 듭니다. 고른 것을 적용하기 전에는 아무것도 지우지 않습니다.",
      "AI looks at your sessions and worktrees and suggests what can be cleaned up. It takes a few minutes and uses your AI quota. Nothing is removed until you apply what you pick.");
    if (state.state === "running") {
      const earlier = (state.previous_items || []).length ? L(" · 아래는 이전 판정 결과", " · earlier results below") : "";
      return L(`판정 중… ${secs(state.started_at)}초`, `Judging… ${secs(state.started_at)}s`) + earlier;
    }
    if (state.state === "applying") return L("적용 중…", "Applying…");
    if (state.state === "failed") return L(`실패: ${state.error || "?"}`, `Failed: ${state.error || "?"}`);
    // 요약 한 줄: 고를 수 있음 · 남김 · 직접 확인. 오래된 판정이면 '이전 판정 결과' 로 보이고 다시 판정 유도
    const at = new Date((state.finished_at || 0) * 1000);
    const old = Date.now() / 1000 - (state.finished_at || 0) > STALE_SEC;
    const count = (groups) => (state.items || []).filter((i) => groups.includes(i.group)).length;
    const when = at.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    const head = old ? L(`이전 판정 결과 · ${at.toLocaleString()} — 다시 판정 권장`, `Earlier judgment · ${at.toLocaleString()} — re-judge suggested`)
      : L(`판정 ${when}`, `Judged ${when}`);
    return `${head} · ` + L(`고를 수 있음 ${selectable().length} · 남김 ${count(["keep", "protected"])} · 직접 확인 ${count(["check", "none"])}`,
      `selectable ${selectable().length} · keep ${count(["keep", "protected"])} · check yourself ${count(["check", "none"])}`);
  }

  // 머리줄 오른쪽: 판정 중이면 돌아가는 표시와 초, 끝났고 아직 안 봤으면 후보 수
  let noteUntil = 0;  // 창을 닫을 때 '뒤에서 계속' 안내를 잠깐 붙임

  function renderChip() {
    const secs = Math.max(0, Math.round(Date.now() / 1000 - (state.started_at || 0)));
    const unseen = state.state && !busy() && String(state.finished_at || "") !== seen();
    ui.chip.hidden = !(busy() || unseen) || ui.dialog.open;
    ui.chip.dataset.state = busy() ? "running" : state.state === "failed" ? "failed" : "done";
    const results = state.results || [];
    const applied = state.applied_at && (state.finished_at || 0) >= state.applied_at;
    const done = results.filter((r) => r.ok).length;
    let text = state.state === "running" ? L(`🧹 정리(AI) 판정 중 · ${secs}초`, `🧹 Cleanup (AI) judging · ${secs}s`)
      : state.state === "applying"
        ? L(`🧹 정리 중 ${results.length}/${(state.selected || []).length}`, `🧹 Cleaning up ${results.length}/${(state.selected || []).length}`)
      : state.state === "failed" ? L("정리(AI) 실패 · 보기", "Cleanup (AI) failed · view")
      : applied ? L(`🧹 정리 완료 ${done}건 (건너뜀 ${results.length - done}) · 보기`,
                    `🧹 Cleaned up ${done} (skipped ${results.length - done}) · view`)
      : L(`🧹 정리 후보 ${selectable().length}건 · 보기`, `🧹 ${selectable().length} to clean up · view`);
    if (busy() && Date.now() < noteUntil) text += L(" · 뒤에서 계속 진행", " · continues in the background");
    const spin = document.createElement("span");
    spin.className = "clean-spin";
    spin.setAttribute("aria-hidden", "true");
    ui.chip.replaceChildren(...(busy() ? [spin] : []), document.createTextNode(text));
    ui.open.disabled = busy();
  }

  // 목록은 접어 둔 섹션(worktree·열린 탭) 안에 판정별 묶음. '남김·보호' 묶음은 접힘. 열린 상태는 다시 그려도 유지
  const openGroups = new Set();
  const groupOrder = ["auto", "delete", "close", "check", "none", "keep", "protected"];

  function foldable(key, title, count, startOpen = false) {
    const details = el("details", undefined, "clean-fold");
    details.open = openGroups.has(key) || (startOpen && !openGroups.has(`!${key}`));
    details.addEventListener("toggle", () => {
      openGroups.delete(details.open ? `!${key}` : key);
      openGroups.add(details.open ? key : `!${key}`);
    });
    const summary = el("summary");
    summary.append(el("span", title), el("span", String(count), "clean-count"));
    details.append(summary);
    return details;
  }

  function render() {
    renderChip();
    ui.status.textContent = statusText();
    const first = !state.state;  // 한 번도 안 돌림: 설명과 시작 버튼만
    for (const part of [ui.items, ui.all, ui.apply, ui.only.closest("label")]) part.hidden = first;
    ui.items.replaceChildren();
    const onlyPick = ui.only.checked;
    // 다시 판정 중엔 이전 결과를 흐리게 둠 (고를 수 없음), 끝나면 새 결과로 바꾸고 잠깐 강조
    const stale = state.state === "running" && !(state.items || []).length && (state.previous_items || []).length > 0;
    const source = stale ? state.previous_items : state.items || [];  // 판정 중엔 체크 상자가 꺼져 있어 고를 수 없음
    ui.items.classList.toggle("clean-stale", stale);
    ui.items.classList.toggle("clean-fresh", Date.now() < freshUntil);
    for (const [kind, title] of [["worktree", "worktree"], ["tab", L("열린 탭", "Open tabs")]]) {
      const all = source.filter((i) => i.kind === kind);
      const shown = all.filter((i) => !onlyPick || i.selectable);
      const section = foldable(kind, title, onlyPick ? `${shown.length} / ${all.length}` : all.length);
      for (const group of groupOrder) {
        const items = shown.filter((i) => i.group === group);
        if (!items.length) continue;
        const sub = foldable(`${kind}:${group}`, items[0].label, items.length, !["keep", "protected"].includes(group));
        sub.classList.add("clean-group");
        sub.append(itemList(items));
        section.append(sub);
      }
      ui.items.append(section);
    }
    renderResults();
  }

  function itemList(items) {
    const list = el("ul");
    for (const item of items) {
        const li = el("li", undefined, item.selectable ? "clean-pick" : "clean-info");
        const label = el("label");
        const box = el("input");
        box.type = "checkbox";
        box.disabled = !item.selectable || busy();
        box.checked = picked.has(item.id);
        box.addEventListener("change", () => {
          box.checked ? picked.add(item.id) : picked.delete(item.id);
          confirming = false;
          render();
        });
        label.append(box, el("span", item.label, "clean-label"), el("span", item.title, "clean-title"),
          el("span", item.where, "clean-where"), el("span", item.reason, "clean-reason"));
        li.append(label);
        if (item.resume) li.append(el("code", item.resume, "clean-resume"));
        list.append(li);
    }
    return list;
  }

  function renderResults() {
    ui.results.replaceChildren();
    if ((state.results || []).length) {
      ui.results.append(el("h3", L("적용 결과", "Apply results")));
      const list = el("ul");
      for (const r of state.results) list.append(el("li", `${r.ok ? "✓" : "·"} ${r.id.split(":").slice(1).join(":")}  ${r.message}`));
      ui.results.append(list);
    }
    ui.rerun.disabled = busy();
    const spinner = el("span", undefined, "clean-spin");
    spinner.setAttribute("aria-hidden", "true");
    ui.rerun.replaceChildren(...(state.state === "running" ? [spinner, document.createTextNode(L("판정 중…", "Judging…"))]
      : [document.createTextNode(state.state ? L("다시 판정", "Re-judge") : L("살펴보기 시작", "Start looking"))]));
    ui.failed.hidden = busy() || !state.retry_ids?.length;
    ui.failed.textContent = L("실패만 선택", "Select failed");
    ui.all.disabled = busy() || !selectable().length;
    ui.apply.disabled = busy() || !picked.size;
    ui.apply.textContent = confirming
      ? L(`확인: ${picked.size}건 적용`, `Confirm: apply ${picked.size}`)
      : L("고른 것 적용", "Apply selected");
    ui.apply.classList.toggle("clean-danger", confirming);
  }

  let freshUntil = 0;

  async function load() {
    const before = state.state;
    try {
      const response = await fetch("/api/clean", {headers: {"X-Stoner-Token": token}, cache: "no-store"});
      if (!response.ok) throw new Error(String(response.status));
      state = await response.json();
    } catch (error) {
      state = {state: "failed", error: error.message};
    }
    if (before === "running" && state.state === "done") freshUntil = Date.now() + 1600;
    const allowed = new Set(selectable());
    picked = new Set([...picked].filter((id) => allowed.has(id)));
    render();
    clearTimeout(timer);
    if (busy()) timer = setTimeout(load, busy() && !ui.dialog.open ? 1000 : 2000);
  }

  async function post(path, payload) {
    const {ok, result} = await postWrite(path, payload, crypto.randomUUID());
    if (!ok) {
      state = {...state, state: "failed", error: result.error || "error"};
      render();
      return;
    }
    await load();
  }

  function openDialog() {
    markSeen();
    ui.dialog.showModal();
    render();
  }

  ui.open.addEventListener("click", async () => {  // 창만 엶: AI 는 사용자가 무엇을 하는지 읽고 시작을 눌러야 돎
    await load();
    openDialog();
  });
  ui.chip.addEventListener("click", openDialog);
  function closeDialog() {
    confirming = false;
    if (busy()) noteUntil = Date.now() + 4000;  // 창을 닫아도 머리줄 표시로 계속 보임
    ui.dialog.close();
    render();
  }
  ui.close.addEventListener("click", closeDialog);
  ui.dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    closeDialog();
  });
  load();  // 다시 열었을 때도 진행 중·안 본 결과를 보여 줌
  ui.rerun.addEventListener("click", () => {
    picked.clear();
    confirming = false;
    post("/api/clean/start", {});
  });
  ui.failed.addEventListener("click", () => {
    picked = new Set(state.retry_ids || []);
    confirming = false;
    render();
  });
  ui.all.addEventListener("click", () => {
    const every = selectable();
    picked = every.every((id) => picked.has(id)) ? new Set() : new Set(every);
    confirming = false;
    render();
  });
  ui.apply.addEventListener("click", () => {
    if (!picked.size) return;
    if (!confirming) {
      confirming = true;  // 첫 클릭은 확인 단계, 두 번째 클릭에 적용
      render();
      return;
    }
    confirming = false;
    const ids = [...picked];
    picked.clear();
    ui.dialog.close();  // 적용은 뒤에서: 창은 닫고 머리줄이 '정리 중 n/m' 으로
    post("/api/clean/apply", {ids, confirm: true});
  });
})();

// 끝난 탭: 완료 레인(✓·✗·↪) 탭마다 닫을 수 있는지·안 닫는 이유 (GET /api/tabs/done, 운영자만).
// 닫을 수 있는 탭은 전부 닫기, stoner 가 띄우지 않은 탭은 하나씩만. 닫기는 두 번 눌러야 함 (첫 번은 확인 단계).
(() => {
  const L = (ko, eng) => (document.documentElement.lang === "en" ? eng : ko);
  const $ = (id) => document.getElementById(id);
  const ui = {
    open: $("finished-open"), dialog: $("finished-dialog"), status: $("finished-status"), items: $("finished-items"),
    all: $("finished-all"), reload: $("finished-reload"), close: $("finished-close")
  };
  if (!ui.open || typeof personal === "undefined" || !personal) return;
  function label() {
    ui.open.textContent = $("finished-title").textContent = L("끝난 탭", "Finished tabs");
    ui.reload.textContent = L("다시 확인", "Check again");
    ui.close.textContent = L("닫기", "Close");
  }
  label();
  let shown = L("ko", "en");
  new MutationObserver(() => {
    if (shown === L("ko", "en")) return;  // every refresh of the page sets it again
    shown = L("ko", "en");
    label();
    render();
  }).observe(document.documentElement, {attributeFilter: ["lang"]});
  let tabs = [];
  let confirming = null;  // "all" 또는 세션 ID
  let busy = false;
  let note = "";
  const headers = () => ({"X-Stoner-Token": token, "X-Stoner-Operator": operator});
  const closable = () => tabs.filter((x) => x.ok && !x.manual);

  function render() {
    ui.items.replaceChildren(...tabs.map((x) => {
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.className = "finished-name";
      name.textContent = x.name;
      li.append(name);
      if (x.ok && x.manual) {
        const button = document.createElement("button");
        button.type = "button";
        button.disabled = busy;
        button.textContent = confirming === x.session ? L("정말 닫기", "Really close") : L("닫기", "Close");
        button.classList.toggle("clean-danger", confirming === x.session);
        button.addEventListener("click", () => act(x.session));
        li.append(button);
      }
      const why = document.createElement("span");
      why.className = x.ok ? "finished-reason finished-ok" : "finished-reason";
      why.textContent = x.ok
        ? (x.manual ? L("닫을 수 있음 — stoner 가 띄우지 않은 세션이라 하나씩만 닫음", "Can close — not spawned by stoner, so only one at a time")
          : L("닫을 수 있음", "Can close"))
        : x.reason;
      li.append(why);
      return li;
    }));
    const n = closable().length;
    ui.status.textContent = note || (busy ? L("확인 중…", "Checking…")
      : tabs.length ? L(`끝난 탭 ${tabs.length}개 · 닫을 수 있음 ${n}개`, `${tabs.length} finished · ${n} can close`)
        : L("끝난 탭 없음", "No finished tabs"));
    ui.all.disabled = busy || !n;
    ui.all.textContent = confirming === "all" ? L(`정말 ${n}개 닫기`, `Really close ${n}`)
      : L("닫을 수 있는 탭 전부 닫기", "Close all that can close");
    ui.all.classList.toggle("clean-danger", confirming === "all");
    ui.reload.disabled = busy;
  }

  async function load() {
    busy = true;
    note = "";
    render();
    try {
      const response = await fetch("/api/tabs/done", {headers: headers(), cache: "no-store"});
      if (!response.ok) throw new Error(String(response.status));
      tabs = (await response.json()).tabs || [];
    } catch (error) {
      note = L("목록을 못 불러옴: ", "Could not load: ") + error.message;
    }
    busy = false;
    render();
  }

  async function act(target) {
    if (confirming !== target) {
      confirming = target;
      render();
      return;
    }
    confirming = null;
    busy = true;
    render();
    const payload = target === "all" ? {all: true, confirm: true} : {session: target, confirm: true};
    try {
      const response = await fetch("/api/tabs/close", {
        method: "POST", headers: {...headers(), "Content-Type": "application/json"}, body: JSON.stringify(payload)
      });
      if (!response.ok) throw new Error(String(response.status));
      const data = await response.json();
      tabs = data.tabs || [];
      const done = data.results.filter((r) => r.ok).length;
      const kept = data.results.filter((r) => !r.ok).map((r) => `${r.session.slice(0, 8)} ${r.text}`);
      note = L(`${done}개 닫음`, `Closed ${done}`) + (kept.length ? " · " + L("안 닫음: ", "Kept: ") + kept.join(" · ") : "");
    } catch (error) {
      note = L("닫기 실패: ", "Close failed: ") + error.message;
    }
    busy = false;
    render();
  }

  ui.open.addEventListener("click", () => {
    confirming = null;
    ui.dialog.showModal();
    load();
  });
  ui.all.addEventListener("click", () => act("all"));
  ui.reload.addEventListener("click", () => { confirming = null; load(); });
  ui.close.addEventListener("click", () => ui.dialog.close());
})();
