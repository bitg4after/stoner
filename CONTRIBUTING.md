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

User-facing docs come in English and Korean (`*.md` / `*.ko.md`, CHANGELOG too); update both in the same PR.
Keep PRs small and focused, and fill in the PR template.

## License

Contributions are licensed under the repository's [LICENSE](LICENSE).
