import subprocess

import pytest

from scripts import pr_conflicts as check


def test_real_merge_tree(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=test", "-c", "commit.gpgsign=false", "-c", "user.email=t@example.org", *args], text=True
        ).strip()

    git("init", "-q", "-b", "main")
    for name in ("CHANGELOG.md", "a b.py"):
        (tmp_path / name).write_text("base\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")

    def branch(name, *files):
        git("checkout", "-qb", name, base)
        for file in files:
            (tmp_path / file).write_text(name + "\n")
        git("commit", "-qam", name)
        return git("rev-parse", "HEAD")

    first = branch("one", "CHANGELOG.md", "a b.py")
    docs = branch("two", "CHANGELOG.md")
    code = branch("three", "a b.py")
    main = branch("four", "CHANGELOG.md")
    report = check.report(main, {1: first, 2: docs, 3: code})
    assert "main / #1 docs-only" in report
    assert "#1 / #3 code/mixed" in report and "a b.py" in report
    assert "#2 / #3" not in report
    assert "Next: #3" in report
    assert git("status", "--porcelain") == ""
    assert git("rev-parse", "HEAD") == main
    # The new PR inherits main's edit but touches only an unrelated file.
    git("checkout", "-qb", "new", main)
    (tmp_path / "new.py").write_text("new")
    git("add", "new.py")
    git("commit", "-qm", "unrelated")
    new = git("rev-parse", "HEAD")
    mixed = check.report(main, {1: first, 4: new})
    assert "main / #1 docs-only" in mixed
    assert "#1 / #4" not in mixed
    with pytest.raises(subprocess.CalledProcessError):
        check.merge_tree(main, "missing")


def test_stale_results_discarded(monkeypatch, capsys):
    states = iter([("a", {1: "old"}), ("a", {1: "new"}), ("a", {1: "new"})])
    monkeypatch.setattr(check, "snapshot", lambda: next(states))
    monkeypatch.setattr(check, "report", lambda main, prs: prs[1])
    check.main()
    assert capsys.readouterr().out.strip() == "new"


def test_no_stable_heads(monkeypatch):
    states = iter([("a", {}), ("b", {}), ("c", {})])
    monkeypatch.setattr(check, "snapshot", lambda: next(states))
    monkeypatch.setattr(check, "report", lambda main, prs: "stale")
    with pytest.raises(SystemExit):
        check.main()


def test_rank_by_code_then_document_conflicts(monkeypatch):
    heads = {n: str(n) * 40 for n in range(1, 5)}
    states = {"12": ["CONTRIBUTING.md"], "13": ["src/cli.py", "README.md"]}
    monkeypatch.setattr(check.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(check, "merge_tree", lambda a, b, base=None: (b, states.get(a[0] + b[0], [])))
    result = check.report("a" * 40, heads)
    assert "Next: #4 → #2 → #3 → #1" in result
    assert "#1 / #2 docs-only" in result
    assert "#1 / #3 code/mixed" in result
