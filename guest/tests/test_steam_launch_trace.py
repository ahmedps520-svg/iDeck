"""Tests for steam_launch_trace.py (what a game launch waits for)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "usr" / "lib" / "ideck"))
import steam_launch_trace as lt  # noqa: E402


def stat(pid, comm, state, ppid, utime, stime, start):
    """A /proc/<pid>/stat line with the fields the tracer reads."""
    f = ["0"] * 49
    f[0], f[1], f[11], f[12], f[19] = state, str(ppid), str(utime), str(stime), str(start)
    return f"{pid} ({comm}) " + " ".join(f)


class ParseTests(unittest.TestCase):
    def test_stat_fields(self):
        self.assertEqual(lt.parse_stat(stat(923, "reaper", "S", 515, 3, 4, 28800)), ("reaper", "S", 515, 7, 28800))
        # A name with spaces and parentheses.
        self.assertEqual(lt.parse_stat(stat(7, "Web (Content) x", "R", 1, 10, 0, 5)), ("Web (Content) x", "R", 1, 10, 5))
        self.assertIsNone(lt.parse_stat(""))
        self.assertIsNone(lt.parse_stat("12 (short) S 1 2"))
        self.assertIsNone(lt.parse_stat(stat(1, "x", "S", "notanumber", 1, 1, 1)))

    def test_reaper_command_line(self):
        reaper = b"/home/deck/.local/share/Steam/steamrtarm64/reaper\0SteamLaunch\0AppId=380840\0--\0wrapper\0"
        self.assertEqual(lt.launch_app_id(reaper), "380840")
        self.assertIsNone(lt.launch_app_id(b"/usr/bin/pgrep\0-f\0SteamLaunch AppId=\0"))
        self.assertIsNone(lt.launch_app_id(b"reaper\0SteamLaunch\0AppId=\0"))
        self.assertIsNone(lt.launch_app_id(b"steamwebhelper\0--type=renderer\0"))
        self.assertIsNone(lt.launch_app_id(b""))

    def test_short_cmdline_keeps_the_end(self):
        self.assertEqual(lt.short_cmdline(b"/usr/bin/FEXInterpreter\0/games/tw/teeworlds\0"),
                         "/usr/bin/FEXInterpreter /games/tw/teeworlds")
        long = b"\0".join([b"/a/very/long/path/to/a/tool"] * 8) + b"\0/games/tw/teeworlds\0"
        out = lt.short_cmdline(long, 40)
        self.assertEqual(len(out), 40)
        self.assertTrue(out.startswith("...") and out.endswith("/games/tw/teeworlds"))

    def test_blocked_system_call(self):
        self.assertEqual(lt.syscall_name(b"73 0x7f 0x1 0x0 0x0 0x0 0x0 0xffff 0xaaaa\n"), "ppoll")
        self.assertEqual(lt.syscall_name(b"203 0x5 0x1\n"), "connect")
        self.assertEqual(lt.syscall_name(b"999 0x0\n"), "syscall 999")
        # On a CPU, blocked outside a system call, or not readable.
        for text in (b"running\n", b"-1 0xffff 0xaaaa\n", b""):
            self.assertEqual(lt.syscall_name(text), "")

    def test_forks_since_boot(self):
        self.assertEqual(lt.forks_total(b"cpu  1 2 3\nintr 9 0 0\nctxt 77\nprocesses 4242\nprocs_running 1\n"), 4242)
        self.assertIsNone(lt.forks_total(b"cpu  1 2 3\n"))
        self.assertIsNone(lt.forks_total(b"processes many\n"))


class TreeTests(unittest.TestCase):
    # steam(515) > reaper(923) > wrapper(924) > tool(925) > game(1048); the
    # tool also started a helper (930) before the game, and 600 is unrelated.
    PROCS = {
        515: ("steam", "S", 1, 5000, 900),
        600: ("steamwebhelper", "S", 515, 9000, 1200),
        923: ("reaper", "S", 515, 2, 28800),
        924: ("steam-launch-wr", "S", 923, 3, 28810),
        925: ("tool", "S", 924, 40, 28820),
        930: ("helper", "S", 925, 10, 28900),
        1048: ("teeworlds", "R", 925, 300, 33800),
    }

    def test_descendants_are_the_launch_only(self):
        self.assertEqual(sorted(lt.descendants(self.PROCS, 923)), [923, 924, 925, 930, 1048])
        self.assertEqual(lt.descendants(self.PROCS, 4242), [])

    def test_chain_follows_the_newest_child(self):
        chain = lt.newest_chain(self.PROCS, 923)
        self.assertEqual(chain, [923, 924, 925, 1048])
        self.assertEqual(lt.chain_names(self.PROCS, chain), "reaper > steam-launch-wr > tool > teeworlds")
        # Before the game exists the chain ends at what the tool is running.
        early = {p: s for p, s in self.PROCS.items() if p != 1048}
        self.assertEqual(lt.newest_chain(early, 923), [923, 924, 925, 930])
        # A parent loop in bad data ends the walk.
        loop = {1: ("a", "S", 2, 0, 1), 2: ("b", "S", 1, 0, 2)}
        self.assertEqual(lt.newest_chain(loop, 1), [1, 2])

    def test_line(self):
        chain = lt.newest_chain(self.PROCS, 923)
        family = lt.descendants(self.PROCS, 923)
        self.assertEqual(lt.others_summary(self.PROCS, family, chain), "helper")
        cmdline = b"/usr/bin/FEXInterpreter\0/games/tw/teeworlds\0"
        line = lt.format_line("380840", 14.2, self.PROCS, chain, cmdline, "ppoll", "helper", 5, 0.31, 12, 2.04)
        self.assertEqual(line, "launch-trace AppId=380840 +14s: reaper(S) > steam-launch-wr(S) > tool(S) > "
                               "teeworlds(R ppoll) [/usr/bin/FEXInterpreter /games/tw/teeworlds] | also helper | "
                               "5 processes, cpu 0.3s, 12 forks in 2s")
        # Nothing known beyond the chain: the first line of a launch.
        line = lt.format_line("380840", 0.0, self.PROCS, chain, cmdline, "", "", 4, 0.0, None, 0.0)
        self.assertEqual(line, "launch-trace AppId=380840 +0s: reaper(S) > steam-launch-wr(S) > tool(S) > teeworlds(R) "
                               "[/usr/bin/FEXInterpreter /games/tw/teeworlds] | 4 processes, cpu 0.0s in 0s")

    def test_other_processes_are_named_once(self):
        procs = {1: ("reaper", "S", 0, 0, 1), 2: ("tool", "S", 1, 0, 2)}
        procs.update({10 + n: ("sh", "S", 1, 0, 10 + n) for n in range(3)})
        procs.update({20 + n: (f"p{n}", "S", 1, 0, 20 + n) for n in range(7)})
        chain = [1, 26]
        self.assertEqual(lt.others_summary(procs, list(procs), chain), "tool, sh x3, p0, p1, p2, p3, +2 more")
        self.assertEqual(lt.others_summary(procs, [1, 26], chain), "")


class _Stop(Exception):
    pass


class LoopTests(unittest.TestCase):
    """main() against a scripted /proc: one step of the script per sleep."""

    REAPER = b"/steam/steamrtarm64/reaper\0SteamLaunch\0AppId=380840\0--\0wrapper\0"

    def run_script(self, steps):
        """steps: list of {pid: (stat tuple, cmdline)}; returns the printed lines."""
        import contextlib
        import io
        from unittest import mock
        state = {"i": 0}

        def world():
            return steps[min(state["i"], len(steps) - 1)]

        def sleep(_):
            state["i"] += 1
            if state["i"] >= len(steps):
                raise _Stop()

        def read(path, limit=8192):
            parts = path.split("/")
            if parts[2] == "stat":   # seven forks in every two seconds
                return b"cpu  1 2 3\nprocesses %d\nprocs_running 1\n" % (1000 + 7 * state["i"])
            pid, name = int(parts[2]), parts[3]
            if pid not in world():
                return b""
            st, cmdline = world()[pid]
            if name == "stat":
                return stat(pid, st[0], st[1], st[2], st[3], 0, st[4]).encode()
            if name == "syscall":
                return b"73 0x1 0x2\n" if st[1] == "S" else b"running\n"
            return cmdline

        out = io.StringIO()
        with mock.patch.object(lt, "_pids", lambda: list(world())), mock.patch.object(lt, "_read", read), \
                mock.patch.object(lt.time, "sleep", sleep), \
                mock.patch.object(lt.time, "monotonic", lambda: state["i"] * lt.POLL_S), \
                mock.patch.object(lt.os, "sysconf", lambda _: 100, create=True), contextlib.redirect_stdout(out):
            with self.assertRaises(_Stop):
                lt.main()
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "launch-trace: watching for game launches")
        return lines[1:]

    def test_a_launch_that_waits_and_then_starts_the_game(self):
        steam = {515: (("steam", "S", 1, 500, 9), b"/steam/steam\0")}
        forked = {**steam, 923: (("steam", "S", 515, 0, 100), b"/steam/steam\0")}  # before exec
        reaper = {**steam, 923: (("reaper", "S", 515, 1, 100), self.REAPER),
                  924: (("steam-launch-wr", "S", 923, 2, 101), b"steam-launch-wrapper\0--\0tool\0")}
        tool = {**reaper, 925: (("tool", "S", 924, 30, 102), b"/tools/tool\0--wait\0")}
        game = {**tool, 930: (("FEXServer", "S", 925, 0, 110), b"FEXServer\0"),
                1048: (("teeworlds", "R", 925, 250, 130), b"/games/tw/teeworlds\0")}
        lines = self.run_script([steam, forked, reaper, tool] + [tool] * 8 + [game, game, steam, steam, steam])
        self.assertEqual(lines[0], "launch-trace AppId=380840: Steam started the launch (reaper pid 923)")
        self.assertEqual(lines[1], "launch-trace AppId=380840 +0s: reaper(S) > steam-launch-wr(S ppoll) "
                                   "[steam-launch-wrapper -- tool] | 2 processes, cpu 0.0s in 0s")
        self.assertEqual(lines[2], "launch-trace AppId=380840 +2s: reaper(S) > steam-launch-wr(S) > tool(S ppoll) "
                                   "[/tools/tool --wait] | 3 processes, cpu 0.3s, 7 forks in 2s")
        # The wait: the same chain again after 10 s, with no CPU used.
        self.assertEqual(lines[3], "launch-trace AppId=380840 +12s: reaper(S) > steam-launch-wr(S) > tool(S ppoll) "
                                   "[/tools/tool --wait] | 3 processes, cpu 0.0s, 35 forks in 10s")
        # The game appears 20 s after the launch began (8 s after the last line).
        self.assertEqual(lines[4], "launch-trace AppId=380840 +20s: reaper(S) > steam-launch-wr(S) > tool(S) > teeworlds(R) "
                                   "[/games/tw/teeworlds] | also FEXServer | 5 processes, cpu 2.5s, 28 forks in 8s")
        self.assertEqual(lines[5], "launch-trace AppId=380840 +24s: the game's processes are gone")
        self.assertEqual(len(lines), 6)

    def test_a_running_game_is_left_alone_after_a_minute(self):
        steam = {515: (("steam", "S", 1, 500, 9), b"/steam/steam\0")}
        game = {**steam, 923: (("reaper", "S", 515, 1, 100), self.REAPER),
                1048: (("teeworlds", "R", 923, 250, 130), b"/games/tw/teeworlds\0")}
        lines = self.run_script([steam] + [game] * 45)
        self.assertEqual(lines[-1], "launch-trace AppId=380840 +60s: not followed further")
        # 0, 10, ... 60 s: seven samples between the first and the last line.
        self.assertEqual(len(lines), 9)
        # The reaper is not picked up a second time while it keeps running.
        self.assertEqual(sum("Steam started the launch" in line for line in lines), 1)


if __name__ == "__main__":
    unittest.main()
