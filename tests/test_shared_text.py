"""Python·Rust 가 같이 쓰는 문구·MCP 도구 정의(src/stoner/shared/*.json) 정합성. Rust 바이너리 없이도 돎."""
import json
import re
from pathlib import Path

from stoner import mailbox, mcp_server, shared

SRC = Path(shared.__file__).resolve().parents[1]
NATIVE = SRC.parents[1] / "native" / "src"


def test_every_text_id_used_exists():
    used = set()
    for path in [*SRC.glob("*.py"), *NATIVE.rglob("*.rs")]:
        used |= set(re.findall(r'(?:shared\.text|\bt|text::text)\(\s*["\']((?:mcp|mailbox|ago|hook|cli)\.[a-z_]+)["\']',
                               path.read_text()))
    used |= set(re.findall(r'"text": "([a-z_.]+)"', (shared.DIR / "mcp_tools.json").read_text()))
    for path in (SRC / "guard.py", NATIVE / "bin/hook.rs"):  # 거부 이유는 골라서 넘김 (guard.refusal·hook.rs refusal)
        used |= set(re.findall(r'"(guard\.(?:unchecked|failed|no_python))"', path.read_text()))
    used |= {"ago.days", "ago.hours", "ago.minutes", "ago.now"}  # report.ago·text::ago 가 표로 부름
    assert used - set(shared.STRINGS) == set()
    assert set(shared.STRINGS) - used == set()  # 안 쓰는 문구가 남지 않게


def test_every_string_has_korean_and_english_except_known():
    ko_only = {k for k, v in shared.STRINGS.items() if "en" not in v}
    assert ko_only == {"hook.codex_session"}  # 예전부터 영어 화면에서도 한국어 그대로였던 안내


def test_ack_states_match_mailbox():
    ack = next(t for t in json.loads((shared.DIR / "mcp_tools.json").read_text()) if t["name"] == "ack")
    assert ack["inputSchema"]["properties"]["state"]["enum"] == list(mailbox.HANDOFF_STATES[1:])


def test_tools_localized_in_both_languages(monkeypatch):
    for lang, word in (("ko", "메시지 보내기"), ("en", "send a message")):
        monkeypatch.setenv("STONER_LANG", lang)
        tools = mcp_server.tools()
        assert '"text":' not in json.dumps(tools)
        assert any(t["description"].startswith(word) for t in tools)
