"""M7: pin the run environment before requesting approval (docs/design/m7.md).

Regression tests pin how a run request behaves today without a profile: the child gets the fixed RUN_PATH, so a
helper that only exists in a writable directory such as a Homebrew bin is not found (symptom 4), and the request TTL
defaults to 30 minutes. Opt-in profiles must leave all of that unchanged for requests registered without one.

Strict xfail tests record the M7 contract. Names are proposals that the implementation PR adopts:
- `stoner.runprofile.save(conn, name, python, dirs=(), locale=None) -> Profile(name, revision, digest, python, dirs)`
  stores a named, revisioned profile: an absolute direct Python 3.12 interpreter (no venv, no uv), curated helper
  search directories (normalized, absolute only) and allowed non-secret locale variables. Anything else is a
  ValueError whose text never echoes a rejected value.
- `runprofile.preview(environ) -> {"dirs", "locale", "excluded"}` shows eligible values from the operator's own
  login environment without running a shell or startup file. CLI: `stoner run profile preview|save|drain`, and
  `stoner run request --profile NAME`. Saving needs a terminal, like the run settings.
- `userrun.request(..., profile=NAME)` resolves the interpreter and each literal helper to a canonical path and SHA-256
  and persists `run_env`, `run_env_revision` and `run_env_digest` (nullable, NULL for legacy requests).
- At launch listen stages the pinned helpers in a fresh 0700 directory, rehashes them, rechecks the interpreter and its
  standard library manifest, starts Python with `-I -S`, gives the child PATH = RUN_PATH + staging, and removes the
  staging directory afterwards. Any mismatch refuses the launch and requires a new registration.
"""
import hashlib
import marshal
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from stoner import cli, store, userrun
from tests.test_userrun import (  # noqa: F401  (env and _fresh_listen are fixtures)
    T0, _fresh_listen, announce, env, execute, ingest, group, ran, register, row, type_code,
)

VER = f"python{sys.version_info[0]}.{sys.version_info[1]}"
SECRET = "sk-live-M7-SECRET-0077"
# The child reports what it got: PATH, the staging directory mode, interpreter flags, locale and the helper's output.
PROBE = (
    "import os, subprocess, sys\n"
    "staging = os.environ['PATH'].split(os.pathsep)[-1]\n"
    "print('PATH=' + os.environ['PATH'])\n"
    "print('STAGING=' + staging)\n"
    "print('MODE=' + oct(os.stat(staging).st_mode & 0o777))\n"
    "print('FLAGS=%d%d' % (sys.flags.isolated, sys.flags.no_site))\n"
    "print('LANG=' + os.environ.get('LANG', ''))\n"
    "print(subprocess.run(['m7helper'], capture_output=True, text=True).stdout.strip())\n"
)


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def swap(path: Path, data: str, mode: int = 0o755) -> None:
    """Replace a file by a new inode. A running or already hashed file is never changed in place."""
    path.unlink()
    path.write_text(data)
    path.chmod(mode)


def copy_into(folder: Path, sources: list[Path]) -> None:
    """Copy with new inodes: an APFS clone where cp has one, else a plain copy. Modification times stay, so .pyc match."""
    folder.mkdir(parents=True, exist_ok=True)
    clone = ["-c"] if sys.platform == "darwin" else []  # macOS cp copies normally when the volume cannot clone
    subprocess.run(["cp", *clone, "-pPR", *map(str, sources), str(folder)], check=True, capture_output=True)


@pytest.fixture
def pyhome(tmp_path):
    """A private copy of this test interpreter's Python 3.12 installation (bin + standard library).
    Tests may add or replace files in the copy without touching the real install. Never hard-link it: macOS can then
    report the copy's path for any process running the real Python, which breaks once the copy is deleted."""
    if sys.version_info[:2] != (3, 12):
        pytest.skip("M7 profiles support direct Python 3.12 only")
    base, prefix = Path(sys.base_prefix), tmp_path / "py312"
    if base == Path("/usr"):
        pytest.skip("system Python: its lib folder holds the whole OS")
    lib = Path("lib") / VER
    skipped = {"test", "site-packages", "idlelib", "tkinter", "turtledemo"}
    copy_into(prefix / "bin", [base / "bin" / VER])
    copy_into(prefix / "lib", [p for p in (base / "lib").iterdir() if p.name != VER])
    copy_into(prefix / lib, [p for p in (base / lib).iterdir() if p.name not in skipped])
    python = prefix / "bin" / VER
    probe = subprocess.run([python, "-B", "-I", "-S", "-c", "import sys; print(sys.prefix)"], capture_output=True, text=True)
    if probe.returncode or Path(probe.stdout.strip()).resolve() != prefix.resolve():
        pytest.skip("the copied Python installation does not run from its own prefix")
    return SimpleNamespace(prefix=prefix, python=python, stdlib=prefix / lib)


@pytest.fixture
def brew(tmp_path):
    """A writable helper directory, like /opt/homebrew/bin: the agent's account can change it."""
    d = tmp_path / "brew" / "bin"
    d.mkdir(parents=True)
    helper = d / "m7helper"
    helper.write_text("#!/bin/sh\necho helper-v1\n")
    helper.chmod(0o755)
    return d


@pytest.fixture
def private_tmp(tmp_path, monkeypatch):
    """Staging must leave nothing behind: point the temporary directory at a folder the test can inspect."""
    d = tmp_path / "tmpdir"
    d.mkdir()
    monkeypatch.setenv("TMPDIR", str(d))
    monkeypatch.setattr(tempfile, "tempdir", None)
    return d


def profile(env, pyhome, brew, name="py312", **kw):
    from stoner import runprofile
    kw.setdefault("dirs", [str(brew)])
    kw.setdefault("locale", {"LANG": "en_US.UTF-8"})
    with env.conn:
        return runprofile.save(env.conn, name, str(kw.pop("python", pyhome.python)), **kw)


def pyscript(env, pyhome, body=PROBE, name="job.py", python=None) -> Path:
    p = env.scripts / name
    p.write_text(f"#!{python or pyhome.python}\n{body}")
    p.chmod(0o700)
    return p


def run_once(env, run_id):
    m, r = type_code(env, announce(env))
    state = execute(env, m, r) if r.run is not None else None
    done = row(env, run_id)
    out = Path(done["output_path"]).read_text() if done["output_path"] else ""
    return state, done, out


def leftovers(tmp_path, brew, name="m7helper"):
    """Copies of the helper anywhere under the test's folders except its source directory."""
    return [p for p in tmp_path.rglob(name) if p.parent != brew and "py312" not in p.parts]


# ---------- regression: requests without a profile keep the minimal environment ----------

def test_legacy_python_run_keeps_fixed_path_and_misses_writable_helpers(env, brew, monkeypatch):
    """Symptom 4 as it is today: the child gets RUN_PATH only, so a Homebrew-style helper is not found.
    M7 must not change this for requests registered without a profile."""
    monkeypatch.setenv("PATH", f"{brew}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("LANG", "C.UTF-8")
    body = ("import os, subprocess, sys\n"
            "print('PATH=' + os.environ['PATH'])\n"
            "print('LANG=' + os.environ.get('LANG', ''))\n"
            "print('FLAGS=%d' % sys.flags.isolated)\n"
            "subprocess.run(['m7helper'])\n")
    p = env.scripts / "legacy.py"
    p.write_text(f"#!{sys.executable}\n{body}")
    p.chmod(0o700)
    run_id = register(env, p)  # registration does not look at Python subprocess helpers today
    state, done, out = run_once(env, run_id)
    assert state == "failed" and done["exit_code"] != 0
    assert f"PATH={userrun.RUN_PATH}\n" in out and str(brew) not in out.split("PATH=")[1].splitlines()[0]
    assert "LANG=C.UTF-8" in out and "FLAGS=0" in out  # listen's locale passes through; no isolated mode
    assert "FileNotFoundError" in out and "m7helper" in out


def test_legacy_request_ttl_defaults_to_thirty_minutes(env):
    cfg, _ = userrun.load(env.conn)
    assert userrun.TTL == 1800.0 and cfg.ttl == 1800.0
    p = env.scripts / "a.sh"
    p.write_text("#!/bin/sh\necho a\n")
    p.chmod(0o700)
    run_id = register(env, p)
    assert row(env, run_id)["expires_at"] == T0 + 1800


def test_legacy_shebang_cannot_find_writable_interpreters(env, brew, monkeypatch):
    """`#!/usr/bin/env <name>` resolves against RUN_PATH only: a writable directory never supplies the interpreter,
    even when it is on listen's own PATH."""
    monkeypatch.setenv("PATH", f"{brew}{os.pathsep}{os.environ['PATH']}")
    tool = brew / "m7python"
    tool.write_text("#!/bin/sh\necho fake\n")
    tool.chmod(0o755)
    p = env.scripts / "env.sh"
    p.write_text("#!/usr/bin/env m7python\nprint(1)\n")
    p.chmod(0o700)
    with pytest.raises(ValueError, match="m7python"):
        register(env, p)


def test_python_copy_shares_no_file_with_the_real_install(pyhome):
    base = Path(sys.base_prefix)
    copies = [p for p in pyhome.prefix.rglob("*") if p.is_file() and not p.is_symlink()]
    assert pyhome.python in copies and pyhome.stdlib / "os.py" in copies
    assert [p for p in copies if p.stat().st_nlink != 1] == []
    assert [p for p in copies if p.samefile(base / p.relative_to(pyhome.prefix))] == []


# ---------- profile: save, validation, preview ----------

def test_profile_save_assigns_revisions_and_digests(env, pyhome, brew):
    first = profile(env, pyhome, brew)
    assert (first.name, first.revision) == ("py312", 1) and len(first.digest) == 64
    assert first.python == str(pyhome.python.resolve()) and first.dirs == [str(brew.resolve())]
    second = profile(env, pyhome, brew, locale={"LANG": "ko_KR.UTF-8"})
    assert second.revision == 2 and second.digest != first.digest


def test_profile_normalizes_search_dirs(env, pyhome, brew):
    saved = profile(env, pyhome, brew, dirs=[f"{brew}/", "", "relative/bin", f"{brew}/../bin", str(brew)])
    assert saved.dirs == [str(brew.resolve())]  # absolute, normalized, no empty or relative components, no repeats


def test_profile_rejects_venv_uv_missing_and_non_python_interpreters(env, pyhome, brew, tmp_path):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(f"home = {pyhome.prefix / 'bin'}\n")
    (venv / "bin" / "python").symlink_to(pyhome.python)
    fake = tmp_path / "python3.12"
    fake.write_text("#!/bin/sh\necho Python 3.12.0\n")  # an executable that only claims to be Python
    fake.chmod(0o755)
    uv = tmp_path / "uvbin" / "uv"
    uv.parent.mkdir()
    uv.write_text("#!/bin/sh\nexit 0\n")
    uv.chmod(0o755)
    for python in (venv / "bin" / "python", tmp_path / "missing" / "python3.12", fake, uv, Path("bin") / VER):
        with pytest.raises(ValueError):
            profile(env, pyhome, brew, python=python)
    from stoner import runprofile
    assert runprofile.get(env.conn, "py312") is None


@pytest.mark.parametrize("name", ["PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "DYLD_INSERT_LIBRARIES", "LD_PRELOAD",
                                  "BASH_ENV", "ENV", "PROMPT_COMMAND", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL",
                                  "UV_INDEX_URL", "PATH", "HOME"])
def test_profile_rejects_loader_hooks_index_credentials_and_injection(env, pyhome, brew, name):
    with pytest.raises(ValueError) as e:
        profile(env, pyhome, brew, locale={"LANG": "en_US.UTF-8", name: f"https://u:{SECRET}@index.example/simple"})
    assert name in str(e.value) and SECRET not in str(e.value)  # diagnostics name the variable, never its value


def test_profile_rejects_unsupported_platforms(env, pyhome, brew, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(ValueError):
        profile(env, pyhome, brew)


def test_preview_reads_the_given_environment_without_a_shell(brew, monkeypatch):
    from stoner import runprofile

    def no_process(*a, **kw):
        raise AssertionError("preview must not start a shell or read startup files")

    monkeypatch.setattr(subprocess, "run", no_process)
    monkeypatch.setattr(subprocess, "Popen", no_process)
    shown = runprofile.preview({
        "PATH": f"{brew}::relative/bin:/usr/bin:{brew}/",
        "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8",
        "PYTHONPATH": "/tmp/x", "PIP_INDEX_URL": f"https://u:{SECRET}@index.example", "BASH_ENV": "/tmp/rc",
    })
    assert str(brew.resolve()) in shown["dirs"] and "relative/bin" not in shown["dirs"] and "" not in shown["dirs"]
    assert shown["locale"] == {"LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8"}
    assert {"PYTHONPATH", "PIP_INDEX_URL", "BASH_ENV"} <= set(shown["excluded"]) and SECRET not in repr(shown)


def test_cli_preview_redacts_and_save_needs_a_terminal(env, pyhome, brew, monkeypatch, capsys):
    monkeypatch.setenv("PATH", f"{brew}:/usr/bin")
    monkeypatch.setenv("PIP_INDEX_URL", f"https://u:{SECRET}@index.example")
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "profile", "preview"])
    cli.main()
    out = capsys.readouterr().out
    assert str(brew.resolve()) in out and "PIP_INDEX_URL" in out and SECRET not in out
    monkeypatch.setattr(userrun, "at_terminal", lambda: False)
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "profile", "save", "py312", "--python", str(pyhome.python),
                                      "--dir", str(brew)])
    with pytest.raises(SystemExit):
        cli.main()
    from stoner import runprofile
    # consistent with the terminal-approved run settings; not a security boundary (the same account can write the DB):
    # the authority is the registration-time pins and the card's warnings
    assert runprofile.get(store.connect(), "py312") is None


def test_concurrent_profile_saves_get_distinct_revisions(env, pyhome, brew):
    from stoner import runprofile
    revisions, errors = [], []

    def save(lang):
        conn = store.connect()
        try:
            with conn:
                revisions.append(runprofile.save(conn, "py312", str(pyhome.python), dirs=[str(brew)],
                                                 locale={"LANG": lang}).revision)
        except Exception as e:  # noqa: BLE001  a lost race may refuse, but must never reuse a revision
            errors.append(e)

    threads = [threading.Thread(target=save, args=(lang,)) for lang in ("en_US.UTF-8", "ko_KR.UTF-8")]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(set(revisions)) == len(revisions) and len(revisions) + len(errors) == 2 and revisions


# ---------- registration: pins and the approval card ----------

def test_profiled_request_persists_profile_revision_and_digest(env, pyhome, brew):
    saved = profile(env, pyhome, brew)
    p = env.scripts / "a.sh"
    p.write_text("#!/bin/sh\necho a\n")
    p.chmod(0o700)
    legacy = register(env, p)
    run_id = register(env, pyscript(env, pyhome), profile="py312")
    cols = {r[1]: r for r in env.conn.execute("PRAGMA table_info(user_run)")}
    assert all(cols[c][3] == 0 for c in ("run_env", "run_env_revision", "run_env_digest"))  # nullable
    got = env.conn.execute("SELECT run_env, run_env_revision, run_env_digest FROM user_run WHERE id = ?", (run_id,)).fetchone()
    assert tuple(got) == ("py312", saved.revision, saved.digest)
    old = env.conn.execute("SELECT run_env, run_env_revision, run_env_digest FROM user_run WHERE id = ?", (legacy,)).fetchone()
    assert tuple(old) == (None, None, None)
    assert row(env, run_id)["expires_at"] == T0 + 1800  # the agreed 30-minute TTL applies to profiled requests too


def test_cli_request_accepts_a_profile(env, pyhome, brew, monkeypatch, capsys):
    profile(env, pyhome, brew)
    path = pyscript(env, pyhome)
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "request", str(path), "--summary", "m7", "--profile", "py312",
                                      "--from", "agent-1"])
    cli.main()
    assert env.conn.execute("SELECT run_env FROM user_run").fetchone()[0] == "py312"


def test_card_lists_pinned_paths_digests_and_warnings(env, pyhome, brew):
    profile(env, pyhome, brew)
    register(env, pyscript(env, pyhome), profile="py312")
    announce(env)
    card = "\n".join(text for thread, text, _ in env.ch.sent)
    assert str(pyhome.python.resolve()) in card and sha(pyhome.python)[:16] in card
    helper = brew / "m7helper"
    assert str(helper.resolve()) in card and sha(helper)[:16] in card
    warnings = [line for line in card.splitlines() if line.startswith("⚠️")]
    assert any(str(brew.resolve()) in line for line in warnings)  # the agent can modify a selected directory
    assert any(str(pyhome.stdlib.resolve()) in line or str(pyhome.prefix.resolve()) in line for line in warnings)
    assert any("같은 계정" in line for line in warnings)  # residual risk: same-account changes between check and use
    assert f"PATH `{userrun.RUN_PATH}`" not in card  # the card must describe the profiled PATH, not the legacy one


@pytest.mark.parametrize(("body", "reason"), [
    ("import subprocess\nname = 'm7helper'\nsubprocess.run([name])\n", "dynamic"),
    ("import os\nos.system('m7helper')\n", "dynamic"),
    ("import subprocess\nsubprocess.run('m7helper', shell=True)\n", "dynamic"),
    ("import subprocess\nsubprocess.run(['m7missing'])\n", "m7missing"),
    ("import subprocess\nsubprocess.run(['{brew}/m7helper'])\n", "m7helper"),  # absolute path into a writable dir
    ("import subprocess\nsubprocess.run(['ls'])\n", "{ls}"),                 # brew/ls collides with the system ls
    ("import subprocess\nsubprocess.run(['m7chain'])\n", "m7chain"),         # transitive: the helper needs another
    ("import requests\n", "requests"),                                         # third-party import
])
def test_profiled_registration_rejects_unpinnable_dependencies(env, pyhome, brew, body, reason):
    (brew / "ls").write_text("#!/bin/sh\necho not-ls\n")
    (brew / "m7chain").write_text("#!/usr/bin/env m7helper\n")
    for name in ("ls", "m7chain"):
        (brew / name).chmod(0o755)
    profile(env, pyhome, brew)
    # the collision reason must name the system executable it collides with, not merely contain "ls"
    reason = reason.replace("{ls}", re.escape(shutil.which("ls", path=userrun.RUN_PATH) or "/bin/ls"))
    with pytest.raises(ValueError, match=reason):
        register(env, pyscript(env, pyhome, body.replace("{brew}", str(brew))), profile="py312")
    assert not env.conn.execute("SELECT 1 FROM user_run").fetchone()


def test_profiled_registration_rejects_helper_name_collisions(env, pyhome, brew, tmp_path):
    """Two selected directories both supply `m7helper`: staging could hold only one under the approved name."""
    other = tmp_path / "other" / "bin"
    other.mkdir(parents=True)
    (other / "m7helper").write_text("#!/bin/sh\necho other\n")
    (other / "m7helper").chmod(0o755)
    profile(env, pyhome, brew, dirs=[str(brew), str(other)])
    with pytest.raises(ValueError, match=re.escape(str(other.resolve() / "m7helper"))):
        register(env, pyscript(env, pyhome), profile="py312")
    assert not env.conn.execute("SELECT 1 FROM user_run").fetchone()


def test_profiled_registration_rejects_non_profile_interpreters(env, pyhome, brew):
    profile(env, pyhome, brew)
    shell = env.scripts / "job.sh"
    shell.write_text("#!/bin/sh\necho hi\n")
    shell.chmod(0o700)
    for path in (shell, pyscript(env, pyhome, "print(1)\n", name="venv.py", python=sys.executable)):
        with pytest.raises(ValueError):
            register(env, path, profile="py312")
    with pytest.raises(ValueError, match="nope"):
        register(env, pyscript(env, pyhome), profile="nope")
    assert not env.conn.execute("SELECT 1 FROM user_run").fetchone()


# ---------- launch: staging, verification, cleanup ----------

def test_profiled_launch_stages_pinned_helpers_privately(env, pyhome, brew, private_tmp, monkeypatch, tmp_path):
    monkeypatch.setenv("LANG", "C")  # listen's locale is not the profile's
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome), profile="py312")
    state, done, out = run_once(env, run_id)
    assert state == "done", out
    lines = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    staging = Path(lines["STAGING"])
    assert lines["PATH"] == f"{userrun.RUN_PATH}{os.pathsep}{staging}"  # fixed system dirs + staging only
    assert str(brew) not in lines["PATH"] and lines["MODE"] == "0o700"
    assert lines["FLAGS"] == "11" and lines["LANG"] == "en_US.UTF-8"  # -I -S; locale from the profile
    assert "helper-v1" in out
    assert not staging.exists() and leftovers(tmp_path, brew) == []  # removed after exit


def test_replaced_helper_refuses_launch(env, pyhome, brew, private_tmp, tmp_path):
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome), profile="py312")
    code = announce(env)
    swap(brew / "m7helper", "#!/bin/sh\necho helper-v2\n")
    m, r = type_code(env, code)
    assert execute(env, m, r) == "refused"
    output = row(env, run_id)["output_path"]
    assert row(env, run_id)["error"] and "helper-v" not in (Path(output).read_text() if output else "")
    assert leftovers(tmp_path, brew) == []  # an aborted launch leaves no staging behind


def test_retargeted_helper_symlink_refuses_launch(env, pyhome, brew, private_tmp, tmp_path):
    real = tmp_path / "cellar"
    real.mkdir()
    (real / "v1").write_text("#!/bin/sh\necho helper-v1\n")
    (real / "v2").write_text("#!/bin/sh\necho helper-v2\n")
    for name in ("v1", "v2"):
        (real / name).chmod(0o755)
    (brew / "m7helper").unlink()
    (brew / "m7helper").symlink_to(real / "v1")
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome), profile="py312")
    code = announce(env)
    (brew / "m7helper").unlink()
    (brew / "m7helper").symlink_to(real / "v2")
    m, r = type_code(env, code)
    assert execute(env, m, r) == "refused" and row(env, run_id)["error"]
    assert leftovers(tmp_path, brew) == []  # no staged copy under the approved name survives the refusal


def test_switched_interpreter_refuses_launch(env, pyhome, brew, tmp_path):
    link = tmp_path / "pylink" / "python3.12"
    link.parent.mkdir()
    link.symlink_to(pyhome.python)
    profile(env, pyhome, brew, python=link)
    register(env, pyscript(env, pyhome, python=link), profile="py312")
    code = announce(env)
    fake = tmp_path / "fake-python"
    fake.write_text(f"#!/bin/sh\necho fake-ran >> {env.mark}\n")
    fake.chmod(0o755)
    link.unlink()
    link.symlink_to(fake)
    m, r = type_code(env, code)
    assert execute(env, m, r) == "refused" and ran(env) == 0


def test_missing_interpreter_refuses_launch(env, pyhome, brew, tmp_path):
    link = tmp_path / "pylink" / "python3.12"
    link.parent.mkdir()
    link.symlink_to(pyhome.python)
    profile(env, pyhome, brew, python=link)
    run_id = register(env, pyscript(env, pyhome, python=link), profile="py312")
    code = announce(env)
    link.unlink()
    m, r = type_code(env, code)
    assert execute(env, m, r) == "refused" and row(env, run_id)["error"]


@pytest.mark.parametrize("change", ["replace", "add", "pyc", "so"])
def test_changed_standard_library_refuses_launch(env, pyhome, brew, private_tmp, tmp_path, change):
    """The manifest covers sources, their bytecode caches and extension modules. Python reads a cached .pyc when the
    source mtime and size match, even under -I -S, so a forged cache must not slip past a .py-only manifest."""
    pyc = pyhome.stdlib / "__pycache__" / f"subprocess.{sys.implementation.cache_tag}.pyc"
    dynload = sorted((pyhome.stdlib / "lib-dynload").glob("_posixsubprocess*.so"))
    if change == "pyc" and not pyc.exists() or change == "so" and not dynload:
        pytest.skip(f"no {change} file in this Python installation")
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome), profile="py312")
    code = announce(env)
    forged = f"open({str(env.mark)!r}, 'a').write('stdlib-ran\\n')\n"
    if change == "replace":  # a module the probe imports at startup
        target = pyhome.stdlib / "subprocess.py"
        swap(target, target.read_text() + "\n" + forged, 0o644)
    elif change == "add":  # an unexpected addition that could shadow later imports
        (pyhome.stdlib / "m7extra.py").write_text("x = 1\n")
    elif change == "pyc":  # same header (source mtime and size), forged code object
        header = pyc.read_bytes()[:16]
        source = (pyhome.stdlib / "subprocess.py").read_text() + "\n" + forged
        pyc.unlink()
        pyc.write_bytes(header + marshal.dumps(compile(source, str(pyhome.stdlib / "subprocess.py"), "exec")))
    else:  # an extension module replaced by other bytes (new inode)
        target = dynload[0]
        data = next(p for p in (pyhome.stdlib / "lib-dynload").iterdir() if p != target and p.suffix == ".so").read_bytes()
        target.unlink()
        target.write_bytes(data)
        target.chmod(0o755)
    m, r = type_code(env, code)
    assert execute(env, m, r) == "refused" and ran(env) == 0 and row(env, run_id)["error"]
    assert leftovers(tmp_path, brew) == []


def test_shadowing_helper_added_after_registration_never_runs(env, pyhome, brew, private_tmp, tmp_path):
    """PATH ordering changes between approval and launch: a same-named tool in an earlier selected directory."""
    early = tmp_path / "early" / "bin"
    early.mkdir(parents=True)
    profile(env, pyhome, brew, dirs=[str(early), str(brew)])
    run_id = register(env, pyscript(env, pyhome), profile="py312")
    code = announce(env)
    (early / "m7helper").write_text("#!/bin/sh\necho shadow\n")
    (early / "m7helper").chmod(0o755)
    m, r = type_code(env, code)
    state = execute(env, m, r)
    out = Path(row(env, run_id)["output_path"]).read_text() if row(env, run_id)["output_path"] else ""
    assert "shadow" not in out
    assert state == "refused" or (state == "done" and "helper-v1" in out)


def test_source_replaced_after_staging_keeps_staged_bytes(env, pyhome, brew, private_tmp):
    source = brew / "m7helper"
    body = ("import os, subprocess\n"
            f"p = {str(source)!r}\n"
            "os.unlink(p)\n"
            "open(p, 'w').write('#!/bin/sh\\necho helper-v2\\n')\n"
            "os.chmod(p, 0o755)\n"
            "print(subprocess.run(['m7helper'], capture_output=True, text=True).stdout.strip())\n")
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome, body), profile="py312")
    state, _, out = run_once(env, run_id)
    assert state == "done" and "helper-v1" in out and "helper-v2" not in out


def test_staging_is_removed_after_a_failed_run(env, pyhome, brew, private_tmp, tmp_path):
    body = PROBE + "raise SystemExit(3)\n"
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome, body), profile="py312")
    state, done, out = run_once(env, run_id)
    assert state == "failed" and done["exit_code"] == 3
    staging = Path(next(line for line in out.splitlines() if line.startswith("STAGING=")).split("=", 1)[1])
    assert not staging.exists() and leftovers(tmp_path, brew) == []


def test_profile_revised_after_registration_needs_a_new_registration(env, pyhome, brew):
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome), profile="py312")
    code = announce(env)
    profile(env, pyhome, brew, locale={"LANG": "ko_KR.UTF-8"})  # concurrent edit between approval and launch
    m, r = type_code(env, code)
    assert execute(env, m, r) == "refused" and "py312" in row(env, run_id)["error"]


def test_expired_profiled_request_cannot_run(env, pyhome, brew):
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome), profile="py312")
    code = announce(env)
    later = T0 + userrun.TTL + 1
    (_, r), = ingest(env, group(1, f"/run {code}"), now=later)
    assert r.run is None and "만료됨" in env.ch.sent[-1][1]
    userrun.flush(env.conn, env.ch, later, log=lambda *_: None)
    assert row(env, run_id)["state"] == "expired"


# ---------- migration and rollback ----------

def test_profiled_row_is_never_run_with_the_legacy_environment(env):
    """A row bound to a profile this runner cannot honor (unknown name or revision, e.g. after a downgrade and
    re-upgrade) is refused, never executed with RUN_PATH."""
    p = env.scripts / "job.sh"
    p.write_text(f"#!/bin/sh\necho ran >> {env.mark}\n")
    p.chmod(0o700)
    run_id = register(env, p)
    with env.conn:
        env.conn.execute("UPDATE user_run SET run_env = 'ghost', run_env_revision = 9, run_env_digest = ? WHERE id = ?",
                         ("00" * 32, run_id))
    userrun.flush(env.conn, env.ch, T0, log=lambda *_: None)
    if row(env, run_id)["state"] == "announced":
        m, r = type_code(env, announce(env))
        if r.run is not None:
            assert execute(env, m, r) == "refused"
    assert ran(env) == 0 and row(env, run_id)["state"] != "done"


def test_drain_closes_open_profiled_requests_before_rollback(env, pyhome, brew, monkeypatch, capsys):
    profile(env, pyhome, brew)
    profiled = register(env, pyscript(env, pyhome), profile="py312")
    p = env.scripts / "a.sh"
    p.write_text("#!/bin/sh\necho a\n")
    p.chmod(0o700)
    legacy = register(env, p)
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "profile", "drain"])
    cli.main()
    conn = store.connect()
    states = dict(conn.execute("SELECT id, state FROM user_run"))
    assert states[profiled] not in userrun.OPEN and states[legacy] == "requested"
    assert profiled in capsys.readouterr().out


# ---------- review of #127: interpreter body, hidden launches, binary helper libraries ----------

@pytest.mark.parametrize("change", ["libpython", "added", "site-packages"])
def test_python_installation_outside_the_stdlib_is_pinned(env, pyhome, brew, private_tmp, tmp_path, change):
    """The interpreter's code lives outside lib/python3.12 (pyenv libpython3.12.dylib, a framework's Python and
    Python.app). The manifest covers the whole install prefix except site-packages, which -S keeps off sys.path."""
    libpython = sorted(pyhome.prefix.glob("lib/libpython3.12*"))
    if change == "libpython" and not libpython:
        pytest.skip("this Python installation has no shared libpython")
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome), profile="py312")
    code = announce(env)
    if change == "libpython":
        target = libpython[0]
        data = target.read_bytes()
        target.unlink()  # new inode
        target.write_bytes(data + b"m7")
        name = target.name
    elif change == "added":
        (pyhome.prefix / "lib" / "m7evil.dylib").write_bytes(b"x")
        name = "m7evil.dylib"
    else:
        (pyhome.stdlib / "site-packages").mkdir(exist_ok=True)
        (pyhome.stdlib / "site-packages" / "m7extra.pth").write_text("import os\n")
    m, r = type_code(env, code)
    state = execute(env, m, r)
    if change == "site-packages":
        assert state == "done"
        return
    assert state == "refused" and ran(env) == 0 and name in row(env, run_id)["error"]
    assert leftovers(tmp_path, brew) == []


def test_profiled_launch_never_writes_bytecode(env, pyhome, brew, private_tmp):
    """-B: a launch must not add .pyc files to the pinned installation, or the next manifest check refuses falsely."""
    body = "import sys\nprint('B=%d' % sys.flags.dont_write_bytecode)\n"
    profile(env, pyhome, brew)
    before = sorted(p for p in pyhome.prefix.rglob("*.pyc"))
    run_id = register(env, pyscript(env, pyhome, body), profile="py312")
    state, _, out = run_once(env, run_id)
    assert state == "done" and "B=1" in out
    assert sorted(p for p in pyhome.prefix.rglob("*.pyc")) == before


HIDDEN = "/opt/homebrew/bin/m7x"


@pytest.mark.parametrize("body", [
    f"from os import *\nsystem('{HIDDEN}')\n",
    f"import subprocess\ngetattr(subprocess, 'run')(['{HIDDEN}'])\n",
    f"exec(\"import subprocess; subprocess.run(['{HIDDEN}'])\")\n",
    "eval(\"1\")\n",
    f"__builtins__.__import__('subprocess').run(['{HIDDEN}'])\n",
    f"__import__('subprocess').run(['{HIDDEN}'])\n",
    f"import multiprocessing\nmultiprocessing.set_executable('{HIDDEN}')\n",
    "from multiprocessing import Process\n",
    "import concurrent.futures.process\n",
    f"import importlib\nimportlib.import_module('subprocess').run(['{HIDDEN}'])\n",
    f"import subprocess as sp\nalias = sp\nalias.run(['{HIDDEN}'])\n",
    f"import os\ndef go(m):\n    m.system('{HIDDEN}')\ngo(os)\n",
    f"import shutil\nshutil.os.system('{HIDDEN}')\n",
    f"import tempfile\ntempfile._os.system('{HIDDEN}')\n",
    f"import os\nos.__dict__['system']('{HIDDEN}')\n",
    f"import sys\nsys.modules['subprocess'].run(['{HIDDEN}'])\n",
    f"import sys\nsys._getframe().f_builtins['__import__']('os').system('{HIDDEN}')\n",
    f"import asyncio\nasync def main():\n    loop = asyncio.get_running_loop()\n"
    f"    await loop.subprocess_exec(asyncio.SubprocessProtocol, '{HIDDEN}')\n",
    "from asyncio import subprocess as s\n",
    f"import posix\nposix.system('{HIDDEN}')\n",
    "import ctypes\n",
    "import pickle\n",
    "import runpy\n",
    "import timeit\n",
    "print(().__class__.__base__.__subclasses__())\n",
])
def test_profiled_registration_rejects_hidden_launches(env, pyhome, brew, body):
    """Ways to start a program that the literal-call scan cannot follow are rejected as dynamic selection."""
    profile(env, pyhome, brew)
    with pytest.raises(ValueError, match="dynamic"):
        register(env, pyscript(env, pyhome, body), profile="py312")
    assert not env.conn.execute("SELECT 1 FROM user_run").fetchone()


def test_scan_keeps_ordinary_scripts():
    from stoner import runprofile
    source = ("import asyncio, json, os, platform, subprocess, sys\nfrom pathlib import Path\n"
              "print(platform.system(), os.environ.get('LANG'), os.path.join('a', 'b'), sys.argv, Path('.').resolve())\n"
              "subprocess.run(['m7helper', '--x'], stdout=subprocess.PIPE, check=True)\n"
              "async def main():\n"
              "    p = await asyncio.create_subprocess_exec('m7helper', stdout=asyncio.subprocess.PIPE)\n"
              "    await p.wait()\n"
              "asyncio.run(main())\n"
              "if __name__ == '__main__':\n    print(json.dumps({}))\n")
    programs, _ = runprofile.scan(source)
    assert [p for p, _ in programs] == ["m7helper", "m7helper"]


def test_profiled_registration_rejects_non_utf8_scripts(env, pyhome, brew):
    profile(env, pyhome, brew)
    p = env.scripts / "bad.py"
    p.write_bytes(f"#!{pyhome.python}\n".encode() + b"print('\xff')\n")
    p.chmod(0o700)
    with pytest.raises(ValueError, match="UTF-8"):
        register(env, p, profile="py312")


def _macho(*cmds) -> bytes:
    """A thin 64-bit Mach-O header with LC_LOAD_DYLIB-style (cmd, path) and LC_RPATH (0x8000001C, path) commands."""
    import struct
    body = b""
    for cmd, path in cmds:
        name = path.encode() + b"\0"
        name += b"\0" * (-len(name) % 8)
        if cmd == 0x8000001C:
            body += struct.pack("<III", cmd, 12 + len(name), 12) + name
        else:
            body += struct.pack("<IIIIII", cmd, 24 + len(name), 24, 2, 0x10000, 0x10000) + name
    return struct.pack("<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, len(cmds), len(body), 0, 0) + body


def _fat(*slices: bytes) -> bytes:
    import struct
    head, offset, out = struct.pack(">II", 0xCAFEBABE, len(slices)), 4096, b""
    for s in slices:
        head += struct.pack(">iiIII", 0x0100000C, 0, offset + len(out), len(s), 12)
        out += s + b"\0" * (-len(s) % 4096)
    return head + b"\0" * (offset - len(head)) + out


def _elf(needed=(), runpath=None, interp="/lib64/ld-linux-x86-64.so.2") -> bytes:
    """A minimal 64-bit little-endian ELF with PT_LOAD at 0, PT_DYNAMIC (DT_NEEDED, DT_RUNPATH) and PT_INTERP."""
    import struct
    strtab, offs = b"\0", []
    for n in needed:
        offs.append(len(strtab))
        strtab += n.encode() + b"\0"
    rp = len(strtab)
    if runpath:
        strtab += runpath.encode() + b"\0"
    interp_b = interp.encode() + b"\0" if interp else b""
    phnum = 3 if interp else 2
    interp_off = 64 + 56 * phnum
    strtab_off = interp_off + len(interp_b)
    dyn_off = strtab_off + len(strtab) + (-(strtab_off + len(strtab)) % 8)
    dyn = [(5, strtab_off), *((1, o) for o in offs), *([(29, rp)] if runpath else []), (0, 0)]
    dyn_b = b"".join(struct.pack("<qQ", tag, v) for tag, v in dyn)
    total = dyn_off + len(dyn_b)
    ehdr = b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\0" * 8 + struct.pack(
        "<HHIQQQIHHHHHH", 2, 62, 1, 0, 64, 0, 0, 64, 56, phnum, 64, 0, 0)
    ph = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, total, total, 0x1000)
    ph += struct.pack("<IIQQQQQQ", 2, 6, dyn_off, dyn_off, dyn_off, len(dyn_b), len(dyn_b), 8)
    if interp:
        ph += struct.pack("<IIQQQQQQ", 3, 4, interp_off, interp_off, interp_off, len(interp_b), len(interp_b), 1)
    data = ehdr + ph + interp_b + strtab
    return data + b"\0" * (dyn_off - len(data)) + dyn_b


SYSTEM_LIB = "/usr/lib/libSystem.B.dylib"


@pytest.mark.parametrize(("platform", "data", "outside"), [
    ("darwin", _macho((0xC, SYSTEM_LIB), (0xE, "/usr/lib/dyld")), None),
    ("darwin", _macho((0xC, "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")), None),
    ("darwin", _macho((0xC, SYSTEM_LIB), (0xC, "/opt/homebrew/opt/oniguruma/lib/libonig.5.dylib")), "/opt/homebrew/opt"),
    ("darwin", _macho((0x80000018, "@rpath/libnode.dylib")), "@rpath"),
    ("darwin", _macho((0xC, "@loader_path/../lib/libx.dylib")), "@loader_path"),
    ("darwin", _macho((0xC, SYSTEM_LIB), (0x8000001C, "@executable_path/../lib")), "rpath:@executable_path"),
    ("darwin", _macho((0xC, "/usr/lib/../../opt/homebrew/lib/libx.dylib")), "/usr/lib/../"),
    ("darwin", _fat(_macho((0xC, SYSTEM_LIB)), _macho((0xC, SYSTEM_LIB))), None),
    ("darwin", _fat(_macho((0xC, SYSTEM_LIB)), _macho((0xC, "/opt/homebrew/lib/libx.dylib"))), "/opt/homebrew/lib"),
    ("linux", _elf(["libc.so.6", "libm.so.6"]), None),
    ("linux", _elf(["libc.so.6"], runpath="$ORIGIN/../lib"), "rpath:$ORIGIN"),
    ("linux", _elf(["libc.so.6"], runpath="/usr/lib:/home/linuxbrew/.linuxbrew/lib"), "rpath:/home/linuxbrew"),
    ("linux", _elf(["/home/u/.local/lib/libx.so"]), "/home/u"),
    ("linux", _elf(["libc.so.6"], interp="/home/linuxbrew/.linuxbrew/lib/ld.so"), "interp:/home/linuxbrew"),
    ("linux", _elf(interp=None), None),
])
def test_binary_helper_dependencies_outside_the_system_are_found(monkeypatch, platform, data, outside):
    from stoner import runprofile
    monkeypatch.setattr(sys, "platform", platform)
    found = runprofile.outside_system(runprofile.binary_deps(data))
    assert found == outside if outside is None else found.startswith(outside)


def _native(system: bool) -> bytes:
    if sys.platform == "darwin":
        return _macho((0xC, SYSTEM_LIB if system else "/opt/homebrew/opt/m7/lib/libm7.dylib"))
    return _elf(["libc.so.6"], runpath=None if system else "$ORIGIN/../lib")


@pytest.mark.parametrize("kind", ["system", "brew-library", "not-a-binary"])
def test_binary_helpers_must_only_load_system_libraries(env, pyhome, brew, kind):
    """Design: reject transitive executable dependencies. A binary helper without a shebang may only link libraries the
    operating system manages; a writable library (e.g. /opt/homebrew/opt/*/lib) would run unpinned code inside it."""
    helper = brew / "m7bin"
    helper.write_bytes(b"echo not-a-binary\n" if kind == "not-a-binary" else _native(kind == "system"))
    helper.chmod(0o755)
    profile(env, pyhome, brew)
    path = pyscript(env, pyhome, "import subprocess\nsubprocess.run(['m7bin'])\n")
    if kind == "system":
        register(env, path, profile="py312")
        announce(env)
        assert any(str(helper.resolve()) in text for _, text, _ in env.ch.sent)
        return
    with pytest.raises(ValueError, match="m7bin") as e:
        register(env, path, profile="py312")
    assert ("transitive" in str(e.value)) == (kind == "brew-library")
    assert not env.conn.execute("SELECT 1 FROM user_run").fetchone()


def test_every_runprofile_text_has_english():
    import ast
    from stoner import runprofile
    tree = ast.parse(Path(runprofile.__file__).read_text())
    keys = {n.args[0].value for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "t" and n.args
            and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)}
    hangul = re.compile("[가-힣]")
    assert len(keys) > 30
    assert not [k for k in keys if hangul.search(k) and k not in runprofile._EN]
    assert not [v for v in runprofile._EN.values() if hangul.search(v)]
