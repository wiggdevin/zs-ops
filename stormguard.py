#!/usr/bin/env python3
"""stormguard.py — stop a runaway process storm before it exhausts memory and panics the kernel.

Written after the 2026-12-16 kernel panics. A `next dev` server (zs-agency-site, Next 16 with
Tailwind's PostCSS plugin) forked 3,826 postcss.js workers: this user's process count went from
about 900 to 5,058 in under 77 s, they asked for about 171 GB on this 48 GB Mac, the compressor ran
out of segments and the kernel panicked at 02:58. memguard stops only test runners, memwatch only
records, and claude-resource-watch only notifies; their `ps` calls timed out under the load.

What counts as a storm (this user's processes only; one sample, no `ps` fork):
  tree     the lowest process with more than STORM_PROCS processes below it (no child of it has
           that many on its own). Its whole tree is stopped. On 2026-12-16 the largest normal
           tree here held 48 processes.
  orphans  more than STORM_PROCS processes with the same name whose parent is launchd (pid 1),
           as when the parent of a storm has died. Those processes and their trees are stopped.

Never stopped: this process and its ancestors, the main executable of any .app bundle (Claude,
T3 Code, iTerm2, ChatGPT, ego lite ...), and agent CLIs (claude, codex). When the lowest storm
process is one of those, its children's trees are stopped instead, never the process itself.

Stopping reuses memguard.stop_all: freeze (SIGSTOP), rescan for workers forked meanwhile,
SIGTERM + SIGCONT, SIGKILL after GRACE_S; a pid whose start time changed is never signalled.
Each storm is logged to ~/Library/Logs/zs-stormguard.jsonl and shown as a notification.

Runs every 10 s from launchd (com.zs.stormguard) on /usr/bin/python3 (3.9), no third-party modules.

Tuning (env):
  ZS_STORMGUARD_PROCS    processes below one root that make a storm   (default 250)
  ZS_STORMGUARD_GRACE_S  SIGTERM to SIGKILL, seconds                  (default 3, at most 30)
  ZS_STORMGUARD_DRY_RUN  1 = decide and log, stop nothing
  ZS_STORMGUARD=0        turn the guard off

stdout is one JSON line with "status": off, busy, ok, dry_run, stopped, partial or error.
"""

import ctypes
import fcntl
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memguard as mg  # noqa: E402  (stop_all, identity, ancestors, list_procs fallback)

LOG = Path.home() / "Library/Logs/zs-stormguard.jsonl"
LOCK = Path.home() / "Library/Logs/.zs-stormguard.lock"
LOG_CAP_BYTES = 2 * 1024 * 1024
NUMBERS = (("procs", "ZS_STORMGUARD_PROCS", 250.0, 100000), ("grace_s", "ZS_STORMGUARD_GRACE_S", 3.0, 30))
# A real app's main executable: /Applications, ~/Applications, /System/Applications or CoreServices, one
# optional folder deep. Not Python.app or other bundles nested in frameworks (Xcode's and Homebrew's python).
APP_MAIN = re.compile(r"^(?:/System)?(?:/Users/[^/]+)?/(?:Applications|Library/CoreServices)/"
                      r"(?:[^/]+(?<!\.app)/)?[^/]+\.app/Contents/MacOS/[^/]+$")
PROTECTED_NAMES = {"claude", "codex", "launchd", "loginwindow"}


def config():
    cfg, errors = {}, []
    for key, env, default, top in NUMBERS:
        raw = os.environ.get(env, "").strip()
        try:
            v = float(raw) if raw else default
        except ValueError:
            v = float("nan")
        if not (math.isfinite(v) and 0 < v <= top):
            errors.append("%s invalid, using %g" % (env, default))
            v = default
        cfg[key] = v
    cfg["dry_run"] = os.environ.get("ZS_STORMGUARD_DRY_RUN") == "1"
    cfg["errors"] = errors
    return cfg


# --- process table straight from the kernel (no fork, works when ps stalls) ---

class _BsdInfo(ctypes.Structure):  # struct proc_bsdinfo (sys/proc_info.h)
    _fields_ = [(n, ctypes.c_uint32) for n in ("flags", "status", "xstatus", "pid", "ppid", "uid", "gid",
                                                "ruid", "rgid", "svuid", "svgid", "rfu_1")] + \
        [("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32)] + \
        [(n, ctypes.c_uint32) for n in ("nfiles", "pgid", "pjobc", "e_tdev", "e_tpgid")] + \
        [("nice", ctypes.c_int32), ("start_tvsec", ctypes.c_uint64), ("start_tvusec", ctypes.c_uint64)]


PROC_PIDTBSDINFO = 3
_LIBPROC = mg._LIBPROC


def path_of(pid):
    if _LIBPROC is None:
        return ""
    buf = ctypes.create_string_buffer(4096)
    n = _LIBPROC.proc_pidpath(int(pid), buf, ctypes.c_uint32(4096))
    return buf.value.decode("utf-8", "replace") if n > 0 else ""


def kernel_procs():
    """{pid: (ppid, name)} for this user's live processes; None when libproc is unavailable."""
    if _LIBPROC is None:
        return None
    n = _LIBPROC.proc_listallpids(None, 0)
    if n <= 0:
        return None
    arr = (ctypes.c_int * (n + 512))()
    n = _LIBPROC.proc_listallpids(arr, ctypes.sizeof(arr))
    if n <= 0:
        return None
    uid, size, out = os.getuid(), ctypes.sizeof(_BsdInfo), {}
    info = _BsdInfo()
    for pid in arr[:n]:
        if pid <= 0:
            continue
        if _LIBPROC.proc_pidinfo(pid, PROC_PIDTBSDINFO, ctypes.c_uint64(0), ctypes.byref(info), size) != size:
            continue  # gone, or another user's process we cannot read
        if info.uid != uid or info.status == 5:  # SZOMB
            continue
        name = (info.name or info.comm).decode("utf-8", "replace")
        out[int(pid)] = (int(info.ppid), name)
    return out


def list_procs():
    procs = kernel_procs()
    if procs:
        return procs, "libproc"
    raw = mg.list_procs()  # ps fallback: {pid: (ppid, command)}
    return {p: (pp, os.path.basename(cmd.split()[0]) if cmd.split() else "?") for p, (pp, cmd) in raw.items()}, "ps"


# --- the decision (pure) ---

def _children(procs):
    kids = {}
    for pid, (ppid, _) in procs.items():
        kids.setdefault(ppid, []).append(pid)
    return kids


def _subtree(kids, root, skip):
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        if p in skip or p in out:
            continue
        out.append(p)
        todo.extend(kids.get(p, []))
    return out


def _sizes(procs, kids):
    """{pid: number of processes below it} for every pid in procs, without recursion."""
    sizes, order, seen = {}, [], set()
    for root in procs:
        if root in seen:
            continue
        stack = [(root, False)]
        while stack:
            p, done = stack.pop()
            if done:
                sizes[p] = sum(1 + sizes.get(c, 0) for c in kids.get(p, []) if c in procs)
                continue
            if p in seen:
                continue
            seen.add(p)
            stack.append((p, True))
            stack.extend((c, False) for c in kids.get(p, []) if c in procs and c not in seen)
    return sizes


def is_protected(name, path):
    return bool(APP_MAIN.search(path or "")) or name in PROTECTED_NAMES or \
        os.path.basename(path or "") in PROTECTED_NAMES


def decide(procs, me, limit, path=path_of):
    """procs {pid: (ppid, name)}. Returns [(root, name, [pids], rule)]. No signals, no I/O but `path`."""
    kids = _children(procs)
    mine = set(mg.ancestors({p: (v[0], "") for p, v in procs.items()}, me)) | {me}
    sizes = _sizes(procs, kids)
    storms, claimed = [], set()

    def protected(pid):
        return pid in mine or is_protected(procs[pid][1], path(pid))

    def add(root, rule):
        pids = _subtree(kids, root, mine | claimed)
        if pids:
            claimed.update(pids)
            storms.append((root, procs[root][1], pids, rule))

    lowest = [p for p, n in sizes.items() if n > limit and not any(sizes.get(c, 0) > limit for c in kids.get(p, []))]
    for root in sorted(lowest, key=lambda p: -sizes[p]):
        if not protected(root):
            add(root, "tree")
            continue
        for child in kids.get(root, []):  # the storm sits under an app or agent CLI: stop its children only
            if child in procs and not protected(child):
                add(child, "tree_children")

    orphans = {}
    for pid, (ppid, name) in procs.items():
        if ppid == 1 and pid not in claimed:
            orphans.setdefault(name, []).append(pid)
    for name, pids in orphans.items():
        if len(pids) > limit:
            for pid in pids:
                if not protected(pid):
                    add(pid, "orphans")
    return storms


# --- run ---

def notify(msg):
    try:
        subprocess.Popen(["/usr/bin/osascript", "-e", 'display notification "%s" with title "zs-stormguard"'
                          % re.sub(r'["\\]', "'", msg)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass
    slack = os.path.expanduser("~/bin/zs-slack")
    if os.access(slack, os.X_OK):
        try:
            subprocess.Popen([slack, "--key", "stormguard", "--every", "600", "alerts", "zs-stormguard: " + msg],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass


def append_log(rec):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(json.dumps(rec) + "\n")
    if LOG.stat().st_size > LOG_CAP_BYTES:
        lines = LOG.read_text().splitlines(keepends=True)
        tmp = LOG.with_name(LOG.name + ".tmp")
        tmp.write_text("".join(lines[len(lines) // 2:]))
        os.replace(tmp, LOG)


def _emit(out, code=0):
    out["summary"] = re.sub(r"[^\w .,:()=/+-]", "", out.get("summary", ""))[:200]
    if out.get("status") != "ok" or out.get("errors") or sys.stdout.isatty():  # launchd runs it every 10 s
        print(json.dumps(out))
    return code


def _refresh(me):
    def refresh(targets):
        """Workers forked below a target since the sample, with their identities."""
        try:
            procs, _ = list_procs()
        except mg.SampleError:
            return {}
        flat = {p: (v[0], "") for p, v in procs.items()}
        skip = set(mg.ancestors(flat, me)) | {me}
        out = {}
        for pid in procs:
            if pid not in targets and pid not in skip and any(a in targets for a in mg.ancestors(flat, procs[pid][0])):
                ident = mg.identity(pid)
                if ident is not None:
                    out[pid] = ident
        return out
    return refresh


def main(me=None):
    if os.environ.get("ZS_STORMGUARD") == "0":
        return _emit({"status": "off", "summary": "ZS_STORMGUARD=0"})
    me = os.getpid() if me is None else me
    try:
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        lock = LOCK.open("a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return _emit({"status": "busy", "summary": "another stormguard is running"})
    except OSError:
        lock = None  # a lock error never skips the guard
    try:
        return _guard(me)
    finally:
        if lock is not None:
            lock.close()


def _guard(me):
    cfg = config()
    errors = list(cfg["errors"])
    try:
        procs, source = list_procs()
    except mg.SampleError as e:
        return _emit({"status": "error", "summary": str(e), "errors": errors + [str(e)]}, 1)
    storms = decide(procs, me, int(cfg["procs"]))
    if not storms:
        return _emit({"status": "ok", "summary": "%d processes, no storm (%s)" % (len(procs), source),
                      "errors": errors})

    targets = {}
    for _, _, pids, _ in storms:
        for p in pids:
            ident = mg.identity(p)
            if ident is not None:
                targets[p] = ident
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "dry_run": cfg["dry_run"], "user_procs": len(procs),
           "source": source, "limit": int(cfg["procs"]), "errors": errors,
           "storms": [{"root": r, "name": n, "path": path_of(r)[:300], "procs": len(p), "rule": rule,
                       "top_names": _top_names(procs, p)} for r, n, p, rule in storms]}
    names = ", ".join("%s pid %d (%d procs)" % (n, r, len(p)) for r, n, p, _ in storms[:4])
    try:
        append_log(dict(rec, phase="dry_run" if cfg["dry_run"] else "stopping"))
    except OSError as e:
        errors.append("log: %s" % e)
    if cfg["dry_run"]:
        notify("Would stop a process storm: %s" % names)
        return _emit({"status": "dry_run", "summary": "would stop " + names, "errors": errors})

    results = mg.stop_all(targets, cfg["grace_s"], refresh=_refresh(me))
    counts = {}
    for r in results.values():
        counts[r] = counts.get(r, 0) + 1
    rec["results"] = counts
    try:
        append_log(dict(rec, phase="done"))
    except OSError as e:
        errors.append("log: %s" % e)
    notify("Stopped a process storm: %s" % names)
    status = "partial" if counts.get("denied") else "stopped"
    return _emit({"status": status, "summary": "stopped %s; %s" % (names, json.dumps(counts)), "errors": errors})


def _top_names(procs, pids):
    counts = {}
    for p in pids:
        n = procs[p][1] if p in procs else "?"
        counts[n] = counts.get(n, 0) + 1
    return sorted(counts.items(), key=lambda kv: -kv[1])[:3]


if __name__ == "__main__":
    sys.exit(main())
