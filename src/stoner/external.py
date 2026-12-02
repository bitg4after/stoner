import json
import re
import shutil
from dataclasses import dataclass

from stoner.proc import run


@dataclass
class PullRequest:
    number: int
    head: str
    base: str
    state: str  # OPEN | MERGED | CLOSED
    head_oid: str | None
    url: str
    title: str = ""
    created_at: float | None = None
    merged_at: float | None = None
    github_updated_at: float | None = None


@dataclass
class Ticket:
    key: str
    summary: str
    status: str
    category: str  # new | indeterminate | done
    parent_key: str | None = None
    parent_type: str | None = None  # 에픽 | 작업 | 스토리 ...
    parent_title: str | None = None


def _iso(value: str | None) -> float | None:
    from datetime import datetime
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None


def fetch_prs(slug: str, branches: list[str]) -> list[PullRequest] | None:
    """브랜치별로 조회. 전체 PR 목록 조회는 PR 이 수천 개인 레포에서 2분 넘게 걸려서 안 씀."""
    owner, name = slug.split("/", 1)
    prs: list[PullRequest] = []
    for i in range(0, len(branches), 40):
        chunk = branches[i:i + 40]
        fields = " ".join(
            f"b{j}: pullRequests(headRefName: {json.dumps(b)}, first: 20) "
            "{ nodes { number headRefName baseRefName state headRefOid url title createdAt mergedAt updatedAt } }"
            for j, b in enumerate(chunk)
        )
        query = f"query {{ repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ {fields} }} }}"
        out = run(["gh", "api", "graphql", "-f", f"query={query}"], timeout=60)
        if out is None:
            return None
        for conn in json.loads(out)["data"]["repository"].values():
            prs.extend(
                PullRequest(p["number"], p["headRefName"], p["baseRefName"], p["state"], p["headRefOid"], p["url"],
                            p["title"], _iso(p.get("createdAt")), _iso(p.get("mergedAt")), _iso(p.get("updatedAt")))
                for p in conn["nodes"]
            )
    return prs


SKIP_NODES = {"inlineCard", "blockCard", "embedCard", "mediaSingle", "mediaGroup", "media", "taskList"}


def adf_text(node) -> str:
    """Jira 설명(ADF)을 줄글로. 링크 카드·첨부·체크리스트는 빼고, 제목·문단·목록 항목을 한 줄씩."""
    lines: list[str] = []

    def inline(n) -> str:
        if n.get("type") in SKIP_NODES:
            return ""
        if n.get("type") == "text":
            return n.get("text", "")
        return "".join(inline(c) for c in n.get("content") or [])

    def walk(n, depth=0):
        kind = n.get("type")
        if kind in SKIP_NODES:
            return
        if kind in ("heading", "paragraph"):
            text = inline(n).strip()
            if text:
                lines.append(("  " * depth + ("- " if depth else "")) + text if kind == "paragraph" else text)
            return
        child_depth = depth + 1 if kind == "listItem" else depth
        for c in n.get("content") or []:
            walk(c, child_depth)

    if isinstance(node, dict):
        walk(node)
    return "\n".join(line for line in lines if line.strip(" -\u00a0"))


def fetch_descriptions(keys: list[str]) -> dict[str, dict[str, str]] | None:
    """티켓 키 → {"description": 설명 줄글, "comments": 댓글 (최근 10개, "작성자: 내용")}. 조회 실패 시 None."""
    out: dict[str, dict[str, str]] = {}
    for i in range(0, len(keys), 50):
        chunk = keys[i:i + 50]
        res = run(["twg", "-o", "json", "--output-summary", "none", "jira", "workitem", "query",
                   "--jql", f"key in ({', '.join(chunk)})", "--limit", str(len(chunk)), "--fields",
                   "description,comment"], timeout=120)
        if res is None:
            return None
        for issue in json.loads(res)["data"]["issues"]:
            comments = ((issue.get("comment") or {}).get("comments") or [])[-10:]
            out[issue["key"]] = {
                "description": adf_text(issue.get("description")),
                "comments": "\n".join(f"{(c.get('author') or {}).get('displayName', '?')}: "
                                      + adf_text(c.get("body")).replace("\n", " / ") for c in comments),
            }
    return out


PR_BOILERPLATE = re.compile(r"<!--.*?-->|^> \*\*Jira\*\*:[^\n]*", re.S | re.M)  # 자동 삽입 Jira 링크·주석


NOTE_LIMIT = 200  # 댓글 하나 길이. 리뷰 봇의 긴 요약이 다른 댓글을 밀어내지 않게


def _pr_text(pr: dict) -> dict[str, str]:
    """본문(자동 삽입 Jira 링크 제외) · 리뷰·댓글(봇 계정 제외, 수정 요청과 코드 줄 댓글 먼저) · 바뀐 파일."""
    body = PR_BOILERPLATE.sub("", pr.get("body") or "").strip()

    def who(x):
        return (x.get("author") or {}).get("login", "?")

    def human(x):
        return (x.get("author") or {}).get("__typename") != "Bot" and (x.get("body") or "").strip()

    def short(text):
        text = " / ".join(line.strip() for line in text.strip().splitlines() if line.strip())
        return text[:NOTE_LIMIT] + ("…" if len(text) > NOTE_LIMIT else "")

    reviews = [r for r in (pr.get("reviews") or {}).get("nodes") or [] if human(r)]
    asked = [f"{who(r)}(수정 요청): {short(r['body'])}" for r in reviews if r.get("state") == "CHANGES_REQUESTED"]
    lines = [f"{who(c)} [{c.get('path', '')}]: {short(c['body'])}"
             for th in (pr.get("reviewThreads") or {}).get("nodes") or []
             for c in (th.get("comments") or {}).get("nodes") or [] if human(c)]
    rest = [f"{who(r)}({(r.get('state') or '').lower()}): {short(r['body'])}" for r in reviews
            if r.get("state") != "CHANGES_REQUESTED"]
    rest += [f"{who(c)}: {short(c['body'])}" for c in (pr.get("comments") or {}).get("nodes") or [] if human(c)]
    files = [f"{f['path']} +{f['additions']} -{f['deletions']}" for f in (pr.get("files") or {}).get("nodes") or []]
    return {"body": body, "reviews": "\n".join(asked + lines + rest), "files": "\n".join(files)}


def fetch_pr_details(slug: str, numbers: list[int]) -> dict[int, dict[str, str]] | None:
    """PR 번호 → {"body", "reviews"(리뷰·댓글·코드 리뷰 댓글), "files"("경로 +추가 -삭제")}. 조회 실패 시 None.
    코드 변경 내용(diff)은 가져오지 않음 — 양이 크고 비밀값이 섞일 수 있어서 바뀐 파일·줄 수만."""
    owner, name = slug.split("/", 1)
    out: dict[int, dict[str, str]] = {}
    for i in range(0, len(numbers), 10):
        chunk = numbers[i:i + 10]
        fields = " ".join(
            f"p{n}: pullRequest(number: {n}) {{ body reviews(last: 10) {{ nodes {{ author {{ __typename login }} state body }} }} "
            "comments(last: 10) { nodes { author { __typename login } body } } "
            "reviewThreads(last: 10) { nodes { comments(first: 3) { nodes { author { __typename login } body path } } } } "
            "files(first: 60) { nodes { path additions deletions } } }" for n in chunk)
        query = f"query {{ repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ {fields} }} }}"
        res = run(["gh", "api", "graphql", "-f", f"query={query}"], timeout=90)
        if res is None:
            return None
        for key, pr in (json.loads(res)["data"]["repository"] or {}).items():
            if pr:
                out[int(key[1:])] = _pr_text(pr)
    return out


def _query_tickets(jql: str, limit: int) -> list[Ticket] | None:
    out = run(["twg", "-o", "json", "--output-summary", "none", "jira", "workitem", "query",
               "--jql", jql, "--limit", str(limit), "--fields", "summary,status,parent"], timeout=120)
    if out is None:
        return None
    found = []
    for issue in json.loads(out)["data"]["issues"]:
        status = issue["status"]
        parent = issue.get("parent") or {}
        found.append(Ticket(
            issue["key"], issue["summary"], status["name"], status["statusCategory"]["key"],
            parent.get("key"), ((parent.get("fields") or {}).get("issuetype") or {}).get("name"),
            (parent.get("fields") or {}).get("summary"),
        ))
    return found


@dataclass
class TicketLookup:
    tickets: dict[str, Ticket] | None
    cli_missing: bool = False


def lookup_tickets(keys: list[str]) -> TicketLookup:
    """Jira 에 없는 키는 결과에서 빠짐. 조회 실패와 CLI 미설치를 구분함."""
    if keys and shutil.which("twg") is None:
        return TicketLookup(None, cli_missing=True)
    tickets: dict[str, Ticket] = {}
    for i in range(0, len(keys), 50):
        chunk = keys[i:i + 50]
        found = _query_tickets(f"key in ({', '.join(chunk)})", len(chunk))
        if found is None:
            return TicketLookup(None)
        tickets.update((x.key, x) for x in found)
    return TicketLookup(tickets)


def fetch_tickets(keys: list[str]) -> dict[str, Ticket] | None:
    """조회할 수 없으면 None. Jira 에 없는 키는 결과에서 빠짐."""
    return lookup_tickets(keys).tickets


def fetch_todo(limit: int = 50) -> list[Ticket] | None:
    """나에게 할당된 '할 일' 상태 티켓 (최근 수정 순). 조회 실패 시 None."""
    return _query_tickets('assignee = currentUser() AND statusCategory = "To Do" ORDER BY updated DESC', limit)
