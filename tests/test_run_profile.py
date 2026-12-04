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

M7 = pytest.mark.xfail(strict=True, reason="M7 run profiles are not implemented")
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
    """Replace a file by a new inode. The Python copy is hard-linked to the real install: never write in place."""
    path.unlink()
    path.write_text(data)
    path.chmod(mode)


@pytest.fixture
def pyhome(tmp_path):
    """A private, hard-linked copy of this test interpreter's Python 3.12 installation (bin + standard library).
    Tests may add or replace files in the copy without touching the real install."""
    if sys.version_info[:2] != (3, 12):
        pytest.skip("M7 profiles support direct Python 3.12 only")
    base, prefix = Path(sys.base_prefix), tmp_path / "py312"
    lib = Path("lib") / VER
    try:
        (prefix / "bin").mkdir(parents=True)
        os.link(base / "bin" / VER, prefix / "bin" / VER)
        for root, dirs, files in os.walk(base / "lib"):
            rel = Path(root).relative_to(base)
            if rel == lib:
                dirs[:] = [d for d in dirs if d not in ("test", "site-packages", "idlelib", "tkinter", "turtledemo")]
            (prefix / rel).mkdir(parents=True, exist_ok=True)
            for name in files:
                os.link(Path(root) / name, prefix / rel / name)
    except OSError as e:
        pytest.skip(f"cannot hard-link the Python installation: {e}")
    python = prefix / "bin" / VER
    probe = subprocess.run([python, "-I", "-S", "-c", "import sys; print(sys.prefix)"], capture_output=True, text=True)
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


# ---------- profile: save, validation, preview ----------

@M7
def test_profile_save_assigns_revisions_and_digests(env, pyhome, brew):
    first = profile(env, pyhome, brew)
    assert (first.name, first.revision) == ("py312", 1) and len(first.digest) == 64
    assert first.python == str(pyhome.python.resolve()) and first.dirs == [str(brew.resolve())]
    second = profile(env, pyhome, brew, locale={"LANG": "ko_KR.UTF-8"})
    assert second.revision == 2 and second.digest != first.digest


@M7
def test_profile_normalizes_search_dirs(env, pyhome, brew):
    saved = profile(env, pyhome, brew, dirs=[f"{brew}/", "", "relative/bin", f"{brew}/../bin", str(brew)])
    assert saved.dirs == [str(brew.resolve())]  # absolute, normalized, no empty or relative components, no repeats


@M7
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


@M7
@pytest.mark.parametrize("name", ["PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "DYLD_INSERT_LIBRARIES", "LD_PRELOAD",
                                  "BASH_ENV", "ENV", "PROMPT_COMMAND", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL",
                                  "UV_INDEX_URL", "PATH", "HOME"])
def test_profile_rejects_loader_hooks_index_credentials_and_injection(env, pyhome, brew, name):
    with pytest.raises(ValueError) as e:
        profile(env, pyhome, brew, locale={"LANG": "en_US.UTF-8", name: f"https://u:{SECRET}@index.example/simple"})
    assert name in str(e.value) and SECRET not in str(e.value)  # diagnostics name the variable, never its value


@M7
def test_profile_rejects_unsupported_platforms(env, pyhome, brew, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(ValueError):
        profile(env, pyhome, brew)


@M7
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


@M7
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


@M7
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

@M7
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


@M7
def test_cli_request_accepts_a_profile(env, pyhome, brew, monkeypatch, capsys):
    profile(env, pyhome, brew)
    path = pyscript(env, pyhome)
    monkeypatch.setattr(sys, "argv", ["stoner", "run", "request", str(path), "--summary", "m7", "--profile", "py312",
                                      "--from", "agent-1"])
    cli.main()
    assert env.conn.execute("SELECT run_env FROM user_run").fetchone()[0] == "py312"


@M7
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


@M7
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


@M7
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


@M7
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

@M7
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


@M7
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


@M7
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


@M7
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


@M7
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


@M7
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


@M7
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


@M7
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


@M7
def test_staging_is_removed_after_a_failed_run(env, pyhome, brew, private_tmp, tmp_path):
    body = PROBE + "raise SystemExit(3)\n"
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome, body), profile="py312")
    state, done, out = run_once(env, run_id)
    assert state == "failed" and done["exit_code"] == 3
    staging = Path(next(line for line in out.splitlines() if line.startswith("STAGING=")).split("=", 1)[1])
    assert not staging.exists() and leftovers(tmp_path, brew) == []


@M7
def test_profile_revised_after_registration_needs_a_new_registration(env, pyhome, brew):
    profile(env, pyhome, brew)
    run_id = register(env, pyscript(env, pyhome), profile="py312")
    code = announce(env)
    profile(env, pyhome, brew, locale={"LANG": "ko_KR.UTF-8"})  # concurrent edit between approval and launch
    m, r = type_code(env, code)
    assert execute(env, m, r) == "refused" and "py312" in row(env, run_id)["error"]


@M7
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

@M7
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


@M7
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
