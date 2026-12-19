#!/usr/bin/env python3
"""iDeck desktop test host: boots a runtime image under stock QEMU and
drives it exactly as the iPad app does (same core library for the QEMU
command line, same agent protocol, same controller packets).

Used by CI to produce real evidence for each runtime build:
  * boot time to the guest agent's "ready" event
  * guest provisioning (Steam ARM64 client download + install, FEX RootFS)
  * self-test report, CPU benchmark (TCG), virtual controller creation
  * QMP screenshots of the guest display (e.g. the Steam window)

  python3 tools/ideck_host.py --core build/libideck_core.so --runtime out/ \
      --report out/boot-test --timeout-boot 1800 --steam-wait 1800
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import NamedTuple


class Core:
    def __init__(self, path: str):
        self.lib = ctypes.CDLL(path)
        self.lib.ideck_call.restype = ctypes.c_void_p
        self.lib.ideck_call.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        self.lib.ideck_free.argtypes = [ctypes.c_void_p]
        self.lib.ideck_input_encode.argtypes = [ctypes.c_void_p, ctypes.c_char_p]

    def call(self, method: str, args: dict):
        p = self.lib.ideck_call(method.encode(), json.dumps(args).encode())
        try:
            reply = json.loads(ctypes.string_at(p).decode())
        finally:
            self.lib.ideck_free(p)
        if not reply.get("ok"):
            raise RuntimeError(f"{method}: {reply.get('error')}")
        return reply["result"]


class PadState(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint8), ("pad", ctypes.c_uint8), ("kind", ctypes.c_uint8),
                ("seq", ctypes.c_uint16), ("buttons", ctypes.c_uint32),
                ("lx", ctypes.c_float), ("ly", ctypes.c_float), ("rx", ctypes.c_float), ("ry", ctypes.c_float),
                ("lt", ctypes.c_float), ("rt", ctypes.c_float)]


class LineChannel:
    def __init__(self, path: str, timeout: float = 120):
        deadline = time.time() + timeout
        while True:
            try:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(path)
                break
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(0.5)
        self.buf = b""
        self.backlog: list[dict] = []

    def send(self, obj: dict, crlf=False):
        self.sock.sendall(json.dumps(obj).encode() + (b"\r\n" if crlf else b"\n"))

    def recv(self, timeout: float) -> dict | None:
        if self.backlog:
            return self.backlog.pop(0)
        self.sock.settimeout(timeout)
        while b"\n" not in self.buf:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                return None
            if not chunk:
                raise ConnectionError("channel closed")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        line = line.strip()
        return json.loads(line) if line else None


class Agent:
    def __init__(self, ch: LineChannel, log):
        self.ch, self.log, self.next_id = ch, log, 1
        self.events: list[dict] = []

    def wait_event(self, name: str, timeout: float):
        deadline = time.time() + timeout
        while time.time() < deadline:
            m = self.ch.recv(min(5, max(0.1, deadline - time.time())))
            if m and "event" in m:
                self.events.append(m)
                if m["event"] == "provision":
                    self.log("provision", m.get("data"))
                if m["event"] == name:
                    return m.get("data", {})
        return None

    def request(self, op: str, args: dict | None = None, timeout: float = 120):
        rid = self.next_id
        self.next_id += 1
        self.ch.send({"id": rid, "op": op, "args": args or {}})
        deadline = time.time() + timeout
        while time.time() < deadline:
            m = self.ch.recv(min(5, max(0.1, deadline - time.time())))
            if not m:
                continue
            if "event" in m:
                self.events.append(m)
                continue
            if m.get("id") == rid:
                if not m.get("ok"):
                    raise RuntimeError(f"{op}: {m.get('error')}")
                return m.get("result")
        raise TimeoutError(op)


class QMP:
    def __init__(self, path: str):
        self.ch = LineChannel(path)
        greeting = self.ch.recv(30)
        assert greeting and "QMP" in greeting, greeting
        self.ch.send({"execute": "qmp_capabilities", "id": 0}, crlf=True)
        self._wait(0)

    def _wait(self, rid):
        while True:
            m = self.ch.recv(60)
            if m is None:
                raise TimeoutError("qmp")
            if m.get("id") == rid:
                if "error" in m:
                    raise RuntimeError(m["error"])
                return m.get("return")

    def run(self, cmd: str, args: dict | None = None, rid=[1]):
        rid[0] += 1
        msg = {"execute": cmd, "id": rid[0]}
        if args:
            msg["arguments"] = args
        self.ch.send(msg, crlf=True)
        return self._wait(rid[0])


def steam_updater_summary(journal: str) -> dict:
    """What the Steam client's own updater did after the bootstrap: package
    files it found missing, downloads it queued, the size of its update and
    whether it extracted or had nothing to do."""
    lines = journal.splitlines()
    total_kb = 0
    for ln in lines:
        if "Downloading update (" in ln and " of " in ln:
            try:
                total_kb = max(total_kb, int(ln.split(" of ")[1].split(" KB")[0].replace(",", "")))
            except (IndexError, ValueError):
                pass
    return {
        "missing_package_files": sum("missing or incorrect size" in ln for ln in lines),
        "pending_downloads": sum("Add pending download" in ln for ln in lines),
        "update_kb": total_kb,
        "extracted": any("Extracting package" in ln for ln in lines),
        "installing": any("Installing update" in ln for ln in lines),
        "uninstalled_manifest": any("uninstalled manifest found" in ln for ln in lines),
        "nothing_to_do": any("Nothing to do" in ln or "Download skipped" in ln for ln in lines),
        "manifest_lines": [ln.split("] ", 1)[-1] for ln in lines
                           if "Downloaded new manifest" in ln or "Download skipped:" in ln][-3:],
    }


JIT_KEYS = {
    "TB count": "tb_count",
    "TB flush count": "tb_flush",
    "TB invalidate count": "tb_invalidate",
    "TLB full flushes": "tlb_full_flushes",
    "TLB partial flushes": "tlb_partial_flushes",
    # iDeck's QEMU only (engine/qemu/0003): indirect branches looked up in the
    # vCPUs' jump caches, those that had to go through the hash table, how
    # often a whole cache was emptied, and flushes for a process switch.
    "jmp cache lookups": "jmp_lookups",
    "jmp cache misses": "jmp_misses",
    "jmp cache flushes": "jmp_flushes",
    "TLB ASID flushes": "asid_flushes",
    # engine/qemu/0004, a jump cache per process: switches to another
    # process's cache, caches taken from a process for a new one, and
    # invalidations of one page or of a range that emptied every cache.
    "jmp space switches": "jmp_space_switches",
    "jmp space evictions": "jmp_space_evictions",
    "jmp page clears": "jmp_page_clears",
    "jmp range clears": "jmp_range_clears",
}


def jit_delta(before: dict, after: dict) -> dict:
    """What QEMU's counters (parse_jit_info) grew by between two readings,
    with the share of jump cache lookups that missed."""
    out = {k: after[k] - before[k] for k in ("jmp_lookups", "jmp_misses", "jmp_flushes", "asid_flushes",
                                             "jmp_space_switches", "jmp_space_evictions", "jmp_page_clears",
                                             "jmp_range_clears", "tb_invalidate", "tb_flush", "tlb_partial_flushes")
           if isinstance(before.get(k), int) and isinstance(after.get(k), int)}
    if out.get("jmp_lookups"):
        out["jmp_miss_percent"] = round(100.0 * out.get("jmp_misses", 0) / out["jmp_lookups"], 2)
    return out


def sign_in_button_pixels(ppm: bytes) -> int:
    """About how many pixels of a screendump (PPM, P6) have the colour of the
    blue button on Steam's sign-in page: 12,000 with the page up, whatever
    the screen's size; a few hundred for the spinner on the splash before it.

    Until run 50040643016 a window counted as up once its screenshots had
    stayed the same size for 5 s. The client of December 2026 shows a splash
    (blurred covers and a small spinner) that passes that test for as long as
    Steam loads."""
    head = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", ppm)
    if not head:
        return 0
    width, height = int(head[1]), int(head[2])
    start, row, step, found = head.end(), width * 3, 4, 0
    for y in range(0, height, step):
        line = ppm[start + y * row:start + (y + 1) * row]
        for r, g, b in zip(line[0::3 * step], line[1::3 * step], line[2::3 * step]):
            found += b >= 240 and r <= 70 and 100 <= g <= 200
    return found * step * step


def qemu_memory(smaps: str, ram_mb: int, tb_mb: int) -> dict:
    """Resident MiB of a QEMU process by use, from /proc/<pid>/smaps: guest
    RAM, the TCG cache, and the rest split into files (QEMU and its
    libraries) and QEMU's own data. The last is what a device pays on top of
    Linux and the cache (core/src/memory_planner.cpp, kQemuBaseMb)."""
    out = {"guest_ram": 0, "tcg_cache": 0, "files": 0, "data": 0}
    use = None
    for line in smaps.splitlines():
        head = re.match(r"([0-9a-f]+)-([0-9a-f]+) (\S+) \S+ \S+ (\d+) *(.*)", line)
        if head:
            size = (int(head[2], 16) - int(head[1], 16)) >> 20
            if size >= ram_mb and "x" not in head[3]:
                use = "guest_ram"
            elif "x" in head[3] and head[4] == "0":
                # One entry per region between guard pages.
                use = "tcg_cache"
            else:
                use = "files" if head[4] != "0" else "data"
        elif use and line.startswith("Rss:"):
            out[use] += int(line.split()[1])
    return {k: round(v / 1024, 1) for k, v in out.items()} | {"tcg_cache_size": tb_mb, "guest_ram_size": ram_mb}


def host_cpu(cpuinfo: str | None = None) -> dict:
    """The test machine's processors, for the report: their number and kind
    from /proc/cpuinfo. Two CI machines of the same name differ (the same row
    took 23 s on one and 41 s on another), so times compare within a run."""
    if cpuinfo is None:
        try:
            cpuinfo = Path("/proc/cpuinfo").read_text()
        except OSError:
            cpuinfo = ""
    kinds = set()
    count = 0
    for block in cpuinfo.split("\n\n"):
        fields = dict(re.findall(r"^([^\t:\n]+)\t*: *(.*)$", block, re.M))
        if "processor" not in fields:
            continue
        count += 1
        if "model name" in fields:
            kinds.add(fields["model name"])
        elif "CPU part" in fields:
            kinds.add(f'{fields.get("CPU implementer", "?")}/{fields["CPU part"]}')
    return {"cpus": count or os.cpu_count() or 0, "cpu": ", ".join(sorted(kinds))}


def disk_delta(before: dict, after: dict) -> dict:
    """What the virtual disks read between two "disk.io" answers of the
    agent: read requests, MiB and the time the requests took, per disk."""
    out = {}
    for name, now in ((after or {}).get("devices") or {}).items():
        then = ((before or {}).get("devices") or {}).get(name)
        if not then:
            continue
        out[name] = {"reads": now["reads"] - then["reads"],
                     "read_mb": round((now["read_sectors"] - then["read_sectors"]) * 512 / (1 << 20), 1),
                     "read_ms": now["read_ms"] - then["read_ms"]}
    return out


def steam_service_starts(journal: str) -> list:
    """Seconds since boot of every start of ideck-steam.service, from journal
    lines like "[  254.221645] ideck systemd[1]: Started ideck-steam.service - ..."."""
    out = []
    for ln in journal.splitlines():
        if "Started ideck-steam.service" in ln and ln.startswith("[") and "]" in ln:
            try:
                out.append(float(ln[1:ln.index("]")]))
            except ValueError:
                pass
    return out


CEF_LINE = re.compile(r"^\[(\d+):(\d+):\d{4}/(\d{2})(\d{2})(\d{2})\.(\d+):[A-Z]+:[A-Za-z_0-9.]+\(\d+\)\] (.*)")


def cef_helper_starts(log: str) -> list:
    """From Chromium's own log of Steam's web helper (cef_log.txt): one entry
    per start of the helper's browser process, oldest first, with its pid
    and, in seconds after its first line, what went wrong in its life:

    child_gave_up_s: a child process ended itself because the browser had not
      connected to it in time (ChildThreadImpl::EnsureConnected; Chromium's
      limit is 15 s from the child's own start, --ipc-connection-timeout).
    network_service_crashed_s, gpu_exited_s: what the browser then reports."""
    starts: list = []
    for ln in log.splitlines():
        m = CEF_LINE.match(ln)
        if not m:
            continue
        pid, tid, hh, mm, ss, frac, text = m.groups()
        t = int(hh) * 3600 + int(mm) * 60 + int(ss) + float("0." + frac)
        if pid == tid and "This is Chrome version" in text:
            starts.append({"pid": int(pid), "t": t, "child_gave_up_s": []})
            continue
        if not starts:
            continue
        after = round((t - starts[-1]["t"]) % 86400, 1)  # a log may pass midnight
        if "ChildThreadImpl::EnsureConnected" in text:
            starts[-1]["child_gave_up_s"].append(after)
        elif "Network service crashed" in text:
            starts[-1].setdefault("network_service_crashed_s", after)
        elif "GPU process exited unexpectedly" in text:
            starts[-1].setdefault("gpu_exited_s", after)
    for s in starts:
        del s["t"]
    return starts


def steam_start_marks(journal: str) -> dict:
    """What the journal of ideck-steam.service says about the newest start
    of the Steam client, in seconds:

    launcher_s: from systemd's "Started" line to Steam's first line. That is
      ideck-steam-launch's own work and the loading of Steam's binary; None
      if the "Started" line is not in this part of the journal.
    webhelper_launches: after Steam's first line, each launch of the web
      helper (Valve's steamwebhelper.sh prints one line per launch). More
      than one: Steam started the helper again, 10 s after the launch
      before, because the first did not come up for it. The times of such
      a start are not those of a normal one.
    dump_uploads: after Steam's first line, each upload of a minidump. One
      per web helper is usual on Linux: the helper asserts
      CefCrashReportingEnabled() once Chromium is up (html_chrome.cpp), and
      Steam writes and uploads a dump for it."""
    started = began = None
    launches: list = []
    dumps: list = []
    launcher = None
    for ln in journal.splitlines():
        if not (ln.startswith("[") and "]" in ln):
            continue
        try:
            t = float(ln[1:ln.index("]")])
        except ValueError:
            continue
        if "Started ideck-steam.service" in ln:
            started = t
        elif "Startup - updater built" in ln:
            began, launches, dumps = t, [], []
            launcher = None if started is None else round(t - started, 2)
            started = None
        elif began is None:
            continue
        elif "for steamwebhelper to get store working" in ln:
            launches.append(round(t - began, 1))
        elif "Uploading dump" in ln:
            dumps.append(round(t - began, 1))
    return {"launcher_s": launcher, "webhelper_launches": launches, "dump_uploads": dumps}


def steam_log_starts(webhelper_log: str, steamui_html_log: str) -> dict:
    """Steam's own start-up times, from the logs it keeps in its logs folder.

    browser_requested_s: per start of the client, seconds after its start at
      which it asked the web helper for the SteamUI browser
      (steamui_html.txt, "STARTUP SteamUI browser requested at +9245ms").
    helpers: per launch of the web helper, seconds after that launch
      (webhelper.txt, "STARTUP ... t=6.659"): created, the first browser
      exists (Steam launches the helper again if this takes more than about
      10 s); shared_loaded, the page that holds Steam's JavaScript has
      loaded; login_created, the sign-in window was asked for."""
    requested = [round(int(ms) / 1000, 1)
                 for ms in re.findall(r"STARTUP SteamUI browser requested at \+(\d+)ms", steamui_html_log)]
    helpers = []
    for block in re.split(r"(?=^\[[^\]\n]*\] Startup - webhelper launched)", webhelper_log, flags=re.M)[1:]:
        def first(pattern: str):
            m = re.search(pattern, block)
            return round(float(m.group(1)), 1) if m else None
        helpers.append({
            "created": first(r"STARTUP BrowserCreated t=([0-9.]+)"),
            "shared_loaded": first(r"Shared JS Context[^\n]*STARTUP LoadEnd t=([0-9.]+)"),
            "login_created": first(r"DesktopLoginWindow[^\n]*STARTUP BrowserCreated t=([0-9.]+)"),
        })
    return {"browser_requested_s": requested, "helpers": helpers}


def parse_jit_info(text: str) -> dict:
    """Numbers from QEMU's `info jit` (QMP x-query-jit): how full the TCG
    code buffer is, how many translation blocks exist, and how often the
    whole buffer was flushed (every flush stops all vCPUs and retranslates)."""
    out: dict = {}
    for ln in text.splitlines():
        ln = ln.strip()
        if ln.startswith("gen code size") and "/" in ln:
            used, total = ln[len("gen code size"):].strip().split("/", 1)
            try:
                out["gen_code_bytes"], out["code_buffer_bytes"] = int(used), int(total.split()[0])
            except ValueError:
                pass
            continue
        for key, name in JIT_KEYS.items():
            if ln.startswith(key + " "):
                val = ln[len(key):].strip().split()
                if val and val[0].isdigit():
                    out[name] = int(val[0])
    return out


# --steam-light-ab: label, extra switches for steamwebhelper ("+" is a space
# inside one switch), and whether Linux's file cache is emptied before the
# start. Each switch set is a way Chromium could do less work on an emulated
# CPU; none is used by default until it shows a gain here.
# Measured and not better than "base" (docs/PERFORMANCE.md):
#   run 47438014152: --js-flags=--jitless (no JIT compiler at all: typed text
#     was not on screen 10 s after the last key), --in-process-gpu (one process
#     fewer, same times), --disable-lcd-text --force-prefers-reduced-motion
#     --disable-smooth-scrolling;
#   run 47564480517: --js-flags=--no-maglev+--no-turbofan (5 of 150 typed
#     letters on screen).
# Third field: True for a start with nothing of Steam in memory, which is
# what every first start after the iPad boots Linux is like. Linux's file
# cache is emptied first; QEMU then also translates Steam's code again,
# because a translation belongs to the memory page the code was in.
#   run 47658279491: 34.6 s cold against 28.4 s warm;
#   run 47665554506 (a slower machine): 61.0 and 62.5 s cold against 53.2 s
#     warm, reading 464 MiB in 5969 requests. A larger read-ahead on the
#     virtual disks did not help: 63.9 s with 512 KiB, 65.5 s with 2048,
#     60.9 s with 8192 (half the requests, up to 816 MiB read). Linux's
#     default of 128 KiB stays.
#   run 47697252810: --v8-cache-options=none, 50.2 and 51.6 s against 54.7
#     and 51.7 s without it. Steam's build of Chromium does not obey the
#     switch: with it on the browser's command line the trace still showed
#     three scripts taking their code from the cache and sp.js compiled in
#     full ("eager") with a 38 MB cache made for it.
#
# Measured and better, now what steam-path/taskset always adds: a limit for
# Chromium's disk caches that lets the compiled form of Steam's main script
# in. Steam's pages run with "compile everything and cache it" (in Chromium
# 126 only the setting kFullCodeWithoutHeatCheck gives an eager compile).
# sp.js is 16 MB of JavaScript and its compiled form 34 MB. Chromium's disk
# cache takes no entry larger than an eighth of its limit, and without a
# switch the limit follows the free space of the disk: 200 MiB below
# 19.5 GiB free, then 1% of it up to 320 MiB (net/disk_cache/cache_util.cc,
# simple/simple_backend_impl.cc). So below about 26 GiB free, which is
# CI's 24 GB disk and the iPad's, sp.js was compiled in full at every start
# and its code thrown away.
#   run 47708045298, --disk-cache-size=1073741824: the start that filled the
#     cache 27.1 s, the ones after it 19.5 and 20.9 s, against 28.6 s before
#     (cold 27.2 s; 33 to 35 s in earlier runs on machines as fast). The
#     entry stays once it is in: the starts without the switch after that
#     took 17.9 to 18.0 s, and --disk-cache-size=1 did not remove it either
#     (17.9 and 19.4 s). QEMU looked up 645 to 687 million jumps for such a
#     start; 934 to 1043 million in every start of the six runs before.
# The first start of a run fills the cache, so every row here has it.
#
# Measured after that and not better, with the script taken from the cache
# (run 47715964536; flags of V8 12.6, src/flags/flag-definitions.h):
#   --js-flags=--no-flush-bytecode (V8 keeps the bytecode of functions that
#     did not run for six garbage collections) 33.3 s,
#   --js-flags=--always-sparkplug (machine code from the baseline compiler
#     at once, no interpreter first) 34.9 s,
#   --js-flags=--invocation-count-for-maglev=100 (the first optimizing
#     compiler after 100 calls instead of 400) 31.9 s,
#   against 34.8 s without; typing 36.4, 37.4 and 36.7 against 36.6
#   CPU-seconds; 673 to 678 million jump lookups in all four starts.
# V8 takes nothing from a code cache made with other flags. The start after
# a change of --js-flags compiled everything again (56 to 58 s; 87 s with
# --always-sparkplug) and the entries of the old flags stayed in the cache
# (178 MB after four sets). A set of --js-flags is measured in the start
# after the one that filled the cache.
# That run's last starts are not usable: from the start with an empty file
# cache on, Steam launched its web helper a second time 10 s after the
# first (webhelper_launches in each row now), and the window took 90 to
# 107 s. The runs with the launcher's switches alone (47708045298,
# 47715513817, 47726352704) had one launch per start. The cause was found
# in run 47746336937 (below): /dev/shm was full.
#
# Steam's own logs (run 47726352704, a slow machine, warm starts) put the
# first browser 6.3 to 8.4 s after the helper's launch: Chromium is up after
# about 4.5 s, Steam asks for the browser 5.4 s after the launch, and the
# helper has it 1.1 to 1.5 s later.
#
# Two options of Steam itself, measured and not used (run 47734362355,
# steam.configure "steam_args"; windows of 16.4 to 19.4 s with and without,
# 631 to 649 million jump lookups):
#   -cef-disable-breakpad gives the helper Chromium's --disable-breakpad.
#     The helper still asserts CefCrashReportingEnabled() at every start
#     (CEF has it only with a crash_reporter.cfg next to the binary, which
#     Steam for Linux does not ship), and Steam still uploads a minidump
#     for it.
#   -cef-disable-hang-timeouts gives it --disable-hang-monitor and
#     --disable-gpu-watchdog, Chromium's own checks. It is not what makes
#     Steam launch the helper a second time.
# In that run a helper that started 8 s late (a sleep in steam-path/taskset,
# since removed) was not launched again: Steam asked for the browser when
# the helper answered, 8 s after the launch, asked once more 2 to 3 s
# later (RetryCreateBrowser in steamui_html.txt, as in every start with an
# empty file cache) and had it 10.2 s after the launch.
#
# More options the installed client has (steam-options.txt of run
# 47740656273), measured and not used (run 47746336937, a slow machine;
# three plain starts against three with the set, alternating):
#   -no-child-update-ui -disablelauncherservice -noipv6 -vrskip together
#     (no second steam process for the update window, no start of a launcher
#     service the ARM64 client does not have, no IPv6 tests, no SteamVR
#     check): windows of 34.9, 30.2 and 31.8 s against 31.7, 31.8 and
#     33.3 s; the sign-in window made 24.7, 22.2 and 22.5 s after Steam's
#     first line against 23.4, 21.1 and 24.1 s; 642 to 696 against 659 to
#     674 million jump lookups.
#   -nocrashmonitor, -noassert: 31.8 s each, and the minidump of the web
#     helper's assert is uploaded as before.
#   -profilestartup makes Steam load its interface six times, 13 s apart
#     (98.9 s to a window that stays). Not a setting for use.
#
# What makes Steam launch a second helper (same run): /dev/shm was full.
# Steam's shared memory is files there that it does not remove when it
# stops, and the 13th start of the session found 56 MB free, then 3 MB
# (cef_log.txt: "Less than 64MB of free space in temporary directory for
# shared memory files"). The helper did not come up, Steam launched it
# again after 10 s ("Restart webhelper process" in steamui_html.txt), the
# window took 82 s, its script could not load its parts (ChunkLoadError)
# and typed text was not drawn; the three starts after that showed no
# window. Run 47715964536 went wrong the same way from its 11th start
# on. ideck-steam.service now runs steam-shm-clean after every stop,
# each row records what /dev/shm holds (shm_after_stop, shm_running), and
# the step "steam-shm" fails when a stop leaves more than SHM_LEFT_LIMIT.
#
# With the clean-up (run 47759677488, 17 plain rows): 22 starts of Steam
# in the session, one helper launch and a window in each, windows of 30.3
# to 36.4 s. /dev/shm (2,053,922,816 bytes, half of the RAM) held 0 bytes
# in 0 files after each of the 20 stops. A running Steam held 82 to 344 MB
# there a minute after its start, nearly all of it in 2 to 12 files
# "u1000-Shm_<8 hex digits>" of 26,218,496 bytes each.
#
# Steam's own -no-shared-textures, measured and not used (run 47776918651,
# two starts with it between three plain ones): windows of 30.3 and 30.4 s
# against 33.4, 31.8 and 30.3 s, 657 and 652 against 657 to 667 million
# jump lookups, typing 37.2 against 38.6 and 36.7 CPU-seconds. The files
# of 26,218,496 bytes are there with it as without (4 and 6 against 2, 4
# and 10).
#
# /tmp is memory too (a quarter of the RAM) and Steam writes a minidump
# there at every start. Nothing builds up that matters: 9.8, 3.6, 11.1,
# 11.8, 12.4 and 11.8 MB of 1,027 MB with Steam running in the six rows of
# that run.
#
# Each row: a label, what steam.configure gets besides the usual, and
# whether Linux's file cache is emptied first.
LIGHT_AB = [("base", {}, False), ("cold", {}, True), ("base-again", {}, False)]
# Bytes a stopped Steam may leave in /dev/shm. A running one holds 82 to
# 344 MB; nothing else in the session keeps anything there.
SHM_LEFT_LIMIT = 16 << 20
# Seconds a row waits for its window: a start that launches its helper twice
# took up to 107 s, and one that never shows a window should not take the
# 15 minutes the first start of a run is given.
LIGHT_WINDOW_LIMIT_S = 300
# The typing test runs after these only.
LIGHT_TYPED = {"base", "base-again"}


def failed_steam_steps(steps: list) -> list:
    """The steps of a boot test that fail it: a restart of Steam without a
    window ("steam-ab-..."), shared memory left by a stopped Steam, and
    Steam's settings refused when Linux has just come up."""
    return [s["step"] for s in steps
            if not s.get("ok") and (str(s.get("step")).startswith("steam-ab-")
                                    or s.get("step") in ("steam-shm", "steam-configure-at-ready"))]


# The compiled form of Steam's main script is by far the largest entry of the
# code cache, and it is there only if the limit let it in: 34 MB with the
# client of 2026-12-07 (the next entry 4.8 MB), 7.1 MB with the client of
# 2026-12-17 (the next one 1.7 MB; 84 entries where there were 24). The
# number is between the main script of either client and the next entry.
CODE_CACHE_BIG_ENTRY = 6 << 20
SHIM = Path(__file__).resolve().parent.parent / "guest/rootfs/usr/lib/ideck/steam-path/taskset"


def shim_switches(text: str | None = None) -> list:
    """The Chromium switches steam-path/taskset gives every steamwebhelper,
    after Steam's own."""
    if text is None:
        try:
            text = SHIM.read_text(encoding="utf-8")
        except OSError:
            return []
    words: list = []
    for ln in text.splitlines():
        m = re.fullmatch(r'\s*set -- "\$@"((?: --[A-Za-z0-9=,._/:-]+)+)\s*', ln)
        if m:
            words += m.group(1).split()
    return words

# Kernel boot parameters that take work out of system calls, page faults and
# page-table walks. Debian's kernel has all of this hardening on, and under
# emulation it is emulated code. The VM runs one user's Linux and nothing
# else. Measured one at a time by --bench-only boots (runtime.yml, kernel_ab)
# and together by whole Steam starts (--steam-boot-ab).
#
# Run 47658279491, against two boots of the default line. Now default
# (core/src/qemu_args.cpp, tools/make_manifest.py):
#   randomize_kstack_offset=off  a system call 1548-1588 ns, was 1756-1805
#   psi=0                        waking a thread on another CPU 23.0-24.1 us,
#                                was 25.5-27.8
#   arm64.nolva                  48-bit addresses, four page-table levels
#                                instead of five on QEMU's "max" CPU: memory
#                                latency 157-163 ns, was 159-171
#   cgroup_disable=memory        a page fault 7.5-8.1 us, was 8.4-8.5
# Steam's own start did not change with them (32-36 s either way) and the
# CPU for the typing test was within its noise.
# --steam-trace: Chromium's own trace of Steam's web helper, to see what its
# threads do during a start and for each typed letter (which tasks, which
# JavaScript functions, layout, paint). Chromium writes the file itself;
# after the shutdown it is read out of the disk image with debugfs.
# "toplevel" is one event per task on every thread of every process,
# "devtools.timeline" what the Performance panel of the developer tools
# shows, and the v8.cpu_profiler samples name the JavaScript functions.
#
# The CPU profiler changes what it measures. With it V8 reports every
# function it compiles or takes from a cache to the profiler and works out
# its source positions, so script compilation takes several times as long:
# a profiled start took 119 and 125 s where the same machine needed 52 to
# 55 s (run 47697252810). Times of v8.compile from a profiled trace are not
# times of a normal start. TRACE_START leaves the profiler out; TRACE_PROFILED
# is for finding out which JavaScript functions run.
TRACE_FILE = "/home/deck/ideck-trace-{name}.json"
TRACE_START = "toplevel,devtools.timeline,loading"
TRACE_PROFILED = "toplevel,devtools.timeline,loading,disabled-by-default-v8.cpu_profiler"
TRACE_TYPING = "toplevel,devtools.timeline,v8,input,latency,disabled-by-default-v8.cpu_profiler"
# Name, categories, seconds, ring, and more switches for the web helper.
# No categories: a start that is only timed, to leave the cache in the state
# the next trace is about. ring: the typing test is traced. It begins about
# 130 s after the window is up (CPU samples and an idle period come first),
# so only the newest events are kept.
TRACES = [
    ("start", TRACE_START, 100, False, ""),
    # ("typing", TRACE_TYPING, 330, True, "") was read in run 47692708871:
    # Steam's sign-in page builds its QR code again for every typed letter.
    # Run 47708045298 traced starts with --disk-cache-size=1 and =1073741824
    # after timed ones with the same switch: sp.js came from the cache in
    # both (1.0 s on a helper thread, then 1.5 s to run it).
]
# What Chromium keeps for Steam's pages, listed after the shutdown: the code
# cache is in there, one file per entry.
CACHE_DIR = "/home/deck/.local/share/Steam/config/htmlcache"
# Steam's own log files, copied out of the disk image after the shutdown.
STEAM_LOGS = "/home/deck/.local/share/Steam/logs"
STEAM_LOG_MAX = 4 << 20
# The client's programs that read launch options, wherever they are one
# directory below Steam's own.
STEAM_ROOT = "/home/deck/.local/share/Steam"
STEAM_OPTION_FILES = {"steam", "steamui.so", "steamclient.so", "steamwebhelper"}
STEAM_BINARY_MAX = 256 << 20


def option_words(binary: bytes) -> set:
    """The strings of a program that look like launch options: a string of
    its own that is one dash and a lower-case word (-silent,
    -cef-disable-breakpad). Steam compares its command line with such
    strings, so an option that is not among them is one this client does not
    know. Other strings of that shape (-nan) come along."""
    return {w.decode("ascii") for w in re.findall(rb"(?<=\x00)-[a-z][a-z0-9_-]{2,48}(?=\x00)", binary)}


# Steam launches its web helper again when the first one is slow (boot tests
# 50325188957 and 50327268631). What it waits for, and how long, is in no
# document; the messages its programs can log about the helper are a start.
HELPER_WORDS = (b"webhelper", b"web helper", b"createbrowser", b"sharedjscontext", b"steamui browser")


def helper_messages(binary: bytes) -> set:
    """The readable strings of a program that name Steam's web helper or the
    browser Steam asks it for: log messages, settings, format strings."""
    return {s.decode("ascii") for s in re.findall(rb"[\x20-\x7e]{8,240}", binary)
            if any(w in s.lower() for w in HELPER_WORDS)}


def trace_switches(name: str, categories: str, seconds: int, ring: bool, more: str = "") -> str:
    """Switches that make steamwebhelper trace itself from its start for
    `seconds` and write the result as JSON; without categories, `more` alone."""
    if not categories:
        return more
    words = [f"--trace-startup={categories}", f"--trace-startup-file={TRACE_FILE.format(name=name)}",
             f"--trace-startup-duration={seconds}", "--trace-startup-format=json"]
    if ring:
        words.append("--trace-startup-record-mode=record-continuously")
    return " ".join(words + ([more] if more else []))


def guest_image_paths(guest_path: str) -> list:
    """/home is its own disk in the guest: the same path with and without
    that prefix, for looking into either disk image."""
    return [guest_path] + ([guest_path[len("/home"):]] if guest_path.startswith("/home/") else [])


def parse_debugfs_ls(text: str) -> list:
    """(name, is_dir, bytes) for each entry of `debugfs -R "ls -p DIR"`,
    whose lines are /inode/mode/uid/gid/name/size/ (no size for a
    directory)."""
    out = []
    for ln in text.splitlines():
        f = ln.split("/")
        if len(f) < 7 or f[0] or not f[1].isdigit() or f[5] in (".", ".."):
            continue
        try:
            mode = int(f[2], 8)
        except ValueError:
            continue
        out.append((f[5], mode & 0o170000 == 0o040000, int(f[6]) if f[6].isdigit() else 0))
    return out


def list_guest_tree(images: list, guest_dir: str, depth: int = 4) -> list:
    """Files below a directory of an ext4 disk image that is not in use, as
    (path below the directory, bytes), largest first."""
    debugfs = shutil.which("debugfs") or "/usr/sbin/debugfs"

    def ls(image, path: str) -> list:
        try:
            out = subprocess.run([debugfs, "-R", f'ls -p "{path}"', str(image)], capture_output=True, text=True,
                                 timeout=300)
        except (OSError, subprocess.TimeoutExpired):
            return []
        return parse_debugfs_ls(out.stdout)

    for image in images:
        for root in guest_image_paths(guest_dir):
            files, todo = [], [("", 0)]
            while todo:
                rel, level = todo.pop()
                for name, is_dir, size in ls(image, f"{root}/{rel}".rstrip("/")):
                    child = f"{rel}/{name}".lstrip("/")
                    if is_dir and level < depth:
                        todo.append((child, level + 1))
                    elif not is_dir:
                        files.append((child, size))
            if files:
                return sorted(files, key=lambda f: (-f[1], f[0]))
    return []


def dump_guest_file(images: list, guest_path: str, out: Path) -> str:
    """Copies one file out of an ext4 disk image that is not in use, without
    mounting it. /home is its own disk in the guest, so the same file is
    looked for with and without that prefix. Returns the image it was in,
    or "" if it is in none."""
    debugfs = shutil.which("debugfs") or "/usr/sbin/debugfs"
    for image in images:
        for path in guest_image_paths(guest_path):
            out.unlink(missing_ok=True)
            try:
                subprocess.run([debugfs, "-R", f"dump {path} {out}", str(image)], capture_output=True, timeout=900)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if out.exists() and out.stat().st_size > 0:
                return f"{Path(image).name}:{path}"
    out.unlink(missing_ok=True)
    return ""


# Not adopted, nothing got cheaper in that run: apparmor=0 (the kernel then
# starts SELinux in AppArmor's place), audit=0, init_on_alloc=0,
# hardened_usercopy=off.
#
# --steam-boot-ab: the same disks booted once per row. This is the
# comparison on one machine that separate CI runs cannot give (their
# machines differ by a factor of two).
#
# Measured before: iDeck's QEMU with a jump cache per process
# (engine/qemu/0004, which also keeps the caches when a translation is
# invalidated, 0003) against the same QEMU without. Runs 47674005137 and
# 47674008655: the miss rate of the jump cache while typing fell from 16.8%
# to 14.1%, the time to Steam's window and the CPU for the typing test did
# not move beyond the two runs of one set. So the app does not switch it on.
class Boot(NamedTuple):
    label: str
    words: tuple = ()      # extra kernel parameters
    cpu_extra: str = ""    # extra -cpu properties
    memory: int = 0        # MiB of guest RAM, vCPUs, MiB of TCG cache;
    cpus: int = 0          # 0 = as in the main test
    tb_mb: int = 0
    screen: tuple = ()     # (width, height)
    restarts: tuple = ()   # (label, steam.configure options) in this boot
    host_cpus: int = 0     # QEMU confined to this many of the machine's processors


def boot_argv(argv: list, row: Boot) -> list:
    """The command for one row: `argv` is the main test's QEMU."""
    out = list(argv)

    def change(option: str, value) -> None:
        i = out.index(option) + 1
        out[i] = value(out[i])
    change("-append", lambda v: " ".join(v.split() + [w for w in row.words if w not in v.split()]))
    if row.cpu_extra:
        # A later property of the same name wins in QEMU.
        change("-cpu", lambda v: v + "," + row.cpu_extra)
    if row.memory:
        change("-m", lambda v: f"{row.memory}M")
    if row.cpus:
        change("-smp", lambda v: re.sub(r"\b(cpus|cores)=\d+", rf"\g<1>={row.cpus}", v))
    if row.tb_mb:
        change("-accel", lambda v: re.sub(r"\btb-size=\d+", f"tb-size={row.tb_mb}", v))
    if row.screen:
        out = [re.sub(r"xres=\d+,yres=\d+", "xres={},yres={}".format(*row.screen), v) for v in out]
    if row.host_cpus:
        # vCPUs that share processors are slow ones: a slow device on any
        # test machine. taskset replaces itself with QEMU, so the process
        # started is QEMU.
        out = ["taskset", "-c", f"0-{row.host_cpus - 1}"] + out
    return out


# How small can Linux get before Steam stops working? An iPhone X has 3 GB
# of RAM and 2 fast cores; by the app's rule (40% of the device's RAM) that
# is 1 GiB for Linux, and 2 vCPUs.
# Run 50040643016: Steam's sign-in page came up and took text in every size
# from 4 GiB down to 1 GiB, with nothing killed; its times ended at the splash
# (sign_in_button_pixels) and do not count.
# Run 50051272821, 2 vCPUs and 128 MiB of TCG cache: the page came up and took
# text in 1 GiB, 768 and 512 MiB; at 512 Steam launched its web helper twice
# in each start. From Steam's start to the page 52.5 s in 1 GiB against 23.4 s
# with 4 GiB, 4 vCPUs and a cache of 1 GiB, and QEMU emptied its cache 79
# times against once. Steam's window buffers in /dev/shm are 2560 x 2560
# pixels at 960 x 540 as at 1280 x 720.
# Run 50325188957, one of the three at a time, on a machine that needed 41 s
# for the row the run before had in 23 s: 2 vCPUs instead of 4 cost 45 to 75%
# of the start, 1 GiB instead of 4 GiB 65%, a cache of 128 MiB instead of 256
# 13 to 16%. The plan's row for a 3 GB iPhone (1 GiB, 4 vCPUs, 256 MiB) took
# 53.7 s against 41.3 s for the large one.
# Run 50327268631, swappiness 100 against 180 with 2 vCPUs and 256 MiB: no
# gain (first starts of 102.9 and 72.7 s with 100, 75.3 s with 180, at 1 GiB;
# 105.5 and 102.5 against 104.0 s at 768 MiB). Two equal boots differ by up
# to 30 s there: Steam held 12 of its window buffers in one and 6 in the
# other.
# In the slow starts of those two runs (every one at 768 MiB, two restarts
# at 1 GiB with 2 vCPUs) Steam launched its web helper a second time, 26 to
# 28 s after the first launch, mostly after a crash dump of that moment. A
# time that fixed is a timer. Now: whether one of two options of Steam turns
# it off, one restart each between two plain ones: -cef-disable-hang-timeouts
# (Chromium's own checks for a hung process) and -cef-disable-renderer-restart.
# With 1 vCPU as well, so that a fast machine shows it too, and with Steam's
# own logs of each start (save_steam_logs), which say what it waited for.
# Run 50345146544, on a fast machine (20 s for the large row): one launch in
# each of its 14 starts, also with 1 vCPU, where the helper answered Steam
# (CreateResponse in steamui_html.txt) 15 to 21 s after its launch and the
# sign-in window came after 73 to 135 s. So a slow start as such does not
# bring the second launch. In the starts that had it (runs 50325188957 and
# 50327268631) the crash dump's name is stamped about 25 to 31 s after the
# launch. A guess, not checked against Chromium's source: its watchdog for
# the GPU process, which Steam starts although it draws in software. Now on
# processors shared between the vCPUs (host_cpus), a slow device whatever
# the machine: Steam's option, which gives the helper --disable-hang-monitor
# and --disable-gpu-watchdog, and each of those two by itself (run
# 50360479548).
# Run 50345420879, the same rows as 50345146544 on a slow machine (40 s for
# the large row): a second launch in all five starts with 768 MiB and 2 vCPUs,
# with either option of Steam as without, so it is neither of Chromium's
# checks. Steam's own log has it: "Restart webhelper process, counter 2",
# then "Shutting down webhelper process", in the starts where Steam asked for
# its browser 25 s or more after it had launched the helper; where it asked
# within 21 s there is none. With 1 vCPU one start had five launches, 21 to
# 32 s apart, before Steam asked at all, and one never drew a window. Steam's
# programs hold the message "PushCommand: Restarting webhelper process due to
# IPC timeout" and no option for that time.
# Two readings: the helper has to be up within some 20 s of its launch and
# is not, or Steam's own start keeps it from looking at the helper for that
# long. In both, the two compete for the vCPUs. Now: who goes first. The
# agent sets the nice value of a helper in its first two minutes
# (steam.configure "webhelper_start_nice"): -10 puts it ahead of Steam, 19
# behind it, which is what the app's "away" did to it until runtime 0.1.19.
# What the agent's daemon says when the window is seen (ui_at_window) shows
# the value in force.
# "behind": a start with the app on its own screens, which is how a device
# starts Steam until the Linux screen is opened, and what no row has done so
# far (the agent's state was "visible" in every start). The screen opens
# after as long as the row's plain restart took (behind_the_app).
# Runs 50368055763 (slow machine, rows on all its processors) and
# 50369379411 (fast machine, rows on 1 and 2 processors), who goes first:
# no rule. With 768 MiB the helper ahead of Steam (-10) had one launch and
# 78 s against two launches and 120 s in one run, two launches and 124 s
# against 114 s in the other; behind Steam (19) it had one, two and three
# launches. A start behind the app's screens had one launch in both rows and
# its page 1.0 to 1.1 s after the Linux screen opened; the helper kept its
# starting value there.
# What Chromium's log (cef_log.txt) shows in those two runs and in run
# 50345420879, the first start of each image left out (its helper is
# launched again for the sandbox): of 32 launches of a further helper, 18
# came after a child process of the helper before had written
# "ChildThreadImpl::EnsureConnected()", 19.4 to 29.1 s after that helper's
# start and 5 to 17 s before the next launch (29 s once). Of the other 14,
# 13 replaced a helper that was a replacement itself (10 with 1 vCPU), and
# one was the helper ahead of Steam. The fast run 50345146544 has neither
# the line nor a second launch.
# In Chromium's source (126.0.6478.183, child_thread_impl.cc) that line is a
# child ending itself: the browser process has not connected to it within
# 15 s of the child's own start (kConnectionTimeoutS), and the first
# children start with the helper. Six helpers had the line and were not
# replaced; each logged "Network service crashed, restarting service", and
# one of those starts (1 GiB, 4 vCPUs, run 50368055763) showed no window in
# 10 minutes.
# The limit has a switch, --ipc-connection-timeout=<seconds>, which the
# browser passes on to its children (browser_child_process_host_impl.cc,
# render_process_host_impl.cc). Runs 50384657816 and 50384681507 gave the
# helper 300 s against none, twice each in turn (webhelper_args). The switch
# was in the helper's command line and no child gave up with it (0 of 4
# starts with 768 MiB, against 5 of 6 without), and Steam still launched a
# second helper in 3 of those 4, 26 to 32 s after the first, as it did in
# all 6 without. So the limit is not what makes Steam replace its helper:
# Steam does that by itself when the helper's start takes that long. The
# times were the same with and without. The switch is not a default.
# helper_children in each start's result is cef_helper_starts() of its log.
BEHIND = ("behind", {"behind_app": True})
WARM = (("warm", {}), BEHIND)
BOOT_AB = [
    Boot("4096", restarts=WARM),
    Boot("768-slow", memory=768, cpus=2, tb_mb=256, host_cpus=1, restarts=WARM),
    # The plan's row for a 3 GB iPhone, its 4 vCPUs on 2 processors.
    Boot("1024-slow", memory=1024, cpus=4, tb_mb=256, host_cpus=2, restarts=WARM),
]
# A machine on which the first row's start takes this long is slow as it is
# (the two kinds seen so far need 20 and 40 s): its rows run on all of its
# processors, whatever their host_cpus says.
SLOW_MACHINE_S = 30
# How long the agent counts a web helper as starting (steam_ui.hpp,
# kWebhelperStartSeconds).
WEBHELPER_START_S = 120


# Typed into the account-name field of Steam's sign-in window to measure
# what one interaction costs (typing_cost). Never submitted.
TYPING_TEXT = "idecktypingtest" * 10
# The middle of that field on the 1280x720 screen the boot test uses.
TYPING_FIELD = (520, 281)


def qmp_key_events(text: str) -> list:
    """QMP input-send-event arguments that type `text`: a press and a release
    for each character (lower-case letters and digits, whose QEMU key names
    are the characters themselves)."""
    out = []
    for ch in text:
        if not (ch.isascii() and (ch.islower() or ch.isdigit())):
            raise ValueError(f"cannot type {ch!r}")
        key = {"type": "qcode", "data": ch}
        out.append({"events": [{"type": "key", "data": {"down": True, "key": key}}]})
        out.append({"events": [{"type": "key", "data": {"down": False, "key": key}}]})
    return out


def qmp_click_events(x: int, y: int, width: int, height: int) -> list:
    """QMP input-send-event arguments for a left click at pixel (x, y) of a
    width x height screen. Absolute axes run from 0 to 0x7fff."""
    ax = round(x * 0x7fff / (width - 1))
    ay = round(y * 0x7fff / (height - 1))
    return [
        {"events": [{"type": "abs", "data": {"axis": "x", "value": ax}},
                    {"type": "abs", "data": {"axis": "y", "value": ay}}]},
        {"events": [{"type": "btn", "data": {"down": True, "button": "left"}}]},
        {"events": [{"type": "btn", "data": {"down": False, "button": "left"}}]},
    ]


def typing_extra_cpu(c0: dict, c1: dict, c2: dict, idle_s: float, busy_s: float) -> dict:
    """CPU seconds per command that typing cost: what was used while typing
    (c1 to c2, busy_s long) less what the same time costs idle (the rate
    from c0 to c1, idle_s long). The c values are CPU time since start."""
    out = {}
    for comm in sorted(set(c0) & set(c1) & set(c2)):
        if None in (c0[comm], c1[comm], c2[comm]) or idle_s <= 0:
            continue
        idle_rate = (c1[comm] - c0[comm]) / idle_s
        out[comm] = round((c2[comm] - c1[comm]) - idle_rate * busy_s, 1)
    return out


def top_summary(top: dict) -> dict:
    """The agent's `top` reply cut down to what matters for Steam's UI."""
    procs = top.get("processes", []) or []
    helpers = [p for p in procs if str(p.get("comm", "")).startswith("steamwebhelper")]

    def busiest(comm: str) -> list:
        # Processes come sorted by CPU; "threads" names what each one is doing.
        return [{"pid": p.get("pid"), "cpu": p.get("cpu"), "cpu_s": p.get("cpu_s"), "threads": p.get("threads_top")}
                for p in procs if p.get("comm") == comm][:3]

    return {
        "cpu_percent": top.get("cpu_percent"),
        "online_cpus": top.get("online_cpus"),
        "by_command": (top.get("by_command") or [])[:6],
        "webhelper_cpus_allowed": sorted({str(p.get("cpus")) for p in helpers}),
        "webhelper_processes_listed": len(helpers),
        # All steamwebhelper processes (by_command covers every process).
        "webhelper": next(({"processes": g.get("processes"), "cpu": g.get("cpu"), "rss_mb": g.get("rss_mb")}
                           for g in top.get("by_command") or [] if g.get("comm") == "steamwebhelper"), None),
        "steam_busiest": busiest("steam"),
        "webhelper_busiest": busiest("steamwebhelper"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--core", required=True, help="path to libideck_core shared library")
    ap.add_argument("--runtime", required=True, type=Path, help="dir with Image, initrd.img, system.img")
    ap.add_argument("--report", required=True, type=Path)
    ap.add_argument("--qemu", default="qemu-system-aarch64")
    ap.add_argument("--memory", type=int, default=4096)
    ap.add_argument("--cpus", type=int, default=4)
    ap.add_argument("--cpu-model", default="neoverse-n1")
    ap.add_argument("--cpu-extra", default="",
                    help="appended to QEMU's -cpu value, e.g. x-host-vfp-debug=1 (engine diagnostics)")
    ap.add_argument("--tlb-keep-global", action="store_true",
                    help="keep kernel TLB entries across process switches (needs --qemu built with engine/qemu)")
    ap.add_argument("--host-vfp", action="store_true",
                    help="guest FP/SIMD instructions on the host CPU (needs --qemu built with engine/qemu)")
    ap.add_argument("--data-size-gb", type=int, default=24)
    ap.add_argument("--timeout-boot", type=int, default=1800)
    ap.add_argument("--timeout-provision", type=int, default=5400)
    ap.add_argument("--steam-wait", type=int, default=3600)
    ap.add_argument("--steam-software-ui", action="store_true",
                    help="start Steam with -cef-disable-gpu -cef-disable-gpu-compositing (the app's Software-rendered Steam UI)")
    ap.add_argument("--steam-observe", type=int, default=0,
                    help="keep taking screenshots this many seconds after the first Steam window")
    ap.add_argument("--skip-bench", action="store_true")
    ap.add_argument("--steam-apply-update", action="store_true",
                    help="restart Steam once, wait for its update check and report whether it installed again")
    ap.add_argument("--bench-only", action="store_true",
                    help="boot with ideck.noprovision (no Steam, no provisioning), run the benchmark, power off")
    ap.add_argument("--cmdline-remove", action="append", default=[],
                    help="drop this word from the kernel command line (repeatable)")
    ap.add_argument("--cmdline-add", action="append", default=[],
                    help="append this word to the kernel command line (repeatable)")
    ap.add_argument("--tb-cache-mb", type=int, default=512,
                    help="TCG translation cache (tb-size); the iPad uses 384 for a 4 GiB guest")
    ap.add_argument("--steam-pin-ab", action="store_true",
                    help="restart Steam with and without Steam's CPU pinning of steamwebhelper and time its window")
    ap.add_argument("--steam-light-ab", action="store_true",
                    help="restart Steam with each set of extra Chromium switches in LIGHT_AB and time its window")
    ap.add_argument("--steam-trace", action="store_true",
                    help="restart Steam twice with Chromium's tracing on (its start, then the typing test) and "
                         "keep the traces as trace-*.json.gz")
    ap.add_argument("--steam-zink-check", action="store_true",
                    help="restart Steam with its UI on the GPU through Zink and check that the window draws")
    ap.add_argument("--steam-boot-ab", action="store_true",
                    help="after the test, boot the same disks once per row of BOOT_AB (RAM, vCPUs, TCG cache, "
                         "kernel parameters, -cpu properties) and time Steam's window and the typing test")
    ap.add_argument("--bench-group", default="", choices=["", "kernel"],
                    help="with --bench-only: run only this group of benchmarks (ideck-bench --only)")
    ap.add_argument("--no-fpcheck", action="store_true",
                    help="with --bench-only: skip the floating-point instruction check")
    ap.add_argument("--perf", default="",
                    help="path of Linux perf: sample QEMU's own threads (sudo, software clock) during one "
                         "Steam start and while typing, with --steam-light-ab")
    a = ap.parse_args()
    if a.bench_only:
        a.cmdline_add.append("ideck.noprovision")

    a.report.mkdir(parents=True, exist_ok=True)
    u = os.uname()  # a struct sequence: no _asdict()
    host = {k: getattr(u, k) for k in ("sysname", "nodename", "release", "version", "machine")}
    host.update(host_cpu())
    report: dict = {"started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "host": host,
                    "steps": []}
    t0 = time.time()

    def log(step, data=None, ok=True):
        entry = {"t": round(time.time() - t0, 1), "step": step, "ok": ok, "data": data}
        report["steps"].append(entry)
        print(json.dumps(entry)[:2000], flush=True)
        (a.report / "report.json").write_text(json.dumps(report, indent=2))

    core = Core(a.core)
    run = Path(tempfile.mkdtemp(prefix="ideck-"))
    data = run / "data.img"
    core.call("storage.create_sparse", {"path": str(data), "size": a.data_size_gb << 30})
    system = run / "system.img"
    shutil.copy2(a.runtime / "system.img", system)  # keep the artifact pristine
    cfg = {
        "profile": "desktop-test", "kernel": str(a.runtime / "Image"), "initrd": str(a.runtime / "initrd.img"),
        "system_disk": str(system), "data_disk": str(data), "guest_mb": a.memory, "cpus": a.cpus,
        "tb_cache_mb": a.tb_cache_mb, "cpu_model": a.cpu_model, "host_vfp": a.host_vfp,
        "tlb_keep_global": a.tlb_keep_global,
        "gl": False, "vulkan": False,
        "qmp_socket": str(run / "q.sock"), "control_socket": str(run / "c.sock"),
        "input_socket": str(run / "i.sock"), "console_log": str(a.report / "console.log"), "audio": "none",
    }
    argv = core.call("qemu.args", cfg)["argv"]
    argv[0] = a.qemu
    if a.cpu_extra:
        i = argv.index("-cpu") + 1
        argv[i] = argv[i] + "," + a.cpu_extra
    if a.cmdline_remove or a.cmdline_add:
        i = argv.index("-append") + 1
        words = [w for w in argv[i].split() if w not in a.cmdline_remove]
        argv[i] = " ".join(words + [w for w in a.cmdline_add if w not in words])
    report["kernel_cmdline"] = argv[argv.index("-append") + 1]
    (a.report / "qemu-argv.json").write_text(json.dumps(argv, indent=2))
    log("qemu-start", {"argv": " ".join(argv)})
    qemu = subprocess.Popen(argv, stdout=open(a.report / "qemu.log", "w"), stderr=subprocess.STDOUT)
    rc = 1
    try:
        qmp = QMP(str(run / "q.sock"))
        log("qmp-connected", qmp.run("query-status"))
        agent = Agent(LineChannel(str(run / "c.sock")), log)
        ready = agent.wait_event("ready", a.timeout_boot)
        if ready is None:
            log("boot", "agent not ready before timeout", ok=False)
            return 1
        report["boot_seconds"] = round(time.time() - t0, 1)
        log("agent-ready", ready)
        report["kpti"] = (ready or {}).get("kpti", "")
        # Boot messages that show which kernel parameters took effect.
        report["kernel_log"] = (ready or {}).get("kernel_log")
        if not a.bench_only:
            # What the app does the moment the agent answers: its Steam
            # settings, before /home is mounted and long before Steam starts.
            # The system disk is new here, as after a runtime update. Until
            # runtime 0.1.20 the agent could not write them then (nothing had
            # made /var/lib/ideck) and Steam started with the copy /home
            # held: on the iPad an old one with GPU drawing, which crashed
            # iDeck (build 52). No run sent them this early before.
            try:
                agent.request("steam.configure", {"lightweight": True, "cef_software": a.steam_software_ui})
                log("steam-configure-at-ready", {"cef_software": a.steam_software_ui})
            except Exception as e:  # noqa: BLE001
                log("steam-configure-at-ready", str(e), ok=False)
        log("status", agent.request("status"))

        def fpcheck():
            """Every FP instruction pattern in the guest against the hardware reference in the image."""
            try:
                r = agent.request("fpcheck.run", {"quick": False}, timeout=3600)
            except Exception as e:  # an image without the check, or a failed run
                log("fpcheck", str(e), ok=False)
                return
            (a.report / "fpcheck.json").write_text(json.dumps(r, indent=2))
            report["fpcheck"] = r
            log("fpcheck", r, ok=bool(r.get("match")) and bool(r.get("flags_match")))

        if a.bench_only:
            if not a.no_fpcheck:
                fpcheck()
            bench_args: dict = {"quick": False}
            if a.bench_group:
                bench_args["only"] = a.bench_group
            bench = agent.request("bench.run", bench_args, timeout=3600)
            (a.report / "bench.json").write_text(json.dumps(bench, indent=2))
            report["bench"] = {r["name"]: r.get("value") for r in bench.get("results", []) if r.get("ok")}
            log("benchmark", report["bench"])
            agent.request("power.off")
            qemu.wait(timeout=180)
            log("shutdown", {"qemu_exit": qemu.returncode})
            return 0

        # Controller path: connect a virtual pad and confirm the kernel sees it.
        inp = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        inp.connect(str(run / "i.sock"))
        buf = ctypes.create_string_buffer(32)
        for t in (2, 1):
            st = PadState(type=t, pad=0, kind=1, seq=1, buttons=1, lx=0.5)
            core.lib.ideck_input_encode(ctypes.byref(st), buf)
            inp.sendall(buf.raw)
        time.sleep(2)
        devs = agent.request("input.devices")["devices"]
        log("virtual-controller", devs, ok=any("X-Box 360" in d for d in devs))

        # Provisioning (Steam ARM64 client install etc.).
        deadline = time.time() + a.timeout_provision
        prov = {}
        while time.time() < deadline:
            prov = agent.request("provision.status") or {}
            if prov.get("state") in ("done", "failed"):
                break
            agent.wait_event("__none__", 30)
        log("provision", prov, ok=prov.get("state") == "done")
        if a.steam_software_ui:
            # Same path as the app: write the launch options, restart Steam.
            try:
                agent.request("steam.configure", {"cef_software": True})
                log("steam-software-ui", agent.request("steam.restart", timeout=120))
            except Exception as e:  # noqa: BLE001  (keep observing Steam either way)
                log("steam-software-ui", str(e), ok=False)
        log("steam-status", agent.request("steam.status"))

        # The refresh-rate setting: X accepts a 120 Hz mode on virtio-gpu.
        for hz in (120, 60):
            try:
                r = agent.request("display.set", {"width": 1280, "height": 720, "refresh": hz}, timeout=60)
                out = (r or {}).get("output", "") if isinstance(r, dict) else str(r)
                log(f"display-{hz}hz", out.strip()[-300:], ok=f"{hz}." in out or f"{hz - 1}." in out)
            except Exception as e:  # noqa: BLE001
                log(f"display-{hz}hz", str(e), ok=False)

        if not a.skip_bench:
            fpcheck()
            try:
                bench = agent.request("bench.run", {"quick": False}, timeout=3600)
                (a.report / "bench.json").write_text(json.dumps(bench, indent=2))
                log("benchmark", bench)
            except Exception as e:  # noqa: BLE001
                log("benchmark", str(e), ok=False)

        # Steam window: screenshot every 2 minutes. An empty session (only
        # the background colour) compresses to ~5 KB; once a frame is much
        # larger a window is on screen, so take one more and stop.
        deadline = time.time() + a.steam_wait
        shot = 0
        window_seen_at = None
        while time.time() < deadline:
            st = agent.request("steam.status")
            path = a.report / f"screen-{shot:02d}.png"
            size = 0
            try:
                qmp.run("screendump", {"filename": str(path), "format": "png"})
                time.sleep(1)
                size = path.stat().st_size if path.exists() else 0
            except Exception as e:  # noqa: BLE001
                log("screendump", str(e), ok=False)
            log("steam-wait", {"pids": st.get("pids"), "service": st.get("service"), "screenshot": path.name,
                               "png_bytes": size})
            shot += 1
            if size > 20000 and window_seen_at is None:
                window_seen_at = shot
                report["steam_window_seconds"] = round(time.time() - t0, 1)
                deadline = min(deadline, time.time() + max(a.steam_observe, 1))
            elif window_seen_at is not None and a.steam_observe <= 0:
                break
            time.sleep(120)
        report["steam_window_seen"] = window_seen_at is not None

        # Steam's own output (stdout/stderr go to the journal of ideck-steam).
        for unit in ("ideck-steam.service", "ideck-provision.service", "ideck-session.service"):
            try:
                out = agent.request("logs", {"unit": unit, "lines": 1500}, timeout=120)
                (a.report / f"journal-{unit}.txt").write_text(out.get("output", ""))
                if unit == "ideck-steam.service":
                    report["steam_updater"] = steam_updater_summary(out.get("output", ""))
                    log("steam-updater", report["steam_updater"])
            except Exception as e:  # noqa: BLE001
                log("journal", f"{unit}: {e}", ok=False)

        # The client's updater state as the bootstrap left it, and (if the
        # client queued an install) as the client itself leaves it after a
        # restart applies it: shows which files record the installed version.
        def package_snapshot(name: str) -> dict:
            try:
                snap = agent.request("steam.package", timeout=60)
                (a.report / f"steam-package-{name}.json").write_text(json.dumps(snap, indent=2))
                small = {e["name"]: e["size"] for e in snap.get("entries", []) if ".zip." not in e["name"]}
                log(f"steam-package-{name}", small)
                return snap
            except Exception as e:  # noqa: BLE001
                log(f"steam-package-{name}", str(e), ok=False)
                return {}

        package_snapshot("before")

        # Steam's UI while the iPad shows iDeck's screens: steam-ui-daemon
        # minimises its windows ("away"). Guest CPU over 60 s with the window
        # shown, hidden, and shown again, plus a screenshot of each.
        def cpu_average(seconds: int):
            agent.request("status")  # starts a new sampling interval
            vals = []
            for _ in range(max(1, seconds // 5)):
                agent.wait_event("__none__", 5)
                v = agent.request("status").get("cpu_percent")
                if isinstance(v, (int, float)):
                    vals.append(v)
            return round(sum(vals) / len(vals), 1) if vals else None

        def screenshot(name: str) -> int:
            p = a.report / f"{name}.png"
            try:
                qmp.run("screendump", {"filename": str(p), "format": "png"})
                time.sleep(1)
                return p.stat().st_size
            except Exception:  # noqa: BLE001
                return 0

        def sign_in_page_up() -> bool:
            p = run / "screen.ppm"
            try:
                qmp.run("screendump", {"filename": str(p)})
                return sign_in_button_pixels(p.read_bytes()) >= 6000
            except Exception:  # noqa: BLE001
                return False

        def jit_counters() -> dict:
            try:
                return parse_jit_info((qmp.run("x-query-jit") or {}).get("human-readable-text", ""))
            except Exception:  # noqa: BLE001
                return {}

        def jit(label: str) -> dict:
            try:
                text = (qmp.run("x-query-jit") or {}).get("human-readable-text", "")
                (a.report / f"jit-{label}.txt").write_text(text)
                stats = parse_jit_info(text)
            except Exception as e:  # noqa: BLE001
                stats = {"error": str(e)}
            report.setdefault("jit", {})[label] = stats
            log(f"jit-{label}", stats)
            # Disk flushes so far (each one is a host fsync of the image).
            try:
                disks = {d.get("device") or d.get("qdev"): {k: d["stats"].get(k) for k in
                         ("flush_operations", "flush_total_time_ns", "wr_operations", "wr_bytes")}
                         for d in qmp.run("query-blockstats") or [] if "stats" in d}
                report.setdefault("disks", {})[label] = disks
                log(f"disks-{label}", disks)
            except Exception as e:  # noqa: BLE001
                log(f"disks-{label}", str(e), ok=False)
            return stats

        def top(label: str) -> dict:
            try:
                t = agent.request("top", {"interval_ms": 5000, "limit": 40,
                                          "threads_of": ["steam", "steamwebhelper"]}, timeout=60)
                (a.report / f"top-{label}.json").write_text(json.dumps(t, indent=2))
                s = top_summary(t)
            except Exception as e:  # noqa: BLE001
                s = {"error": str(e)}
            report.setdefault("top", {})[label] = s
            log(f"top-{label}", s)
            return s

        jit("steam-window")
        if window_seen_at is not None:
            top("steam-visible")
            try:
                report["webhelpers"] = agent.request("steam.webhelpers", timeout=60).get("processes")
                log("steam-webhelpers", report["webhelpers"])
            except Exception as e:  # noqa: BLE001
                log("steam-webhelpers", str(e), ok=False)
            ui: dict = {}
            try:
                ui["visible_cpu"] = cpu_average(60)
                ui["away_reply"] = agent.request("steam.ui", {"state": "away"}, timeout=30)
                agent.wait_event("__none__", 10)
                ui["away_png_bytes"] = screenshot("screen-steam-away")
                ui["away_cpu"] = cpu_average(60)
                ui["away_daemon"] = agent.request("steam.ui", {}, timeout=30).get("daemon")
                agent.request("steam.ui", {"state": "visible"}, timeout=30)
                agent.wait_event("__none__", 15)
                ui["visible_again_png_bytes"] = screenshot("screen-steam-visible-again")
                ui["visible_again_cpu"] = cpu_average(60)
                ui["visible_again_daemon"] = agent.request("steam.ui", {}, timeout=30).get("daemon")
                log("steam-ui", ui, ok=bool(ui.get("away_daemon")))
            except Exception as e:  # noqa: BLE001
                log("steam-ui", f"{e} ({ui})", ok=False)
            report["steam_ui"] = ui
            jit("after-ui")

            # The agent's own measurement of Steam's start (steam.bench,
            # guest/agent/steam_bench.hpp): what the app runs on a device,
            # where nobody watches the screen. Here the screen is watched as
            # well: screen_window_s is, for each start, when the sign-in page
            # was drawn, counted from the step in which the agent began to
            # wait for the window (about a second after its start request).
            bench: dict = {}
            try:
                bench = agent.request("steam.bench", {"starts": 1 if a.skip_bench else 2, "idle_s": 20,
                                                      "cold_first": True, "actions": ["steam://open/games"]},
                                      timeout=60)
                t_bench = time.time()
                drawn: dict = {}  # "start 1 of 2" -> [began to wait, page drawn]
                while bench.get("state") == "running" and time.time() - t_bench < 3000:
                    agent.wait_event("__none__", 1)
                    bench = agent.request("steam.bench", {}, timeout=60)
                    key, _, what = (bench.get("step") or "").partition(": ")
                    if what.startswith("waiting"):
                        times = drawn.setdefault(key, [time.time(), None])
                        if times[1] is None and sign_in_page_up():
                            times[1] = time.time()
                bench["screen_window_s"] = [round(b - t, 1) if b else None for t, b in drawn.values()]
            except Exception as e:  # noqa: BLE001
                bench["error"] = str(e)
            report["steam_bench"] = bench
            starts = (bench.get("report") or {}).get("starts") or []
            log("steam-bench", bench, ok=bench.get("state") == "done" and bool(starts)
                and all(s.get("window_s") is not None for s in starts))

        def disk_io() -> dict:
            """The agent's disk counters; {} from an agent without that
            operation (runtimes before 0.1.16)."""
            try:
                return agent.request("disk.io", timeout=30)
            except Exception:  # noqa: BLE001
                return {}

        def shm() -> dict:
            """What /dev/shm holds: size, bytes used, number of files and the
            largest, and under "tmp" the size of /tmp and the bytes used
            there (not in runtime 0.1.19); {} from an agent without that
            operation (runtimes before 0.1.19)."""
            try:
                return agent.request("shm", timeout=30)
            except Exception:  # noqa: BLE001
                return {}

        def memory_detail() -> dict:
            """Who holds the guest's memory (agent request "mem.detail")."""
            try:
                return agent.request("mem.detail", timeout=60)
            except Exception as e:  # noqa: BLE001
                return {"error": str(e)}

        def save_steam_logs(label: str) -> list:
            """Saves the ends of Steam's own logs about its web helper as
            steamlog-<label>-<name> (agent request "steam.logs") and returns
            their names. A boot row runs on a copy of the disks that is
            thrown away, so its logs are in no image afterwards."""
            try:
                files = agent.request("steam.logs", {"bytes": 48 << 10}, timeout=60).get("files") or {}
            except Exception:  # noqa: BLE001
                return []
            for name, text in files.items():
                if re.fullmatch(r"[A-Za-z0-9._-]+", name):
                    (a.report / f"steamlog-{label}-{name}").write_text(text, encoding="utf-8", errors="replace")
            return sorted(files)

        def helper_children(label: str, res: dict) -> None:
            """After save_steam_logs(label): res["helper_children"], what
            Chromium's log says about each web helper of the newest start of
            Steam (cef_helper_starts). The log goes on from start to start;
            the newest start's helpers are its last entries."""
            try:
                log = (a.report / f"steamlog-{label}-cef_log.txt").read_text(encoding="utf-8", errors="replace")
            except OSError:
                return
            launches = len(res.get("webhelper_launches") or []) or 1
            res["helper_children"] = cef_helper_starts(log)[-launches:]

        def host_memory() -> dict:
            """QEMU's resident memory on the host (qemu_memory)."""
            try:
                args = qemu.args
                ram = int(args[args.index("-m") + 1].rstrip("M"))
                tb = int(re.search(r"tb-size=(\d+)", args[args.index("-accel") + 1])[1])
                return qemu_memory(Path(f"/proc/{qemu.pid}/smaps").read_text(), ram, tb)
            except Exception as e:  # noqa: BLE001
                return {"error": repr(e)}

        def wait_for_window(label: str, t_start: float, limit_s: float):
            """Screenshots about once a second until Steam's sign-in page is up.
            Returns the times of the first drawn frame (Steam's splash) and of
            the page (None if not seen)."""
            first_at = None
            while time.time() - t_start < limit_s:
                size = screenshot(f"screen-ab-{label}")
                if size > 25000 and first_at is None:
                    first_at = time.time()
                    shutil.copyfile(a.report / f"screen-ab-{label}.png",
                                    a.report / f"screen-ab-{label}-first.png")
                if sign_in_page_up():
                    return first_at, time.time()
                agent.wait_event("__none__", 0.5)
            return first_at, None

        # A/B of Steam launch options: stop Steam, start it with each set and
        # time it until the sign-in window is drawn again (a blank screen is
        # ~4 KB as PNG, the sign-in window ~34 KB), then sample processes and
        # CPU. --steam-pin-ab: Steam's own CPU pinning of steamwebhelper (2-6)
        # kept versus iDeck's override.
        def behind_the_app(t_start: float, away_s: float) -> dict:
            """The first away_s of a start with the app on its own screens
            ("away"), as on a device until the Linux screen is opened; then
            that screen ("visible"). Returns what the agent's daemon said
            about the web helper meanwhile: its first look with a helper, its
            last, and every nice value a starting helper had (steam_ui.hpp:
            kWebhelperStartNice alone)."""
            seen: dict = {"away_s": away_s, "start_nice_seen": []}
            try:
                while time.time() - t_start < away_s:
                    d = agent.request("steam.ui", {}, timeout=30).get("daemon") or {}
                    d["at_s"] = round(time.time() - t_start, 1)
                    if d.get("webhelpers"):
                        seen.setdefault("first_helper", d)
                        if 0 <= d.get("webhelper_age_s", -1) < WEBHELPER_START_S \
                                and d.get("webhelper_nice") not in seen["start_nice_seen"]:
                            seen["start_nice_seen"].append(d.get("webhelper_nice"))
                    seen["last"] = d
                    agent.wait_event("__none__", 3)
            finally:
                agent.request("steam.ui", {"state": "visible"}, timeout=30)
            seen["visible_at_s"] = round(time.time() - t_start, 1)
            return seen

        def restart_timing(label: str, options: dict, cold: bool = False, profile: bool = False,
                           limit_s: float = 900, away_s: float = 0) -> dict:
            """Stops Steam, starts it with these options and times its window
            from the start request, for at most limit_s. cold: Linux's file
            cache is emptied in between, so Steam is read from the disk
            again; only the start is measured then. profile: QEMU is sampled
            on the host during the start (--perf). away_s: the app is on its
            own screens for that long from the start request
            (behind_the_app); the window is looked for after that."""
            res: dict = dict(options)
            try:
                agent.request("steam.configure", {"lightweight": True, "cef_software": a.steam_software_ui,
                                                  **options})
                t_stop = time.time()
                agent.request("steam.stop", timeout=120)
                while time.time() - t_stop < 90:
                    if agent.request("steam.status").get("service") in ("inactive", "failed"):
                        break
                    agent.wait_event("__none__", 1)
                # The old window must be gone before the new one is looked for.
                blank = False
                while time.time() - t_stop < 150:
                    if screenshot(f"screen-ab-{label}") < 10000:
                        blank = True
                        break
                    agent.wait_event("__none__", 2)
                res["stop_s"] = round(time.time() - t_stop, 1)
                # What the Steam that just stopped left in /dev/shm.
                res["shm_after_stop"] = shm()
                if cold:
                    agent.request("mem.drop_caches", timeout=120)
                    res["cold"] = True
                io_before = disk_io()
                jit_before = jit_counters()
                perf_job = perf_start(f"start-{label}", 40) if profile else None
                if away_s:
                    agent.request("steam.ui", {"state": "away"}, timeout=30)
                t_start = time.time()
                agent.request("steam.start", timeout=120)
                res["started_at"] = t_start
                if away_s:
                    res["away"] = behind_the_app(t_start, away_s)
                first_at, window_at = wait_for_window(label, t_start, limit_s) if blank else (None, None)
                if away_s and window_at:
                    # From the Linux screen's opening to Steam's page on it.
                    res["away"]["window_after_visible_s"] = round(
                        window_at - t_start - res["away"]["visible_at_s"], 1)
                # The web helper's nice value and age at this moment
                # (steam_ui.hpp: one that is starting has its own value).
                try:
                    res["ui_at_window"] = agent.request("steam.ui", {}, timeout=30).get("daemon")
                except Exception as e:  # noqa: BLE001
                    res["ui_at_window"] = {"error": str(e)}
                # What QEMU's jump caches did during the start.
                res["jit"] = jit_delta(jit_before, jit_counters())
                perf_finish(perf_job)
                # What the start read from the disks, up to its window.
                res["disk"] = disk_delta(io_before, disk_io())
                res["first_frame_s"] = round(first_at - t_start, 1) if first_at else None
                res["window_s"] = round(window_at - t_start, 1) if window_at else None
                if window_at:
                    agent.wait_event("__none__", 20)
                    res["png_bytes"] = screenshot(f"screen-ab-{label}")  # kept for a look
                    # The window must still be there: a web helper that
                    # crashes after its first frame leaves a blank screen.
                    res["still_drawn"] = res["png_bytes"] > 25000
                    if not res["still_drawn"]:
                        t_blank = time.time()
                        while time.time() - t_blank < 120:
                            agent.wait_event("__none__", 5)
                            if screenshot(f"screen-ab-{label}-later") > 25000:
                                res["redrawn_after_s"] = round(time.time() - t_blank, 1)
                                break
                    # cpu_s in the top is CPU time since each process
                    # started: with top_at_s, what this start cost.
                    if not cold:
                        res["top_at_s"] = round(time.time() - t_start, 1)
                        res["top"] = top(f"ab-{label}")
                        res["cpu_60s"] = cpu_average(60)
                # What this Steam holds there while it runs.
                res["shm_running"] = shm()
                res["mem"] = memory_detail()
                res["host_mem"] = host_memory()
            except Exception as e:  # noqa: BLE001
                res["error"] = str(e)
            try:
                tail = agent.request("logs", {"unit": "ideck-steam.service", "lines": 400}, timeout=120)
                (a.report / f"journal-steam-{label}.txt").write_text(tail.get("output", ""))
                res.update(steam_start_marks(tail.get("output", "")))
            except Exception:  # noqa: BLE001
                pass
            save_steam_logs(label)
            helper_children(label, res)
            log(f"steam-ab-{label}", res, ok=res.get("window_s") is not None)
            return res

        def perf_start(label: str, seconds: int):
            """Samples QEMU's own threads on the host for `seconds`: which of
            its functions the emulation spends its time in."""
            if not a.perf:
                return None
            data = run / f"perf-{label}.data"
            try:
                proc = subprocess.Popen(["sudo", a.perf, "record", "-q", "-e", "cpu-clock", "-F", "499",
                                         "-p", str(qemu.pid), "-o", str(data), "--", "sleep", str(seconds)],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as e:
                log(f"perf-{label}", str(e), ok=False)
                return None
            return label, data, proc

        def perf_finish(job) -> None:
            if not job:
                return
            label, data, proc = job
            try:
                proc.wait(timeout=600)
                sizes = {}
                # By QEMU thread, by thread and object, and by function.
                for name, sort in (("threads", "comm"), ("objects", "comm,dso"), ("symbols", "dso,symbol")):
                    out = subprocess.run(["sudo", a.perf, "report", "-i", str(data), "--stdio", "--sort", sort,
                                          "--percent-limit", "0.3"], capture_output=True, text=True, timeout=900)
                    lines = out.stdout.splitlines()[:400]
                    (a.report / f"perf-{label}-{name}.txt").write_text("\n".join(lines) + "\n")
                    sizes[name] = len(lines)
                log(f"perf-{label}", sizes, ok=all(sizes.values()))
            except Exception as e:  # noqa: BLE001
                log(f"perf-{label}", str(e), ok=False)
            finally:
                subprocess.run(["sudo", "rm", "-f", str(data)], check=False)

        # What one interaction costs: TYPING_TEXT typed into the account-name
        # field of the sign-in window (Steam's React form is laid out and
        # drawn again for every letter), against the same time spent idle
        # just before. Nothing is submitted. profile: QEMU is sampled on the
        # host while the keys arrive (--perf).
        def typing_cost(label: str, profile: bool = False) -> dict:
            res: dict = {"chars": len(TYPING_TEXT)}

            def used() -> tuple:
                # CPU time since start per command, and the part of it spent
                # in the kernel (absent from agents before runtime 0.1.16).
                t = agent.request("top", {"interval_ms": 1000, "limit": 1}, timeout=30)
                groups = [g for g in t.get("by_command") or [] if g.get("comm") in ("steam", "steamwebhelper", "Xorg")]
                return ({g.get("comm"): g.get("cpu_s") for g in groups},
                        {g.get("comm"): g.get("sys_s") for g in groups})
            try:
                window = 25
                res["png_before"] = screenshot(f"screen-typing-{label}-before")
                (c0, s0), t0 = used(), time.time()
                agent.wait_event("__none__", window)
                (c1, s1), t1 = used(), time.time()
                for ev in qmp_click_events(*TYPING_FIELD, 1280, 720):
                    qmp.run("input-send-event", ev)
                time.sleep(0.5)
                jit_before = jit_counters()
                perf_job = perf_start(f"typing-{label}", 16) if profile else None

                def type_text() -> None:
                    for ev in qmp_key_events(TYPING_TEXT):
                        qmp.run("input-send-event", ev)
                        time.sleep(0.05)
                    res["typed_in_s"] = round(time.time() - t1, 1)

                # The keys go in from a second thread (nothing else uses QMP
                # meanwhile), so the agent can sample which threads of Steam
                # and its web helper do the work while they arrive.
                typer = threading.Thread(target=type_text, daemon=True)
                typer.start()
                try:
                    during = agent.request("top", {"interval_ms": 12000, "limit": 40,
                                                   "threads_of": ["steam", "steamwebhelper"]}, timeout=60)
                    (a.report / f"top-typing-{label}.json").write_text(json.dumps(during, indent=2))
                    s = top_summary(during)
                    res["while_typing"] = {k: s.get(k) for k in ("cpu_percent", "steam_busiest", "webhelper_busiest")}
                except Exception as e:  # noqa: BLE001
                    res["while_typing"] = {"error": str(e)}
                typer.join(120)
                agent.wait_event("__none__", max(1, window - (time.time() - t1)))
                res["jit"] = jit_delta(jit_before, jit_counters())
                (c2, s2), t2 = used(), time.time()
                res["cpu_s"] = typing_extra_cpu(c0, c1, c2, t1 - t0, t2 - t1)
                res["cpu_s_total"] = round(sum(res["cpu_s"].values()), 1)
                # The part of that spent in the kernel: system calls, page
                # faults and switches between threads.
                res["kernel_cpu_s"] = typing_extra_cpu(s0, s1, s2, t1 - t0, t2 - t1)
                res["kernel_cpu_s_total"] = round(sum(res["kernel_cpu_s"].values()), 1)
                perf_finish(perf_job)
                res["idle_cpu_s_per_min"] = {k: round((c1[k] - c0[k]) * 60 / (t1 - t0), 1)
                                             for k in c0 if k in c1 and None not in (c0[k], c1[k])}
                res["png_after"] = screenshot(f"screen-typing-{label}-after")
                # The letters must be on screen (a blinking caret changes the
                # PNG by a few bytes, a filled field by hundreds).
                res["text_drawn"] = res["png_after"] > res["png_before"] + 300
            except Exception as e:  # noqa: BLE001
                res["error"] = str(e)
            return res

        if a.steam_pin_ab and window_seen_at is not None:
            report["pin_ab"] = {
                "pinned": restart_timing("pinned", {"pin_webhelper": True}),
                "unpinned": restart_timing("unpinned", {"pin_webhelper": False}),
            }
            jit("after-pin-ab")
        if a.steam_light_ab and window_seen_at is not None:
            # Chromium switches for Steam's UI, one set per restart, added by
            # steam-path/taskset. "base" runs first and last: the difference
            # between those two is the noise of this measurement.
            ab: dict = {}
            for label, options, cold in LIGHT_AB:
                # steam.configure writes every setting each time: what a
                # row does not name is back at its default.
                options = {"webhelper_args": "", "steam_args": "", **options}
                res = restart_timing(f"light-{label}", options, cold=cold, limit_s=LIGHT_WINDOW_LIMIT_S)
                try:
                    helpers = agent.request("steam.webhelpers", timeout=60).get("processes") or []
                    got = next((p.get("switches") for p in helpers if p.get("type") == "browser"), None)
                    res["browser_switches"] = got
                    # The row's own, and the ones the launcher always adds.
                    res["switches_applied"] = all(w.replace("+", " ") in (got or "")
                                                  for w in shim_switches() + options["webhelper_args"].split())
                    res["helper_processes"] = len(helpers)
                except Exception as e:  # noqa: BLE001
                    res["webhelpers_error"] = str(e)
                if res.get("window_s") is not None and label in LIGHT_TYPED:
                    res["typing"] = typing_cost(label)
                ab[label] = res
            report["light_ab"] = ab
            log("steam-light-ab", {k: {**{f: v.get(f) for f in ("window_s", "top_at_s", "cpu_60s", "switches_applied",
                                                                "still_drawn", "cold", "disk", "launcher_s",
                                                                "webhelper_launches", "dump_uploads", "helper_processes",
                                                                "error")},
                                       "typing": v.get("typing")} for k, v in ab.items()})
            # A stopped Steam must not leave its shared memory behind.
            left = {k: (v.get("shm_after_stop") or {}).get("used") for k, v in ab.items()}
            held = {k: (v.get("shm_running") or {}) for k, v in ab.items()}
            log("steam-shm", {"size": next((h.get("size") for h in held.values() if h.get("size")), None),
                              "left_after_stop": left,
                              "used_running": {k: h.get("used") for k, h in held.items()},
                              "files_running": {k: h.get("files") for k, h in held.items()},
                              "largest_running": next((h.get("largest") for h in reversed(list(held.values()))
                                                       if h.get("largest")), None),
                              # /tmp is memory as well; Steam writes a minidump
                              # there at every start. Recorded, not judged:
                              # it held 3.6 to 12.4 MB and did not build up.
                              "tmp_size": next(((h.get("tmp") or {}).get("size") for h in held.values()
                                                if h.get("tmp")), None),
                              "tmp_used_running": {k: (h.get("tmp") or {}).get("used") for k, h in held.items()}},
                ok=all(isinstance(b, int) and b <= SHM_LEFT_LIMIT for b in left.values()))
            jit("after-light-ab")
            if a.perf:
                # One more start and one more typing test with QEMU sampled on
                # the host. Kept out of the timed runs above: sampling costs.
                report["perf_start"] = restart_timing("light-perf", {"webhelper_args": ""}, profile=True)
                if report["perf_start"].get("window_s") is not None:
                    report["perf_typing"] = typing_cost("perf", profile=True)
                    log("perf-typing", report["perf_typing"])
        traced: list = []
        if a.steam_trace and window_seen_at is not None:
            report["trace"] = {}
            for name, categories, seconds, ring, more in TRACES:
                res = restart_timing(f"trace-{name}",
                                     {"webhelper_args": trace_switches(name, categories, seconds, ring, more)})
                if ring and res.get("window_s") is not None:
                    res["typing"] = typing_cost(f"trace-{name}")
                    # Seconds after Steam's start at which the last key went in.
                    res["typed_by_s"] = round(time.time() - res["started_at"], 1)
                report["trace"][name] = res
                if not categories:
                    continue
                # Chromium ends the trace `seconds` after its start and then
                # collects it from every process; Steam must run until the
                # file is written.
                agent.wait_event("__none__", max(1, res.get("started_at", time.time()) + seconds + 90 - time.time()))
                traced.append(name)
            log("steam-trace", {k: {f: v.get(f) for f in ("window_s", "typed_by_s", "error")}
                                for k, v in report["trace"].items()})
        if a.steam_zink_check and window_seen_at is not None:
            # GPU-drawn Steam UI through Zink. CI's Vulkan is lavapipe (CPU),
            # so this checks that the window draws, not how fast.
            # CI has no GPU and Zink ignores CPU Vulkan devices unless asked:
            # "zink-cpu" puts it on lavapipe, which checks Chromium on Zink.
            report["zink_check"] = restart_timing("zink", {"cef_software": False, "webhelper_gl": "zink-cpu"})
            try:
                report["zink_check"]["webhelpers"] = agent.request("steam.webhelpers", timeout=60).get("processes")
                log("steam-webhelpers-zink", report["zink_check"]["webhelpers"])
            except Exception as e:  # noqa: BLE001
                log("steam-webhelpers-zink", str(e), ok=False)
            restart_timing("back-to-default", {"webhelper_gl": ""})
            jit("after-zink")

        # A Steam restart (the next iDeck launch) must not install the
        # client again: with the bootstrap's package/*.manifest the updater
        # should report the installed version and skip.
        if a.steam_apply_update:
            def steam_journal() -> str:
                return agent.request("logs", {"unit": "ideck-steam.service", "lines": 3000}, timeout=120).get("output", "")

            before = steam_journal().splitlines()
            agent.request("steam.restart", timeout=60)
            done_at, new = None, []
            end = time.time() + 25 * 60
            while time.time() < end:
                agent.wait_event("__none__", 60)
                lines = steam_journal().splitlines()
                new = lines[len(before):] if len(lines) < 3000 else lines
                text = "\n".join(new)
                if "Update complete" in text or "Download skipped" in text or "Downloaded new manifest" in text:
                    done_at = round(time.time() - t0, 1)
                    break
            agent.wait_event("__none__", 90)  # let the restarted client write its state
            lines = steam_journal().splitlines()
            new = lines[len(before):] if len(lines) < 3000 else lines
            (a.report / "journal-ideck-steam.service-after-restart.txt").write_text("\n".join(new))
            after = steam_updater_summary("\n".join(new))
            report["steam_after_restart"] = {"checked_at": done_at, **after}
            log("steam-restart-check", report["steam_after_restart"],
                ok=done_at is not None and not after["installing"] and not after["pending_downloads"])
            package_snapshot("after-restart")

        try:
            log("selftest", agent.request("selftest.run", timeout=900))
        except Exception as e:  # noqa: BLE001
            log("selftest", str(e), ok=False)
        log("library", agent.request("steam.library", timeout=120))
        agent.request("power.off")
        qemu.wait(timeout=180)
        log("shutdown", {"qemu_exit": qemu.returncode})
        # A start of Steam that showed no window, or shared memory left
        # behind, fails the test: run 47746336937 ended with three starts
        # without a window and was reported as passed.
        failed = failed_steam_steps(report["steps"])
        if failed:
            log("steam-failed", failed, ok=False)
        rc = 1 if failed else 0
        for name in traced:
            # The disks are closed now: read Chromium's trace out of them.
            raw = run / f"trace-{name}.json"
            found = dump_guest_file([data, system], TRACE_FILE.format(name=name), raw)
            info = {"from": found, "bytes": raw.stat().st_size if found else 0}
            if found:
                subprocess.run(["gzip", "-6", "-f", str(raw)], check=False)
                packed = Path(str(raw) + ".gz")
                if packed.exists():
                    shutil.move(str(packed), str(a.report / packed.name))
                    info["gz_bytes"] = (a.report / packed.name).stat().st_size
            log(f"trace-{name}", info, ok=bool(found))
        if window_seen_at is not None:
            # What the last start left in Chromium's caches: an entry of the
            # code cache is one file. Without the compiled form of sp.js in
            # it, every start compiles that script again.
            files = list_guest_tree([data, system], CACHE_DIR)
            (a.report / "steam-htmlcache-files.txt").write_text(
                "".join(f"{size:>12}  {path}\n" for path, size in files))
            code = [s for p, s in files if "Code Cache/js/" in p]
            report["htmlcache"] = {"files": len(files), "bytes": sum(s for _, s in files),
                                   "code_cache_bytes": sum(code), "code_cache_largest": max(code, default=0),
                                   "largest": [{"path": p, "bytes": s} for p, s in files[:12]]}
            log("steam-htmlcache", report["htmlcache"], ok=max(code, default=0) >= CODE_CACHE_BIG_ENTRY)
            # Steam's own logs (the client's, its web helper's, Chromium's):
            # the journal has Steam's output only, not its reasons.
            kept = []
            for rel, size in list_guest_tree([data, system], STEAM_LOGS, depth=0):
                # The name goes into a debugfs command and a file name here.
                if 0 < size <= STEAM_LOG_MAX and re.fullmatch(r"[A-Za-z0-9._-]+\.(txt|log)", rel):
                    if dump_guest_file([data, system], f"{STEAM_LOGS}/{rel}", a.report / f"steamlog-{rel}"):
                        kept.append(rel)
            log("steam-logs", sorted(kept), ok=bool(kept))

            def steam_log(name: str) -> str:
                try:
                    return (a.report / f"steamlog-{name}").read_text(encoding="utf-8", errors="replace")
                except OSError:
                    return ""
            # In the order of the starts of this run (Steam appends to them).
            report["steam_starts"] = steam_log_starts(steam_log("webhelper.txt"), steam_log("steamui_html.txt"))
            log("steam-starts", report["steam_starts"], ok=bool(report["steam_starts"]["helpers"]))

            # The launch options this client knows. What is written elsewhere
            # about Steam's options may be about another version or platform.
            known: dict = {}
            messages: dict = {}
            for rel, size in list_guest_tree([data, system], STEAM_ROOT, depth=1):
                if (rel.rsplit("/", 1)[-1] in STEAM_OPTION_FILES and 0 < size <= STEAM_BINARY_MAX
                        and re.fullmatch(r"[A-Za-z0-9._/-]+", rel)):
                    raw = run / "steam-binary"
                    if dump_guest_file([data, system], f"{STEAM_ROOT}/{rel}", raw):
                        binary = raw.read_bytes()
                        for word in option_words(binary):
                            known.setdefault(word, []).append(rel)
                        for text in helper_messages(binary):
                            messages.setdefault(text, []).append(rel)
                    raw.unlink(missing_ok=True)
            (a.report / "steam-options.txt").write_text(
                "".join(f"{word}  {' '.join(sorted(known[word]))}\n" for word in sorted(known)))
            (a.report / "steam-helper-messages.txt").write_text(
                "".join(f"{text}  [{' '.join(sorted(messages[text]))}]\n" for text in sorted(messages)))
            log("steam-options", {"options": len(known), "cef": sorted(w for w in known if w.startswith("-cef-")),
                                  "helper_messages": len(messages)})

        # Kernel parameters or engine options against whole Steam starts: the
        # same disks booted once per entry of BOOT_AB. Each boot is what the
        # iPad does when iDeck opens: Linux boots, Steam starts with nothing
        # in memory.
        def boot_variant(row: Boot) -> dict:
            nonlocal qemu, qmp, agent
            label = row.label
            res: dict = {"row": {k: v for k, v in row._asdict().items() if v and k not in ("label", "restarts")}}
            argv2 = boot_argv(argv, row)
            for k, v in enumerate(argv2):
                if v.startswith("file,id=con0,path="):
                    argv2[k] = "file,id=con0,path=" + str(a.report / f"console-boot-{label}.log")
            t_start = time.time()
            qemu = subprocess.Popen(argv2, stdout=open(a.report / f"qemu-boot-{label}.log", "w"),
                                    stderr=subprocess.STDOUT)
            try:
                qmp = QMP(str(run / "q.sock"))
                agent = Agent(LineChannel(str(run / "c.sock")), log)
                ready = agent.wait_event("ready", a.timeout_boot)
                if ready is None:
                    raise TimeoutError("agent not ready")
                res["boot_s"] = round(time.time() - t_start, 1)
                res["cmdline"] = ready.get("cmdline")
                res["kernel_log"] = ready.get("kernel_log")
                first_at, window_at = wait_for_window(f"boot-{label}", t_start, 1500)
                res["first_frame_s"] = round(first_at - t_start, 1) if first_at else None
                res["window_s"] = round(window_at - t_start, 1) if window_at else None
                tail = agent.request("logs", {"unit": "ideck-steam.service", "lines": 400}, timeout=120)
                (a.report / f"journal-steam-boot-{label}.txt").write_text(tail.get("output", ""))
                # Provisioning runs before Steam's unit (in CI with its whole
                # self-test, every boot), so the time that compares is from
                # the unit's start (seconds since boot, from the journal) to
                # the window. QEMU starts the kernel within a fraction of a
                # second of t_start.
                starts = steam_service_starts(tail.get("output", ""))
                res["steam_starts"] = starts
                # The first start's launches of the web helper, as a restart
                # has them.
                res.update({k: v for k, v in steam_start_marks(tail.get("output", "")).items() if k != "launcher_s"})
                save_steam_logs(f"boot-{label}")
                helper_children(f"boot-{label}", res)
                if window_at and starts:
                    res["steam_to_window_s"] = round(res["window_s"] - starts[0], 1)
                if window_at:
                    agent.wait_event("__none__", 20)
                    res["top_at_s"] = round(time.time() - t_start, 1)
                    res["top"] = top(f"boot-{label}")
                    res["mem"] = memory_detail()
                    res["typing"] = typing_cost(f"boot-{label}")
                    res["mem_after_typing"] = memory_detail()
                    res["shm_running"] = shm()
                    res["host_mem"] = host_memory()
                for name, options in row.restarts:
                    options = {"webhelper_args": "", "steam_args": "", **options}
                    away_s = 0
                    if options.pop("behind_app", False):
                        # Behind the app's screens for as long as the first
                        # restart of this row, a plain one, took to its page.
                        first = next(iter(res.get("restarts", {}).values()), {})
                        away_s = first.get("window_s") or 0
                        if not away_s:
                            res.setdefault("restarts", {})[name] = {"skipped": "no plain restart to go by"}
                            continue
                    r = restart_timing(f"{label}-{name}", options, limit_s=600, away_s=away_s)
                    if options["steam_args"] or options["webhelper_args"]:
                        # Whether the row's options reached the web helper.
                        try:
                            helpers = agent.request("steam.webhelpers", timeout=60).get("processes") or []
                            r["browser_switches"] = next((p.get("switches") for p in helpers
                                                          if p.get("type") == "browser"), None)
                        except Exception as e:  # noqa: BLE001
                            r["webhelpers_error"] = str(e)
                    if r.get("window_s") is not None:
                        r["typing"] = typing_cost(f"{label}-{name}")
                    res.setdefault("restarts", {})[name] = r
                if row.restarts:
                    # The next boot starts with the usual settings.
                    agent.request("steam.configure", {"lightweight": True, "cef_software": a.steam_software_ui})
                # QEMU's counters for the whole boot, Steam's start and the
                # typing.
                res["jit"] = jit_counters()
            except Exception as e:  # noqa: BLE001
                res["error"] = repr(e)
            finally:
                try:
                    agent.request("power.off")
                    qemu.wait(timeout=180)
                except Exception:  # noqa: BLE001
                    qemu.kill()
                    qemu.wait(timeout=30)
            log(f"steam-boot-{label}", res, ok=res.get("window_s") is not None)
            return res

        if a.steam_boot_ab and window_seen_at is not None:
            report["boot_ab"] = {}
            slow_machine = False
            for k, row in enumerate(BOOT_AB):
                if slow_machine:
                    row = row._replace(host_cpus=0)
                res = report["boot_ab"][row.label] = boot_variant(row)
                if k == 0:
                    slow_machine = (res.get("steam_to_window_s") or SLOW_MACHINE_S) >= SLOW_MACHINE_S
            log("steam-boot-ab", {k: {f: v.get(f) for f in ("row", "boot_s", "window_s",
                                                             "steam_to_window_s", "error")}
                                  | {"typing_cpu_s": (v.get("typing") or {}).get("cpu_s_total"),
                                     "typing_kernel_cpu_s": (v.get("typing") or {}).get("kernel_cpu_s_total"),
                                     "text_drawn": (v.get("typing") or {}).get("text_drawn")}
                                  for k, v in report["boot_ab"].items()})
            # A row's restart without a window fails the test like one of
            # the main boot's: run 50368055763 had one and was reported as
            # passed.
            if failed_steam_steps(report["steps"]):
                rc = 1
    except Exception as e:  # noqa: BLE001
        log("error", repr(e), ok=False)
    finally:
        if qemu.poll() is None:
            qemu.kill()
        report["finished"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        (a.report / "report.json").write_text(json.dumps(report, indent=2))
        shutil.rmtree(run, ignore_errors=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
