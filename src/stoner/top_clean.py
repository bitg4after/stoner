"""stoner top 의 '정리(AI)': `stoner clean --ai` 미리보기를 백그라운드로 돌리고, 사용자가 고른 항목만 적용.

TUI(top.py)·웹(top_web.py)이 같은 상태 파일(DB 옆 top_clean.json)을 씀.
- 미리보기: 별도 프로세스(`python -m stoner.top_clean preview`)가 worktree 판정(gc·gcjudge)과 열린 탭 판정(tabjudge)을 모아 저장
- 고를 수 있는 항목 = `--apply` 가 지우거나 닫는 것만: worktree 는 확정(자동정리) 또는 AI 추천(AI 지워도 됨 + 잃을 것 없음),
  탭은 AI '닫아도 됨'. 보호·남김·직접 확인 항목은 보여 주기만 함
- 적용: 별도 프로세스(`... apply`)가 고른 것만 처리. 스냅샷을 새로 떠서 같은 규칙을 다시 확인하고, worktree 는 gc.remove
  (지우기 직전 git 재확인), 탭은 닫기 직전 화면·기록 재확인 (tabjudge.close_checked)"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from stoner import classify, i18n, store

_EN = {
    "정리(AI)": "Cleanup (AI)",
    "아직 판정 안 함 — R 로 시작": "not judged yet — press R to start",
    "판정 중… {n}초": "judging… {n}s",
    "(이전 판정 결과 — 새 판정이 끝나면 바뀜)": "(earlier judgment — replaced when the new one finishes)",
    "적용 중… {n}초": "applying… {n}s",
    "판정 {at} · 고를 수 있는 항목 {n}건": "judged {at} · {n} selectable",
    "실패: {msg}": "failed: {msg}",
    "R 다시 판정 · x 선택 · X 추천 전부 · F 실패만 선택 · a 적용 · Esc 닫기": "R re-judge · x select · X all suggested · F failed only · a apply · Esc close",
    "worktree": "worktrees", "열린 탭": "open tabs", "적용 결과": "apply results",
    "확정": "confirmed", "AI: 지워도 됨": "AI: safe to remove", "AI: 닫아도 됨": "AI: safe to close",
    "AI: 남김": "AI: keep", "AI: 직접 확인": "AI: check yourself", "보호": "protected", "AI 의견 없음": "no AI opinion",
    "없음": "none",
    "고른 항목 없음": "nothing selected",
    "고른 {n}건 적용? y 확인 · 다른 키 취소": "apply {n} selected? y to confirm · any other key cancels",
    "적용 시작 {n}건": "applying {n}",
    "취소": "cancelled",
    "이미 판정·적용 중": "already running",
    "summarizer 없음. 설정: stoner config set summarizer '<명령>'": "no summarizer. Set one: stoner config set summarizer '<command>'",
    "summarizer 가 승인한 값과 다름 → stoner config approve summarizer": "summarizer differs from the approved value → stoner config approve summarizer",
    "이미 없음": "already gone",
    "판정이 바뀌어 건너뜀": "skipped: verdict changed",
    "이미 닫힘": "already closed",
    "삭제": "removed",
    "건너뜀: {msg}": "skipped: {msg}",
    "닫음": "closed",
    "판정 결과가 없음": "no judgment to apply",
}
t = i18n.translator(_EN)

GROUPS = ("auto", "delete", "close", "keep", "check", "none", "protected")
LABELS = {"auto": "확정", "delete": "AI: 지워도 됨", "close": "AI: 닫아도 됨", "keep": "AI: 남김",
          "check": "AI: 직접 확인", "none": "AI 의견 없음", "protected": "보호"}


def state_path() -> Path:
    return store.db_path().parent / "top_clean.json"


def load() -> dict:
    try:
        return json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(state: dict) -> None:
    path = state_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return True


def status() -> dict:
    """지금 상태. 돌던 프로세스가 죽었으면 실패로 바꿔 보여 줌."""
    state = load()
    since = state.get("applied_at") or state.get("started_at") or 0
    if state.get("state") in ("running", "applying") and not _alive(state.get("pid")) \
            and ("pid" in state or time.time() - since > 30):  # pid 를 적기 전 잠깐은 돌고 있는 것으로 봄
        state = {**state, "state": "failed", "error": state.get("error") or "stopped"}
    return state


def busy() -> bool:
    return status().get("state") in ("running", "applying")


def _spawn(action: str, root: str, idle_days: int) -> int:
    from stoner import distribution
    proc = subprocess.Popen([distribution.python(), "-m", "stoner.top_clean", action, root, str(idle_days)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True, env={**os.environ, "STONER_NO_RECORD": "1"})
    return proc.pid


def start(root: str | None = None, idle_days: int = 14) -> dict:
    """미리보기를 백그라운드로 시작. 이미 돌고 있으면 그대로."""
    if busy():
        return status()
    old = status()
    state = {"state": "running", "started_at": time.time(), "items": [], "selected": [], "results": []}
    if old.get("state") == "done" and old.get("items"):  # 새 판정이 끝날 때까지 이전 결과를 흐리게 보여 줌
        state["previous"] = {"items": old["items"], "finished_at": old.get("finished_at")}
    save(state)
    state["pid"] = _spawn("preview", root or store.work_root(), idle_days)
    current = load()
    if current.get("state") == "running" and "pid" not in current:  # 자식이 먼저 끝냈으면 덮어쓰지 않음
        save({**current, "pid": state["pid"]})
    return status()


def retry_ids(state: dict) -> list[str]:
    allowed = {i["id"] for i in state.get("items", []) if i.get("selectable")}
    succeeded = {r["id"] for r in state.get("results", []) if r["ok"]}
    return list(dict.fromkeys(r["id"] for r in state.get("results", [])
                              if not r["ok"] and r.get("retryable", True)
                              and r["id"] in allowed and r["id"] not in succeeded))


def select(ids: list[str]) -> dict:
    """고른 항목 저장. 고를 수 없는 항목은 버림."""
    state = status()
    if state.get("state") != "done":
        return state
    allowed = {i["id"] for i in state.get("items", []) if i.get("selectable")}
    state["selected"] = [i for i in ids if i in allowed]
    save(state)
    return state


def apply(ids: list[str] | None = None, root: str | None = None, idle_days: int = 14) -> dict:
    """고른 항목 적용을 백그라운드로 시작. ids 를 주면 먼저 그것으로 고름."""
    state = status()
    if state.get("state") != "done":
        return state
    if ids is not None:
        state = select(ids)
    if not state.get("selected"):
        return state
    state = {**state, "state": "applying", "applied_at": time.time(), "results": []}
    save(state)
    state["pid"] = _spawn("apply", root or store.work_root(), idle_days)
    current = load()
    if current.get("state") == "applying" and "pid" not in current:
        save({**current, "pid": state["pid"]})
    return status()


# ---------- 자식 프로세스 ----------

def _command(conn) -> str:
    from stoner import worklog
    try:
        command = worklog.summarizer(conn)
    except SystemExit:
        raise RuntimeError(t("summarizer 가 승인한 값과 다름 → stoner config approve summarizer")) from None
    if not command:
        raise RuntimeError(t("summarizer 없음. 설정: stoner config set summarizer '<명령>'"))
    return command


def _short(root: Path, p: Path) -> str:
    return str(p.relative_to(root)) if root in p.parents else str(p)


def preview(root: str, idle_days: int = 14) -> list[dict]:
    from stoner import gc, gcjudge, snapshot, tabjudge
    conn = store.connect()
    try:
        command = _command(conn)
        snap = snapshot.gather(Path(root), idle_days)
        ask = [r for r in snap.rows if r.verdict.tier == classify.ASK]
        opinions = gcjudge.judge(ask, command)
        items = []
        for r in snap.rows:
            if r.verdict.tier not in (classify.AUTO, classify.ASK):
                continue
            op = opinions.get(str(r.wt.path))
            auto = r.verdict.tier == classify.AUTO
            items.append({
                "id": f"wt:{r.wt.path}", "kind": "worktree", "title": r.wt.ticket_key or r.wt.branch or "-",
                "where": _short(Path(root), r.wt.path),
                "group": "auto" if auto else (op["decision"] if op else "none"),
                "reason": i18n.tr("; ".join(r.verdict.reasons)) if auto or not op else op["reason"],
                "selectable": auto or (r.wt.repo not in snap.pr_failed and gc.likely(r, op)),
            })
        found, protected, infos, entries, ops = tabjudge.collect(conn, command)
        reasons = {tabjudge.key(tab): reason for tab, reason in protected}
        for tab in found:
            k = tabjudge.key(tab)
            op = ops.get(k)
            info = infos.get(k)
            item = {"id": f"tab:{k}", "kind": "tab", "title": tab.title, "where": f"{tab.kind} {tab.id}",
                    "group": "protected" if k in reasons else (op["decision"] if op else "none"),
                    "reason": reasons.get(k) or (op or {}).get("reason", ""),
                    "selectable": bool(op and op["decision"] == "close" and info)}
            if info:
                item["info"] = info
                item["resume"] = tabjudge.resume(info, store.resolve_session(conn, tab.session))
            items.append(item)
        return items
    finally:
        conn.close()


def apply_selected(root: str, ids: list[str], items: list[dict], idle_days: int = 14,
                   results: list | None = None) -> list[dict]:
    """고른 항목만 처리 → [{"id", "ok", "message"}]. 같은 규칙을 새 스냅샷으로 다시 확인.
    results 를 주면 거기에 하나씩 넣음 (진행 표시용으로 넣을 때마다 저장하는 목록)."""
    from stoner import gc, snapshot, tabjudge, worktree_tabs
    from stoner import sync as sync_mod
    by_id = {i["id"]: i for i in items}
    picked = [by_id[i] for i in ids if i in by_id and by_id[i].get("selectable")]
    results = results if results is not None else []
    removed = []
    wts = [i for i in picked if i["kind"] == "worktree"]
    root_p = Path(root)
    if wts:
        snap = snapshot.gather(root_p, idle_days)
        rows = {f"wt:{r.wt.path}": r for r in snap.rows}
        for item in wts:
            r = rows.get(item["id"])
            if not r:
                results.append({"id": item["id"], "ok": False, "retryable": False, "message": t("이미 없음")})
                continue
            auto = r.verdict.tier == classify.AUTO
            allowed = auto or (r.verdict.tier == classify.ASK and r.wt.repo not in snap.pr_failed
                               and item["group"] == "delete" and gc.likely(r, {"decision": "delete"}))
            if not allowed:
                results.append({"id": item["id"], "ok": False, "retryable": False, "message": t("판정이 바뀌어 건너뜀")})
                continue
            ok, msg = gc.remove(r)
            if ok:
                removed.append(r.wt.path)
                gc._record(r.wt.path, f"{'자동정리' if auto else 'AI 추천 정리'} {_short(root_p, r.wt.path)}", time.time())
            results.append({"id": item["id"], "ok": ok, "message": t("삭제") if ok else t("건너뜀: {msg}", msg=msg)})
        for tab in worktree_tabs.find(removed):  # 지운 worktree 에 붙은 탭 (clean --apply 와 같음)
            if tab.skip:
                results.append({"id": f"tab:{tab.kind}:{tab.id}", "ok": False, "message": t("건너뜀: {msg}", msg=tab.skip)})
                continue
            ok, msg = worktree_tabs.close(tab)
            results.append({"id": f"tab:{tab.kind}:{tab.id}", "ok": ok, "message": t("닫음") if ok else msg})
    tabs = [i for i in picked if i["kind"] == "tab"]
    if tabs:
        live = {f"tab:{tabjudge.key(x)}": x for x in worktree_tabs.find_all()}
        conn = store.connect()
        try:
            for item in tabs:
                tab = live.get(item["id"])
                if not tab:
                    msg = (worktree_tabs.t("herdr 관리 대상 탭을 확인할 수 없음")
                           if item["id"].startswith("tab:herdr:") else t("이미 닫힘"))
                    results.append({"id": item["id"], "ok": False, "retryable": False, "message": msg})
                    continue
                ok, msg = tabjudge.close_checked(conn, tab, item.get("info") or {})
                results.append({"id": item["id"], "ok": ok, "message": msg})
        finally:
            conn.close()
    if wts:
        conn = store.connect()
        try:
            with conn:
                sync_mod.sync(conn, snapshot.gather(root_p, idle_days))
        finally:
            conn.close()
    return results


def main(argv: list[str]) -> int:
    action, root, idle_days = argv[0], argv[1], int(argv[2])
    state = load()
    try:
        if action == "preview":
            state.update(state="done", items=preview(root, idle_days), selected=[], results=[], error=None)
            state.pop("previous", None)
        else:
            class Progress(list):  # 하나 처리할 때마다 저장 → 웹 머리줄이 '정리 중 n/m' 을 보여 줌
                def append(self, item):
                    super().append(item)
                    save({**load(), "results": list(self)})  # 파일의 pid 등은 그대로 두고 결과만

            state.update(state="done", results=list(apply_selected(root, state.get("selected") or [], state.get("items") or [],
                                                                   idle_days, Progress())), selected=[])
    except Exception as exc:  # 화면에 사유를 남기고 끝냄
        state.update(state="failed", error=str(exc) or type(exc).__name__)
    state["finished_at"] = time.time()
    state.pop("pid", None)
    save(state)
    return 0


# ---------- TUI ----------

def tui_lines(now: float) -> list:
    """top 상세 화면 줄. 고를 수 있는 항목은 kind='clean_item'."""
    from stoner.top import Item
    state = status()
    picked = set(state.get("selected") or [])
    out: list = [t("R 다시 판정 · x 선택 · X 추천 전부 · F 실패만 선택 · a 적용 · Esc 닫기"), ""]
    st = state.get("state")
    if not st:
        return out + [t("아직 판정 안 함 — R 로 시작")]
    if st == "running":
        out.append(t("판정 중… {n}초", n=int(now - state.get("started_at", now))))
    elif st == "applying":
        out.append(t("적용 중… {n}초", n=int(now - state.get("applied_at", now))))
    elif st == "failed":
        out.append(t("실패: {msg}", msg=state.get("error") or "?"))
    else:
        n = sum(1 for i in state.get("items", []) if i.get("selectable"))
        out.append(t("판정 {at} · 고를 수 있는 항목 {n}건",
                     at=time.strftime("%m-%d %H:%M", time.localtime(state.get("finished_at", now))), n=n))
    results = state.get("results") or []
    if results:
        out += ["", Item(t("적용 결과"), bold=True)]
        out += [f"  {'✓' if r['ok'] else '·'} {r['id'].split(':', 1)[1]}  {r['message']}" for r in results]
    shown = state.get("items", [])
    if st == "running" and (state.get("previous") or {}).get("items"):  # 판정 중엔 이전 결과를 참고로 (고를 수 없음)
        shown = [{**i, "selectable": False} for i in state["previous"]["items"]]
        out += ["", t("(이전 판정 결과 — 새 판정이 끝나면 바뀜)")]
    for kind, title in (("worktree", "worktree"), ("tab", "열린 탭")):
        items = [i for i in shown if i["kind"] == kind]
        out += ["", Item(f"{t(title)} ({len(items)})", bold=True)]
        if not items:
            out.append("  " + t("없음"))
        for group in GROUPS:
            for i in (x for x in items if x["group"] == group):
                box = ("[x]" if i["id"] in picked else "[ ]") if i.get("selectable") else "   "
                text = f"{box} {t(LABELS[group]):<14} {i['title'][:36]:<36} {i['where'][:40]:<40} {i['reason']}"
                out.append(Item(text, "clean_item" if i.get("selectable") else None, i["id"]))
    return out


def tui_key(app, key: int, line) -> bool:
    """상세 화면(kind='clean')의 키. 처리했으면 True."""
    confirm = getattr(app, "clean_confirm", False)
    app.clean_confirm = False
    if confirm:
        if key == ord("y"):
            state = apply(root=app.root)
            app.message = t("적용 시작 {n}건", n=len(state.get("selected") or []))
        else:
            app.message = t("취소")
        app.reload()
        return True
    if key == ord("R"):  # r 은 top 전체의 갱신 키
        app.message = t("이미 판정·적용 중") if busy() else ""
        start(app.root)
    elif key == ord("x") and line is not None and line.kind == "clean_item":
        picked = set(status().get("selected") or [])
        select(sorted(picked ^ {line.ref}))
    elif key == ord("F"):
        select(retry_ids(status()))
    elif key == ord("X"):
        state = status()
        every = [i["id"] for i in state.get("items", []) if i.get("selectable")]
        select([] if set(state.get("selected") or []) >= set(every) else every)
    elif key == ord("a"):
        n = len(status().get("selected") or [])
        if not n:
            app.message = t("고른 항목 없음")
        else:
            app.clean_confirm = True
            app.message = t("고른 {n}건 적용? y 확인 · 다른 키 취소", n=n)
    else:
        return False
    app.reload()
    return True


# ---------- 웹 ----------

def web(path: str, payload: dict, root: str | None) -> dict:
    """POST /api/clean/{start,apply}. apply 는 confirm: true 와 ids 가 있어야 함."""
    if path == "/api/clean/start":
        return start(root)
    if path == "/api/clean/apply":
        if not isinstance(payload, dict):
            raise ValueError("invalid")
        ids = payload.get("ids")
        if payload.get("confirm") is not True or not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ValueError("invalid")
        return apply(ids, root)
    raise KeyError(path)


def web_state() -> dict:
    """GET /api/clean: 상태 + 항목 (세션 정보는 빼고 보냄)."""
    state = status()
    return {"retry_ids": retry_ids(state), "state": state.get("state"), "error": state.get("error"), "started_at": state.get("started_at"),
            "finished_at": state.get("finished_at"), "applied_at": state.get("applied_at"),
            "selected": state.get("selected") or [],
            "results": state.get("results") or [],
            "items": [{k: v for k, v in i.items() if k != "info"} | {"label": t(LABELS[i["group"]])}
                      for i in state.get("items") or []],
            "previous_finished_at": (state.get("previous") or {}).get("finished_at"),
            "previous_items": [{k: v for k, v in i.items() if k != "info"} | {"label": t(LABELS[i["group"]])}
                               for i in (state.get("previous") or {}).get("items") or []]}


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
