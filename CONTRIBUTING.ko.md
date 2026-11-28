# stoner 에 기여하기

[English](CONTRIBUTING.md) · **한국어**

stoner 의 메인테이너는 [@Leondon9](https://github.com/Leondon9) 이고, PR 리뷰와 머지·릴리스 결정을 맡음.

## 시작하기 전에

- 작은 수정보다 큰 일이면 먼저 이슈를 열어 주세요.
- 보안 문제는 공개 이슈·PR 말고 [SECURITY.md](SECURITY.md) 경로로.

## 개발

필요한 것: Python 3.12+, git, [uv](https://docs.astral.sh/uv/). `uv run pytest -q` 로 Python 만으로 전체 테스트가 통과해야 함.
CLI 는 표준 라이브러리만 씀 — 실행 의존성 추가 금지. Rust 도 구현한 경로(`native/`, `scanner/`)를 바꾸면 바이너리를 빌드해 `tests/test_native_compare.py` 도 돌릴 것 ([설치 문서](docs/install.ko.md)).

## 브랜치

`main` 에서 `feat/`, `fix/`, `docs/`, `chore/` + 짧은 kebab-case 이름으로 만듦 (예: `fix/watchdog-new-message`). `main` 에 직접 push 하지 않음.

## 커밋 메시지

[Conventional Commits](https://www.conventionalcommits.org/) 형식, 영어: `type(scope): summary` (명령형), 본문엔 왜. scope 는 모듈 이름 (예: `mailbox`, `ingress`, `agentnet`) — `fix(mailbox): expand session ID prefixes when sending`.

## 문서와 PR

사용자용 문서는 영어·한국어 두 벌(`*.md` / `*.ko.md`, CHANGELOG 포함) — 같은 PR 에서 둘 다 고칠 것.
PR 은 작게 한 가지 일만, PR 템플릿을 채워 주세요.

## 라이선스

기여한 내용은 이 레포의 [LICENSE](LICENSE) 를 따름.
