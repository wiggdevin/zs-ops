"""path-guards/codex: `codex exec` in the workspace-write sandbox is refused, everything else runs.

Each case runs through a real shell (sh, bash and zsh when present), with the guard first on PATH and
a stub standing in for the real codex, and checks whether the stub ran, the guard refused, or
neither (plain text that never calls codex). Portable: Python 3.9+, no real codex needed."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

GUARDS = Path(__file__).resolve().parent.parent / "path-guards"
SHELLS = [s for s in ("sh", "bash", "zsh") if shutil.which(s)]

BLOCKED = [
    "codex exec -s workspace-write x",
    "codex exec --sandbox workspace-write x",
    "codex exec --sandbox=workspace-write x",
    "codex exec -sworkspace-write x",
    "codex exec -s=workspace-write x",
    "codex e -s workspace-write x",
    "codex exec --full-auto x",
    "codex exec --approve-for-me x",
    "codex --approve-for-me exec x",
    "codex -c sandbox_mode=workspace-write exec x",
    "codex -s workspace-write exec x",
    "codex exec --config=sandbox_mode=workspace-write x",
    "codex exec -csandbox_mode=workspace-write x",
    "codex exec -c 'sandbox_mode = \"workspace-write\" # worker profile' x",
    "codex exec -c 'profiles.ui.sandbox_mode=workspace-write' x",
    "codex exec -s workspace-write -c sandbox_mode=read-only x",  # -s wins in codex; any signal denies
    "codex exec -s workspace-write -- review",
    "codex exec -s workspace-write review",
    "codex exec 'the prompt' -s workspace-write",
    "codex --image a.png b.png -s workspace-write exec x",
    "codex --remote ws://127.0.0.1:1 exec -s workspace-write x",
    "codex exec --thread-source review -s workspace-write x",
    "codex exec -s workspace-write -o -s-out.md x",
    "codex exec -m gpt-6.3-astra -c model_reasoning_effort=high -C . -s workspace-write -o a.md - < /dev/null",
    "env -u FOO codex exec -s workspace-write x",
    "nice -n 10 codex exec -s workspace-write x",
    "sh -c 'cd . && codex exec -s workspace-write x'",
    "eval \"codex exec -s workspace-write x\"",
    "printf x | xargs codex exec -s workspace-write",
    "if true; then codex exec -s workspace-write x; fi",
    "out=\"$(codex exec -s workspace-write x)\"",
    "2>/dev/null codex exec -s workspace-write x",
    "codex exec >/dev/null 2>&1 -s workspace-write x",
    "codex exec -s workspace-write</dev/null",
    "true # it's fine\ncodex exec -s workspace-write x",
    "cat <<EOF\n$(codex exec -s workspace-write x)\nEOF",
    "codex-deepseek exec -s workspace-write x",
    "ZS_CODEX_SANDBOX_OK=0 codex exec -s workspace-write x",
]

RAN = [
    "codex exec x",
    "codex exec -s read-only x",
    "codex exec -s danger-full-access x",
    "codex exec review --base main",
    "codex exec -c model=gpt-6.2-sol -s read-only x",
    "codex exec -c sandbox_mode=read-only x",
    "codex sandbox -c sandbox_mode=workspace-write -- true",
    "codex -s workspace-write 'an interactive prompt'",
    "codex exec -s workspace-write --help",
    "codex exec -- --full-auto",
    "codex exec -- -s workspace-write",
    "codex exec -o -s-out.md x",
    "codex -i a.png exec -s workspace-write x",  # clap reads exec as a second image: no exec runs
    "codex app-server",
    "codex --version",
    "ZS_CODEX_SANDBOX_OK=1 codex exec -s workspace-write x",
    "codex-deepseek exec -s read-only x",
]

TEXT = [  # mention the flag but never call codex
    "echo 'codex exec -s workspace-write x'",
    "printf '%s\\n' 'docs: note\ncodex exec -s workspace-write kills browsers'",
    "cat <<'EOF'\ncodex exec -s workspace-write\nEOF",
    "cat <<'END-TEXT'\n  END-TEXT\ncodex exec --full-auto\nEND-TEXT",
    "printf '%s\\n' ';' codex exec -s workspace-write",
    "grep -c 'codex exec -s workspace-write' /dev/null || true",
]


def setup():
    root = Path(tempfile.mkdtemp(prefix="codex-guard-"))
    stub_bin = root / "bin"
    stub_bin.mkdir()
    real = root / "real-codex"
    real.write_text('#!/bin/sh\necho ran >> "$HOME/ran"\n')
    real.chmod(0o755)
    deep = stub_bin / "codex-deepseek"  # like ~/bin/codex-deepseek: calls `codex` through PATH
    deep.write_text('#!/bin/sh\nexec codex --profile deepseek-v4-flash "$@"\n')
    deep.chmod(0o755)
    home = root / "home"
    (home / ".config/zs-ops").mkdir(parents=True)
    env = {
        "PATH": "%s:%s:/usr/bin:/bin" % (GUARDS, stub_bin),
        "HOME": str(home),
        "ZS_CODEX_REAL": str(real),
    }
    return root, home, env


def outcome(shell, command):
    root, home, env = setup()
    try:
        if shell != "bash" and "$'" in command:
            return None
        r = subprocess.run([shell, "-c", command], cwd=str(root), env=env, capture_output=True, text=True, timeout=20)
        ran = (home / "ran").exists()
        log = home / ".config/zs-ops/codex-guard.log"
        denied = log.exists() and " DENY " in log.read_text()
        if ran and denied:
            return "both"
        if denied:
            return "blocked"
        return "ran" if ran else "none"
    finally:
        shutil.rmtree(str(root), ignore_errors=True)


def check(cases, want):
    bad = []
    for shell in SHELLS:
        for c in cases:
            got = outcome(shell, c)
            if got is not None and got != want:
                bad.append("%s: %r -> %s (want %s)" % (shell, c, got, want))
    assert not bad, "\n".join(bad)


def test_blocked():
    check(BLOCKED, "blocked")


def test_ran():
    check(RAN, "ran")


def test_text_is_not_a_launch():
    check(TEXT, "none")


def test_bash_ansi_c_quoting():
    if "bash" not in SHELLS:
        return
    assert outcome("bash", "codex exec -c $'sandbox_mode\\t=\\tworkspace-write' x") == "blocked"
    assert outcome("bash", "printf '%s\\n' $'don\\'t; codex exec -s workspace-write x'") == "none"


def test_exit_code_and_log_hold_no_arguments():
    root, home, env = setup()
    try:
        r = subprocess.run(["sh", "-c", "codex exec -s workspace-write 'SECRET_PROMPT' TOKEN=abc"],
                           cwd=str(root), env=env, capture_output=True, text=True)
        assert r.returncode == 3, r
        assert "BLOCKED by the codex guard" in r.stderr and "ZS_CODEX_SANDBOX_OK=1" in r.stderr, r.stderr
        log = (home / ".config/zs-ops/codex-guard.log").read_text()
        assert " DENY -s workspace-write cwd=" in log, log
        assert "SECRET_PROMPT" not in log and "TOKEN" not in log, log
        env["ZS_CODEX_SANDBOX_OK"] = "1"
        r = subprocess.run(["sh", "-c", "codex exec -s workspace-write x"], cwd=str(root), env=env)
        assert r.returncode == 0 and (home / "ran").exists()
        assert "ALLOW-OVERRIDE" in (home / ".config/zs-ops/codex-guard.log").read_text()
    finally:
        shutil.rmtree(str(root), ignore_errors=True)


def test_missing_real_binary():
    root, home, env = setup()
    try:
        env["ZS_CODEX_REAL"] = str(root / "nope")
        r = subprocess.run(["sh", "-c", "codex exec x"], cwd=str(root), env=env, capture_output=True, text=True)
        assert r.returncode == 127 and "real codex not found" in r.stderr
    finally:
        shutil.rmtree(str(root), ignore_errors=True)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    sys.exit(0)
