"""Paths shared by checkout and Homebrew installs."""
import json
import shutil
import sys
from pathlib import Path

BREW_FORMULA = "bitg4after/tap/stoner"
BREW_UPGRADE = f"brew upgrade {BREW_FORMULA}"


def brew_prefix() -> Path | None:
    """The formula writes its unversioned opt prefix into its private venv."""
    try:
        prefix = Path((Path(sys.prefix) / ".stoner-homebrew").read_text().strip())
    except FileNotFoundError:
        return None
    return prefix if prefix.is_absolute() else None


_after_upgrade: Path | None = None


def remember_python() -> None:
    """Call in a long-lived process: an upgrade deletes this install's interpreter and marker file with its folder."""
    global _after_upgrade
    if prefix := brew_prefix():
        _after_upgrade = prefix / "libexec/bin/python"


def python() -> str:
    """This interpreter, or the current install's once an upgrade has deleted this one."""
    if _after_upgrade is not None and not Path(sys.executable).exists():
        return str(_after_upgrade)
    return sys.executable


def brew_command(prefix: Path | None) -> str | None:
    if prefix and (brew := shutil.which(str(prefix.parent.parent / "bin/brew"))):
        return brew
    return shutil.which("brew")


def brew_paths_file() -> Path:
    return Path.home() / ".stoner/homebrew-paths.json"


def brew_data_path(key: str) -> Path | None:
    if brew_prefix():
        try:
            value = json.loads(brew_paths_file().read_text()).get(key)
            if isinstance(value, str) and Path(value).is_absolute():
                return Path(value)
        except (OSError, ValueError, AttributeError):
            pass
    return None


def source_tree() -> Path:
    if prefix := brew_prefix():
        return prefix / "share/stoner"
    return Path(__file__).resolve().parents[2]


def command() -> str:
    if prefix := brew_prefix():
        return str(prefix / "bin/stoner")
    return shutil.which("stoner") or str(Path.home() / ".local/bin/stoner")
