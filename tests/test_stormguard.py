"""stormguard: storm detection, protection rules, config, and a real stop of a small forked storm.
The live test only ever sees its own process tree. Python 3.9+, macOS for the libproc test."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import stormguard as sg  # noqa: E402

for k in [k for k in os.environ if k.startswith("ZS_STORMGUARD")]:
    del os.environ[k]

NO_PATH = lambda pid: ""  # noqa: E731


def merge(a, b):
    out = dict(a)
    out.update(b)
    return out


def fan(parent, first, n, name="node"):
    return {first + i: (parent, name) for i in range(n)}


def base():
    # launchd(1) -> iTerm2(10) -> zsh(11) -> npm(12) -> next-server(13) -> workers
    return {10: (1, "iTerm2"), 11: (10, "zsh"), 12: (11, "npm"), 13: (12, "next-server"), 50: (11, "claude"),
            51: (50, "Python")}


def test_quiet_machine_has_no_storm():
    procs = merge(base(), fan(13, 1000, 40))
    assert sg.decide(procs, 51, 250, NO_PATH) == []


def test_lowest_root_is_stopped_with_its_tree():
    procs = merge(base(), fan(13, 1000, 300))
    (root, name, pids, rule), = sg.decide(procs, 51, 250, NO_PATH)
    assert (root, name, rule) == (13, "next-server", "tree") and len(pids) == 301
    assert 12 not in pids and 11 not in pids and 10 not in pids


def test_grandchild_storm_spread_over_workers_stops_their_common_parent():
    procs = merge(base(), fan(13, 1000, 10))
    for i in range(10):
        procs.update(fan(1000 + i, 2000 + 100 * i, 30))
    (root, _, pids, _), = sg.decide(procs, 51, 250, NO_PATH)
    assert root == 13 and len(pids) == 311


def test_never_stops_itself_or_its_ancestors():
    procs = merge(base(), fan(51, 1000, 300))  # the storm is under the guard's own parent chain
    storms = sg.decide(procs, 51, 250, NO_PATH)
    pids = [p for s in storms for p in s[2]]
    assert {s[3] for s in storms} == {"tree_children"} and 51 not in pids and 50 not in pids and len(pids) == 300


def test_app_main_and_agent_cli_are_protected_children_stopped():
    app = {10: "/Applications/T3 Code (Beta).app/Contents/MacOS/T3 Code (Beta)"}
    procs = {10: (1, "T3 Code (Beta)"), 99: (1, "Python")}
    procs.update(fan(10, 1000, 300))
    storms = sg.decide(procs, 99, 250, lambda p: app.get(p, ""))
    assert {s[3] for s in storms} == {"tree_children"} and all(10 not in s[2] for s in storms)
    assert sum(len(s[2]) for s in storms) == 300
    procs = {20: (1, "claude"), 99: (1, "Python")}
    procs.update(fan(20, 1000, 300))
    assert all(20 not in s[2] for s in sg.decide(procs, 99, 250, NO_PATH))


def test_orphaned_same_name_storm_under_launchd():
    procs = merge(base(), fan(1, 1000, 300, "node"))
    storms = sg.decide(procs, 51, 250, NO_PATH)
    assert len(storms) == 300 and {s[3] for s in storms} == {"orphans"}
    procs = merge(base(), fan(1, 1000, 300, "Google Chrome Helper"))
    procs[1000] = (1, "zsh")  # one other name does not hide the 299 same-name orphans
    assert len(sg.decide(procs, 51, 250, NO_PATH)) == 299


def test_app_main_matches_real_apps_not_framework_python():
    for path in ("/Applications/Claude.app/Contents/MacOS/Claude", "/Applications/iTerm.app/Contents/MacOS/iTerm2",
                 "/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder",
                 "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal",
                 "/Users/me/Applications/Devin Search.app/Contents/MacOS/DevinSearch"):
        assert sg.APP_MAIN.search(path), path
    for path in ("/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/"
                 "Resources/Python.app/Contents/MacOS/Python",
                 "/opt/homebrew/Cellar/python@3.12/3.12.15/Frameworks/Python.framework/Versions/3.12/Resources/"
                 "Python.app/Contents/MacOS/Python",
                 "/Applications/Claude.app/Contents/Frameworks/Claude Helper (Renderer).app/Contents/MacOS/Claude "
                 "Helper (Renderer)", "/opt/homebrew/bin/node"):
        assert not sg.APP_MAIN.search(path), path


def test_config_falls_back_on_bad_values():
    os.environ["ZS_STORMGUARD_PROCS"] = "-3"
    try:
        cfg = sg.config()
        assert cfg["procs"] == 250 and cfg["errors"]
    finally:
        del os.environ["ZS_STORMGUARD_PROCS"]


def test_off_switch():
    out = subprocess.run([sys.executable, str(Path(sg.__file__))], env=dict(os.environ, ZS_STORMGUARD="0"),
                         capture_output=True, text=True)
    assert out.returncode == 0 and json.loads(out.stdout)["status"] == "off"


def test_real_storm_is_stopped():
    if sg.kernel_procs() is None:
        print("skip test_real_storm_is_stopped: no libproc")
        return
    parent = subprocess.Popen([sys.executable, "-c",
                               "import subprocess,time\n"
                               "ps=[subprocess.Popen(['sleep','60']) for _ in range(30)]\n"
                               "time.sleep(60)"])
    saved = (sg.list_procs, sg.LOG, sg.notify)
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            mine = {p: v for p, v in sg.kernel_procs().items() if p == parent.pid or v[0] == parent.pid}
            if len(mine) >= 31:
                break
            time.sleep(0.1)
        assert len(mine) == 31, len(mine)

        def only_the_storm():  # never let the test see, or stop, anything else on this machine
            return {p: v for p, v in sg.kernel_procs().items() if p == parent.pid or v[0] == parent.pid}, "test"
        sg.list_procs, sg.LOG, sg.notify = only_the_storm, Path("/dev/null"), lambda m: None
        os.environ["ZS_STORMGUARD_PROCS"], os.environ["ZS_STORMGUARD_GRACE_S"] = "20", "1"
        sg._guard(os.getpid())
        parent.wait(timeout=10)
        time.sleep(0.3)
        left = [p for p in mine if sg.kernel_procs().get(p)]
        assert left == [], left
    finally:
        sg.list_procs, sg.LOG, sg.notify = saved
        os.environ.pop("ZS_STORMGUARD_PROCS", None)
        os.environ.pop("ZS_STORMGUARD_GRACE_S", None)
        if parent.poll() is None:
            parent.kill()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
