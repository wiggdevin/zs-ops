"""stormguard: storm detection, protection rules, config, and a real stop of a small forked storm.
The live test only ever sees its own process tree. Python 3.9+; the live test needs macOS libproc."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import stormguard as sg  # noqa: E402

for k in [k for k in os.environ if k.startswith("ZS_STORMGUARD")]:
    del os.environ[k]

NO_PATH = lambda pid: "/opt/homebrew/bin/node"  # noqa: E731  (a plain, unprotected binary)
T3 = "/Applications/T3 Code (Beta).app/Contents/MacOS/T3 Code (Beta)"
CLAUDE = "/Users/me/.local/share/claude/versions/2.1.348"


def P(ppid, name="node"):
    return (ppid, name, (0, 0))


def merge(*parts):
    out = {}
    for p in parts:
        out.update(p)
    return out


def fan(parent, first, n, name="node"):
    return {first + i: P(parent, name) for i in range(n)}


def base():
    # launchd(1) -> iTerm2(10) -> zsh(11) -> npm(12) -> next-server(13) -> workers;  zsh -> claude(50) -> guard(51)
    return {10: P(1, "iTerm2"), 11: P(10, "zsh"), 12: P(11, "npm"), 13: P(12, "next-server"), 50: P(11, "2.1.348"),
            51: P(50, "Python")}


def paths(mapping):
    return lambda pid: mapping.get(pid, "/opt/homebrew/bin/node")


def test_quiet_machine_has_no_storm():
    assert sg.decide(merge(base(), fan(13, 1000, 40)), 51, 250, NO_PATH) == []


def test_lowest_root_is_stopped_with_its_tree():
    (root, name, pids), = sg.decide(merge(base(), fan(13, 1000, 300)), 51, 250, NO_PATH)
    assert (root, name, len(pids)) == (13, "next-server", 301)
    assert not {10, 11, 12, 50, 51} & set(pids)


def test_grandchild_storm_spread_over_workers_stops_their_common_parent():
    procs = merge(base(), fan(13, 1000, 10), *[fan(1000 + i, 2000 + 100 * i, 30) for i in range(10)])
    (root, _, pids), = sg.decide(procs, 51, 250, NO_PATH)
    assert root == 13 and len(pids) == 311


def test_never_stops_itself_its_ancestors_or_what_runs_under_them():
    procs = merge(base(), fan(51, 1000, 300))  # the storm hangs off the guard's own parent chain
    assert sg.decide(procs, 51, 250, paths({50: CLAUDE})) == []


def test_app_and_agent_trees_never_count_or_get_stopped():
    procs = merge({10: P(1, "T3 Code (Beta)"), 99: P(1, "Python")}, fan(10, 1000, 300))
    assert sg.decide(procs, 99, 250, paths({10: T3})) == []  # 300 helpers under an app: not a storm
    procs = merge(base(), fan(50, 1000, 300))  # 300 tools under a claude session (name is its version)
    assert sg.decide(procs, 99, 250, paths({50: CLAUDE})) == []
    # 20 agent sessions of 20 tools each under one shell: protected subtrees are cut off, so zsh counts 0
    procs = merge(base(), {200 + i: P(11, "codex") for i in range(20)},
                  *[fan(200 + i, 3000 + 100 * i, 20) for i in range(20)])
    assert sg.decide(procs, 99, 250, NO_PATH) == []


def test_protected_process_inside_a_storm_survives():
    procs = merge(base(), fan(13, 1000, 300), {5000: P(13, "codex"), 5001: P(5000, "node")})
    (root, _, pids), = sg.decide(procs, 51, 250, NO_PATH)
    assert root == 13 and 5000 not in pids and 5001 not in pids


def test_app_exe_and_agent_paths():
    for path in (T3, "/Applications/Claude.app/Contents/MacOS/Claude",
                 "/System/Volumes/Preboot/Cryptexes/App/System/Applications/Safari.app/Contents/MacOS/Safari",
                 "/Applications/Claude.app/Contents/Frameworks/Claude Helper (Renderer).app/Contents/MacOS/Claude "
                 "Helper (Renderer)", CLAUDE, "/Users/me/.local/bin/agy"):
        assert sg.is_protected(os.path.basename(path), path), path
    for path in ("/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/"
                 "Resources/Python.app/Contents/MacOS/Python", "/opt/homebrew/bin/node", "/bin/zsh"):
        assert not sg.is_protected(os.path.basename(path), path), path


def test_config_rejects_bad_and_fractional_values():
    for raw in ("-3", "0.5", "10", "abc", "999999999"):
        os.environ["ZS_STORMGUARD_PROCS"] = raw
        try:
            cfg = sg.config()
            assert cfg["procs"] == 250 and cfg["errors"], raw
        finally:
            del os.environ["ZS_STORMGUARD_PROCS"]
    os.environ["ZS_STORMGUARD_PROCS"] = "400"
    try:
        assert sg.config()["procs"] == 400
    finally:
        del os.environ["ZS_STORMGUARD_PROCS"]


def test_off_switch():
    out = subprocess.run([sys.executable, str(Path(sg.__file__))], env=dict(os.environ, ZS_STORMGUARD="0"),
                         capture_output=True, text=True)
    assert out.returncode == 0 and json.loads(out.stdout)["status"] == "off"


def test_real_storm_is_stopped():
    if sg._LIBPROC is None:
        print("skip test_real_storm_is_stopped: no libproc")
        return
    parent = subprocess.Popen([sys.executable, "-c",
                               "import subprocess,time\n"
                               "ps=[subprocess.Popen(['sleep','60']) for _ in range(60)]\n"
                               "time.sleep(60)"], start_new_session=True)
    saved = (sg.sample, sg.LOG, sg.notify)
    try:
        def only_the_storm():  # never let the test see, or stop, anything else on this machine
            return {p: v for p, v in saved[0]().items() if p == parent.pid or v[0] == parent.pid}
        deadline = time.time() + 10
        while time.time() < deadline and len(only_the_storm()) < 61:
            time.sleep(0.1)
        mine = only_the_storm()
        assert len(mine) == 61, len(mine)
        sg.sample, sg.LOG, sg.notify = only_the_storm, Path(os.devnull), lambda m: None
        os.environ["ZS_STORMGUARD_PROCS"], os.environ["ZS_STORMGUARD_GRACE_S"] = "50", "1"
        out = sg.run_once(os.getpid())
        assert out["status"] == "stopped", out
        parent.wait(timeout=10)
        time.sleep(0.3)
        left = [p for p in mine if sg.bsdinfo(p)]
        assert left == [], left
    finally:
        sg.sample, sg.LOG, sg.notify = saved
        os.environ.pop("ZS_STORMGUARD_PROCS", None)
        os.environ.pop("ZS_STORMGUARD_GRACE_S", None)
        try:
            os.killpg(parent.pid, signal.SIGCONT)
            os.killpg(parent.pid, signal.SIGKILL)  # the parent and every sleeper, even if frozen
        except OSError:
            pass
        parent.wait(timeout=5) if parent.poll() is None else None


def test_pid_reuse_cycle_in_sample_terminates():
    procs = merge(base(), {700: P(701), 701: P(700)}, fan(13, 1000, 300))
    (root, _, pids), = sg.decide(procs, 51, 250, NO_PATH)
    assert root == 13 and len(pids) == 301


def test_cycle_back_edge_is_not_counted_and_does_not_hide_a_storm():
    # pid reuse during the sample: the root's parent slot is now one of its own workers
    procs = merge(base(), {13: P(1005, "next-server")}, fan(13, 1000, 300))
    (root, _, pids), = sg.decide(procs, 51, 250, NO_PATH)
    assert root == 13 and len(pids) == 301
    ring = {2000 + i: P(2000 + (i + 1) % 250) for i in range(250)}  # 250 distinct pids in a loop: not > 250
    assert sg.decide(merge(base(), ring), 51, 250, NO_PATH) == []


def test_unreadable_path_is_protected():
    assert sg.is_protected("node", "")
    procs = merge(base(), fan(13, 1000, 300))
    assert sg.decide(procs, 51, 250, paths({13: "", **{1000 + i: "" for i in range(300)}})) == []


def test_refuses_root():
    real = os.getuid
    os.getuid = lambda: 0
    try:
        assert sg.main([]) == 1
    finally:
        os.getuid = real


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
