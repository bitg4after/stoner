"use strict";
// 정리(AI): stoner clean --ai 미리보기(백그라운드) → 판정 목록 → 고른 것만 적용 (확인 단계 필수).
// 버튼(작업·세션 화면 도구, 보이기는 dashboard.js)은 판정을 뒤에서 시작만 하고 화면을 막지 않음.
// 진행은 머리줄 오른쪽 작은 표시(clean-chip), 끝나면 '정리 후보 n건' → 눌러서 결과 창. token·postWrite 는 dashboard.js 것.
(() => {
  const en = document.documentElement.lang === "en";
  const L = (ko, eng) => (en ? eng : ko);
  const $ = (id) => document.getElementById(id);
  const ui = {
    open: $("clean-open"), dialog: $("clean-dialog"), status: $("clean-status"), items: $("clean-items"),
    results: $("clean-results"), rerun: $("clean-rerun"), all: $("clean-all"), apply: $("clean-apply"),
    close: $("clean-close"), chip: $("clean-chip")
  };
  if (!ui.open || document.documentElement.dataset.writable !== "true") return;
  const seenKey = "stoner-top-clean-seen";
  const seen = () => { try { return sessionStorage.getItem(seenKey); } catch { return null; } };
  const markSeen = () => { try { sessionStorage.setItem(seenKey, String(state.finished_at || "")); } catch { /* disabled */ } };
  ui.open.textContent = $("clean-title").textContent = L("정리(AI)", "Cleanup (AI)");
  ui.rerun.textContent = L("다시 판정", "Re-judge");
  ui.all.textContent = L("추천 전부", "All suggested");
  ui.close.textContent = L("닫기", "Close");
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
    if (!state.state) return L("아직 판정 안 함 — '다시 판정' 으로 시작", "Not judged yet — press Re-judge");
    if (state.state === "running") return L(`판정 중… ${secs(state.started_at)}초`, `Judging… ${secs(state.started_at)}s`);
    if (state.state === "applying") return L("적용 중…", "Applying…");
    if (state.state === "failed") return L(`실패: ${state.error || "?"}`, `Failed: ${state.error || "?"}`);
    const at = new Date((state.finished_at || 0) * 1000).toLocaleString();
    return L(`판정 ${at} · 고를 수 있는 항목 ${selectable().length}건`, `Judged ${at} · ${selectable().length} selectable`);
  }

  // 머리줄 오른쪽: 판정 중이면 돌아가는 표시와 초, 끝났고 아직 안 봤으면 후보 수
  function renderChip() {
    const secs = Math.max(0, Math.round(Date.now() / 1000 - (state.started_at || 0)));
    const unseen = state.state && !busy() && String(state.finished_at || "") !== seen();
    ui.chip.hidden = !(busy() || unseen) || ui.dialog.open;
    ui.chip.dataset.state = busy() ? "running" : state.state === "failed" ? "failed" : "done";
    const text = state.state === "running" ? L(`정리(AI) 판정 중 ${secs}초`, `Cleanup (AI) judging ${secs}s`)
      : state.state === "applying" ? L("정리 적용 중…", "Applying cleanup…")
      : state.state === "failed" ? L("정리(AI) 실패 · 보기", "Cleanup (AI) failed · view")
      : L(`🧹 정리 후보 ${selectable().length}건 · 보기`, `🧹 ${selectable().length} to clean up · view`);
    const spin = document.createElement("span");
    spin.className = "clean-spin";
    spin.setAttribute("aria-hidden", "true");
    ui.chip.replaceChildren(...(busy() ? [spin] : []), document.createTextNode(text));
    ui.open.disabled = busy();
  }

  function render() {
    renderChip();
    ui.status.textContent = statusText();
    ui.items.replaceChildren();
    for (const [kind, title] of [["worktree", "worktree"], ["tab", L("열린 탭", "Open tabs")]]) {
      const items = (state.items || []).filter((i) => i.kind === kind);
      const section = el("section");
      section.append(el("h3", `${title} (${items.length})`));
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
      section.append(list);
      ui.items.append(section);
    }
    ui.results.replaceChildren();
    if ((state.results || []).length) {
      ui.results.append(el("h3", L("적용 결과", "Apply results")));
      const list = el("ul");
      for (const r of state.results) list.append(el("li", `${r.ok ? "✓" : "·"} ${r.id.split(":").slice(1).join(":")}  ${r.message}`));
      ui.results.append(list);
    }
    ui.rerun.disabled = busy();
    ui.all.disabled = busy() || !selectable().length;
    ui.apply.disabled = busy() || !picked.size;
    ui.apply.textContent = confirming
      ? L(`확인: ${picked.size}건 적용`, `Confirm: apply ${picked.size}`)
      : L("고른 것 적용", "Apply selected");
    ui.apply.classList.toggle("clean-danger", confirming);
  }

  async function load() {
    try {
      const response = await fetch("/api/clean", {headers: {"X-Stoner-Token": token}, cache: "no-store"});
      if (!response.ok) throw new Error(String(response.status));
      state = await response.json();
    } catch (error) {
      state = {state: "failed", error: error.message};
    }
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

  ui.open.addEventListener("click", async () => {
    await load();
    if (busy()) return;
    if (state.state === "done" && String(state.finished_at || "") !== seen()) {
      openDialog();  // 아직 안 본 결과가 있으면 그것부터
      return;
    }
    await post("/api/clean/start", {});  // 뒤에서 판정 시작, 진행은 머리줄 표시로
  });
  ui.chip.addEventListener("click", openDialog);
  ui.close.addEventListener("click", () => {
    confirming = false;
    ui.dialog.close();
    render();
  });
  load();  // 다시 열었을 때도 진행 중·안 본 결과를 보여 줌
  ui.rerun.addEventListener("click", () => {
    picked.clear();
    confirming = false;
    post("/api/clean/start", {});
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
    post("/api/clean/apply", {ids: [...picked], confirm: true});
    picked.clear();
  });
})();
