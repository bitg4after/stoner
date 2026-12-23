import json
import os

import pytest

from stoner import cli, token_usage

A, B = "claude-opus-5-5", "claude-opus-5-6"


def _reply(mid, model, tokens, ts="2026-12-23T03:00:00Z"):
    i, o, r, w = tokens
    return {"type": "assistant", "timestamp": ts, "message": {"id": mid, "model": model, "usage": {
        "input_tokens": i, "output_tokens": o, "cache_read_input_tokens": r, "cache_creation_input_tokens": w}}}


def _prompt(uid, text="hi", **extra):
    return {"type": "user", "uuid": uid, "origin": {"kind": "human"}, "message": {"content": text}, **extra}


def _write(root, name, rows):
    path = root / "proj" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def _by(rows, *keys):
    return {tuple(r[k] for k in keys): r for r in rows}


def test_response_split_over_lines_counts_once_even_with_a_zero_line(tmp_path):
    _write(tmp_path, "s1.jsonl", [_prompt("u1"), _reply("m1", A, (2, 100, 1000, 50)), _reply("m1", A, (2, 100, 1000, 50)),
                                  _reply("m1", A, (0, 0, 0, 0))])

    (row,) = token_usage.summarize(token_usage.read(tmp_path))

    assert (row["responses"], row["prompts"]) == (1, 1)
    assert row["total"] == {"input": 2, "output": 100, "cache_read": 1000, "cache_write": 50}


def test_model_switch_splits_responses_and_prompts(tmp_path):
    _write(tmp_path, "s1.jsonl", [_prompt("u1"), _reply("m1", A, (1, 10, 0, 0)), _reply("m2", A, (1, 30, 0, 0)),
                                  _prompt("u2"), _reply("m3", B, (1, 50, 0, 0))])

    rows = _by(token_usage.summarize(token_usage.read(tmp_path)), "model")

    assert rows[(A,)]["per_response"]["output"] == 20 and rows[(A,)]["per_prompt"]["output"] == 40
    assert (rows[(B,)]["responses"], rows[(B,)]["prompts"]) == (1, 1)


def test_subagent_belongs_to_parent_session_but_stays_separate(tmp_path):
    _write(tmp_path, "s1.jsonl", [_prompt("u1"), _reply("m1", A, (1, 10, 0, 0))])
    _write(tmp_path, "s1/subagents/agent-x.jsonl", [_prompt("u9"), _reply("m2", A, (1, 5, 0, 0))])

    rows = _by(token_usage.summarize(token_usage.read(tmp_path), "session"), "session", "thread")

    assert rows[("s1", "main")]["total"]["output"] == 10
    assert rows[("s1", "sub")]["total"]["output"] == 5 and rows[("s1", "sub")]["per_prompt"] is None


def test_history_copied_into_a_resumed_session_counts_once(tmp_path, monkeypatch):
    old = [_prompt("u1"), _reply("m1", A, (1, 10, 0, 0))]
    first = _write(tmp_path, "zz-original.jsonl", old)
    second = _write(tmp_path, "aa-resumed.jsonl", [*old, _prompt("u2"), _reply("m2", A, (1, 20, 0, 0))])
    monkeypatch.setattr(token_usage, "_files", lambda root: [first, second])

    rows = _by(token_usage.summarize(token_usage.read(tmp_path), "session"), "session")

    assert rows[("zz-original",)]["total"]["output"] == 10
    assert rows[("aa-resumed",)]["total"]["output"] == 20
    assert sum(r["prompts"] for r in rows.values()) == 2


@pytest.mark.parametrize("row", [
    {"type": "user", "uuid": "x", "toolUseResult": {}, "message": {"content": [{"type": "tool_result"}]}},
    {"type": "user", "uuid": "x", "origin": {"kind": "task-notification"}, "message": {"content": "done"}},
    {"type": "user", "uuid": "x", "isMeta": True, "message": {"content": "note"}},
    {"type": "user", "uuid": "x", "isCompactSummary": True, "message": {"content": "summary"}},
    {"type": "user", "uuid": "x", "message": {"content": "<bash-input>ls</bash-input>"}},
    {"type": "user", "uuid": "x", "message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]}},
])
def test_lines_that_are_not_user_prompts(row):
    assert not token_usage._is_prompt(row)


def test_prompts_without_origin_and_prompts_queued_mid_turn_count():
    assert token_usage._is_prompt({"type": "user", "message": {"content": "old record"}})
    assert token_usage._is_prompt({"type": "attachment", "attachment": {"type": "queued_command", "origin": {"kind": "human"}}})


def test_broken_lines_and_synthetic_notices_are_skipped(tmp_path):
    path = _write(tmp_path, "s1.jsonl", [_reply("m0", "<synthetic>", (0, 0, 0, 0)), _reply("m1", A, (1, 10, 0, 0))])
    with path.open("a") as f:
        f.write('["usage"]\n{"type": "assistant", "message": {"usage"')

    assert [r["model"] for r in token_usage.read(tmp_path)] == [A]


def test_cli_filters_and_prints_numbers_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    _write(tmp_path / "projects", "s1.jsonl", [
        _prompt("u1", "SECRET"), _reply("m1", A, (1, 10, 0, 0), "2026-12-01T03:00:00Z"),
        _prompt("u2", "SECRET"), _reply("m2", B, (1, 1234, 0, 0))])
    before = sorted(os.listdir(tmp_path))

    monkeypatch.setattr("sys.argv", ["stoner", "usage", "tokens", "--by", "day", "--since", "2026-12-20", "--json"])
    cli.main()
    (row,) = json.loads(capsys.readouterr().out)
    assert row["model"] == B and row["day"] == "2026-12-23"

    monkeypatch.setattr("sys.argv", ["stoner", "usage", "tokens", "--model", "5-6"])
    cli.main()
    out = capsys.readouterr().out
    assert "1,234" in out and A not in out and "SECRET" not in out
    assert sorted(os.listdir(tmp_path)) == before
