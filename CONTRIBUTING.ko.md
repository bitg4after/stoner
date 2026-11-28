# stoner 에 기여하기

[English](CONTRIBUTING.md) · **한국어**

도와주셔서 고마움. stoner 의 메인테이너는 [@Leondon9](https://github.com/Leondon9) 이고, PR 리뷰와 머지·릴리스 결정을 맡음. 머지·릴리스는 메인테이너만 함.

## 시작하기 전에

- 작은 수정보다 큰 일이면 먼저 이슈를 열어 방향을 맞춰 주세요.
- **보안 문제:** 공개 이슈나 PR 로 올리지 말고 [SECURITY.md](SECURITY.md) 의 비공개 제보 경로를 써 주세요.

## 개발 환경

필요한 것: Python 3.12+, git, [uv](https://docs.astral.sh/uv/). Rust(cargo) 는 선택.

```sh
git clone https://github.com/bitg4after/stoner && cd stoner
uv run pytest -q          # Python 만으로 전체 테스트가 통과해야 함
```

- stoner CLI 는 표준 라이브러리만 씀. 실행 의존성을 추가하지 말 것. 선택 의존성(`agentnet`, `relay-mysql`)은 선택으로 둠.
- Python 이 정본. Rust 의 자주 도는 경로(`native/`, `scanner/`)도 구현한 동작을 바꾸면 둘 다 고칠 것. `tests/test_native_compare.py` 가 Rust 와 Python 의 응답·출력·DB 변화가 같은지 확인함. Rust 바이너리가 없으면 skip 되므로, 그 경로를 건드릴 때는 빌드해서(`stoner setup` 또는 `native/`·`scanner/` 에서 `cargo build --locked` 후 `STONER_NATIVE_DIR` 로 지정) 돌려 볼 것.
- hook 은 에이전트를 막으면 안 됨: 실패해도 exit 0 하고 `hook-errors.log` 에 남김.

## 브랜치

`main` 에서 종류 접두사 + 짧은 kebab-case 이름으로 만듦:

```
feat/remote-answer
fix/watchdog-new-message
docs/readme-why
chore/pre-public-cleanup
```

접두사: `feat/`, `fix/`, `docs/`, `chore/` (테스트만, 리팩터링만이면 `test/`, `refactor/`). `main` 에 직접 push 하지 않음.

## 커밋 메시지

[Conventional Commits](https://www.conventionalcommits.org/) 형식, 영어로:

```
type(scope): summary in the imperative, lower case, no period

Body: why the change is needed and what it does, wrapped at ~72 columns.
Bullets are fine for several related changes.
```

- **type:** `feat`, `fix`, `docs`, `test`, `chore`, `refactor`
- **scope** (선택): 모듈이나 영역. 예: `agentnet`, `ingress`, `mailbox`, `guard`, `remote`, `top`, `telegram`, `watchdog`, `failover`, `report`
- 이 레포의 예: `fix(mailbox): expand session ID prefixes when sending`, `feat(remote): risky permission prompts via the run approval chat`
- 커밋 하나에 논리적 변경 하나.

## 문서

사용자용 문서는 영어·한국어 두 벌(`README.md`/`README.ko.md`, `docs/*.md`/`docs/*.ko.md`, `CHANGELOG.md`/`CHANGELOG.ko.md`). 같은 PR 에서 둘 다 고칠 것. 사용자에게 보이는 변경은 CHANGELOG 에 적음.

## PR

- 작고 한 가지 일만. 상관없는 변경은 나눔.
- 설명에: 무엇을 왜 바꿨는지, 어떻게 테스트했는지, 문서(EN/KO)를 고쳤는지. PR 템플릿이 그대로 물어봄.
- 테스트 전체 통과 (`uv run pytest -q`).
- 리뷰와 머지는 메인테이너가 함. 자기 PR 을 직접 머지하지 말 것.

## 라이선스

기여한 내용은 이 레포의 [LICENSE](LICENSE) 를 따르는 데 동의하는 것으로 봄.
