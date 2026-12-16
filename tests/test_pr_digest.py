from datetime import date
import json

import pytest

from stoner import digest, i18n, pr_digest


def test_review_queue(monkeypatch):
    base = dict(number=1, url="https://github.com/o/r/pull/1", title="Fix <!channel> & more",
                author={"login": "dev"}, additions=4, deletions=2, isDraft=False,
                updatedAt="2026-12-15T16:00:00Z", mergeStateStatus="CLEAN", reviewDecision="APPROVED")
    mine = [base, dict(base, isDraft=True), dict(base, reviewDecision="REVIEW_REQUIRED"),
            dict(base, mergeStateStatus="BLOCKED"), dict(base, reviewDecision="CHANGES_REQUESTED")]
    new = dict(base, comments=[], reviews=[])
    review = dict(author={"login": "ME"}, submittedAt="2026-12-10T00:00:00Z")
    comment = dict(author={"login": "me"}, createdAt="2026-12-11T00:00:00Z")
    replies = iter(["me", json.dumps(mine), json.dumps([new, dict(new, reviews=[review], comments=[comment])])])
    monkeypatch.setattr(pr_digest, "_command", lambda args: next(replies))
    groups = pr_digest.fetch(["o/r", "o/r"])
    assert list(map(len, groups)) == [1, 1, 2, 1, 1]
    with i18n.using_language("ko"):
        text = pr_digest.render(groups, date(2026, 12, 16), slack=True)
    assert "내가 리뷰할 차례 (2)" in text
    assert "dev · 오늘 갱신 · +4/-2 · 💬 내 댓글 5일 전" in text
    assert "<https://github.com/o/r/pull/1|o/r#1> Fix &lt;!channel&gt; &amp; more" in text


def test_slack_opt_in(monkeypatch):
    sent = []
    monkeypatch.setattr(pr_digest, "fetch", lambda repos: [[], [], [], [], []])
    monkeypatch.setattr(digest.store, "connect", lambda: None)
    monkeypatch.setattr(digest, "post_slack", lambda conn, data, text: sent.append(text))
    pr_digest.run(["o/r"], False)
    assert not sent
    pr_digest.run(["o/r"], True)
    assert len(sent) == 1


def test_missing_gh(monkeypatch):
    def missing(args):
        raise FileNotFoundError

    monkeypatch.setattr(pr_digest, "_command", missing)
    with pytest.raises(SystemExit, match="gh auth"):
        pr_digest.run(["o/r"], True)
