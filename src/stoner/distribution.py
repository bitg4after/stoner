"""Paths shared by checkout and Homebrew installs."""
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


def source_tree() -> Path:
    if prefix := brew_prefix():
        return prefix / "share/stoner"
    return Path(__file__).resolve().parents[2]


def command() -> str:
    if prefix := brew_prefix():
        return str(prefix / "bin/stoner")
    return shutil.which("stoner") or str(Path.home() / ".local/bin/stoner")
