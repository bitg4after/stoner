"""README 스크린샷용 가짜 summarizer. stdin 의 report 프롬프트에서 티켓을 읽어, 예시 데이터에 맞춘 문장을 늘 같게 돌려줌.

    stoner config set summarizer 'python3 scripts/demo_summarizer.py'   (STONER_DB 를 예시 DB 로 둔 상태에서)
clean --ai 의 판단 프롬프트가 오면 worktree 마다 의견을 돌려줌."""
import json
import re
import sys

ITEMS = {
    "ACME-101": {"what": "Added exponential backoff retries and per-gateway timeouts to payment approval; shipped to dev, "
                         "production PR in review.",
                 "done": ["Retry and timeout policy shipped to dev", "Retry boundary tests"],
                 "doing": ["Production PR in review (making the max retry interval configurable)"],
                 "todo_extra": ["Check the payment failure rate after release"]},
    "ACME-102": {"what": "Order history can be downloaded as CSV with the current filters; large exports are emailed.",
                 "done": ["CSV export shipped to dev and production", "Date and status filters applied"],
                 "doing": [], "todo_extra": []},
    "ACME-103": {"what": "Opened a PR adding the order-events topic and its ACLs.",
                 "done": [], "doing": ["order-events topic and ACL PR in review"], "todo_extra": ["Hook up the analytics consumer"]},
    "ACME-104": {"what": "Drafted a Redis cache for product search with invalidation on product change events.",
                 "done": [], "doing": ["Search cache and invalidation commits (no PR yet)"],
                 "todo_extra": ["Decide the cache TTL", "Cache hit rate dashboard"]},
    "ACME-105": {"what": "Fixed login form labels and focus order, and made errors readable by screen readers.",
                 "done": ["Accessibility fixes shipped to dev"], "doing": [], "todo_extra": []},
    "ACME-106": {"what": "Routed all payment alerts to one channel.", "done": ["Alert channel consolidation in production"],
                 "doing": [], "todo_extra": []},
}
LINES = {
    "ACME-101": "Payment retry and timeout policy on dev, production PR in review",
    "ACME-102": "Order history CSV export shipped to production",
    "ACME-103": "Kafka topic for order events waiting for review",
    "ACME-104": "Product search cache in progress (TTL to decide)",
    "ACME-105": "Login page accessibility fixes on dev",
    "ACME-106": "Payment alert channels consolidated",
}


def main() -> None:
    prompt = sys.stdin.read()
    data = json.loads(prompt[prompt.rindex("\n{\n") + 1:])  # 맨 끝의 데이터 JSON (위쪽 형식 예시는 건너뜀)
    if "groups" not in data:  # clean --ai 판단: worktree 경로 → 의견
        out = {}
        for path, ev in data.items():
            if ev.get("ticket_status") == "Done" or "main" in " ".join(ev.get("this_branch_prs") or []):
                out[path] = {"decision": "delete", "reason": "Shipped to production and nothing left locally"}
            elif ev.get("changed_files"):
                out[path] = {"decision": "keep", "reason": "Uncommitted changes; looks like ongoing work"}
            else:
                out[path] = {"decision": "check", "reason": "Only on dev so far; check the production plan"}
        print(json.dumps(out, ensure_ascii=False))
        return
    ids = [it["id"] for g in data["groups"] for it in g["items"]]
    summary = [LINES[i] for i in ids if i in LINES][:5]
    print(json.dumps({"summary": summary, "items": {i: ITEMS[i] for i in ids if i in ITEMS}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
