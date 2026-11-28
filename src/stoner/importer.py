"""설치 전 기록 가져오기 (stoner import). 에이전트 대화 기록을 읽어 hook 이 남겼을 세션·worktree·PR 기록을 복원함.

- Claude: ~/.claude/projects/*/<세션 ID>.jsonl — 줄마다 cwd·timestamp, 도구 호출(tool_use)과 결과(tool_result)
- Codex: ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl — session_meta(ID·cwd), turn_context(cwd), 도구 호출과 결과
hook 과 같은 규칙(hook.candidate_paths·work_paths·created_prs)으로 worktree 와 PR 을 뽑음.
이미 hook 이 기록 중인 세션은 세션 행은 그대로 두고, 빠진 worktree 기록만 채움.
가져온 세션은 프로세스를 알 수 없어서 종료로 둠. 아직 살아 있으면 다음 hook 때 되살아남(hook.handle)."""
import glob
import json
import os
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from stoner import hook, i18n, store, titles

_EN = {
    "가져오는 중: Claude 대화 {c}개 · Codex 대화 {x}개 (최근 {days}일)": "importing: {c} Claude and {x} Codex conversations (last {days} days)",
    "가져옴: 새 세션 {new} · 기존 세션 보강 {old} · worktree 기록 {wt} · PR {pr} ({sec}초)":
        "imported: {new} new sessions · {old} existing sessions filled · {wt} worktree links · {pr} PRs ({sec}s)",
}
t = i18n.translator(_EN)


def _ts(value: str | None) -> float | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None
    except ValueError:
        return None


class Session:
    def __init__(self, sid: str, agent: str):
        self.sid, self.agent = sid, agent
        self.start_cwd = self.version = None
        self.started = self.last = self.prompt = None
        self.links: dict[str, dict] = {}  # worktree 경로 → first·last·touches·worked
        self.prs: dict[str, float] = {}

    def seen(self, ts: float | None) -> None:
        if ts:
            self.started = min(self.started or ts, ts)
            self.last = max(self.last or ts, ts)

    def tool(self, ts: float | None, cwd: str | None, name: str | None, tool_input) -> None:
        """hook 의 PostToolUse 한 번과 같게 처리."""
        if not ts or not cwd:
            return
        payload = {"cwd": cwd, "tool_name": name, "tool_input": tool_input}
        roots = {r for r in map(_root, hook.candidate_paths(payload)) if r}
        worked = {r for r in map(_root, hook.work_paths(payload)) if r} & roots
        for r in roots:
            link = self.links.setdefault(str(r), {"first": ts, "last": ts, "touches": 0, "worked": None})
            link["first"], link["last"] = min(link["first"], ts), max(link["last"], ts)
            link["touches"] += 1
            if r in worked:
                link["worked"] = max(link["worked"] or 0, ts)


_roots: dict[str, Path | None] = {}


def _root(path: Path) -> Path | None:
    key = str(path)
    if key not in _roots:
        _roots[key] = hook.worktree_root(path)
    return _roots[key]


def _text(value) -> str:
    """도구 결과를 글자로. Claude 는 문자열 또는 [{type: text, text}] 목록, Codex 는 문자열 또는 {output} JSON 문자열."""
    if isinstance(value, list):
        return "\n".join(_text(v.get("text") if isinstance(v, dict) else v) for v in value)
    if isinstance(value, dict):
        return _text(value.get("output") or value.get("text") or "")
    if isinstance(value, str) and value.startswith("{"):
        try:
            return _text(json.loads(value))
        except ValueError:
            pass
    return value if isinstance(value, str) else ""


def _pr_urls(command: str, output) -> list[str]:
    return hook.created_prs({"hook_event_name": "PostToolUse", "tool_name": "Bash",
                             "tool_input": {"command": command}, "tool_response": {"stdout": _text(output)}})


def read_claude(path: str) -> Session:
    s = Session(Path(path).stem, "claude")
    pending: dict[str, str] = {}  # gh pr create 를 실행한 tool_use id → 명령
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"timestamp"' not in line:
                continue
            if '"tool_use"' not in line and '"tool_result"' not in line and '"user"' not in line:
                continue  # 대부분인 응답 본문 줄은 파싱하지 않음 (대화 기록이 수백 MB)
            try:
                e = json.loads(line)
            except ValueError:
                continue
            ts, cwd = _ts(e.get("timestamp")), e.get("cwd")
            s.seen(ts)
            s.start_cwd = s.start_cwd or cwd
            s.version = s.version or e.get("version")
            content = (e.get("message") or {}).get("content")
            if e.get("type") == "user" and not e.get("isMeta") and (
                    isinstance(content, str) or any(c.get("type") == "text" for c in content or [] if isinstance(c, dict))):
                s.prompt = max(s.prompt or 0, ts or 0) or None
            for c in content if isinstance(content, list) else []:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "tool_use":
                    s.tool(ts, cwd, c.get("name"), c.get("input"))
                    cmd = (c.get("input") or {}).get("command")
                    if isinstance(cmd, str) and hook.GH_PR_CREATE_RE.search(cmd):
                        pending[c.get("id")] = cmd
                elif c.get("type") == "tool_result" and c.get("tool_use_id") in pending:
                    for url in _pr_urls(pending.pop(c["tool_use_id"]), c.get("content")):
                        s.prs.setdefault(url, ts)
    return s


def read_codex(path: str) -> Session | None:
    s, cwd = None, None
    pending: dict[str, str] = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            kind, p = e.get("type"), e.get("payload") or {}
            ts = _ts(e.get("timestamp"))
            if kind == "session_meta":
                s = Session(p.get("id") or p.get("session_id"), "codex")
                s.start_cwd = cwd = p.get("cwd")
                s.version = p.get("cli_version")
            if s is None:
                continue
            s.seen(ts)
            if kind == "turn_context" and p.get("cwd"):
                cwd = p["cwd"]
            if kind != "response_item":
                continue
            ptype = p.get("type")
            if ptype == "message" and p.get("role") == "user":
                s.prompt = max(s.prompt or 0, ts or 0) or None
            elif ptype in ("function_call", "custom_tool_call"):
                raw = p.get("arguments") if ptype == "function_call" else p.get("input")
                try:
                    tool_input = json.loads(raw) if ptype == "function_call" else {"input": raw}
                except (TypeError, ValueError):
                    tool_input = {"input": raw}
                s.tool(ts, (tool_input.get("workdir") if isinstance(tool_input, dict) else None) or cwd,
                       p.get("name"), tool_input)
                cmd = next((tool_input.get(k) for k in ("command", "cmd", "input") if tool_input.get(k)), "") \
                    if isinstance(tool_input, dict) else ""
                if "gh pr create" in (" ".join(map(str, cmd)) if isinstance(cmd, list) else str(cmd)):
                    pending[p.get("call_id")] = "gh pr create"  # 결과에 PR 주소가 있을 때만 생성으로 셈
            elif ptype in ("function_call_output", "custom_tool_call_output") and p.get("call_id") in pending:
                for url in _pr_urls(pending.pop(p["call_id"]), p.get("output")):
                    s.prs.setdefault(url, ts)
    return s


def _save(conn, s: Session) -> tuple[bool, int]:
    """(새 세션인지, 채운 worktree 기록 수)."""
    new = not store.session_exists(conn, s.sid)
    if new:
        conn.execute(
            "INSERT INTO agent_session (session_id, agent, agent_version, start_cwd, owner, host, started_at, "
            "last_seen_at, last_prompt_at, ended_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (s.sid, s.agent, s.version, s.start_cwd, store._owner(), store._host(), s.started, s.last, s.prompt, s.last))
        title, _ = titles.meta_for(s.sid, s.agent)
        if title:
            conn.execute("UPDATE agent_session SET title = ? WHERE session_id = ?", (title, s.sid))
    filled = 0
    for path, link in s.links.items():
        # 이미 있는 기록은 hook 이 실시간으로 남긴 것이 더 정확해서, 빠진 값만 채움
        cur = conn.execute(
            "INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, touches, worked_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(session_id, worktree_path) DO UPDATE SET "
            "first_seen_at = MIN(first_seen_at, excluded.first_seen_at), "
            "worked_at = COALESCE(worked_at, excluded.worked_at)",
            (s.sid, path, link["first"], link["last"], link["touches"], link["worked"]))
        filled += cur.rowcount
    for url, ts in s.prs.items():
        conn.execute("INSERT OR IGNORE INTO session_pr VALUES (?, ?, ?)", (s.sid, url, ts))
    return new, filled


def run(days: int, quiet: bool = False) -> dict:
    since = time.time() - days * 86400
    home = Path.home()
    claude = [p for p in glob.glob(str(home / ".claude/projects/*/*.jsonl")) if os.path.getmtime(p) >= since]
    codex = [p for p in glob.glob(str(home / ".codex/sessions/*/*/*/*.jsonl")) if os.path.getmtime(p) >= since]
    if not quiet:
        print(t("가져오는 중: Claude 대화 {c}개 · Codex 대화 {x}개 (최근 {days}일)", c=len(claude), x=len(codex), days=days))
    started = time.time()
    counts = defaultdict(int)
    conn = store.connect()
    for path, reader in [(p, read_claude) for p in claude] + [(p, read_codex) for p in codex]:
        s = reader(path)
        if not s or not s.sid or not s.started:
            continue
        with conn:
            new, filled = _save(conn, s)
        counts["new" if new else "old"] += 1
        counts["wt"] += filled
        counts["pr"] += len(s.prs)
    with conn:
        titles.refresh_all(conn)  # 백그라운드로 이어진 Claude 대화(continued-in)를 합침
    from stoner import tickets
    tickets.refresh_from_commits(conn, days)  # 가져온 기간의 커밋에 나온 티켓 키 확인 (report 분류용)
    tickets.refresh_descriptions(conn)
    tickets.refresh_todo(conn)
    tickets.refresh_pr_details(conn)
    conn.close()
    if not quiet:
        print(t("가져옴: 새 세션 {new} · 기존 세션 보강 {old} · worktree 기록 {wt} · PR {pr} ({sec}초)",
                new=counts["new"], old=counts["old"], wt=counts["wt"], pr=counts["pr"], sec=int(time.time() - started)))
    return dict(counts)
