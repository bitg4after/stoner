"""에이전트 hook 진입점. 어떤 오류도 에이전트를 막으면 안 되므로 항상 exit 0. 출력은 대기 메시지 주입 JSON 뿐.
에이전트 도구 호출마다 실행되므로, 자주 안 쓰는 모듈(agents·adapters·mailbox·subprocess)은 필요할 때만 불러옴."""
import json
import os
import re
import sys
import time
from pathlib import Path

from stoner import store, timing

PATH_KEYS = {"cwd", "workdir", "path", "file_path", "notebook_path", "new_cwd", "old_cwd"}
ABS_PATH_RE = re.compile(r"(?:(?<=\s)|(?<=^)|(?<=[='\"(]))(~/|/Users/|/private/|/tmp/|/Volumes/)[^\s'\"`;|&<>()]*")
PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.M)
PR_URL_RE = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
GH_PR_CREATE_RE =re.compile(r"(?:^|[\n;&|(])\s*(?:\w+=\S*\s+)*gh\s+pr\s+create\b")
# 작업 신호 (did_work): 커밋·push·새 worktree·새 브랜치. 셸 편집(sed 등)은 hook 이 못 알아봐서 커밋으로 봄
GIT_WORK_RE = re.compile(r"(?:^|[\n;&|(])\s*(?:\w+=\S*\s+)*git\s+(?:-[cC]\s+\S+\s+)*"
                         r"(?:commit|push|worktree\s+add|checkout\s+-[bB]|switch\s+-[cC])(?:\s|$)")
# 여기 쓴 파일은 작업으로 안 봄: 임시 파일(조회용 스크립트 등)과 Claude 가 스스로 남기는 기억·대화 기록 (~/.claude/projects)
SCRATCH_DIRS = ("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/")
# hookSpecificOutput.additionalContext 를 받는 이벤트 (각 에이전트 공식 문서 기준). Codex 는 Stop 미지원.
# Claude Stop 도 주입하지 않음: Stop hook 은 async 라 출력이 대화에 안 들어감. 여기서 '전달됨' 으로 표시하면
# 턴 끝 무렵 온 메시지를 깨우기 대기자(hook-wait)가 '이미 전달됨' 으로 보고 안 깨움 → 세션이 못 본 채 쉼
INJECT_EVENTS = {
    "claude": {"SessionStart", "UserPromptSubmit", "PostToolUse"},
    "codex": {"SessionStart", "UserPromptSubmit", "PostToolUse"},
}


def worktree_root(path: Path) -> Path | None:
    """가장 가까운 .git(파일 또는 디렉터리)이 있는 상위 디렉터리. 존재하지 않는 경로(새 파일)는 존재하는 상위부터 탐색."""
    p = path
    while not p.exists() and p != p.parent:
        p = p.parent
    if p.is_file():
        p = p.parent
    home = Path.home()
    while p != p.parent and p != home:
        if (p / ".git").exists():
            return p
        p = p.parent
    return None


def candidate_paths(payload: dict) -> list[Path]:
    cwd = Path(payload.get("cwd") or os.getcwd())
    found: list[Path] = [cwd]

    def add(raw: str) -> None:
        p = Path(os.path.expanduser(raw))
        found.append(p if p.is_absolute() else cwd / p)

    def walk(value, key=None) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, k)
        elif isinstance(value, list):
            for v in value:
                walk(v, key)
        elif isinstance(value, str):
            if key in PATH_KEYS and value:
                add(value)
            for m in ABS_PATH_RE.finditer(value):
                add(m.group(0))
            for m in PATCH_FILE_RE.finditer(value):
                add(m.group(1).strip())

    walk(payload.get("tool_input"))
    for key in ("new_cwd", "old_cwd"):
        if payload.get(key):
            add(payload[key])
    return found


def work_paths(payload: dict) -> list[Path]:
    """candidate_paths 중 '그 worktree 에서 작업함' 으로 볼 경로: 작업 위치(cwd), 파일 수정 도구의 대상, patch 대상.
    명령에 경로가 나오거나 파일을 읽기만 한 것은 참고로만 봄 (다른 작업을 하다 잠깐 들여다본 worktree 를 구분하려고)."""
    cwd = Path(payload.get("cwd") or os.getcwd())
    found: list[Path] = [cwd]
    if payload.get("new_cwd"):
        found.append(Path(os.path.expanduser(payload["new_cwd"])))
    return [p if p.is_absolute() else cwd / p for p in found] + edited_files(payload)


def edited_files(payload: dict) -> list[Path]:
    """파일 수정 도구의 대상과 patch 대상."""
    cwd = Path(payload.get("cwd") or os.getcwd())
    found: list[Path] = []
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict) and payload.get("tool_name") in WRITE_TOOLS:
        found += [Path(os.path.expanduser(tool_input[k])) for k in ("file_path", "notebook_path")
                  if isinstance(tool_input.get(k), str) and tool_input[k]]
    stack = [tool_input]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            stack += value.values()
        elif isinstance(value, list):
            stack += value
        elif isinstance(value, str):
            found += [Path(os.path.expanduser(m.group(1).strip())) for m in PATCH_FILE_RE.finditer(value)]
    return [p if p.is_absolute() else cwd / p for p in found]


def did_work(payload: dict) -> bool:
    """이 도구 호출이 조회가 아닌 실제 작업인지 → agent_session.work_at (직접 연 세션의 할 일 줄, tasks.add_direct).
    native/src/bin/hook.rs did_work 와 같음."""
    if payload.get("hook_event_name") != "PostToolUse":
        return False
    scratch = (*SCRATCH_DIRS, f"{Path.home()}/.claude/projects/")
    if any(not str(p).startswith(scratch) for p in edited_files(payload)):
        return True
    tool_input = payload.get("tool_input")
    command = (tool_input.get("command") or tool_input.get("cmd")) if isinstance(tool_input, dict) else None
    if isinstance(command, list):
        command = "\n".join(map(str, command))
    return isinstance(command, str) and GIT_WORK_RE.search(command) is not None


def agent_pid(agent: str) -> int | None:
    """hook 프로세스의 조상 중 에이전트 프로세스를 찾음 (중간에 sh 가 끼어 있음). 이 pid 는 --reassign 의 근거
    (mailbox.runs_under_session)라서 계보는 PATH 를 따르지 않는 proc.parent_of 로 읽음."""
    from stoner.proc import parent_of
    pid = os.getppid()
    for _ in range(6):
        found = parent_of(pid)
        if not found:
            return None
        ppid, comm = found
        name = Path(comm.strip()).name
        # Claude 백그라운드 세션은 프로세스 이름이 "claude bg-spare" 처럼 바뀌어 있음
        if name == agent or name.startswith(agent + " "):
            return pid
        pid = ppid
        if pid <= 1:
            return None
    return None


def agent_version(agent: str, pid: int | None) -> str | None:
    from stoner import agents
    from stoner.proc import run
    if agent == "claude" and os.environ.get("CLAUDE_CODE_EXECPATH"):
        m = agents.VERSION_RE.search(os.environ["CLAUDE_CODE_EXECPATH"])
        if m:
            return m.group(0)
    if pid:
        comm = run(["ps", "-o", "comm=", "-p", str(pid)], timeout=3)
        if comm:
            return agents._version(comm.strip())
    return None


def _mcp_created_pr(response) -> str | None:
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except ValueError:
            return None
    if isinstance(response, list):
        urls = {url for block in response if isinstance(block, dict) and block.get("type") == "text"
                if (url := _mcp_created_pr(block.get("text")))}
        return next(iter(urls)) if len(urls) == 1 else None
    if not isinstance(response, dict) or response.get("isError"):
        return None
    for key in ("html_url", "url"):
        url = response.get(key)
        if isinstance(url, str) and PR_URL_RE.fullmatch(url):
            return url
    for key in ("structuredContent", "content", "pull_request"):
        if (url := _mcp_created_pr(response.get(key))):
            return url
    return None


def created_prs(payload: dict) -> list[str]:
    """PR 을 만드는 도구 호출(gh pr create, GitHub MCP create_pull_request)의 결과에서 PR URL 추출."""
    if payload.get("hook_event_name") != "PostToolUse":
        return []
    # 셸 명령에서 실제로 실행되는 위치(줄 처음, && ; | 뒤)의 gh pr create 만 봄.
    # 파일 내용·스크립트 문자열·grep 패턴에 든 같은 글자는 PR 생성이 아님
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command") or tool_input.get("cmd") or "" if isinstance(tool_input, dict) else ""
    command = command if isinstance(command, str) else "\n".join(map(str, command))
    response = payload.get("tool_response") or ""
    if (payload.get("tool_name") or "").endswith("create_pull_request"):
        url = _mcp_created_pr(response)
        return [url] if url else []
    if not GH_PR_CREATE_RE.search(command):
        return []
    # gh pr create 는 만든 PR 주소 한 줄만 따로 찍음. 주소만 있는 줄 중 마지막 하나만 셈
    # (같은 명령의 다른 출력 — PR 목록·본문에 든 주소 — 은 세지 않음. 대화 기록에는 그 뒤에 안내 줄이 붙기도 함)
    text = response.get("stdout") or "" if isinstance(response, dict) else str(response)
    last = next((line.strip() for line in reversed(text.splitlines()) if PR_URL_RE.fullmatch(line.strip())), None)
    return [last] if last else []


def _may_have_mail(conn, session_id: str, now: float) -> bool:
    """이 세션이 받을 수도 있는 메시지가 있는지. 없으면 mailbox 를 불러오지 않음 (hook 의 대부분이 여기서 끝남).
    수신자 규칙은 mailbox._matches 와 같게 SQL 로 판정하되, 티켓은 경로에 키가 들어 있는지(LIKE)로 넉넉하게 봄.
    정확한 판정은 mailbox.pending_for 가 다시 함."""
    return conn.execute(
        "SELECT 1 FROM message m WHERE (m.expires_at IS NULL OR m.expires_at > ?2) AND m.sender != ?1 "
        "AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id AND d.session_id = ?1) AND ("
        " m.to_type = 'broadcast'"
        " OR (m.to_type = 'session' AND m.to_value = ?1)"
        " OR (m.to_type = 'agent' AND m.to_value = (SELECT agent FROM agent_session WHERE session_id = ?1))"
        " OR (m.to_type IN ('worktree', 'ticket') AND EXISTS (SELECT 1 FROM session_worktree sw"
        "     LEFT JOIN worktree w ON w.path = sw.worktree_path WHERE sw.session_id = ?1 AND ("
        "     sw.worktree_path = m.to_value OR w.work_unit_id = m.to_value"
        "     OR (m.to_type = 'ticket' AND instr(sw.worktree_path, m.to_value) > 0))))"
        ") LIMIT 1",
        (session_id, now)).fetchone() is not None


def _deliver_mail(conn, session_id: str, now: float) -> str | None:
    from stoner import mailbox
    pending = mailbox.claim_pending(conn, session_id, now, "hook-inject")
    if not pending:
        return None
    return mailbox.render(pending, conn)


RETRY_PID_EVENTS = ("SessionStart", "UserPromptSubmit")
UPDATE_NOTICE_EVERY = 24 * 3600


def _update_notice(conn, now: float) -> str | None:
    """업데이트가 있으면 세션 시작 때 에이전트에게 알림. 여러 세션에 반복되지 않게 하루 한 번만.
    hook 은 빨라야 해서 원격은 보지 않고 updates.check 가 저장한 결과만 읽음."""
    behind = int(store.get_setting(conn, "update_behind", "") or 0)
    # float: 0.2.33 까지 updates.notify_dispatcher 가 소수로 저장한 값이 남아 있음 (#463)
    if behind <= 0 or now - float(store.get_setting(conn, "update_notified_at", "") or 0) < UPDATE_NOTICE_EVERY:
        return None
    store.set_setting(conn, "update_notified_at", str(int(now)))  # Rust hook 과 같은 모양 (정수 초)
    from stoner import shared
    return shared.text("hook.update", n=behind)


def _report_nudge(conn, now: float) -> str | None:
    """주간 report 권유 (nudge.weekly). 다음 확인 시각 전에는 모듈도 불러오지 않음 (hot path).
    Rust hook 도 같은 시각만 보고, 지났거나 비었으면 여기로 넘김."""
    next_at = store.get_setting(conn, "report_nudge_next_at", "")
    if next_at.isdigit() and now < int(next_at):
        return None
    from stoner import nudge
    return nudge.weekly(conn, now)


# 턴이 끝난 이벤트 → agent_session.turn_ended_at (lanes.py). native/src/bin/hook.rs TURN_END_EVENTS 와 같음
TURN_END_EVENTS = ("Stop", "SessionEnd")
# Claude SessionStart sources that begin a new turn context. compact keeps the idle turn and its rewake waiter.
# native/src/bin/hook.rs CLAUDE_RESET_SOURCES 와 같음
CLAUDE_RESET_SOURCES = ("startup", "resume", "clear")
# waittab.CLEAR_EVENTS 와 같음 (native/src/bin/hook.rs WAIT_CLEAR_EVENTS 도)
WAIT_CLEAR_EVENTS = ("UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd")
WAIT_PENDING_SQL = "cleared_at IS NULL OR restore_failures BETWEEN 1 AND 2"  # waittab.PENDING_SQL


def _legacy_dispatcher_lineage(conn, session_id: str) -> tuple[int, dict[int, str | None]] | None:
    row = conn.execute(
        "SELECT pid FROM agent_session WHERE session_id = ? AND agent = 'claude' AND pid > 1 "
        "AND pid_start_id IS NULL AND ended_at IS NULL AND continued_in IS NULL", (session_id,),
    ).fetchone()
    if row:
        from stoner import mailbox
        if mailbox.is_dispatcher(conn, session_id):
            pid = row[0]
            chain = mailbox._ancestors(os.getppid())
            if pid in chain and all(chain.values()):
                # The first walk can see an old parent link and a new start ID.
                # Confirm both the identities and their nearest-first order before locking.
                confirmed = mailbox._ancestors(os.getppid())
                if tuple(confirmed.items()) == tuple(chain.items()):
                    return pid, confirmed
    return None


def _record_legacy_dispatcher_start(conn, session_id: str, pid: int, chain: dict[int, str | None]) -> None:
    from stoner import mailbox, proc

    # Use the existing hook write transaction so a concurrent registration or role change
    # cannot slip between the nearest-session check and the conditional write.
    if (mailbox.is_dispatcher(conn, session_id)
            and mailbox.runs_under_session(conn, session_id, chain, allow_legacy=True, warn_legacy=False)
            and proc.start_id(pid) == chain[pid]):
        conn.execute(
            "UPDATE agent_session SET pid_start_id = ? WHERE session_id = ? AND agent = 'claude' "
            "AND pid = ? AND pid_start_id IS NULL AND ended_at IS NULL AND continued_in IS NULL",
            (chain[pid], session_id, pid),
        )


def handle(agent: str, payload: dict, now: float) -> str | None:
    """기록 후, 주입 가능한 이벤트면 대기 메시지를 hook 출력 JSON 으로 반환."""
    session_id = payload.get("session_id")
    if not session_id:
        return None
    event = payload.get("hook_event_name", "")
    if event == "PreToolUse" and agent == "codex":
        # 넓게 프로세스 끄기와 (Top 버튼 승인이 켜진 동안) 다른 탭에 키 넣기만 거부 (메일은 다음 hook 에서 전달).
        # 그 밖의 권한 판정은 Codex 에 맡김
        from stoner import guard, guard_broadkill
        if denied := guard_broadkill.denial(payload):
            return denied
        # Check mail before a potentially long command. Leave tool permissions and wait state to their own hooks.
        with timing.measure("db_open"):
            conn = store.connect()
        try:
            if denied := guard.typing_refusal(conn, payload):
                return denied
            if not _may_have_mail(conn, session_id, now):
                return None
            with timing.measure("db_transaction"), conn:
                conn.execute("BEGIN IMMEDIATE")
                context = _deliver_mail(conn, session_id, now)
            if context:
                return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}},
                                  ensure_ascii=False)
            return None
        finally:
            conn.close()
    if event == "PreToolUse":  # 도구 제한 판정만 (기록은 PostToolUse 에서)
        from stoner import guard
        return guard.check_in_time(payload)  # 감시 시계: hook timeout(5초) 전에 끝냄
    with timing.measure("worktree_paths"):
        roots = {r for r in (worktree_root(p) for p in candidate_paths(payload)) if r}
        worked = {r for r in (worktree_root(p) for p in work_paths(payload)) if r} & roots
    with timing.measure("db_open"):
        conn = store.connect()
    in_herdr = os.environ.get("HERDR_ENV") == "1"
    cmux_surface = None if in_herdr else os.environ.get("CMUX_SURFACE_ID") or None
    legacy_lineage = None
    if agent == "claude" and event in ("UserPromptSubmit", "Stop"):
        # Probe the OS ancestry before the hook takes its usual write lock.
        legacy_lineage = _legacy_dispatcher_lineage(conn, session_id)
    with timing.measure("db_transaction"), conn:
        state = store.session_state(conn, session_id)
        if state is None:
            from stoner import agents
            pid = agent_pid(agent)
            store.insert_session(
                conn, session_id, agent, agent_version(agent, pid), agents.env_stack(dict(os.environ)),
                payload.get("cwd"), pid, now,
            )
        elif event != "SessionEnd" and not state[2] and (
                state[0] is not None or (state[1] and not store._alive(state[1]))
                or (agent == "claude" and event == "SessionStart")
                or (state[1] is None and event in RETRY_PID_EVENTS)):
            # 끈 세션을 같은 ID 로 다시 열면(resume) 종료 기록과 옛 pid 가 남아 있어서 되살림.
            # 다른 세션으로 합쳐진 옛 세션(continued_in)은 되살리지 않음.
            # 에이전트 프로세스를 못 찾은 세션(pid 없음)은 다시 찾기를 프롬프트·세션 시작 때만 함:
            # 도구 호출마다 찾으면 그때마다 ps 를 최대 6번 띄움
            store.revive_session(conn, session_id, agent_pid(agent))
        elif state[2] and event == "UserPromptSubmit":
            # 백그라운드로 옮겨 새 ID 로 이어진 뒤 옛 ID 로는 프롬프트가 안 옴 → 오면 옛 ID 를 다시 열어 쓰는 것
            store.reopen_continued(conn, session_id, agent_pid(agent))
        if state is not None and (event == "SessionStart" or (in_herdr and event != "SessionEnd" and not state[2])):
            # Codex can run a turn hook after resuming even when SessionStart was missed.
            from stoner import agents
            store.set_terminal_env(conn, session_id, agents.env_stack(dict(os.environ)), cmux_surface)
        claude_reset = agent == "claude" and event == "SessionStart" and payload.get("source") in CLAUDE_RESET_SOURCES
        if agent == "claude" and (event in TURN_END_EVENTS or event == "UserPromptSubmit" or claude_reset):
            request = None
            if event == "UserPromptSubmit":
                launch = conn.execute(
                    "SELECT w.handoff_id FROM spawned_work w JOIN agent_session s USING (session_id) "
                    "WHERE w.session_id = ? AND w.handoff_id IS NOT NULL "
                    "AND s.last_prompt_at IS NULL AND s.turn_ended_at IS NULL",
                    (session_id,),
                ).fetchone()
                if launch:
                    from stoner.ingress import WORK_PROMPT
                    if payload.get("prompt") in WORK_PROMPT.values():
                        request = launch[0]
            conn.execute("UPDATE agent_session SET choice_turn_request = ?, claude_stop_pending = ? "
                         "WHERE session_id = ?", (request, event == "Stop", session_id))
        with timing.measure("db_session_touch"):
            store.touch_session(conn, session_id, now, prompt=event == "UserPromptSubmit", ended=event == "SessionEnd",
                                turn_end=event in TURN_END_EVENTS,
                                socket_path=os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET"),
                                # top 의 cmux 이동에 씀 (알림은 adapters.cmux_surface_of)
                                cmux_surface=cmux_surface)
            store.touch_worktrees(conn, session_id, roots, now, worked)
            if did_work(payload):
                conn.execute("UPDATE agent_session SET work_at = ? WHERE session_id = ? AND work_at IS NULL", (now, session_id))
        if legacy_lineage:
            _record_legacy_dispatcher_start(conn, session_id, *legacy_lineage)
        if event == "PostToolUse":  # M1c: renew the lease only when one active assignment can be inferred
            from stoner import assignment
            assignment.renew_on_tool_use(conn, session_id)
        for url in created_prs(payload):
            conn.execute("INSERT OR IGNORE INTO session_pr VALUES (?, ?, ?)", (session_id, url, now))
        if event in ("UserPromptSubmit", "SessionEnd") or claude_reset:
            from stoner import adapters
            adapters.stop_waiter(conn, session_id)
        if agent == "codex" and event == "Stop":
            # Codex 는 Claude 의 asyncRewake 가 없음 → 쉬는 중이라고 기록만 하고, 메시지가 오면 listen 이 codex queue 로 전달
            from stoner import adapters
            adapters.codex_wait(conn, session_id, now)
        prompt_id = None
        if event == "UserPromptSubmit":
            from stoner import guard
            guard.on_prompt(conn, session_id, payload.get("prompt"), now)
            prompt_id = guard.record_prompt(conn, session_id, payload.get("prompt"), now)
        context = []
        if event == "UserPromptSubmit" and prompt_id:
            from stoner import shared
            context.append(shared.text("hook.terminal_prompt", id=prompt_id))
        # Codex 는 MCP 서버·셸에 자기 세션 ID 를 알려 주지 않아서, 메시지 도구에 넘길 값을 대화에 직접 알려 줌
        if agent == "codex" and event == "SessionStart":
            from stoner import shared
            launch_id = os.environ.get("STONER_LAUNCH_ID")
            if launch_id and payload.get("cwd") and payload.get("source", "startup") == "startup":
                store.claim_codex_launch(conn, launch_id, session_id, payload["cwd"], now)
            if payload.get("source") == "resume" and os.environ.get("STONER_DISPATCH_RESUME"):
                from stoner import dispatcher_resume
                if not dispatcher_resume.claim(conn, session_id, payload.get("cwd"), now):
                    context.append(dispatcher_resume.t("재개 인증 실패 — CLI 배정 표시가 비활성화됩니다."))
            context.append(shared.text("hook.codex_session", session_id=session_id))
        elif agent == "claude" and event == "SessionStart" and payload.get("cwd"):
            from stoner import lease_failover
            lease_failover.claim_replacement(conn, session_id, session_id, payload["cwd"], agent, now)
        if event == "SessionStart" and event in INJECT_EVENTS.get(agent, ()) and (notice := _update_notice(conn, now)):
            context.append(notice)
        if event == "SessionStart" and event in INJECT_EVENTS.get(agent, ()) and (nudge := _report_nudge(conn, now)):
            context.append(nudge)
        if event in INJECT_EVENTS.get(agent, ()):
            with timing.measure("mailbox"):
                if _may_have_mail(conn, session_id, now) and (mail := _deliver_mail(conn, session_id, now)):
                    context.append(mail)
            if event == "SessionStart":
                from stoner import autonomy
                policy = autonomy.start_context(conn, session_id, now, source=payload.get("source"))
                if policy and not any(policy in part for part in context):
                    context.append(policy)
    _clear_wait_after_record(conn, session_id, event, payload, now)
    if agent == "codex" and event == "Stop":
        from stoner import adapters
        adapters.codex_turn_end(conn, session_id, payload, now)
    conn.close()
    if event in ("PostToolUse", "PostToolUseFailure") and payload.get("tool_name") == "Bash":
        from stoner import scope  # M3: 범위 안 push 의 결과를 listen 에 알림 (Rust stoner-hook 은 push 후보를 여기로 넘김)
        scope.on_tool_result(payload)
    if not context:
        return None
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n\n".join(context)}},
                      ensure_ascii=False)


def _clear_wait_after_record(conn, session_id: str, event: str, payload: dict, now: float) -> None:
    # 사용자가 답함 → 옮긴 탭 되돌림 (Rust stoner-hook 은 기록이 있으면 여기로 넘김). 기록이 있을 때만 waittab 을 불러옴 (hot path)
    if event in WAIT_CLEAR_EVENTS and conn.execute(
            f"SELECT 1 FROM session_wait WHERE session_id = ? AND ({WAIT_PENDING_SQL})", (session_id,)).fetchone():
        with timing.measure("waittab_clear"):
            from stoner import waittab
            waittab.clear(conn, session_id, now, event=event, tool_use_id=payload.get("tool_use_id"),
                          input_key=waittab.input_key(payload), cwd=payload.get("cwd"))


def codex_stop_after_record() -> None:
    """Internal entry point for the side effects of a Stop already committed by Rust."""
    from contextlib import closing
    from stoner import adapters

    payload, now = json.load(sys.stdin)
    session_id = payload["session_id"]
    with closing(store.connect()) as conn:
        _clear_wait_after_record(conn, session_id, "Stop", payload, now)
        adapters.codex_turn_end(conn, session_id, payload, now)


def _read_stdin() -> str:
    buf = getattr(sys.stdin, "buffer", None)  # 로캘과 상관없이 UTF-8 (시험은 StringIO)
    return buf.read().decode("utf-8", "replace") if buf else sys.stdin.read()


def _emit(output: str) -> None:
    """판정을 표준 출력에 씀. 이유에 든 글자(짝 없는 surrogate)나 로캘 때문에 못 쓰면 ASCII 로 — 못 쓴 거부는 통과가 됨."""
    try:
        print(output, flush=True)
    except UnicodeError:
        print(json.dumps(json.loads(output.encode("utf-8", "replace"))), flush=True)


def _skimmed(raw: str) -> dict:
    """JSON 으로 못 읽은 입력에서 권한 생략 세션의 PreToolUse 인지만 글자로 봄 (Rust hook 의 skim_bypass 와 같음)."""
    import re
    if re.search(r'"hook_event_name"\s*:\s*"PreToolUse"', raw) and \
            re.search(r'"permission_mode"\s*:\s*"bypassPermissions"', raw):
        return {"hook_event_name": "PreToolUse", "permission_mode": "bypassPermissions"}
    return {}


def _prompts_skipped(agent: str, payload) -> bool:
    """권한 확인 생략(bypassPermissions) 세션의 PreToolUse 인지 (codex 의 PreToolUse 는 메일과 guard_broadkill 만 봄)."""
    return (agent != "codex" and isinstance(payload, dict) and payload.get("hook_event_name") == "PreToolUse"
            and payload.get("permission_mode") == "bypassPermissions")


def _refusal(e: Exception) -> str:
    try:
        from stoner import guard
        return guard.refusal(e)
    except Exception:  # noqa: BLE001 — guard 를 불러오지 못해 여기 왔을 수 있음: 그래도 거부는 냄
        return json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "Blocked: the Stoner guard could not check this call. / 확인하지 못해 실행하지 않음"}},
            ensure_ascii=False)


def _call_note(payload, refused: bool) -> str:
    """오류 기록 머리줄에 붙일 세션 앞 8자리·도구·결과 (명령은 남기지 않음)."""
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "PreToolUse":
        return ""
    return f" {str(payload.get('session_id'))[:8]} {payload.get('tool_name')} {'거부' if refused else '무응답'}"


def main(agent: str) -> None:
    if os.environ.get("STONER_NO_RECORD"):  # stoner 가 직접 띄운 에이전트(report 요약 등)는 기록하지 않음
        sys.exit(0)
    started = time.monotonic()
    payload: dict = {}
    answered = False
    try:
        with timing.capture() as timings:
            with timing.measure("read_payload"):
                raw = _read_stdin()
                try:
                    payload = json.loads(raw or "{}")
                except Exception:
                    payload = _skimmed(raw)  # 못 읽는 입력이라도 권한 생략 세션인지는 알아야 거부함
                    raise
            output = handle(agent, payload, time.time())
            if output:
                _emit(output)
            answered = True
        if (ms := (time.monotonic() - started) * 1000) >= 200:  # 평소에는 incident 를 불러오지도 않음
            from stoner import incident
            incident.check_slow("hook", ms, {str(payload.get("hook_event_name") or "?"): ms}, timings=timings)
    except Exception as e:  # 판정 실패는 무응답 (= Claude Code 평소 권한 판정). stoner 가드 확인창은 0.2.9 에서 뺌
        refused = not answered and _prompts_skipped(agent, payload)
        if refused:  # 이어받을 판정이 없어 무응답이면 그대로 실행됨 → 거부. 기록보다 먼저 답함
            _emit(_refusal(e))
        import traceback
        from stoner import incident
        from stoner.channels import redact
        incident.record_exc("hook")
        log = store.db_path().parent / "hook-errors.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(redact(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {agent}{_call_note(payload, refused)}\n{traceback.format_exc()}"))
    sys.exit(0)
