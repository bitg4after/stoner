"""stoner 실행 파일의 진입점. hook 은 에이전트 도구 호출마다 실행되므로 CLI 전체(명령 해석·영문 사전·
모든 모듈)를 불러오지 않고 바로 hook 으로 보냄. 그 밖의 명령은 cli.main."""
import sys

HOOK_AGENTS = ("claude", "codex", "gemini")  # agents.AGENT_TYPES 와 같음 (agents 를 불러오지 않으려고 따로 둠)


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "hook" and sys.argv[2] in HOOK_AGENTS:
        from stoner import hook
        hook.main(sys.argv[2])
    if len(sys.argv) == 3 and sys.argv[1] == "hook-notify" and sys.argv[2] in HOOK_AGENTS:
        from stoner import remote  # 권한 확인 창 직전에 돌므로 CLI 전체를 불러오지 않음
        remote.hook_main(sys.argv[2])
    try:
        if sys.argv[1:] == ["status"]:
            from stoner import i18n, report

            language = i18n.lang()
            if language == "en":
                # The full CLI loads these modules' stored event translations at import time.
                from stoner import gc, sync  # noqa: F401
            with i18n.using_language(language):
                report.cli_status()
            return
        from stoner import cli

        cli.main()
    except Exception:  # 처리 못 한 예외는 사건으로 남기고 그대로 올림 (KeyboardInterrupt·SystemExit 는 Exception 아님)
        if (cli := sys.modules.get("stoner.cli")) and cli.top_web_requested():
            raise
        from stoner import incident
        incident.record_exc(f"cli:{sys.argv[1] if len(sys.argv) > 1 else ''}")
        raise


if __name__ == "__main__":
    main()
