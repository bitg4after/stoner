"""Claude 대화 기록의 응답별 토큰 사용량을 모델·세션·날짜로 집계 — `stoner usage tokens` 용. 숫자만 읽고 저장하지 않음.

- 응답 하나가 내용 블록마다 여러 줄로 남고 줄마다 같은 usage 가 반복됨 → message.id 로 한 번만 셈.
  드물게 0 으로 남은 줄이 섞여 있어 항목별 최댓값을 씀
- 세션을 이어받으면 지난 응답이 새 파일에 같은 ID 로 복사됨 → 먼저 만들어진 파일의 세션으로 셈
- 서브에이전트 기록(<세션>/subagents/**)은 부모 세션에 넣되 sub 로 나눔 (문맥 크기가 달라 평균이 섞이지 않게)
- 사용자 입력은 그 뒤 첫 본 대화 응답의 모델로 셈
- 형식이 다른 줄은 그 줄만 건너뜀 (_response 가 확인)
"""
import argparse
import json
import os
import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from stoner import i18n

t = i18n.translator({
    "Claude 대화 기록의 모델별 토큰 사용량 (숫자만 읽고 저장 안 함)":
        "Token usage per model from Claude transcripts (reads numbers only, stores nothing)",
    "모델과 함께 나눌 기준 (기본: 모델만)": "also split by this (default: model only)",
    "이 문자열이 든 모델만 (여러 번 가능)": "only models containing this text (repeatable)",
    "이 ID 로 시작하는 세션만": "only sessions whose ID starts with this",
    "이 날짜부터 YYYY-MM-DD (지역 시간)": "from this date, YYYY-MM-DD (local time)",
    "집계할 기록 없음": "no usage records found",
    "모델": "model", "세션": "session", "날짜": "date", "구분": "thread", "응답": "responses", "입력 수": "prompts",
    "입력": "input", "출력": "output", "캐시 읽기": "cache read", "캐시 쓰기": "cache write",
    "총량": "Totals", "응답당 평균": "Average per response", "사용자 입력당 평균": "Average per user prompt",
    "main: 본 대화 · sub: 서브에이전트. 입력에는 캐시 읽기·쓰기가 들어 있지 않음. 표본 수(응답·입력 수)가 적으면 평균이 크게 흔들림.":
        "main: main conversation · sub: subagents. Input excludes cache reads and writes. Averages swing widely when the sample (responses, prompts) is small.",
})

FIELDS = {"input": "input_tokens", "output": "output_tokens",
          "cache_read": "cache_read_input_tokens", "cache_write": "cache_creation_input_tokens"}
LABELS = {"input": "입력", "output": "출력", "cache_read": "캐시 읽기", "cache_write": "캐시 쓰기"}
# origin 이 없는 옛 기록에서 사람이 쓴 말이 아닌 줄: 셸 입력·로컬 명령·알림·중단 표시
_NOT_PROMPT = re.compile(r"\s*(<(bash-|local-command-|command-name|task-notification|system-reminder)|\[Request interrupted)")


def projects_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


def _is_prompt(row: dict) -> bool:
    if row.get("type") == "attachment":  # 응답 도중에 넣은 말
        att = row.get("attachment")
        return (isinstance(att, dict) and att.get("type") == "queued_command"
                and isinstance(att.get("origin"), dict) and att["origin"].get("kind") == "human")
    if row.get("type") != "user" or row.get("isMeta") or row.get("isCompactSummary") or "toolUseResult" in row:
        return False
    if isinstance(origin := row.get("origin"), dict):
        return origin.get("kind") == "human"
    msg = row.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, list):
        blocks = [b for b in content if isinstance(b, dict)]
        if any(b.get("type") == "tool_result" for b in blocks):
            return False
        content = " ".join(str(b.get("text") or "") for b in blocks)
    return isinstance(content, str) and not _NOT_PROMPT.match(content)


def _files(root: Path) -> list[Path]:
    """먼저 만들어진 순서. 이어받은 세션의 복사본보다 원래 세션이 앞에 오게."""
    found = []
    for p in root.glob("*/**/*.jsonl"):
        try:
            st = p.stat()
        except OSError:
            continue
        found.append((getattr(st, "st_birthtime", st.st_mtime), str(p), p))
    return [p for *_, p in sorted(found)]


def _rows(path: Path):
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"usage"' not in line and '"user"' not in line and '"queued_command"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):  # 쓰는 중인 마지막 줄, 지나치게 깊은 줄
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        return


def _response(row: dict) -> tuple[str, str, str | None, dict] | None:
    """응답 줄의 ID·모델·날짜·토큰. API 응답이 아니거나 형식이 다르면 None. 날짜만 못 읽으면 날짜가 None."""
    msg = row.get("message")
    if row.get("type") != "assistant" or not isinstance(msg, dict) or not isinstance(usage := msg.get("usage"), dict):
        return None
    mid, model = msg.get("id"), msg.get("model") or "?"
    if not mid or not isinstance(mid, str) or not isinstance(model, str) or model == "<synthetic>":  # API 를 부르지 않은 안내 문구
        return None
    if not model.isprintable():  # 짝 없는 대리 문자는 출력할 때 멈춤
        return None
    tokens = {k: 0 if usage.get(f) is None else usage[f] for k, f in FIELDS.items()}
    if any(type(v) is not int or not 0 <= v < 2 ** 53 for v in tokens.values()):
        return None
    try:
        day = datetime.fromisoformat(str(row.get("timestamp")).replace("Z", "+00:00")).astimezone().date().isoformat()
    except (ValueError, OverflowError, OSError):
        day = None
    return mid, model, day, tokens


def read(root: Path) -> list[dict]:
    """응답 하나에 한 건: model·session·day·thread·prompts(이 응답이 처음 답한 사용자 입력 수)·토큰 네 항목."""
    seen: dict[str, dict] = {}
    prompts: set[str] = set()
    for path in _files(root):
        parts = path.relative_to(root).parts
        sub = "subagents" in parts
        session = parts[1] if sub else path.stem
        waiting = 0
        for row in _rows(path):
            if not sub and _is_prompt(row):
                uid = row.get("uuid")
                if not uid or not isinstance(uid, str):  # ID 가 없으면 복사본인지 알 수 없음 → 하나씩 셈
                    waiting += 1
                elif uid not in prompts:
                    prompts.add(uid)
                    waiting += 1
                continue
            if (found := _response(row)) is None:
                continue
            mid, model, day, tokens = found
            if (hit := seen.get(mid)) is None:
                if day is None:
                    continue
                hit = seen[mid] = {"model": model, "session": session, "day": day,
                                   "thread": "sub" if sub else "main", "prompts": 0, **tokens}
            else:
                hit.update({k: max(hit[k], v) for k, v in tokens.items()})
            hit["prompts"] += waiting
            waiting = 0
    return list(seen.values())


def summarize(responses: list[dict], by: str = "model") -> list[dict]:
    keys = ["model", "thread"] if by == "model" else [by, "model", "thread"]
    groups = defaultdict(list)
    for r in responses:
        groups[tuple(r[k] for k in keys)].append(r)
    out = []
    for key, rs in sorted(groups.items()):
        total = {k: sum(r[k] for r in rs) for k in FIELDS}
        prompts = sum(r["prompts"] for r in rs)
        out.append({**dict(zip(keys, key)), "responses": len(rs), "prompts": prompts, "total": total,
                    "per_response": {k: round(v / len(rs), 1) for k, v in total.items()},
                    "per_prompt": {k: round(v / prompts, 1) for k, v in total.items()} if prompts else None})
    return out


def report(rows: list[dict], by: str = "model") -> str:
    from stoner.top import pad, width
    if not rows:
        return t("집계할 기록 없음")
    names = {"model": "모델", "session": "세션", "day": "날짜", "thread": "구분"}
    keys = ["model", "thread"] if by == "model" else [by, "model", "thread"]
    lines = []
    for title, field in (("총량", "total"), ("응답당 평균", "per_response"), ("사용자 입력당 평균", "per_prompt")):
        shown = [r for r in rows if r[field]]
        if not shown:
            continue
        table = [[t(names[k]) for k in keys] + [t("응답"), t("입력 수")] + [t(v) for v in LABELS.values()]]
        table += [[r[k][:8] if k == "session" else r[k] for k in keys] + [f"{r['responses']:,}", f"{r['prompts']:,}"]
                  + [f"{r[field][k]:,.0f}" for k in FIELDS] for r in shown]
        cols = [max(width(row[i]) for row in table) for i in range(len(table[0]))]
        lines += [t(title)]
        lines += ["  " + "  ".join(pad(c, w) if i < len(keys) else " " * (w - width(c)) + c
                                   for i, (c, w) in enumerate(zip(row, cols))) for row in table]
        lines.append("")
    lines.append(t("main: 본 대화 · sub: 서브에이전트. 입력에는 캐시 읽기·쓰기가 들어 있지 않음. "
                   "표본 수(응답·입력 수)가 적으면 평균이 크게 흔들림."))
    return "\n".join(lines)


def main(argv: list[str], as_json: bool = False) -> None:
    ap = argparse.ArgumentParser(prog="stoner usage tokens",
                                 description=t("Claude 대화 기록의 모델별 토큰 사용량 (숫자만 읽고 저장 안 함)"))
    ap.add_argument("--by", choices=["model", "session", "day"], default="model",
                    help=t("모델과 함께 나눌 기준 (기본: 모델만)"))
    ap.add_argument("--model", action="append", help=t("이 문자열이 든 모델만 (여러 번 가능)"))
    ap.add_argument("--session", help=t("이 ID 로 시작하는 세션만"))
    ap.add_argument("--since", type=date.fromisoformat, help=t("이 날짜부터 YYYY-MM-DD (지역 시간)"))
    ap.add_argument("--json", action="store_true", default=as_json)
    args = ap.parse_args(argv)
    rows = summarize([r for r in read(projects_dir())
                      if (not args.model or any(m in r["model"] for m in args.model))
                      and r["session"].startswith(args.session or "")
                      and (not args.since or r["day"] >= args.since.isoformat())], args.by)
    print(json.dumps(rows, ensure_ascii=False, indent=1) if args.json else report(rows, args.by))
