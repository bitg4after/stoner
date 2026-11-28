# Security policy

## Reporting a vulnerability

Please do not open a public issue for security problems.
Report them privately through GitHub: **Security → Report a vulnerability** on this repository
(private vulnerability reporting). Include the stoner version (`stoner --version` or the commit),
your OS, and steps to reproduce.

You should get a first reply within 7 days. Fixes are released on `main` and noted in
[CHANGELOG.md](CHANGELOG.md); advisories are published once a fix is available.

## Supported versions

Only the latest `main` is supported. stoner is pre-1.0 and has had no external audit;
the agentnet contracts in `contracts/agentnet/` are experimental and unaudited.

## Scope and threat model

What stoner trusts, what it defends against and its known limits are described in
[docs/security.md](docs/security.md) ([한국어](docs/security.ko.md)). In short: stoner defends
against agents being talked into things; it does not defend against other processes running
as the same OS user.

## Updates

`stoner update` follows `update_channel`. The default `main` pulls the upstream branch as is.
`release` accepts only the newest release tag signed with a key listed in
`scripts/allowed_signers`; that list and signed tags are not published yet, so `release`
currently refuses to update.
