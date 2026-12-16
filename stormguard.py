#!/usr/bin/env python3
"""stormguard.py — stop a runaway process storm before it exhausts memory and panics the kernel.

Written after the 2026-12-16 kernel panics. A `next dev` server (zs-agency-site, Next 16 with
Tailwind's PostCSS plugin) forked 3,826 postcss.js workers: this user's process count went from
about 900 to 5,058 in under 77 s, they asked for about 171 GB on this 48 GB Mac, the compressor ran
out of segments and the kernel panicked at 02:58. memguard stops only test runners, memwatch only
records, and claude-resource-watch only notifies; their `ps` calls timed out under the load.

The rule (this user's live processes only, read from the kernel with libproc, no `ps` fork):
  A process is a storm root when more than STORM_PROCS of this user's processes sit below it and
  no child of it has that many on its own. Its tree is stopped. On 2026-12-16 the largest normal
  tree here held 48 processes.

Protected processes are never stopped and never counted, and the count stops at them, so many agent
sessions or browser tabs never add up to a storm. An unprotected tree below a protected one (a
`next dev` an agent started) is still judged on its own. Protected:
  - this process and its ancestors;
  - any executable inside an .app bundle (Claude, T3 Code, Chrome and its helpers, iTerm2,
    Safari, ego lite ...), except a framework Python.app, which is only an interpreter;
  - agent CLIs: claude (also as ~/.local/share/claude/versions/<version>), codex, agy, gemini;
  - any process whose executable path cannot be read (an app or CLI updated while running).
A storm made of protected processes is therefore not caught; that is the price of never killing
an app or an agent session.

Stopping reuses memguard.stop_all (SIGSTOP all, SIGTERM + SIGCONT, SIGKILL after GRACE_S) without
its rescan (a rescan widened the pid-reuse surface for little gain). Each pid is checked against the sample (same parent, same start time) before its
identity is taken, and stop_all checks that identity before every signal. Workers forked after
the sample are caught on the next pass while their parent lives. Known gap: workers whose parent
died are reparented to launchd and no longer form one tree, so a dispersed orphan swarm is not
caught (memwatch's memory pressure alerts still fire).

Runs as a resident loop (`--loop`, one pass every INTERVAL_S) under launchd KeepAlive
(com.zs.stormguard), on /usr/bin/python3 (3.9), no third-party modules. Without `--loop` it makes
one pass and prints one JSON line. Each stop is logged to ~/Library/Logs/zs-stormguard.jsonl and
shown as a notification.

Tuning (env):
  ZS_STORMGUARD_PROCS     processes below one root that make a storm, 50..100000   (default 250)
  ZS_STORMGUARD_GRACE_S   SIGTERM to SIGKILL, seconds, 1..30                         (default 3)
  ZS_STORMGUARD_DRY_RUN   1 = decide and log, stop nothing
  ZS_STORMGUARD=0         turn the guard off
"""

import ctypes
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memguard as mg  # noqa: E402  (stop_all, identity, ancestors)

LOG = Path.home() / "Library/Logs/zs-stormguard.jsonl"
LOCK = Path.home() / "Library/Logs/.zs-stormguard.lock"
LOG_CAP_BYTES = 2 * 1024 * 1024
INTERVAL_S = 5
INTS = (("procs", "ZS_STORMGUARD_PROCS", 250, 50, 100000), ("grace_s", "ZS_STORMGUARD_GRACE_S", 3, 1, 30))
APP_EXE = re.compile(r"\.app/Contents/MacOS/[^/]+$")
INTERPRETER_APP = re.compile(r"/Python\.app/Contents/MacOS/")
AGENT_CLIS = {"claude", "codex", "agy", "gemini"}
CLAUDE_VERSIONS = "/.local/share/claude/versions/"


def config():
    cfg, errors = {}, []
    for key, env, default, low, high in INTS:
        raw = os.environ.get(env, "").strip()
        v = int(raw) if re.fullmatch(r"\d{1,6}", raw or "x") else None
        if raw and (v is None or not low <= v <= high):
            errors.append("%s invalid, using %d" % (env, default))
        cfg[key] = v if (v is not None and low <= v <= high) else default
    cfg["dry_run"] = os.environ.get("ZS_STORMGUARD_DRY_RUN") == "1"
    cfg["errors"] = errors
    return cfg


# --- process table straight from the kernel ---

class _BsdInfo(ctypes.Structure):  # struct proc_bsdinfo (sys/proc_info.h); sizeof 136, checked with clang
    _fields_ = [(n, ctypes.c_uint32) for n in ("flags", "status", "xstatus", "pid", "ppid", "uid", "gid",
                                                "ruid", "rgid", "svuid", "svgid", "rfu_1")] + \
        [("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32)] + \
        [(n, ctypes.c_uint32) for n in ("nfiles", "pgid", "pjobc", "e_tdev", "e_tpgid")] + \
        [("nice", ctypes.c_int32), ("start_tvsec", ctypes.c_uint64), ("start_tvusec", ctypes.c_uint64)]


PROC_PIDTBSDINFO = 3
PROC_FLAG_INEXIT = 0x4
SZOMB = 5
_LIBPROC = mg._LIBPROC
if _LIBPROC is not None:
    _LIBPROC.proc_listallpids.argtypes = [ctypes.c_void_p, ctypes.c_int]
    _LIBPROC.proc_listallpids.restype = ctypes.c_int
    _LIBPROC.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    _LIBPROC.proc_pidinfo.restype = ctypes.c_int
    _LIBPROC.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    _LIBPROC.proc_pidpath.restype = ctypes.c_int


class SampleError(Exception):
    pass


def path_of(pid):
    buf = ctypes.create_string_buffer(4096)
    n = _LIBPROC.proc_pidpath(int(pid), buf, 4096) if _LIBPROC is not None else 0
    return buf.value.decode("utf-8", "replace") if n > 0 else ""


def bsdinfo(pid):
    """(ppid, uid, name, start) for a live, not exiting process; None otherwise."""
    info = _BsdInfo()
    size = ctypes.sizeof(info)
    if _LIBPROC is None or _LIBPROC.proc_pidinfo(int(pid), PROC_PIDTBSDINFO, 0, ctypes.byref(info), size) != size:
        return None
    if info.status == SZOMB or info.flags & PROC_FLAG_INEXIT:
        return None
    name = (info.name or info.comm).decode("utf-8", "replace")
    return int(info.ppid), int(info.uid), name, (info.start_tvsec, info.start_tvusec)


def all_pids():
    """Every pid, retrying with a larger buffer when the kernel fills it (a storm forks meanwhile)."""
    n = _LIBPROC.proc_listallpids(None, 0)
    if n <= 0:
        raise SampleError("proc_listallpids failed")
    cap = n * 2 + 1024
    for _ in range(4):
        arr = (ctypes.c_int * cap)()
        got = _LIBPROC.proc_listallpids(arr, ctypes.sizeof(arr))
        if got <= 0:
            raise SampleError("proc_listallpids failed")
        if got < cap:
            return [p for p in arr[:got] if p > 0]
        cap *= 2
    raise SampleError("process list kept growing past %d" % cap)


def sample():
    """{pid: (ppid, name, start)} for this user's live processes."""
    if _LIBPROC is None:
        raise SampleError("libproc unavailable")
    uid, out = os.getuid(), {}
    for pid in all_pids():
        b = bsdinfo(pid)
        if b is not None and b[1] == uid:
            out[pid] = (b[0], b[2], b[3])
    if not out:
        raise SampleError("no processes read")
    return out


# --- the decision (pure apart from `path`) ---

def is_protected(name, path):
    if not path:
        return True  # unreadable (binary replaced by an update, or gone): never guess it is safe
    base = os.path.basename(path)
    if APP_EXE.search(path) and not INTERPRETER_APP.search(path):
        return True
    return name in AGENT_CLIS or base in AGENT_CLIS or CLAUDE_VERSIONS in path


def _kernel_ancestors(pid):
    """The live parent chain from the kernel, through processes of any user."""
    chain, seen = [], set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        chain.append(pid)
        b = bsdinfo(pid)
        if b is None:
            break
        pid = b[0]
    return chain


def decide(procs, me, limit, path=path_of):
    """procs {pid: (ppid, name, ...)}. Returns [(root, name, [pids])]: trees to stop, protected excluded."""
    kids = {}
    for pid, v in procs.items():
        kids.setdefault(v[0], []).append(pid)
    # the sample walk plus the live kernel chain: a root-owned login in the chain is not in the per-user
    # sample and must not cut the guard's own ancestry short
    mine = set(mg.ancestors({p: (v[0], "") for p, v in procs.items()}, me)) | set(_kernel_ancestors(me)) | {me}
    guarded = {p for p in procs if p in mine or is_protected(procs[p][1], path(p))}

    sizes, back = {}, set()  # back: (parent, child) edges that close a pid-reuse cycle; never counted
    for root in procs:
        if root in guarded or root in sizes:
            continue
        stack, visiting = [(root, False)], set()
        while stack:
            p, done = stack.pop()
            live = [c for c in kids.get(p, []) if c in procs and c not in guarded]
            if done:
                visiting.discard(p)
                sizes[p] = sum(1 + sizes.get(c, 0) for c in live if (p, c) not in back)
            elif p not in sizes and p not in visiting:  # visiting: a pid-reuse cycle in the sample ends here
                visiting.add(p)
                back.update((p, c) for c in live if c in visiting)
                stack.append((p, True))
                stack.extend((c, False) for c in live if c not in sizes and c not in visiting)

    storms = []
    for p, n in sizes.items():
        if n > limit and not any(sizes.get(c, 0) > limit for c in kids.get(p, []) if (p, c) not in back):
            tree, todo, seen = [], [p], set()
            while todo:
                q = todo.pop()
                if q in seen or q in guarded or q not in procs:
                    continue
                seen.add(q)
                tree.append(q)
                todo.extend(kids.get(q, []))
            storms.append((p, procs[p][1], tree))
    return sorted(storms, key=lambda s: -len(s[2]))


def confirmed_targets(storms, procs, path=path_of):
    """{pid: identity} for pids that still match the sample (same parent and start time) both before
    and after the identity is read, and that have not exec'd into a protected program since."""
    targets = {}

    def same(p):
        b = bsdinfo(p)
        return b is not None and (b[0], b[3]) == (procs[p][0], procs[p][2]) and not is_protected(b[2], path(p))
    for _, _, pids in storms:
        for p in pids:
            if not same(p):
                continue
            ident = mg.identity(p)
            if ident is not None and same(p):
                targets[p] = ident
    return targets


# --- run ---

_children = []


def _spawn(argv):
    try:
        c = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        c.zs_started = time.monotonic()
        _children.append(c)
    except OSError:
        pass


def _reap():
    """Drop finished alert helpers; kill (by the Popen handle, our own child) any stuck over 60 s."""
    for c in _children:
        if c.poll() is None and time.monotonic() - c.zs_started > 60:
            c.kill()
            c.poll()
    _children[:] = [c for c in _children if c.poll() is None]


_last_notify = [-1e9]  # monotonic starts near 0 at boot: the first alert must never be muted
NOTIFY_EVERY_S = 60


def notify(msg):
    if time.monotonic() - _last_notify[0] < NOTIFY_EVERY_S or len(_children) > 20:
        return  # the log keeps every stop; alerts are rate-limited
    _last_notify[0] = time.monotonic()
    _spawn(["/usr/bin/osascript", "-e", 'display notification "%s" with title "zs-stormguard"'
            % re.sub(r'["\\\r\n]', "'", msg)])
    slack = os.path.expanduser("~/bin/zs-slack")
    if os.access(slack, os.X_OK):
        _spawn([slack, "--key", "stormguard", "--every", "600", "alerts", "zs-stormguard: " + msg])


def append_log(rec):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    if LOG.exists() and LOG.stat().st_size > LOG_CAP_BYTES:
        os.replace(LOG, LOG.with_name(LOG.name + ".1"))
    with LOG.open("a") as fh:
        fh.write(json.dumps(rec) + "\n")


def _top_names(procs, pids):
    counts = {}
    for p in pids:
        counts[procs[p][1]] = counts.get(procs[p][1], 0) + 1
    return sorted(counts.items(), key=lambda kv: -kv[1])[:3]


def run_once(me):
    """One pass. Returns the result dict (status ok, dry_run, stopped, partial or error)."""
    cfg = config()
    errors = list(cfg["errors"])
    try:
        procs = sample()
    except SampleError as e:
        return {"status": "error", "summary": str(e), "errors": errors + [str(e)]}
    storms = decide(procs, me, cfg["procs"])
    if not storms:
        return {"status": "ok", "summary": "%d processes, no storm" % len(procs), "errors": errors}

    names = ", ".join("%s pid %d (%d procs)" % (n, r, len(p)) for r, n, p in storms[:4])
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "dry_run": cfg["dry_run"], "user_procs": len(procs),
           "limit": cfg["procs"],
           "storms": [{"root": r, "name": n, "path": path_of(r)[:300], "procs": len(p),
                       "top_names": _top_names(procs, p)} for r, n, p in storms[:20]]}
    if cfg["dry_run"]:
        status, summary = "dry_run", "would stop " + names
    else:
        targets = confirmed_targets(storms, procs)
        if not targets:
            return {"status": "ok", "summary": "storm gone before it could be stopped", "errors": errors}
        results = mg.stop_all(targets, cfg["grace_s"])  # no rescan: the next pass catches late workers
        counts = {}
        for r in results.values():
            counts[r] = counts.get(r, 0) + 1
        rec["results"] = counts
        stopped = counts.get("terminated", 0) + counts.get("killed", 0)
        status = "partial" if counts.get("denied") else "stopped"
        summary = "stopped %d of %d: %s" % (stopped, len(targets), names)
    try:
        append_log(dict(rec, status=status, errors=errors))
    except OSError as e:
        errors.append("log: %s" % e)
    notify(("Would stop" if cfg["dry_run"] else "Stopped") + " a process storm: " + names)
    return {"status": status, "summary": summary, "errors": errors}


def _lock():
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    fh = LOCK.open("a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def _emit(out):
    out = dict(out, summary=re.sub(r"[^\w .,:()=/+-]", "", out.get("summary", ""))[:300])
    try:
        print(json.dumps(out), flush=True)
    except (OSError, ValueError):
        pass  # a full or closed log must never take the guard down


_stop_requested = [False]


def _on_term(signum, frame):
    _stop_requested[0] = True  # finish the current pass (never leave a tree frozen), then exit


def main(argv):
    loop = "--loop" in argv
    if 0 in (os.getuid(), os.geteuid()):
        _emit({"status": "error", "summary": "refusing to run as root"})
        return 1
    while loop and os.environ.get("ZS_STORMGUARD") == "0":
        time.sleep(60)  # idle rather than exit: launchd KeepAlive would restart it every 10 s
    if os.environ.get("ZS_STORMGUARD") == "0":
        _emit({"status": "off", "summary": "ZS_STORMGUARD=0"})
        return 0
    lock, errors = None, []
    while True:
        try:
            lock = _lock()
        except OSError as e:
            errors.append("lock: %s" % e)  # run unlocked rather than not at all
            break
        if lock is not None or not loop:
            break
        time.sleep(60)  # another loop holds it (a manual run): wait instead of a restart storm
    if lock is None and not errors:
        _emit({"status": "busy", "summary": "another stormguard is running"})
        return 0
    me = os.getpid()
    signal.signal(signal.SIGTERM, _on_term)  # a pass in progress always finishes: no tree is left frozen
    if not loop:
        out = run_once(me)
        out["errors"] = errors + out["errors"]
        _emit(out)
        return 1 if out["status"] == "error" else 0
    last_error = None
    while not _stop_requested[0]:  # resident: no Python start-up needed when the machine is already drowning
        try:
            out = run_once(me)
        except Exception as e:  # noqa: BLE001  one bad pass must not end the guard
            out = {"status": "error", "summary": "%s: %s" % (type(e).__name__, e), "errors": []}
        out["errors"] = errors + out["errors"]
        errors = []  # startup lock errors are reported once, with the first pass
        try:
            if out["status"] != "ok" or out["errors"]:
                if out["status"] != "error" or out["summary"] != last_error:
                    _emit(out)  # each stop, and each new error once
                last_error = out["summary"] if out["status"] == "error" else None
            _reap()
        except Exception:  # noqa: BLE001
            pass
        if not _stop_requested[0]:
            time.sleep(INTERVAL_S)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
