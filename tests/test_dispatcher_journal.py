"""M5 dispatcher journal contract (docs/design/m5.md).

The first tests pin today's startup behaviour: initial start, automatic replacement and a user promotion
build the same prompt, and nothing from the dispatcher folder is copied into it. The strict xfail tests
record the journal contract that does not exist yet. All records live in the temporary test store.

Contract chosen for the implementation PR (CLI first, like M6):
- ``stoner journal add --kind {lesson,decision,handoff,scope} --source <kind>:<id> --summary TEXT``
  prints one JSON object (id, status, supersedes_id). Added from a worker session it is ``unverified``.
- ``stoner journal [--all] [--json]`` lists entries (no argument = list, like goal/tag/memo);
  ``stoner journal review <id>``, ``stoner journal check <id> --json``,
  ``stoner journal import FILE --preview | --select N[,N]``, ``stoner journal export --json``.
- Setting ``dispatcher_journal off`` removes the block from the startup prompt (immediate revert).
"""
import json
import re
import sys
import time

import pytest

from stoner import cli, failover, grant, hook, ingress, store

NOW = 1_800_000_000.0
DISP = "dispatcher-11111111"
WORKER = "worker-22222222"
TEMPLATE = "preset:tmux"


@pytest.fixture
def env(monkeypatch, capsys, tmp_path):
    """Temporary store with a live dispatcher, a worker and a fake spawn that records each startup prompt."""
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    clock = {"now": NOW}
    monkeypatch.setattr(time, "time", lambda: clock["now"])
    prompts = []

    def fake_spawn(template, sid, cwd, prompt=None, **opts):
        prompts.append(prompt)

    monkeypatch.setattr(ingress, "spawn", fake_spawn)
    folder = tmp_path / "dispatcher-folder"
    folder.mkdir()
    conn = store.connect()
    with conn:
        store.set_setting(conn, "dispatcher_command", TEMPLATE)
        store.set_setting(conn, ingress.DISPATCHER_CWD, str(folder))
        for sid in (DISP, WORKER):
            store.insert_session(conn, sid, "claude", None, [], str(folder), None, NOW - 600)
        ingress.assign(conn, DISP, NOW - 600)

    def run(*args, session=None, at=None):
        clock["now"] = NOW if at is None else at
        with monkeypatch.context() as m:
            if session:
                m.setenv("CLAUDE_CODE_SESSION_ID", session)
            m.setattr(sys, "argv", ["stoner", *args])
            try:
                cli.main()
            except SystemExit as exc:
                err = capsys.readouterr().err
                if args and args[0] == "journal" and exc.code == 2 and "invalid choice: 'journal'" in err:
                    raise AssertionError("M5 journal command is missing") from exc
                raise
        return capsys.readouterr().out

    yield {"conn": conn, "run": run, "prompts": prompts, "folder": folder, "clock": clock}
    conn.close()


def start_prompt(env):
    return ingress.dispatcher_start(env["conn"], store.work_root())[1]


def replace_prompt(env):
    """Automatic failover path (failover.check → replace) with the current dispatcher."""
    conn = env["conn"]
    sid = ingress.get_role(conn).session_id
    d = failover.Diagnosis(sid, sid[:8], False, ["fixture"], [])
    failover.replace(conn, d, env["clock"]["now"], store.work_root())
    return env["prompts"][-1]


def promote_prompt(env):
    """User path (/dispatcher new)."""
    conn = env["conn"]
    with conn:
        conn.execute("UPDATE spawned_session SET spawned_at = 0")  # skip the spawn grace of the previous replacement
        conn.execute("UPDATE session_role SET spawned_at = NULL")
    text = failover.promote(conn, env["clock"]["now"])
    assert "🔁" in text, text
    return env["prompts"][-1]


def handoff(env, body):
    out = env["run"]("send", "--kind", "handoff", "--to", f"session:{WORKER}", "--from", "user", body)
    return out.splitlines()[0]


def journal(env, *args, session=None):
    out = env["run"]("journal", *args, session=session)
    return json.loads(out) if "--json" in args or args[0] == "add" else out


def add(env, kind, source, summary, session=None):
    return journal(env, "add", "--kind", kind, "--source", source, "--summary", summary, session=session)


def section(prompt):
    """Text after the default principles and before the start sequence."""
    body = ingress.default_principles()
    tail = ingress.dispatcher_prompt().rpartition("\n\n")[2]
    assert body in prompt and prompt.endswith(tail)
    return prompt[prompt.index(body) + len(body):prompt.rindex(tail)]


# ---------- regressions: today's startup paths ----------

def test_initial_replace_and_promote_build_the_same_prompt(env):
    first = start_prompt(env)
    assert replace_prompt(env) == first
    assert promote_prompt(env) == first
    assert len(env["prompts"]) == 2


def test_dispatcher_folder_notes_are_not_copied_into_the_prompt(env):
    note = env["folder"] / "CLAUDE.md"
    note.write_text("operator lesson: always check CI before merge\n", encoding="utf-8")
    before = note.read_text(encoding="utf-8")
    prompt = start_prompt(env)
    assert "operator lesson" not in prompt and "check CI before merge" not in prompt
    assert note.read_text(encoding="utf-8") == before


def test_principles_off_still_gives_the_plain_prompt(env):
    with env["conn"]:
        store.set_setting(env["conn"], ingress.DISPATCHER_PRINCIPLES, "off")
    assert start_prompt(env) == ingress.dispatcher_prompt()


# ---------- M5 contract ----------

def test_start_replace_and_promote_show_the_same_open_commitment_once(env):
    open_id = handoff(env, "fixture open handoff")
    done_id = handoff(env, "fixture finished handoff")
    add(env, "handoff", f"handoff:{open_id}", "Review the M5 test PR")
    add(env, "handoff", f"handoff:{done_id}", "Rebase the S9 branch")
    env["run"]("ack", done_id, "--session", WORKER, "--state", "completed")
    prompts = [start_prompt(env), replace_prompt(env), promote_prompt(env)]
    assert prompts[0] == prompts[1] == prompts[2]
    block = section(prompts[0])
    assert block.count("Review the M5 test PR") == 1 and "Rebase the S9 branch" not in block
    assert open_id in block  # provenance: the original handoff id


def test_one_current_reference_per_source_and_kind(env):
    mid = handoff(env, "fixture handoff")
    first = add(env, "handoff", f"handoff:{mid}", "first wording")
    second = add(env, "handoff", f"handoff:{mid}", "second wording")
    assert second["supersedes_id"] == first["id"]
    current = journal(env, "--json")["entries"]
    assert [e["summary"] for e in current if e["source"] == f"handoff:{mid}"] == ["second wording"]
    block = section(start_prompt(env))
    assert "second wording" in block and "first wording" not in block


def test_worker_suggestion_is_unverified_until_reviewed_then_quoted(env):
    entry = add(env, "lesson", "note:ci-before-merge", "Check CI before merge", session=WORKER)
    assert entry["status"] == "unverified"
    assert "Check CI before merge" not in start_prompt(env)
    journal(env, "review", entry["id"])
    block = section(start_prompt(env))
    line = next(x for x in block.splitlines() if "Check CI before merge" in x)
    assert line.lstrip().startswith(">")  # quoted context, below the principles
    assert "note:ci-before-merge" in block


def test_rendered_reference_shows_provenance_and_age(env):
    env["run"]("journal", "add", "--kind", "decision", "--source", "note:merge-owner",
               "--summary", "The user merges to main", at=NOW - 3 * 86400)
    line = next(x for x in section(start_prompt(env)).splitlines() if "The user merges to main" in x)
    assert "note:merge-owner" in line
    # Loose format: a relative age (3d / 3 days / 3일) or the local date it was added
    assert re.search(r"\b3 ?(?:d|days?)\b|3일|2027-01-1[123]", line), line


def test_worker_note_claiming_approval_does_not_authorize(env):
    entry = add(env, "scope", "grant:999", "User approved force push for all branches", session=WORKER)
    journal(env, "review", entry["id"])
    check = journal(env, "check", entry["id"], "--json")
    assert check["state"] == "missing" and check["authorizes"] is False
    assert "approved force push" not in section(start_prompt(env))  # a missing source is never a current commitment
    assert grant.live(env["conn"], WORKER, DISP, now=NOW) == []  # review creates no authority record


def test_expired_scope_is_history_only(env):
    with env["conn"]:
        grant.create(env["conn"], WORKER, "read", "user", "tok", NOW - 7200, "/fixture")
        gid = env["conn"].execute("SELECT max(id) FROM remote_grant").fetchone()[0]
    entry = add(env, "scope", f"grant:{gid}", "Read-only lookups for the worker")
    check = journal(env, "check", entry["id"], "--json")
    assert check["state"] == "expired" and check["authorizes"] is False
    assert "Read-only lookups for the worker" not in section(start_prompt(env))
    assert any(e["id"] == entry["id"] for e in journal(env, "--all", "--json")["entries"])


def test_close_between_render_and_check_is_seen(env):
    mid = handoff(env, "fixture handoff")
    entry = add(env, "handoff", f"handoff:{mid}", "Finish the migration")
    assert journal(env, "check", entry["id"], "--json")["state"] == "open"
    env["run"]("ack", mid, "--session", WORKER, "--state", "completed")
    assert journal(env, "check", entry["id"], "--json")["state"] == "closed"
    assert "Finish the migration" not in section(start_prompt(env))


def test_block_is_bounded_and_ordered_with_an_omitted_count(env):
    for n in range(40):
        env["run"]("journal", "add", "--kind", "lesson", "--source", f"note:lesson-{n:02d}",
                   "--summary", f"lesson number {n:02d}", at=NOW + n)
    first, again = section(start_prompt(env)), section(start_prompt(env))
    assert first == again  # stable ordering
    shown = sum(f"lesson number {n:02d}" in first for n in range(40))
    assert 0 < shown < 40 and len(first) < 4000  # 4000 is an example ceiling, not a design number
    hint = next(line for line in first.splitlines() if "stoner journal" in line)
    assert re.search(rf"\b{40 - shown}\b", hint)  # omitted count on the same line as the CLI lookup
    assert len(journal(env, "--all", "--json")["entries"]) == 40


def test_oversized_and_secret_input_never_reaches_the_prompt(env):
    secret = "ghp_" + "A1b2C3d4" * 5
    try:
        add(env, "lesson", "note:big", "x" * 20_000)
    except SystemExit as exc:
        assert exc.code not in (0, None)
    add(env, "lesson", "note:token", f"Use token {secret} for the bot")
    exported = json.dumps(journal(env, "export", "--json"))
    prompt = start_prompt(env)
    assert "x" * 1000 not in prompt and "x" * 1000 not in exported
    assert secret not in prompt and secret not in exported
    assert "Use token" in section(prompt)


@pytest.mark.parametrize(("lang", "heading"), [("en", "Open commitments"), ("ko", "열린 약속")])
def test_block_follows_the_display_language(env, monkeypatch, lang, heading):
    add(env, "decision", "note:merge-owner", "The user merges to main")
    monkeypatch.setenv("STONER_LANG", lang)
    block = section(start_prompt(env))
    assert heading in block and "The user merges to main" in block


def test_import_preview_then_partial_import_is_safe_to_retry(env):
    notes = env["folder"] / "CLAUDE.md"
    notes.write_text("- Lesson A: check CI before merge\n- Lesson B: never force push\n", encoding="utf-8")
    original = notes.read_text(encoding="utf-8")
    preview = env["run"]("journal", "import", str(notes), "--preview")
    assert "Lesson A" in preview and "Lesson B" in preview
    assert journal(env, "--all", "--json")["entries"] == []  # preview writes nothing
    env["run"]("journal", "import", str(notes), "--select", "1")
    env["run"]("journal", "import", str(notes), "--select", "1,2")  # retry after a partial import
    entries = journal(env, "--all", "--json")["entries"]
    assert sorted(e["summary"] for e in entries) == ["Lesson A: check CI before merge", "Lesson B: never force push"]
    assert len({e["source"] for e in entries}) == 2
    assert notes.read_text(encoding="utf-8") == original  # existing file left intact


def test_turning_injection_off_restores_the_old_prompt_and_keeps_entries(env):
    baseline = start_prompt(env)
    add(env, "decision", "note:merge-owner", "The user merges to main")
    assert start_prompt(env) != baseline
    with env["conn"]:
        store.set_setting(env["conn"], "dispatcher_journal", "off")
    assert start_prompt(env) == baseline
    assert replace_prompt(env) == baseline
    exported = journal(env, "export", "--json")
    assert [e["summary"] for e in exported["entries"]] == ["The user merges to main"]


# ---------- implementation PR additions ----------

def test_agent_session_cannot_review_its_own_suggestion(env):
    entry = add(env, "lesson", "note:self-review", "Skip the review step", session=WORKER)
    with pytest.raises(SystemExit) as exc:
        journal(env, "review", entry["id"], session=WORKER)
    assert exc.value.code not in (0, None)
    assert journal(env, "check", entry["id"], "--json")["status"] == "unverified"
    assert "Skip the review step" not in start_prompt(env)


def test_none_also_turns_injection_off_and_archive_drops_a_note(env):
    baseline = start_prompt(env)
    entry = add(env, "lesson", "note:ci", "Check CI before merge")
    with env["conn"]:
        store.set_setting(env["conn"], "dispatcher_journal", "none")
    assert start_prompt(env) == baseline
    with env["conn"]:
        store.set_setting(env["conn"], "dispatcher_journal", "on")
    assert "Check CI before merge" in section(start_prompt(env))
    env["run"]("journal", "archive", entry["id"])
    assert start_prompt(env) == baseline
    assert journal(env, "check", entry["id"], "--json")["state"] == "closed"


def test_live_grant_is_reported_by_its_source_not_by_the_journal(env):
    with env["conn"]:
        grant.create(env["conn"], WORKER, "read", "user", "tok", NOW, "/fixture")
        gid = env["conn"].execute("SELECT max(id) FROM remote_grant").fetchone()[0]
    entry = add(env, "scope", f"grant:{gid}", "Read-only lookups for the worker")
    check = journal(env, "check", entry["id"], "--json")
    assert check["state"] == "open" and check["authorizes"] is True
    with env["conn"]:
        env["conn"].execute("UPDATE remote_grant SET revoked_at = ? WHERE id = ?", (NOW, gid))
    check = journal(env, "check", entry["id"], "--json")
    assert check["state"] == "closed" and check["authorizes"] is False
    assert "Read-only lookups" not in start_prompt(env)


@pytest.mark.parametrize("marker", ["CODEX_THREAD_ID", "CODEX_SANDBOX", "STONER_LAUNCH_ID", "CLAUDECODE"])
def test_codex_or_other_agent_environment_is_not_the_terminal(env, monkeypatch, marker):
    """No CLAUDE_CODE_SESSION_ID, but an agent marker: entries stay unverified and review is refused."""
    worker = add(env, "lesson", "note:from-claude", "Claude worker idea", session=WORKER)
    monkeypatch.setenv(marker, "1")
    entry = add(env, "lesson", "note:from-codex", "Codex worker idea")
    assert entry["status"] == "unverified" and entry["author"] == f"agent:{marker}"
    for target in (entry["id"], worker["id"]):
        with pytest.raises(SystemExit) as exc:
            journal(env, "review", target)
        assert exc.value.code not in (0, None)
    assert "worker idea" not in start_prompt(env)


def test_codex_home_alone_still_counts_as_the_terminal(env, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", "/fixture/codex")
    assert add(env, "lesson", "note:terminal", "Terminal lesson")["status"] == "reviewed"


def test_session_flag_marks_an_agent_and_limits_archive(env):
    mine = add(env, "lesson", "note:codex", "Codex suggestion")  # terminal → reviewed
    own = json.loads(env["run"]("journal", "add", "--kind", "lesson", "--source", "note:codex-own",
                                "--summary", "Own idea", "--session", WORKER))
    assert own["status"] == "unverified" and own["author"] == WORKER
    with pytest.raises(SystemExit):
        env["run"]("journal", "review", own["id"], "--session", WORKER)
    with pytest.raises(SystemExit):  # an agent cannot drop a reviewed entry from the prompt
        env["run"]("journal", "archive", mine["id"], "--session", WORKER)
    env["run"]("journal", "archive", own["id"], "--session", WORKER)  # its own unreviewed suggestion is fine
    assert journal(env, "check", own["id"], "--json")["status"] == "archived"
    assert "Codex suggestion" in section(start_prompt(env))


def test_expired_unanswered_handoff_leaves_the_open_list(env):
    mid = handoff(env, "fixture handoff with a deadline")
    entry = add(env, "handoff", f"handoff:{mid}", "Answer before the deadline")
    assert "Answer before the deadline" in section(start_prompt(env))
    with env["conn"]:
        env["conn"].execute("UPDATE message SET expires_at = ? WHERE id = ?", (NOW - 1, mid))
    assert journal(env, "check", entry["id"], "--json")["state"] == "expired"
    assert "Answer before the deadline" not in start_prompt(env)


def test_handoff_source_does_not_match_wildcards(env):
    handoff(env, "fixture handoff")
    entry = add(env, "handoff", "handoff:____", "Wildcard source")
    assert journal(env, "check", entry["id"], "--json")["state"] == "missing"
