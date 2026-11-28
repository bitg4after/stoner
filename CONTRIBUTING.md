# Contributing to stoner

**English** · [한국어](CONTRIBUTING.ko.md)

Thanks for helping. stoner is maintained by [@Leondon9](https://github.com/Leondon9), who reviews pull requests and decides what is merged and released. Only the maintainer merges and releases.

## Before you start

- For anything bigger than a small fix, open an issue first so we can agree on the direction.
- **Security problems:** do not open a public issue or PR. Follow [SECURITY.md](SECURITY.md) (private vulnerability reporting).

## Development setup

Requirements: Python 3.12+, git, [uv](https://docs.astral.sh/uv/). Rust (cargo) is optional.

```sh
git clone https://github.com/bitg4after/stoner && cd stoner
uv run pytest -q          # the whole suite must pass with Python alone
```

- The stoner CLI uses the standard library only. Do not add runtime dependencies; optional extras (`agentnet`, `relay-mysql`) stay optional.
- Python is the reference implementation. If you change behavior that the Rust hot paths (`native/`, `scanner/`) also implement, change both. `tests/test_native_compare.py` checks that Rust and Python give the same replies, output and DB changes; it is skipped when no Rust binaries are built, so build them (`stoner setup` or `cargo build --locked` in `native/` and `scanner/`, then point `STONER_NATIVE_DIR` at the binaries) when you touch those paths.
- Hooks must never block an agent: on failure they exit 0 and log to `hook-errors.log`.

## Branches

Branch from `main` with a type prefix and a short kebab-case name:

```
feat/remote-answer
fix/watchdog-new-message
docs/readme-why
chore/pre-public-cleanup
```

Prefixes: `feat/`, `fix/`, `docs/`, `chore/` (use `test/` or `refactor/` when that is all the change does). Do not push to `main` directly.

## Commit messages

[Conventional Commits](https://www.conventionalcommits.org/) style, in English:

```
type(scope): summary in the imperative, lower case, no period

Body: why the change is needed and what it does, wrapped at ~72 columns.
Bullets are fine for several related changes.
```

- **type:** `feat`, `fix`, `docs`, `test`, `chore`, `refactor`
- **scope** (optional): the module or area, e.g. `agentnet`, `ingress`, `mailbox`, `guard`, `remote`, `top`, `telegram`, `watchdog`, `failover`, `report`
- Examples from this repo: `fix(mailbox): expand session ID prefixes when sending`, `feat(remote): risky permission prompts via the run approval chat`
- One logical change per commit.

## Documentation

User-facing docs come in English and Korean (`README.md` / `README.ko.md`, `docs/*.md` / `docs/*.ko.md`, `CHANGELOG.md` / `CHANGELOG.ko.md`). Update both in the same PR. Note user-visible changes in the CHANGELOG.

## Pull requests

- Keep them small and focused; split unrelated changes.
- In the description: what changed and why, how you tested it, and whether docs (EN/KO) were updated. The PR template asks for exactly that.
- All tests pass (`uv run pytest -q`).
- The maintainer reviews and merges. Please don't merge your own PR.

## License

By contributing, you agree that your contributions are licensed under the repository's [LICENSE](LICENSE).
