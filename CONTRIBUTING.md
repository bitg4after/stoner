# Contributing to stoner

**English** · [한국어](CONTRIBUTING.ko.md)

stoner is maintained by [@Leondon9](https://github.com/Leondon9), who reviews pull requests and decides what is merged and released.

## Before you start

- For anything bigger than a small fix, open an issue first.
- Security problems: no public issue or PR — see [SECURITY.md](SECURITY.md).

## Development

Requirements: Python 3.12+, git, [uv](https://docs.astral.sh/uv/). Run `uv run pytest -q`; the whole suite must pass with Python alone.
The CLI uses the standard library only — no new runtime dependencies. If you change a path that Rust also implements (`native/`, `scanner/`), run `tests/test_native_compare.py` with the binaries built ([install guide](docs/install.md)).

For a focused check inside a worktree, run these Git discovery tests from the repository root.
The fixtures isolate their own repositories. Keep Git discovery settings local to the fixture.

```sh
mkdir -p .stoner-tmp
TMPDIR="$PWD/.stoner-tmp" uv run --locked pytest -q tests/test_updates.py tests/test_readonly.py tests/test_readonly_subst.py
```

Use the same command on the base branch when comparing failures. This checks only the listed modules.
Some guard tests require a path without `stoner` or a directory outside the installed checkout.

## Branches

Branch from `main` as `feat/`, `fix/`, `docs/` or `chore/` plus a short kebab-case name, e.g. `fix/watchdog-new-message`. Do not push to `main` directly.

Before integrating parallel PRs, run `python3 scripts/pr_conflicts.py` with a signed-in GitHub CLI and Git supporting `merge-tree --write-tree --merge-base`.
It checks up to 100 open PRs targeting main on GitHub origin against main and each other, fetching missing objects without checking out branches.
Markdown, reStructuredText and changelog TOML conflicts count as docs. The suggested order excludes conflicts with main and ranks by fewest code/mixed conflicts, then docs conflicts, then PR number.
It retries once if heads change. Rerun after each merge. Pairwise checks do not predict a whole sequence, review status or CI.

## Commit messages

[Conventional Commits](https://www.conventionalcommits.org/) in English: `type(scope): summary` in the imperative, with a body that says why. Scope is the module, e.g. `mailbox`, `ingress`, `agentnet` — `fix(mailbox): expand session ID prefixes when sending`.

## Docs and pull requests

User-facing docs come in English and Korean (`*.md` / `*.ko.md`, CHANGELOG too); update both in the same PR.
Keep PRs small and focused, and fill in the PR template.

## License

Contributions are licensed under the repository's [LICENSE](LICENSE).
