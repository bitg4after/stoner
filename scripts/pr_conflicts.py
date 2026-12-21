"""Preview conflicts among open PRs targeting origin/main. No checkout or ref updates."""

import json
import re
import subprocess
import sys
from itertools import combinations
from pathlib import PurePosixPath


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def snapshot():
    url = output("git", "remote", "get-url", "origin")
    repo = re.fullmatch(r"(?:https://github.com/|git@github.com:)([\w.-]+/[\w.-]+?)(?:\.git)?", url)
    if not repo:
        raise SystemExit("Expected a GitHub HTTPS or SSH origin")
    rows = json.loads(
        output("gh", "pr", "list", "--repo", repo[1], "--base", "main", "--state", "open", "--limit", "101", "--json", "number,headRefOid")
    )
    if len(rows) > 100:
        raise SystemExit("More than 100 PRs. Refusing an incomplete pairwise check.")
    main = output("git", "ls-remote", "--exit-code", "origin", "refs/heads/main").split()[0]
    return main, {row["number"]: row["headRefOid"] for row in rows}


def merge_tree(left, right, base=None):
    options = [f"--merge-base={base}"] if base else []
    result = subprocess.run(
        ["git", "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", *options, left, right], stdout=subprocess.PIPE
    )
    tree, *paths = result.stdout.decode(errors="replace").rstrip("\0").split("\0")
    if result.returncode != 1 or not paths:
        result.check_returncode()
    return tree, paths


def is_doc(path):
    file = PurePosixPath(path)
    return file.suffix.lower() in {".md", ".rst"} or (file.parent == PurePosixPath("changelog.d") and file.suffix == ".toml")


def report(main, prs):
    heads = {"main": main, **{f"#{n}": prs[n] for n in sorted(prs)}}
    missing = []
    for sha in set(heads.values()):
        if not re.fullmatch("[0-9a-f]{40}", sha):
            raise SystemExit("Invalid commit ID")
        if subprocess.run(["git", "cat-file", "-e", sha + "^{commit}"], stderr=subprocess.DEVNULL).returncode:
            missing.append(sha)
    if missing:
        output("git", "fetch", "--no-tags", "--no-auto-maintenance", "--no-write-fetch-head", "--no-recurse-submodules", "origin", *missing)

    lines = [f"{name} {sha}" for name, sha in heads.items()]
    blocked = set()
    costs = {f"#{n}": [0, 0, n] for n in prs}
    # Compare changes relative to the same main, even when PRs forked at different times.
    trees = {}
    for left, right in combinations(heads, 2):
        if left == "main":
            trees[right], paths = merge_tree(main, heads[right])
        else:
            _, paths = merge_tree(trees[left], trees[right], base=main)
        if not paths:
            continue
        docs = all(map(is_doc, paths))
        category = "docs-only" if docs else "code/mixed"
        lines.append(f"{left} / {right} {category} {json.dumps(paths, ensure_ascii=False)}")
        if left == "main":
            blocked.add(right)
        else:
            for name in (left, right):
                costs[name][int(docs)] += 1
    ready = sorted(costs.keys() - blocked, key=costs.get)
    lines.append("Next: " + (" → ".join(ready) or "none"))
    if blocked:
        lines.append("Resolve against main first: " + ", ".join(sorted(blocked)))
    return "\n".join(lines)


def main():
    state = snapshot()
    for _ in range(2):
        result = report(*state)
        current = snapshot()
        if current == state:
            print(result)
            return
        state = current
    sys.exit("main or PR heads changed twice. Rerun the check.")


if __name__ == "__main__":
    main()
