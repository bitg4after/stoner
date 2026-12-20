# Contributing to stoner

**English** · [한국어](CONTRIBUTING.ko.md)

stoner is maintained by [@Leondon9](https://github.com/Leondon9), who reviews pull requests and decides what is merged and released.

## Before you start

- For anything bigger than a small fix, open an issue first.
- Security problems: no public issue or PR — see [SECURITY.md](SECURITY.md).

## Development

Requirements: Python 3.12+, git, [uv](https://docs.astral.sh/uv/). Run `uv run pytest -q`; the whole suite must pass with Python alone.
The CLI uses the standard library only — no new runtime dependencies. If you change a path that Rust also implements (`native/`, `scanner/`), run `tests/test_native_compare.py` with the binaries built ([install guide](docs/install.md)).

## Branches

Branch from `main` as `feat/`, `fix/`, `docs/` or `chore/` plus a short kebab-case name, e.g. `fix/watchdog-new-message`. Do not push to `main` directly.

## Commit messages

[Conventional Commits](https://www.conventionalcommits.org/) in English: `type(scope): summary` in the imperative, with a body that says why. Scope is the module, e.g. `mailbox`, `ingress`, `agentnet` — `fix(mailbox): expand session ID prefixes when sending`.

## Docs and pull requests

User-facing docs come in English and Korean (`*.md` / `*.ko.md`); update both in the same PR.
Keep PRs small and focused, and fill in the PR template.

### Changelog fragments

For a user-visible change, add a unique file such as `changelog.d/123-personal-tabs.fixed.toml` in the same PR.
Use a lowercase kebab-case ID (letters and digits), then `added`, `changed` or `fixed`. Write one line per language without bullet markers.
If no fragment is needed, explain why in the PR. Run `python3 scripts/changelog.py --check` from the repo root.

```toml
en = "Keep personal tabs in their original workspace."
ko = "개인 탭을 원래 작업 공간에 유지합니다."
```

Only version PRs update both CHANGELOG files. From a clean checkout of current main, preview with
`python3 scripts/changelog.py X.Y.Z YYYY-MM-DD` and review both languages. Existing Unreleased entries are included once.
Append `--write` to apply the preview and remove the consumed fragments. Commit their removal with both files and the version bump.
Recheck new arrivals before merging. The script does not tag or publish.

## License

Contributions are licensed under the repository's [LICENSE](LICENSE).
