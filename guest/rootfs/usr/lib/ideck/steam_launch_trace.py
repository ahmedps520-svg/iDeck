#!/usr/bin/env python3
"""Logs what happens between Play and the game's first frame.

  steam_launch_trace.py     (started by ideck-steam-launch; runs until Steam exits)

On the iPad (build 42, Teeworlds through FEX) the game's own code started
50 s after Steam began the launch, and Linux was close to idle for most of
that time: something was being waited for, not computed. Steam's log says
nothing about those 50 s.

Steam starts every game under its `reaper` process:
  reaper SteamLaunch AppId=<id> -- <launch wrapper> -- <tool> ... <game>
From the moment a reaper appears, this prints one line whenever the chain of
programs below it changes, and at least every 10 s:

  launch-trace AppId=380840 +14s: reaper(S) > steam-launch-wr(S) > FEXInterpreter(S) [.../teeworlds] | 5 processes, cpu 0.3s in 2s

The chain follows the newest child at each level, so its last entry is what
the launch has reached; S means sleeping, R running. "cpu" is the time all
of them together used since the previous sample: near zero means waiting.

The output goes to the journal of ideck-steam.service, which the app copies
into linux-steam.log. While no game is starting this only lists /proc every
two seconds and looks at processes it has not seen before.
"""
import os
import sys
import time

POLL_S = 2.0
TRACE_S = 240.0     # stop following a launch after this long
STEADY_S = 60.0     # ... or once its chain has not changed for this long
REPEAT_S = 10.0     # print an unchanged chain this often
RECHECKS = 3        # a new process is looked at this many times: its command
                    # line is its parent's until it calls exec


def parse_stat(text: str):
    """(comm, state, ppid, cpu ticks, start time) from /proc/<pid>/stat, or None.

    The name may contain spaces and parentheses: it is the text between the
    first "(" and the last ")"."""
    a, b = text.find("("), text.rfind(")")
    if a < 0 or b < a:
        return None
    f = text[b + 2:].split()
    if len(f) < 20:
        return None
    try:
        return text[a + 1:b], f[0], int(f[1]), int(f[11]) + int(f[12]), int(f[19])
    except ValueError:
        return None


def launch_app_id(cmdline: bytes):
    """The app ID if this /proc/<pid>/cmdline is Steam's reaper starting a game."""
    argv = cmdline.split(b"\0")
    if not argv or os.path.basename(argv[0]) != b"reaper" or b"SteamLaunch" not in argv[1:4]:
        return None
    for arg in argv[1:6]:
        if arg.startswith(b"AppId=") and arg[6:].isdigit():
            return arg[6:].decode()
    return None


def descendants(procs: dict, root: int) -> list:
    """`root` and every process below it. procs: pid -> parse_stat() tuple."""
    children = {}
    for pid, st in procs.items():
        children.setdefault(st[2], []).append(pid)
    out, todo = [], [root]
    while todo:
        pid = todo.pop()
        if pid in procs and pid not in out:
            out.append(pid)
            todo.extend(children.get(pid, []))
    return out


def newest_chain(procs: dict, root: int) -> list:
    """From `root` down, the most recently started child at each level."""
    children = {}
    for pid, st in procs.items():
        children.setdefault(st[2], []).append(pid)
    chain, pid = [], root
    while pid in procs and pid not in chain:
        chain.append(pid)
        kids = [k for k in children.get(pid, []) if k not in chain]
        if not kids:
            break
        pid = max(kids, key=lambda k: (procs[k][4], k))
    return chain


def short_cmdline(cmdline: bytes, limit: int = 100) -> str:
    """The end of a command line: the game or tool is the last thing in it."""
    text = " ".join(a.decode("utf-8", "replace") for a in cmdline.split(b"\0") if a)
    return text if len(text) <= limit else "..." + text[-(limit - 3):]


def chain_names(procs: dict, chain: list) -> str:
    return " > ".join(procs[p][0] for p in chain)


def format_line(app_id: str, since: float, procs: dict, chain: list, leaf_cmdline: bytes,
                count: int, cpu_s: float, interval_s: float) -> str:
    path = " > ".join(f"{procs[p][0]}({procs[p][1]})" for p in chain)
    return (f"launch-trace AppId={app_id} +{since:.0f}s: {path} [{short_cmdline(leaf_cmdline)}] | "
            f"{count} processes, cpu {cpu_s:.1f}s in {interval_s:.0f}s")


def _read(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read(8192)
    except OSError:
        return b""


def _pids() -> list:
    try:
        return [int(n) for n in os.listdir("/proc") if n.isdigit()]
    except OSError:
        return []


def _snapshot() -> dict:
    procs = {}
    for pid in _pids():
        st = parse_stat(_read(f"/proc/{pid}/stat").decode("utf-8", "replace"))
        if st:
            procs[pid] = st
    return procs


def _follow(reaper: int, app_id: str, hz: float) -> None:
    start = time.monotonic()
    last_names, last_print, last_change = None, 0.0, start
    last_ticks, last_time = None, start
    print(f"launch-trace AppId={app_id}: Steam started the launch (reaper pid {reaper})", flush=True)
    while True:
        now = time.monotonic()
        procs = _snapshot()
        if reaper not in procs:
            print(f"launch-trace AppId={app_id} +{now - start:.0f}s: the game's processes are gone", flush=True)
            return
        family = descendants(procs, reaper)
        ticks = sum(procs[p][3] for p in family)
        chain = newest_chain(procs, reaper)
        names = chain_names(procs, chain)
        if names != last_names:
            last_change = now
        if names != last_names or now - last_print >= REPEAT_S:
            # CPU of processes that ended since the last sample is not counted.
            cpu_s = max(0, ticks - last_ticks) / hz if last_ticks is not None else 0.0
            print(format_line(app_id, now - start, procs, chain, _read(f"/proc/{chain[-1]}/cmdline"),
                              len(family), cpu_s, now - last_time), flush=True)
            last_names, last_print = names, now
            last_ticks, last_time = ticks, now
        if now - start >= TRACE_S or now - last_change >= STEADY_S:
            print(f"launch-trace AppId={app_id} +{now - start:.0f}s: not followed further", flush=True)
            return
        time.sleep(POLL_S)


def main() -> int:
    hz = float(os.sysconf("SC_CLK_TCK"))
    seen = set(_pids())
    recent = {}     # pid -> looks left
    while True:
        time.sleep(POLL_S)
        current = set(_pids())
        for pid in current - seen:
            recent[pid] = RECHECKS
        seen = current
        for pid in list(recent):
            app_id = launch_app_id(_read(f"/proc/{pid}/cmdline")) if pid in current else None
            recent[pid] -= 1
            if app_id is None:
                if recent[pid] <= 0 or pid not in current:
                    del recent[pid]
                continue
            # One launch at a time; afterwards only processes newer than
            # this moment are looked at, so a reaper is followed once.
            _follow(pid, app_id, hz)
            seen = set(_pids())
            recent.clear()
            break


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
