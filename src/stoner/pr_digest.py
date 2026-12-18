"""Personal GitHub review queue."""
from datetime import datetime
from html import escape
import json
import subprocess

from stoner import i18n
from stoner.periodic_check import KST, _command

FIELDS = "number,title,url,updatedAt,additions,deletions,author,isDraft"


def fetch(repos):
    viewer = _command(["gh", "api", "user", "--jq", ".login"]).casefold()
    groups = [[], [], [], [], []]
    for repo in dict.fromkeys(repos):
        for mine, query, fields in (
            (True, "author:@me", "mergeStateStatus,reviewDecision"),
            (False, "review-requested:@me", "comments,reviews"),
        ):
            rows = json.loads(_command(["gh", "pr", "list", "--repo", repo, "--state", "open",
                                        "--search", query, "--limit", "1000", "--json", f"{FIELDS},{fields}"]))
            if len(rows) >= 1000:
                raise SystemExit(f"{repo}: GitHub search limit reached (1000)")
            for row in rows:
                if row["isDraft"]:
                    continue
                last = None
                if mine:
                    if row["mergeStateStatus"] == "CLEAN" and row["reviewDecision"] == "APPROVED":
                        group = 0
                    elif row["reviewDecision"] == "REVIEW_REQUIRED" and row["mergeStateStatus"] != "DIRTY":
                        group = 1
                    else:
                        group = 2
                else:
                    last = max((item.get("submittedAt") or item.get("createdAt") or ""
                                for item in row["comments"] + row["reviews"]
                                if (item.get("author") or {}).get("login", "").casefold() == viewer), default=None)
                    group = 4 if last else 3
                groups[group].append((repo, row, last))
    return groups


def render(groups, today, slack=False):
    ko = i18n.lang() == "ko"
    labels = (["🟢 바로 머지 가능", "🟡 내 PR · 리뷰 대기", "🟠 내 PR · 확인 필요", "처음 보는 것", "대화 중"]
              if ko else ["🟢 Ready to merge", "🟡 Awaiting review", "🟠 Needs attention", "New", "In discussion"])
    lines = [("📋 PR 리뷰 알림" if ko else "📋 PR review digest") + f" · {today:%m/%d}"]

    def age(stamp):
        return (today - datetime.fromisoformat(stamp).astimezone(KST).date()).days

    for index, rows in enumerate(groups):
        if index == 3:
            heading = "🔵 내가 리뷰할 차례" if ko else "🔵 Requested reviews"
            lines.append(f"{heading} ({len(rows) + len(groups[4])})")
        if not rows:
            continue
        lines.append(f"{labels[index]} ({len(rows)})")
        for repo, pr, last in sorted(rows, key=lambda item: item[1]["updatedAt"]):
            name = f"{repo}#{pr['number']}"
            title = " ".join(pr["title"].split())
            lines.append(f"<{pr['url']}|{name}> {escape(title, quote=False)}" if slack
                         else f"{name} {title} {pr['url']}")
            days = age(pr["updatedAt"])
            updated = (f"{days}일 전 갱신" if days else "오늘 갱신") if ko else f"updated {days}d ago"
            parts = [pr["author"]["login"]] if index >= 3 else []
            parts.extend([updated, f"+{pr['additions']}/-{pr['deletions']}"])
            if last:
                parts.append(f"💬 내 댓글 {age(last)}일 전" if ko else f"💬 last response {age(last)}d ago")
            lines.append("    " + " · ".join(parts))
    return "\n".join(lines)


def run(repos, slack):
    try:
        groups = fetch(repos)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise SystemExit("pr-digest: GitHub lookup failed. Check gh auth status and --repo.") from None
    today = datetime.now(KST).date()
    print(render(groups, today))
    if slack:
        from stoner import digest, store
        print(digest.post_slack(store.connect(), {}, text=render(groups, today, True)))
