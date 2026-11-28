import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_diagram_copies_match_sources():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "sync_diagrams.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
