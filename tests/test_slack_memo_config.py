from argparse import Namespace

import pytest

from stoner import cli, guard, i18n, ingress, reminders, setup, store, top_config
from tests.test_install import _isolate_setup

KEY = "slack_memos"


def config(action, value=None):
    cli.cmd_config(Namespace(action=action, key=KEY, value=value))


def test_slack_memos_opt_in_is_separate_from_reminders_install(capsys):
    config("get")
    assert capsys.readouterr().out.split()[:2] == [KEY, "off"]
    for mode in ("on", "reminders", "off"):
        config("set", mode)
        assert capsys.readouterr().out.split()[:2] == [KEY, mode]
        with store.connect() as conn:
            assert store.get_setting(conn, KEY, "") == mode
            assert not reminders.enabled(conn)
    config("set", "on")
    config("unset")
    assert capsys.readouterr().out.splitlines()[-1].split()[:2] == [KEY, "off"]


@pytest.mark.parametrize("bad", ["", "ON", "true", "reminder", "reminders "])
def test_slack_memos_invalid_setting_keeps_previous_mode(bad):
    config("set", "on")
    with pytest.raises(SystemExit, match="off .* on .* reminders"):
        config("set", bad)
    with store.connect() as conn:
        assert store.get_setting(conn, KEY, "") == "on"


def test_slack_memos_uses_guarded_channel_settings():
    assert KEY in ingress.WATCHED_SETTINGS
    assert guard.self_protect("Bash", {"command": "stoner config set slack_memos reminders"}, "/tmp/w")
    assert KEY in next(keys for name, _, keys in top_config.groups() if name == "channel")
    assert not top_config.editable(KEY)


@pytest.mark.parametrize("lang, word", [("ko", "기한"), ("en", "deadlines")])
def test_slack_memos_setup_explains_opt_in_without_enabling(tmp_path, monkeypatch, capsys, lang, word):
    _isolate_setup(monkeypatch)
    with i18n.using_language(lang):
        setup.setup(str(tmp_path), False, True, verbose=True)
        output = capsys.readouterr().out
        assert "stoner config set slack_memos on" in output
        for word_in_warning in (("공개 채널", "에이전트", "유지") if lang == "ko" else ("public channel", "agents", "keeps")):
            assert word_in_warning in output and word_in_warning in cli.config_help(KEY)
        help_text = cli.config_help(KEY)
        assert word in help_text and "stoner install-reminders" in help_text
    with store.connect() as conn:
        assert not store.get_setting(conn, KEY, "")
