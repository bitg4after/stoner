"""stoner MCP 서버 (stdio, JSON-RPC 2.0). Claude·Codex 가 공통으로 쓰는 에이전트용 API.
의존성 없이 MCP 의 최소 메서드(initialize, tools/list, tools/call)만 구현."""
import json
import os
import sys
import time

from stoner import adapters, agents, engine_capabilities, features, mailbox, remote, report, shared, store, tags

PROTOCOL_VERSION = "2025-06-18"
ROOT = store.work_root()

t = shared.text


def tools() -> list[dict]:
    """도구 정의는 shared/mcp_tools.json (Rust stoner-mcp 와 같은 정본)."""
    return shared.mcp_tools()


def _session(args: dict) -> str | None:
    return args.get("session") or os.environ.get("CLAUDE_CODE_SESSION_ID")


def _who(conn, now, tag: str | None = None) -> str:
    """tag: 실제로 작업한 작업 단위에 이 태그가 붙은 세션만. 세션 줄 끝에 그 태그들을 붙임"""
    unit_tags = tags.by_unit(conn)
    worked: dict[str, set[str]] = {}
    for sid, unit in conn.execute(
            "SELECT sw.session_id, w.work_unit_id FROM session_worktree sw JOIN worktree w ON w.path = sw.worktree_path "
            "WHERE sw.worked_at IS NOT NULL AND w.is_base = 0"):
        worked.setdefault(sid, set()).update(unit_tags.get(unit, []))
    name = tags.clean(tag) if tag else None
    rows = conn.execute(
        "SELECT s.session_id, s.agent, s.agent_version, s.env_stack, s.pid, s.ended_at, s.last_seen_at, "
        "GROUP_CONCAT(w.worktree_path, ', ') FROM agent_session s "
        "LEFT JOIN session_worktree w USING (session_id) GROUP BY s.session_id ORDER BY s.last_seen_at DESC").fetchall()
    live = agents.live_sessions()
    ids = store.live_ids(conn, live)
    lines = []
    for sid, agent, version, env, pid, ended, seen, paths in rows:
        mine = worked.get(sid, set())
        if store.is_live(live, ids, agent, sid, ended, pid) and (not name or name in mine):
            short = ", ".join(p.removeprefix(ROOT + "/") for p in (paths or "").split(", ") if p)
            lines.append(f"{sid}  {agent} {version or '?'} ({env or '-'})  {report.ago(seen, now)}  {short}"
                         + (f"  {tags.label(sorted(mine))}" if mine else ""))
    return "\n".join(lines) or t("mcp.no_live")


def _tag_new_notice(conn, spec: str | None) -> str:
    return "\n" + tags.new_notice(conn, tags.parse_new(spec)[0]) if spec else ""


ROUTINE_FIELDS = {
    "send": {"body", "to", "reply_to", "kind", "subject", "ticket", "refs", "tags", "choices"},
    "memo": {"body", "title", "kind", "ticket", "for_user"},
    "memo_edit": {"id", "body", "title", "kind"},
    "memo_done": {"id", "undo"},
    "tag": {"action", "tags", "ticket", "task", "name"},
    "goal": {"action", "name", "key_result", "evidence"},
}


def _routine_operation(conn, request: dict) -> tuple[str, dict]:
    operation = request.get("operation")
    arguments = request.get("arguments", {})
    sender = _session(request)
    if not sender or not store.session_exists(conn, sender):
        raise ValueError(t("mcp.session_required"))
    if not isinstance(operation, str) or operation not in ROUTINE_FIELDS or not isinstance(arguments, dict):
        raise ValueError(t("mcp.routine_restricted"))
    if arguments.keys() - ROUTINE_FIELDS[operation]:
        raise ValueError(t("mcp.routine_restricted"))
    action = arguments.get("action") or "list"
    if (operation == "tag" and action not in ("list", "show", "add", "remove")) or (
            operation == "goal" and action not in ("list", "show", "check")):
        raise ValueError(t("mcp.routine_restricted"))
    if operation.startswith("memo") and arguments.get("kind") not in (None, "note", "pending", "done"):
        raise ValueError(t("mcp.routine_restricted"))
    return operation, {**arguments, "session": sender}


def call(name: str, args: dict) -> str:
    conn = store.connect()
    now = time.time()
    try:
        # stoner 가 띄운 Codex 작업 세션: SessionStart hook 이 안 돌면(hook 검토 대기 등) 예약 ID 가 실제 ID 와 안 이어져
        # 넘긴 handoff 가 inbox 에 안 보임 → 첫 도구 호출에서 이음 (hook.py 와 같은 조건: 예약된 ID·같은 폴더·유효 기간 안)
        launch, sid = os.environ.get("STONER_LAUNCH_ID"), _session(args)
        # A goal lookup must not claim a launch, change an assignment or deliver a handoff.
        operation = args.get("operation") if name == "routine" else name
        fields = args.get("arguments", {}) if name == "routine" else args
        looking_up_goal = operation == "goal" and isinstance(fields, dict) and (fields.get("action") or "list") in ("list", "show")
        if launch and sid and launch != sid and not looking_up_goal:
            with conn:
                if not store.session_exists(conn, sid) and conn.execute(
                        "SELECT 1 FROM codex_launch WHERE launch_id = ?", (launch,)).fetchone():
                    store.insert_session(conn, sid, "codex", None, [], os.getcwd(), None, now)  # hook 이 남겼을 기록
                if store.claim_codex_launch(conn, launch, sid, os.getcwd(), now):
                    # hook 이 했을 전달을 여기서: 밀린 메시지를 전달 처리해야 inbox 에 보임
                    mailbox.claim_pending(conn, sid, now, "mcp-claim")
        routine = name == "routine"
        if routine:
            name, args = _routine_operation(conn, args)
        features.gate_tool(conn, name)  # 꺼진 확장 도구: 켜는 법 한 줄을 도구 오류로 돌려줌
        if name == "status":
            from stoner import memo, tasks
            if args.get("ticket"):
                return report.status(conn, now, ROOT, args.get("ticket"))
            board = tasks.render(conn, now, args.get("tag"))  # 사용자 요청 할 일표가 맨 위 (tag 면 그 태그 할 일만)
            if not args.get("tag") and (waits := memo.waiting_section(conn, now)):  # 메모에만 남은 결정 대기
                board += "\n\n" + waits
            if args.get("tag") and not args.get("board"):
                return board + "\n\n" + report.status(conn, now, ROOT, tag=args.get("tag"))
            return board if args.get("board") else board + "\n\n" + report.status(conn, now, ROOT)
        if name == "task":
            from stoner import memo, tasks
            action = args.get("action") or "list"
            if action == "heartbeat":  # M1c: renew this session's lease on one task/epoch (own transaction)
                try:
                    return tasks.heartbeat(conn, args.get("id") or "", args.get("epoch"), _session(args))
                except KeyError as e:
                    raise ValueError(e.args[0]) from None
            with conn:
                if action == "set":
                    try:
                        task = tasks.update(conn, args.get("id") or "", now, state=args.get("state"),
                                            next_step=args.get("next"), owner=args.get("owner"), title=args.get("title"),
                                            caller=_session(args), handoff=args.get("handoff"))
                    except KeyError as e:  # KeyError 는 '모르는 도구' 로 보이므로 도구 실패로 바꿈
                        raise ValueError(e.args[0]) from None
                    return f"#{task.id} {task.title} · {task.state}" + (f" · {task.next_step}" if task.next_step else "")
                if action == "add":
                    tid = tasks.add(conn, args.get("title") or args.get("id") or "", now,
                                    owner=args.get("owner") or _session(args), state=args.get("state") or "working",
                                    next_step=args.get("next"), source_id=args.get("source"),
                                    handoff_id=args.get("handoff"))
                    return f"#{tid}"
            return tasks.render(conn, now)
        if name == "who":
            return _who(conn, now, args.get("tag"))
        if name == "tag":
            action = args.get("action") or "list"
            if action == "list":
                return tags.listing(conn, ROOT) or t("mcp.tag_none")
            words = {"define": [args.get("name"), args.get("description")], "show": [args.get("name")],
                     "retire": [args.get("name")], "rename": [args.get("name"), args.get("to")],
                     "merge": [args.get("name"), args.get("to")]}.get(action, args.get("tags") or [])
            return tags.command(conn, action, words, now, caller=_session(args), root=ROOT, cwd=os.getcwd(),
                                ticket=args.get("ticket"), task_refs=[args["task"]] if args.get("task") else [],
                                edit=bool(args.get("edit")), via="mcp")
        if name == "goal":
            from stoner import goals
            return goals.command(conn, args.get("action") or "list", args.get("name"), now, caller=_session(args),
                                 root=ROOT, desired=args.get("desired_state"), due=args.get("due"),
                                 krs=args.get("key_results") or [], epic=args.get("epic"),
                                 kr_rm=args.get("remove_key_results") or [], seq=args.get("key_result"),
                                 evidence=args.get("evidence"))
        if name == "send":
            sender = _session(args) or "user"
            kind = args.get("kind", "event")
            to = args.get("to", "") if routine or args.get("reply_to") else args["to"]
            if "choices" in args and (not args.get("reply_to") or args["choices"] is None):
                raise ValueError("choices requires a reply and an object")
            to_type, _, to_value = (to.partition(":") if to != "broadcast" else ("broadcast", "", None))
            ticket = args.get("ticket")
            reassign = bool(args.get("reassign")) and not routine  # handoff 만 의미 있음 (tasks.on_send)
            follow_up = args.get("follow_up")
            if follow_up is not None and (routine or isinstance(follow_up, bool) or not isinstance(follow_up, int)):
                raise ValueError("follow_up must be a task number (not in a routine)")
            if follow_up is not None and (kind != "handoff" or args.get("reply_to") or to_type == "new"):
                from stoner import tasks as task_mod
                raise ValueError(task_mod.t("--follow-up 은 handoff 에만"))
            scope = args.get("scope") or []
            if scope and (routine or not isinstance(scope, list) or not all(isinstance(x, str) for x in scope)):
                raise ValueError("scope must be a list of 'push'/'pr' (not in a routine)")
            lineage = mailbox._ancestors(os.getpid()) if reassign or follow_up is not None else None
            verified = mailbox.sender_verified(conn, sender, lineage, warn_legacy=not reassign)
            if args.get("reply_to"):
                # 원 발신자가 external:<채널> 이면 그 채널로, 자기 자신이면 원 메시지의 받는 곳으로 (#233)
                target = mailbox.reply_target(conn, args["reply_to"], sender)
                if not target:
                    raise ValueError(t("mcp.reply_denied", id=args["reply_to"]))
                kind, (to_type, to_value, orig_ticket) = "reply", target
                ticket = ticket or orig_ticket
            local_reply = to_type == "top" and to_value and to_value == args.get("reply_to")
            if routine and not (local_reply or (to_type == "session" and to_value) or (to_type, to_value) == ("role", "dispatcher")):
                raise ValueError(t("mcp.routine_restricted"))
            # M8 강제: CLI send --require 와 같은 판정·모드 (engine_capabilities.send_plan·refusal·warn_dispatcher)
            required = [] if routine else engine_capabilities.normalize(args.get("require") or [])
            if required and to_type == "new":  # 아직 없는 세션은 판정할 수 없음 (CLI 와 같음)
                raise ValueError(engine_capabilities.t(engine_capabilities.REQUIRE_WITH_NEW))
            light = args.get("light", False)
            if not isinstance(light, bool):
                raise ValueError("light must be a boolean")
            goal, tag_names = args.get("goal_orchestrator"), args.get("tags") or []
            if goal is not None and (routine or args.get("reply_to") or follow_up is not None
                                     or to_type not in ("new", "session")):
                raise ValueError("goal_orchestrator requires to=new or session:<id> (not with reply_to, follow_up or in a routine)")
            if to_type == "new":
                from stoner import ingress
                if args.get("asks"):
                    raise ValueError(remote.t("--ask 는 채널로 보내는 글에만"))
                try:
                    msg_id, notice = ingress.handoff_new(conn, sender, to_value, args["body"], now, kind=kind,
                                                      subject=args.get("subject"), ticket_key=ticket,
                                                      refs=args.get("refs", []), engine=args.get("engine"), light=light,
                                                      model=args.get("model"), effort=args.get("effort"),
                                                      tags=args.get("tags") or [],
                                                      tag_new=args.get("tag_new"), sender_verified=verified,
                                                      goal_orchestrator=goal,
                                                      reassign=reassign, lineage=lineage, scope=scope)
                except ingress.OutsideRoot as e:  # S9: 사용자가 승인 대화에서 한 번 허락할 수 있게 (CLI 와 같음)
                    if reassign:  # 승인 카드가 재배정 의도를 못 실어서 카드 전에 거절 (CLI 와 같음)
                        raise ValueError(str(e) + " · " + mailbox.t(mailbox.REASSIGN_OUTSIDE_ROOT)) from None
                    if scope:  # 카드가 승인 범위를 못 실음 (CLI 와 같음)
                        raise ValueError(str(e) + " · " + mailbox.t(mailbox.SCOPE_OUTSIDE_ROOT)) from None
                    if args.get("tag_new"):
                        raise
                    from stoner import oprequest
                    rid = oprequest.request_launch(conn, sender, str(e.path), args["body"], now,
                                                   subject=args.get("subject"), ticket_key=ticket,
                                                   refs=tuple(args.get("refs") or ()), engine=e.profile.engine, model=e.profile.model,
                                                   effort=e.profile.effort, profile_in_card=True,
                                                   tags=tuple(args.get("tags") or ()),
                                                   sender_verified=verified)
                    raise ValueError(str(e) + oprequest.refusal_note(rid)) from None
                return t("mcp.sent", id=msg_id) + "\n" + notice + _tag_new_notice(conn, args.get("tag_new"))
            if "engine" in args or "model" in args:
                raise ValueError("engine and model require to=new")
            if "effort" in args:
                raise ValueError("effort requires to=new")
            if "light" in args:
                raise ValueError("light requires to=new")
            r = mailbox.via_dispatcher(conn, sender, to_type, to_value or None, args["body"], args.get("reply_to"))
            herdr = adapters.herdr_agents() if required else None  # 외부 명령은 쓰기 잠금 밖에서 (CLI 와 같음)
            plan, warning = None, ""
            if goal is not None:
                from stoner import goals
                lead = goals.orchestrator_target(conn, sender, kind, r.to_type, r.to_value, verified)

            def judge() -> dict:
                p = engine_capabilities.send_plan(conn, sender=sender, kind=kind, to_type=to_type,
                                                  to_value=to_value or None, routed=r, required=required,
                                                  refs=args.get("refs") or [], herdr=herdr)
                if reason := engine_capabilities.refusal(p):
                    raise ValueError(reason)  # 메시지를 만들지 않음 (트랜잭션을 되돌림)
                return p

            with conn:
                if goal is not None:
                    tag_names = [*tag_names, goals.register_orchestrator(conn, goal, lead, now, replace=True)]
                if required:  # 판정·저장·재판정을 한 쓰기 트랜잭션에서 (CLI 와 같음)
                    if not conn.in_transaction:
                        conn.execute("BEGIN IMMEDIATE")
                    plan = judge()
                ask_notes: list[str] = []
                msg_id = mailbox.send(conn, kind=kind, sender=sender, to_type=r.to_type, to_value=r.to_value,
                                      body=r.body, now=now, subject=args.get("subject"), ticket_key=ticket,
                                      refs=args.get("refs", []), reply_to=args.get("reply_to"), tags=tag_names,
                                      tag_new=args.get("tag_new"), sender_verified=verified, reassign=reassign, lineage=lineage,
                                      choices=args.get("choices"), follow_up=follow_up, scope=scope, notes=ask_notes)
                remote.attach_asks(conn, msg_id, args.get("asks") or [], r.to_type, notes=ask_notes)
                if plan:
                    plan = judge()  # 저장 직후 실제 수신자로 다시 판정 (판정 뒤 들어온 세션도 이 메시지를 받으므로)
                    engine_capabilities.record_plan(conn, msg_id, plan)  # L4 가 실행 시점에 이 판정으로 다시 확인
                    if plan["enforcement"]["verdict"] == "warn":
                        warning = "\n" + engine_capabilities.warning_line(plan)
                        engine_capabilities.warn_dispatcher(conn, plan, sender)
                pushed = [] if local_reply else adapters.push(conn, now)
            from stoner import codextab
            if closed := codextab.send_notice(conn, kind, r.to_type, r.to_value):
                ask_notes.append(closed)
            return (t("mcp.sent", id=msg_id) + "".join(f"\n  {s[:8]}: {res}" for s, res in pushed)
                    + "".join(f"\n{x}" for x in ask_notes) + (f"\n{r.notice}" if r.notice else "") + warning + _tag_new_notice(conn, args.get("tag_new")))
        if name == "report":
            import contextlib
            import io
            from datetime import date
            from stoner import digest
            kind = args["kind"]
            if kind == "receipt":
                from stoner import receipt
                day = lambda k: date.fromisoformat(args[k]) if args.get(k) else None  # noqa: E731
                out = str(store.data_dir() / "reports" / "receipt-{start}-{end}.html")
                with contextlib.redirect_stdout(io.StringIO()):  # stdout 은 MCP 통신선이라 막음
                    data, path = receipt.run(day("from"), day("to"), args.get("days"), "html", out,
                                             bool(args.get("summarize")), bool(args.get("open")),
                                             short_prompts=bool(args.get("short_prompts")),
                                             show_user=bool(args.get("show_user")))
                return t("mcp.report_html", path=path) + "\n\n" + receipt.render_markdown(data)
            out = str(store.data_dir() / "reports" / f"{kind}-{{date}}.html")
            with contextlib.redirect_stdout(io.StringIO()) as printed:  # stdout 은 MCP 통신선이라 막음
                data = digest.run(kind, date.today(), bool(args.get("prev")), "html", out, False,
                                  summarize=bool(args.get("summarize")), open_=bool(args.get("open")))
            path = next((line.split(": ", 1)[1] for line in printed.getvalue().splitlines() if ": /" in line), "")
            return t("mcp.report_html", path=path) + "\n\n" + digest.render_work_markdown(data)
        if name == "memo" and any(key in args for key in ("slack_url", "previous_url", "remind_at")):
            from stoner import ingress, memo, slack_memo
            if args.keys() - {"session", "slack_url", "previous_url", "remind_at", "title", "body", "kind", "for_user"}:
                raise ValueError(t("mcp.routine_restricted"))
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                if not sid or not ingress.is_active_dispatcher(conn, sid) or not (
                        mailbox.sender_verified(conn, sid) or mailbox.codex_cli_sender_verified(conn, sid)):
                    raise ValueError(t("mcp.routine_restricted"))
                mid = slack_memo.save(conn, url=args.get("slack_url"), title=args.get("title"), body=args.get("body"),
                                      kind=args.get("kind"), author=sid, now=now, previous_url=args.get("previous_url"),
                                      remind_at=args.get("remind_at"))
            return memo.line(memo.get(conn, mid), now, ROOT)
        if name in ("memo", "memos", "memo_done", "memo_edit"):
            from stoner import memo
            if routine and name in ("memo_edit", "memo_done"):
                # Keep the check and the existing memo mutation in the same transaction.
                conn.execute("BEGIN IMMEDIATE")
                old = memo.get(conn, int(args["id"]))
                if old and old.kind == "approved":
                    raise ValueError(t("mcp.routine_restricted"))
            until = memo.parse_until(args["until"], now) if args.get("until") else None
            fields = {"kind": args.get("kind") or None, "source": args.get("source") or None, "until": until}
            if name in ("memo", "memo_edit"):
                body, title = args["body"], args.get("title")
                if name == "memo" and not (isinstance(title, str) and title.strip()):  # 새 메모는 제목 필수
                    raise ValueError(t("mcp.memo_title_required"))
                content = memo.with_title(body, title)
                if name == "memo":
                    mid = memo.add(conn, content, now, author=_session(args), ticket=args.get("ticket"), cwd=os.getcwd(),
                                   for_user=args.get("for_user") is True, **fields)
                    saved = memo.get(conn, mid)
                    result = t("mcp.memo_saved")
                else:
                    saved = memo.edit(conn, int(args["id"]), content, now=now, **fields)
                    result = t("mcp.memo_updated")
                hint = memo.long_line_hint(body, title)
                return "\n".join(part for part in (result, memo.line(saved, now, ROOT), hint) if part)
            if name == "memo_done":
                return memo.line(memo.done(conn, int(args["id"]), now, undo=bool(args.get("undo")),
                                           source=fields["source"], until=until), now, ROOT)
            if args.get("id") is not None:
                mid = int(args["id"])
                found = memo.get(conn, mid)
                return memo.full(found, now, ROOT) if found else memo.t("메모 #{id} 없음", id=mid)
            if args.get("by_kind"):
                return memo.by_kind(conn, now, ROOT, ticket=args.get("ticket"))
            rows = memo.find(conn, include_done=bool(args.get("include_done")), unit=args.get("ticket"),
                             query=args.get("query"), kind=args.get("kind") or None)
            return memo.listing(rows, now, ROOT) or t("mcp.memo_none")
        if name == "search":
            from stoner import search
            hits = search.find(args["query"], days=args.get("days"), agent=args.get("agent"), limit=args.get("limit") or 20)
            return search.render(hits, now)
        if name == "inbox":
            sid = _session(args)
            if not sid:
                return t("mcp.session_required")
            items = mailbox.inbox(conn, sid)
            lines = []
            for m, _, acked in items:
                state = t("mcp.read") if acked else t("mcp.unread")
                head = f"#{m.id} [{m.kind}/{m.state}] {state} from {mailbox.display_sender(m.sender)}"
                suffix, original = mailbox.head_marks(conn, m)
                lines.append(head + suffix)
                if original:
                    lines.append(original)
                lines.extend(mailbox.metadata_lines(None, m.subject, m.tags))
                lines.extend(f"    {line}" for line in mailbox.body_with_choices(conn, m.id, m.body).splitlines())
                if task_line := mailbox.assignment_line(conn, m):  # M1b: Rust stoner-mcp inbox 도 같은 줄
                    lines.append(task_line)
                if line := mailbox.scope_line(conn, m):  # Rust stoner-mcp inbox 도 같은 줄
                    lines.append(line)
            from stoner import autonomy
            if any(m.kind == "handoff" for m, *_ in items) and (policy := autonomy.context(conn, sid)):
                lines.append(policy)
            lines.extend(mailbox.handoff_lines(conn, [m for m, *_ in items]))  # #244 (Rust stoner-mcp inbox 도 같은 줄)
            return "\n".join(lines) or t("mcp.inbox_empty")
        if name == "bug_draft":
            from stoner import bugreport
            return bugreport.agent_draft(args.get("description", ""), args.get("incident"), _session(args))
        if name == "ack":
            sid = _session(args)
            if not sid:
                return t("mcp.session_required")
            with conn:
                mailbox.ack(conn, args["id"], sid, now, args.get("state"))
            return t("mcp.acked", id=args["id"]) + (f" → {args['state']}" if args.get("state") else "")
        raise KeyError(name)
    except ValueError as e:
        from stoner import assignment
        assignment.record_refusal(conn, e, now)  # M6: a refused stale or expired writer (already rolled back)
        raise
    finally:
        conn.close()


def handle(req: dict) -> dict | None:
    method, rid = req.get("method"), req.get("id")
    if rid is None:  # notification (notifications/initialized 등)
        return None
    if method == "initialize":
        from stoner import install
        version = install.code_identity()["version"] or "unknown"
        result = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "stoner", "version": version},
                  "instructions": t("mcp.instructions")}
    elif method == "tools/list":
        conn = store.connect()
        try:
            result = {"tools": features.visible_tools(conn, tools())}  # 꺼진 확장의 도구는 안 보임
        finally:
            conn.close()
    elif method == "tools/call":
        params = req.get("params") or {}
        from stoner import incident
        name, started = None, time.monotonic()
        try:  # params 가 dict 가 아니어도 여기서 잡혀 도구 오류로 돌려줌
            name = params.get("name")
            text, is_error = call(name, params.get("arguments") or {}), False
        except KeyError as e:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": t("mcp.unknown", e=e)}}
        except features.Disabled as e:  # 꺼진 확장: 사건이 아니라 안내
            text, is_error = str(e), True
        except Exception as e:  # 도구 실패는 결과로 돌려줌
            incident.record_exc(f"mcp:{name}")
            text, is_error = t("mcp.error", e=e), True
        ms = (time.monotonic() - started) * 1000
        incident.check_slow(f"mcp:{name}", ms, {str(name): ms})
        result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": t("mcp.unsupported", method=method)}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


STARTED = time.time()
_stale_cache: list = [0.0, None]  # (확인 시각, 안내) — 30초에 한 번만 파일을 봄


def _installed_instead(module, started: float, brew_prefix=None) -> str | None:
    """#234: 이 프로세스가 불러온 stoner 코드(module)가 지금 설치본과 다르면 설치된 버전 ('?' = 모름). 같으면 None.
    - Homebrew: opt 링크(brew_prefix)가 가리키는 버전 폴더가 module 이 든 버전 폴더와 다름 (업그레이드 뒤 옛 Cellar 로 도는 중)
    - 공통: module 폴더가 없어짐, 또는 그 안 코드가 시작 뒤 바뀜 (같은 경로에 새 버전이 깔림)"""
    from pathlib import Path

    from stoner import install, stale
    module = Path(module)
    if brew_prefix is not None:
        current = (Path(brew_prefix) / "libexec").resolve()
        if not str(module.resolve()).startswith(str(current) + os.sep):
            return current.parent.name if current.exists() else "?"
    if not module.is_dir():
        return "?"
    if stale.code_mtime(module) > started + 1:
        return install._version_of(module) or "?"
    return None


def stale_notice(now: float | None = None) -> str | None:
    """오래 떠 있는 이 Python MCP 서버가 옛 코드면 도구 결과 끝에 붙일 안내. 한 번짜리(Rust 가 넘긴 요청)는 해당 없음."""
    from pathlib import Path

    import stoner
    from stoner import distribution
    now = time.time() if now is None else now
    if now - _stale_cache[0] < 30:
        return _stale_cache[1]
    notice = None
    try:
        module = Path(stoner.__file__).parent
        if (installed := _installed_instead(module, STARTED, distribution.brew_prefix())) is not None:
            notice = t("mcp.stale_server", version=stoner_version(), installed=installed)
    except Exception:  # noqa: BLE001 — 안내용이라 실패해도 도구 결과는 그대로
        notice = None
    _stale_cache[:] = [now, notice]
    return notice


_VERSION_AT_START: list = []


def stoner_version() -> str:
    """시작할 때 불러온 코드의 버전 (뒤에 파일이 바뀌어도 그대로)"""
    if not _VERSION_AT_START:
        from stoner import install
        _VERSION_AT_START.append(install.code_identity()["version"] or "?")
    return _VERSION_AT_START[0]


def _with_notice(resp: dict, notice: str) -> dict:
    if isinstance(content := (resp.get("result") or {}).get("content"), list):
        content.append({"type": "text", "text": notice})
    elif isinstance(err := resp.get("error"), dict) and isinstance(err.get("message"), str):
        err["message"] += "\n\n" + notice
    return resp


def main() -> None:
    stoner_version()  # 시작 때 버전을 잡아 둠
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            resp = handle(req)
        except json.JSONDecodeError:
            req, resp = None, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        if resp is not None and isinstance(req, dict) and req.get("method") == "tools/call" \
                and (notice := stale_notice()):
            resp = _with_notice(resp, notice)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
