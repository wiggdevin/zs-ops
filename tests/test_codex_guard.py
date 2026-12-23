"""path-guards/codex: `codex exec` in the workspace-write sandbox is refused, everything else runs.

Each case runs through a real shell (sh, bash and zsh when present), with the guard first on PATH and
a stub standing in for the real codex, and checks whether the stub ran, the guard refused, or
neither (plain text that never calls codex). Portable: Python 3.9+, no real codex needed."""
import os
import shutil
import subprocess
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
    "codex exec --approve-for-me x",
    "codex --approve-for-me exec x",
    "codex -c sandbox_mode=workspace-write exec x",
    "codex -s workspace-write exec x",
    "codex exec --config=sandbox_mode=workspace-write x",
    "codex exec -csandbox_mode=workspace-write x",
    "codex exec -c 'sandbox_mode = \"workspace-write\" # worker profile' x",
    "codex exec -c sandbox_mode=read-only -s workspace-write x",  # -s wins over -c in codex
    "codex -s read-only exec -s workspace-write x",  # exec's own selector wins over the root one
    "codex --yolo exec -s workspace-write x",
    "codex --yolo exec --approve-for-me x",
    "codex --approve-for-me exec -c sandbox_mode=read-only x",  # the preset is appended last
    "codex --image=a.png exec -s workspace-write x",  # an attached image takes one value
    "codex -ia.png exec -s workspace-write x",
    "codex -s workspace-write --image=a.png exec x",
    "codex exec -s workspace-write review help",  # help is review's prompt here
    "codex exec -s workspace-write resume abc help",
    "codex exec -s workspace-write review --base help",
    "codex -s read-only exec --approve-for-me x",
    "codex exec --not-so-yolo x",
    "codex -s workspace-write foo exec x",  # clap binds foo to the root prompt and still runs exec
    "codex --image=a.png b.png -s workspace-write exec x",
    "codex -ia.png b.png -s workspace-write exec x",
    "codex exec --config sandbox_mode=workspace-write x",
    "codex exec -c=sandbox_mode=workspace-write x",
    "codex exec -c 'sandbox_mode=\"workspace-write\"' x",
    "codex exec -s workspace-write -- review",
    "codex exec -s workspace-write review",
    "codex exec 'the prompt' -s workspace-write",
    "codex --image a.png b.png -s workspace-write exec x",
    "codex --remote ws://127.0.0.1:1 exec -s workspace-write x",
    "codex exec --thread-source review -s workspace-write x",
    "codex exec -s workspace-write -o out.md x",
    "codex exec -s workspace-write -- --help",  # after --, --help is the prompt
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
    "codex exec -o -s x",  # -s is the value of -o here
    "codex exec --full-auto x",  # removed in 0.179: codex itself rejects it
    "codex exec -c sandbox_mode=workspace-write -s read-only x",
    "codex exec -c sandbox_mode=workspace-write -c sandbox_mode=read-only x",
    "codex --approve-for-me exec -s read-only x",
    "codex exec -s workspace-write --yolo x",
    "codex exec -s workspace-write --dangerously-bypass-approvals-and-sandbox x",
    "codex -s workspace-write exec -s danger-full-access x",
    "codex --yolo exec x",  # exec inherits the root bypass
    "codex -s workspace-write help exec",
    "codex -s workspace-write review --base exec",
    "codex sandbox -c sandbox_mode=workspace-write echo exec",
    "codex -s workspace-write resume exec",
    "codex -s workspace-write -i a.png - exec",  # - is an image file; exec is too
    "codex exec -s workspace-write --image=a.png help",
    "codex exec --ignore-user-config x",  # built-in default is read-only
    "codex exec -s workspace-write help",
    "codex exec -s workspace-write -hV",
    "codex exec -s read-only -c mcp_servers.b.env.sandbox_mode=workspace-write x",
    "codex exec -c 'developer_instructions=\"avoid profiles.ui.sandbox_mode=workspace-write\"' x",
    "codex exec -c 'profiles.ui.sandbox_mode=workspace-write' x",  # residual: profile keys
    "codex -s workspace-write review --base main",  # reviewers: not exec
    "codex",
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


def setup(guard_shell=None):
    root = Path(tempfile.mkdtemp(prefix="codex-guard-"))
    guards = GUARDS
    if guard_shell:  # the same guard, run by another /bin/sh-like shell
        guards = root / "guards"
        guards.mkdir()
        body = (GUARDS / "codex").read_text().split("\n", 1)[1]
        (guards / "codex").write_text("#!%s\n%s" % (shutil.which(guard_shell), body))
        (guards / "codex").chmod(0o755)
    stub_bin = root / "bin"
    stub_bin.mkdir()
    real = root / "real-codex"
    real.write_text('#!/bin/sh\necho ran >> "$HOME/ran"\nfor a in "$@"; do printf "[%s]" "$a"; done > "$HOME/argv"\n'
                    'cat > "$HOME/stdin"\nprintf "%s" "${ZS_CODEX_SANDBOX_OK-unset}" > "$HOME/okvar"\nexit 7\n')
    real.chmod(0o755)
    deep = stub_bin / "codex-deepseek"  # like ~/bin/codex-deepseek: calls `codex` through PATH
    deep.write_text('#!/bin/sh\nexec codex --profile deepseek-v4-flash "$@"\n')
    deep.chmod(0o755)
    home = root / "home"
    (home / ".config/zs-ops").mkdir(parents=True)
    env = {
        "PATH": "%s:%s:/usr/bin:/bin" % (guards, stub_bin),
        "HOME": str(home),
        "ZS_CODEX_REAL": str(real),
    }
    return root, home, env


def outcome(shell, command, guard_shell=None):
    root, home, env = setup(guard_shell)
    try:
        if shell != "bash" and "$'" in command:
            return None
        r = subprocess.run([shell, "-c", command], cwd=str(root), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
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
    runs = [(s, None) for s in SHELLS] + ([("sh", "dash")] if shutil.which("dash") else [])
    for shell, guard_shell in runs:
        for c in cases:
            got = outcome(shell, c, guard_shell)
            if got is not None and got != want:
                bad.append("%s/%s: %r -> %s (want %s)" % (shell, guard_shell or "sh", c, got, want))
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
    assert outcome("bash", "codex exec -c $'sandbox_mode=\"workspace-write\"\\r' x") == "blocked"
    assert outcome("bash", "codex exec -c $'\\nsandbox_mode=workspace-write' x") == "blocked"


def test_exit_code_and_log_hold_no_arguments():
    root, home, env = setup()
    try:
        r = subprocess.run(["sh", "-c", "codex exec -s workspace-write 'SECRET_PROMPT' TOKEN=abc"],
                           cwd=str(root), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert r.returncode == 3, r
        assert "BLOCKED by the codex guard" in r.stderr and "ZS_CODEX_SANDBOX_OK=1" in r.stderr, r.stderr
        log = (home / ".config/zs-ops/codex-guard.log").read_text()
        assert " DENY workspace-write cwd=" in log, log
        assert "SECRET_PROMPT" not in log and "TOKEN" not in log, log
        env["ZS_CODEX_SANDBOX_OK"] = "1"
        r = subprocess.run(["sh", "-c", "codex exec -s workspace-write x"], cwd=str(root), env=env, stdin=subprocess.DEVNULL)
        assert r.returncode == 7 and (home / "ran").exists()
        assert "ALLOW-OVERRIDE" in (home / ".config/zs-ops/codex-guard.log").read_text()
    finally:
        shutil.rmtree(str(root), ignore_errors=True)


def test_pass_through_keeps_argv_stdin_and_exit_code():
    shells = SHELLS + (["dash"] if shutil.which("dash") else [])
    for shell in shells:  # also the guard itself under dash: run it as `dash guard ...`
        root, home, env = setup()
        try:
            args = ["exec", "-s", "read-only", "", "two words", "line\nbreak", "*", "--", "-x"]
            r = subprocess.run([shell, str(GUARDS / "codex")] + args, cwd=str(root), env=env,
                               input="brief body\n", capture_output=True, text=True)
            assert r.returncode == 7, (shell, r)
            assert r.stderr == "", (shell, r.stderr)
            assert (home / "argv").read_text() == "".join("[%s]" % a for a in args), shell
            assert (home / "stdin").read_text() == "brief body\n", shell
            r = subprocess.run([shell, str(GUARDS / "codex"), "exec", "-s", "workspace-write", "x"],
                               cwd=str(root), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            assert r.returncode == 3 and "BLOCKED by the codex guard" in r.stderr, (shell, r)
        finally:
            shutil.rmtree(str(root), ignore_errors=True)


def test_override_is_one_shot():
    root, home, env = setup()
    try:
        env["ZS_CODEX_SANDBOX_OK"] = "1"
        for c in ("codex exec -s workspace-write x", "codex exec -s read-only x", "codex --version"):
            r = subprocess.run(["sh", "-c", c], cwd=str(root), env=env, stdin=subprocess.DEVNULL)
            assert r.returncode == 7 and (home / "okvar").read_text() == "unset", c
    finally:
        shutil.rmtree(str(root), ignore_errors=True)


def test_no_log_dir_and_no_tr_on_path():
    root, home, env = setup()
    try:
        shutil.rmtree(str(home / ".config"))
        env["PATH"] = str(GUARDS)  # no tr, no date: the guard must still decide and stay quiet
        r = subprocess.run(["/bin/sh", "-c", "codex exec -c sandbox_mode=workspace-write x"],
                           cwd=str(root), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert r.returncode == 3 and "BLOCKED by the codex guard" in r.stderr, r
        assert "not found" not in r.stderr, r.stderr
        (home / ".config/zs-ops").mkdir(parents=True)
        subprocess.run(["/bin/sh", "-c", "codex exec -s workspace-write x"], cwd=str(root), env=env,
                       stdin=subprocess.DEVNULL, capture_output=True)
        line = (home / ".config/zs-ops/codex-guard.log").read_text()
        assert line.startswith("20") and " DENY workspace-write " in line, line
    finally:
        shutil.rmtree(str(root), ignore_errors=True)


def test_missing_real_binary():
    root, home, env = setup()
    try:
        env["ZS_CODEX_REAL"] = str(root / "nope")
        r = subprocess.run(["sh", "-c", "codex exec x"], cwd=str(root), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert r.returncode == 127 and "real codex not found" in r.stderr
        env["ZS_CODEX_REAL"] = str(root)  # a directory is not the binary
        r = subprocess.run(["sh", "-c", "codex exec x"], cwd=str(root), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert r.returncode == 127, r
    finally:
        shutil.rmtree(str(root), ignore_errors=True)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
