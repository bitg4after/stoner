import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/changelog.py"
RELEASE = ("1.2.3", "2030-01-02")
NOTE = 'en = "Second"\nko = "두 번째"\n'


def run(root, *args, ok=True):
    result = subprocess.run([sys.executable, SCRIPT, *args], cwd=root, capture_output=True, text=True)
    assert result.returncode == (0 if ok else 1), result.stderr
    return result.stdout


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "changelog.d").mkdir()
    for name, title in [("CHANGELOG.md", "Fixed"), ("CHANGELOG.ko.md", "수정")]:
        (tmp_path / name).write_text(f"## [Unreleased]\n\n### {title}\n\n- legacy\n\n## [1.0.0] - 2020-01-01\n\n- history\n")
    return tmp_path


def test_preview_and_assembly(repo):
    notes = repo / "changelog.d"
    (notes / "b.fixed.toml").write_text(NOTE)
    (notes / "a.fixed.toml").write_text('en="First"\nko="첫 번째"')
    (notes / "c.added.toml").write_text('en="New"\nko="신규"')
    preview = run(repo, *RELEASE)
    assert run(repo, *RELEASE) == preview
    assert len(list(notes.iterdir())) == 3
    for name in ("CHANGELOG.md", "CHANGELOG.ko.md"):
        assert "1.2.3" not in (repo / name).read_text()
    run(repo, *RELEASE, "--write")
    assert not list(notes.iterdir())
    for name, section in [
        ("CHANGELOG.md", "### Added\n\n- New\n\n### Fixed\n\n- legacy\n- First\n- Second"),
        ("CHANGELOG.ko.md", "### 추가\n\n- 신규\n\n### 수정\n\n- legacy\n- 첫 번째\n- 두 번째"),
    ]:
        assert section in preview
        assert (repo / name).read_text() == (
            f"## [Unreleased]\n\n## [1.2.3] - 2030-01-02\n\n{section}\n\n## [1.0.0] - 2020-01-01\n\n- history\n"
        )
    run(repo, "--check")
    run(repo, *RELEASE, "--write", ok=False)


@pytest.mark.parametrize(
    "name, body",
    [
        ("bad.other.toml", NOTE),
        ("bad.fixed.toml", 'en="missing"'),
        ("bad.fixed.toml", NOTE.replace("Second", " ")),
        ("bad.fixed.toml", NOTE.replace("Second", "line\\n## [9.9.9]")),
        ("same.changed.toml", NOTE),
        ("bad.toml", "broken"),
    ],
)
def test_reject_before_writing(repo, name, body):
    (repo / "changelog.d/same.fixed.toml").write_text(NOTE)
    (repo / "changelog.d" / name).write_text(body)
    run(repo, "--check", ok=False)
    run(repo, *RELEASE, "--write", ok=False)
    assert len(list((repo / "changelog.d").iterdir())) == 2
    assert "1.2.3" not in (repo / "CHANGELOG.md").read_text()


def test_missing_heading_or_existing_version(repo):
    run(repo, "1.0.0", RELEASE[1], "--write", ok=False)
    (repo / "CHANGELOG.ko.md").write_text("broken")
    run(repo, *RELEASE, "--write", ok=False)
    assert "1.2.3" not in (repo / "CHANGELOG.md").read_text()


def test_mixed_legacy_headings(repo):
    ko = repo / "CHANGELOG.ko.md"
    ko.write_text(ko.read_text().replace("### 수정", "### Added\n\n- 하나\n\n### 추가\n\n- 둘\n\n### 수정"))
    en = repo / "CHANGELOG.md"
    en.write_text(en.read_text().replace("### Fixed", "### Added\n\n- one\n- two\n\n### Fixed"))
    run(repo, *RELEASE, "--write")
    assert "### 추가\n\n- 하나\n- 둘" in ko.read_text()
    assert "### Added" not in ko.read_text()


def test_missing_translation_in_legacy_notes(repo):
    ko = repo / "CHANGELOG.ko.md"
    ko.write_text(ko.read_text().replace("- legacy", "- legacy\n- extra"))
    run(repo, "--check", ok=False)


def test_second_version_includes_only_new_notes(repo):
    run(repo, *RELEASE, "--write")
    (repo / "changelog.d/new.changed.toml").write_text(NOTE)
    run(repo, "1.2.4", "2030-02-01", "--write")
    text = (repo / "CHANGELOG.md").read_text()
    assert text.count("- legacy") == text.count("- Second") == 1
    assert text.index("- Second") < text.index("## [1.2.3]") < text.index("- legacy")
