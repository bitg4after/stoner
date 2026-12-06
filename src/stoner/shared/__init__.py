"""Python 과 Rust(native/) 가 같이 쓰는 문구·MCP 도구 정의. 정본은 이 폴더의 JSON 이고 Rust 는 빌드 때 include_str! 로 넣음.
여기 문구를 고치면 Rust 바이너리 지문도 바뀌어서 다음 setup·update 때 다시 빌드됨 (scanner.NATIVE).

strings.json: 문구 ID → {"ko": …, "en": …}. en 이 없으면 영어 화면에서도 ko 그대로.
mcp_tools.json: tools/list 결과 모양 그대로. 설명 자리의 {"text": "<문구 ID>"} 만 현재 언어 문구로 바꿈."""
import json
from pathlib import Path

DIR = Path(__file__).resolve().parent
STRINGS: dict[str, dict[str, str]] = json.loads((DIR / "strings.json").read_text())
ROUTINE_MCP_TOOLS = ("status", "inbox", "who", "search", "memos", "task", "ack", "routine")
CLAUDE_ROUTINE_ENV = "STONER_CLAUDE_ROUTINE"


def text(key: str, **kw) -> str:
    from stoner import i18n
    entry = STRINGS[key]
    s = entry.get("en", entry["ko"]) if i18n.lang() == "en" else entry["ko"]
    return s.format(**kw) if kw else s


def _localize(value):
    if isinstance(value, dict):
        if set(value) == {"text"}:
            return text(value["text"])
        return {k: _localize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_localize(v) for v in value]
    return value


def mcp_tools() -> list[dict]:
    return _localize(json.loads((DIR / "mcp_tools.json").read_text()))


def feature_tools() -> dict[str, str]:
    """확장에 속한 MCP 도구 → 확장 이름 (shared/features.json, Rust stoner-mcp 와 같은 정본)."""
    return json.loads((DIR / "features.json").read_text())["tools"]
