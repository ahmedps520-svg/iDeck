"""Tests for the boot-test helpers in tools/ideck_host.py."""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ideck_host as h  # noqa: E402
import make_manifest  # noqa: E402

# `info jit` as QEMU 8.2 prints it (accel/tcg dump_exec_info): note the
# single space before the value on the longer keys.
JIT_TEXT = """Translation buffer state:
gen code size       301989888/402653184
TB count            812345
TB avg target size  17 max=1024 bytes
TB avg host size    210 bytes (expansion ratio: 12.3)
cross page TB count 9876 (1%)
direct jump count   500000 (61%) (2 jumps=300000 36%)
TB hash buckets     65536/65536 (100.00% head buckets used)
TB hash occupancy   45.10% avg chain occ. Histogram: [0,10)%|_ |[90,100]%
TB hash avg chain   1.234 buckets. Histogram: 1|_|3

Statistics:
TB flush count      3
TB invalidate count 120456
TLB full flushes    4567
TLB partial flushes 89012
TLB elided flushes  345
"""


class JitInfoTests(unittest.TestCase):
    def test_parses_qemu_info_jit(self):
        s = h.parse_jit_info(JIT_TEXT)
        self.assertEqual(s["gen_code_bytes"], 301989888)
        self.assertEqual(s["code_buffer_bytes"], 402653184)
        self.assertEqual(s["tb_count"], 812345)
        self.assertEqual(s["tb_flush"], 3)
        self.assertEqual(s["tb_invalidate"], 120456)
        self.assertEqual(s["tlb_full_flushes"], 4567)
        self.assertEqual(s["tlb_partial_flushes"], 89012)
        self.assertNotIn("tb_avg_target_size", s)

    def test_empty_or_unknown_text(self):
        self.assertEqual(h.parse_jit_info(""), {})
        self.assertEqual(h.parse_jit_info("TB flush count  n/a\n"), {})


class TopSummaryTests(unittest.TestCase):
    def test_webhelper_affinity_and_groups(self):
        top = {
            "cpu_percent": 61.2, "online_cpus": "0-3",
            "processes": [
                {"pid": 10, "comm": "steamwebhelper", "cpu": 80.0, "cpus": "2-3"},
                {"pid": 11, "comm": "steamwebhelper", "cpu": 40.0, "cpus": "2-3"},
                {"pid": 12, "comm": "steam", "cpu": 20.0, "cpus": "0-3"},
            ],
            "by_command": [{"comm": "steamwebhelper", "cpu": 120.0, "processes": 7}] * 8,
        }
        s = h.top_summary(top)
        self.assertEqual(s["webhelper_cpus_allowed"], ["2-3"])
        self.assertEqual(s["webhelper_processes_listed"], 2)
        self.assertEqual(len(s["by_command"]), 6)
        self.assertEqual(s["online_cpus"], "0-3")
        self.assertEqual(s["webhelper"], {"processes": 7, "cpu": 120.0, "rss_mb": None})

    def test_webhelper_group_with_memory(self):
        top = {"by_command": [{"comm": "steam", "cpu": 5.0, "processes": 1, "rss_mb": 300.0},
                              {"comm": "steamwebhelper", "cpu": 40.0, "processes": 5, "rss_mb": 900.5}]}
        self.assertEqual(h.top_summary(top)["webhelper"], {"processes": 5, "cpu": 40.0, "rss_mb": 900.5})

    def test_missing_fields(self):
        s = h.top_summary({})
        self.assertEqual(s["webhelper_cpus_allowed"], [])
        self.assertEqual(s["by_command"], [])
        self.assertIsNone(s["webhelper"])
        self.assertEqual(s["steam_busiest"], [])
        self.assertEqual(s["webhelper_busiest"], [])

    def test_busiest_processes_keep_their_threads_and_cpu_time(self):
        threads = [{"name": "CrBrowserMain", "cpu": 6.0}, {"name": "ThreadPoolForeg", "cpu": 2.0}]
        top = {"processes": [
            {"pid": 12, "comm": "steam", "cpu": 14.4, "cpu_s": 41.5, "threads_top": [{"name": "steam", "cpu": 9.0}]},
            {"pid": 10, "comm": "steamwebhelper", "cpu": 9.2, "cpu_s": 30.1, "threads_top": threads},
            {"pid": 11, "comm": "steamwebhelper", "cpu": 4.6, "cpu_s": 12.0},
            {"pid": 13, "comm": "steamwebhelper", "cpu": 2.8},
            {"pid": 14, "comm": "steamwebhelper", "cpu": 0.0},
        ]}
        s = h.top_summary(top)
        self.assertEqual(s["steam_busiest"],
                         [{"pid": 12, "cpu": 14.4, "cpu_s": 41.5, "threads": [{"name": "steam", "cpu": 9.0}]}])
        self.assertEqual([p["pid"] for p in s["webhelper_busiest"]], [10, 11, 13])
        self.assertEqual(s["webhelper_busiest"][0]["threads"], threads)
        self.assertIsNone(s["webhelper_busiest"][1]["threads"])


class TypingCost(unittest.TestCase):
    def test_keys_are_pressed_and_released_in_order(self):
        ev = h.qmp_key_events("a1")
        self.assertEqual(len(ev), 4)
        self.assertEqual(ev[0], {"events": [{"type": "key", "data": {"down": True, "key": {"type": "qcode", "data": "a"}}}]})
        self.assertEqual(ev[1]["events"][0]["data"]["down"], False)
        self.assertEqual(ev[2]["events"][0]["data"]["key"]["data"], "1")
        for bad in ("A", " ", "\n", "é"):
            with self.assertRaises(ValueError):
                h.qmp_key_events(bad)
        # The test text can be typed, and never ends with Enter.
        self.assertEqual(len(h.qmp_key_events(h.TYPING_TEXT)), 2 * len(h.TYPING_TEXT))

    def test_click_maps_pixels_to_the_absolute_range(self):
        ev = h.qmp_click_events(0, 719, 1280, 720)
        self.assertEqual([e["data"]["value"] for e in ev[0]["events"]], [0, 0x7fff])
        self.assertEqual(ev[1]["events"][0]["data"], {"down": True, "button": "left"})
        self.assertEqual(ev[2]["events"][0]["data"], {"down": False, "button": "left"})
        x, y = (e["data"]["value"] for e in h.qmp_click_events(*h.TYPING_FIELD, 1280, 720)[0]["events"])
        self.assertTrue(0x7fff * 0.40 < x < 0x7fff * 0.41 and 0x7fff * 0.38 < y < 0x7fff * 0.40)

    def test_extra_cpu_is_what_typing_added_to_the_idle_rate(self):
        # Idle: steam 3.0 s in 30 s. Typing window of 20 s: 2.0 s would be idle, 5.5 s were used.
        c0 = {"steam": 100.0, "steamwebhelper": 200.0, "Xorg": 5.0}
        c1 = {"steam": 103.0, "steamwebhelper": 204.5, "Xorg": 5.0}
        c2 = {"steam": 108.5, "steamwebhelper": 219.5, "Xorg": 5.6}
        self.assertEqual(h.typing_extra_cpu(c0, c1, c2, 30.0, 20.0), {"Xorg": 0.6, "steam": 3.5, "steamwebhelper": 12.0})
        # A command missing from one sample is left out.
        self.assertEqual(h.typing_extra_cpu({"steam": 1.0}, {"steam": 2.0, "Xorg": 1.0}, {"steam": 4.0}, 10.0, 10.0),
                         {"steam": 1.0})
        self.assertEqual(h.typing_extra_cpu({"steam": 1.0}, {"steam": 2.0}, {"steam": 4.0}, 0.0, 10.0), {})


def core_kernel_cmdline() -> str:
    """default_kernel_cmdline() of core/src/qemu_args.cpp: its string literals joined."""
    text = (Path(__file__).resolve().parents[2] / "core" / "src" / "qemu_args.cpp").read_text()
    body = text.split("std::string default_kernel_cmdline() {", 1)[1].split("return", 1)[1].split(";", 1)[0]
    return "".join(re.findall(r'"([^"]*)"', body))


class JitCounters(unittest.TestCase):
    def test_jump_cache_counters_of_the_engine(self):
        text = JIT_TEXT + ("jmp cache lookups   1000\njmp cache misses    250\n"
                           "jmp cache flushes   7\nTLB ASID flushes    40\n"
                           "jmp space switches  38\njmp space evictions 3\n"
                           "jmp page clears     500\njmp range clears    2\n")
        got = h.parse_jit_info(text)
        self.assertEqual((got["jmp_lookups"], got["jmp_misses"], got["jmp_flushes"], got["asid_flushes"]),
                         (1000, 250, 7, 40))
        self.assertEqual((got["jmp_space_switches"], got["jmp_space_evictions"], got["jmp_page_clears"],
                          got["jmp_range_clears"]), (38, 3, 500, 2))
        later = dict(got, jmp_lookups=3000, jmp_misses=350, jmp_flushes=7, asid_flushes=100, jmp_space_switches=98,
                     jmp_page_clears=520)
        d = h.jit_delta(got, later)
        self.assertEqual((d["jmp_lookups"], d["jmp_misses"], d["jmp_flushes"], d["asid_flushes"]), (2000, 100, 0, 60))
        self.assertEqual((d["jmp_space_switches"], d["jmp_space_evictions"], d["jmp_page_clears"],
                          d["jmp_range_clears"]), (60, 0, 20, 0))
        self.assertEqual(d["jmp_miss_percent"], 5.0)
        # A QEMU without those counters (Ubuntu's): only what it prints.
        plain = h.parse_jit_info(JIT_TEXT)
        self.assertNotIn("jmp_lookups", h.jit_delta(plain, plain))
        self.assertEqual(h.jit_delta({}, {}), {})


class LightAb(unittest.TestCase):
    def test_switch_sets_are_what_the_agent_accepts(self):
        # guest/agent/steam_ui.cpp, valid_webhelper_args.
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789=,._/:+-")
        labels = [label for label, _, _ in h.LIGHT_AB]
        self.assertEqual(len(labels), len(set(labels)))
        # The control, twice, from a warm file cache: their difference is
        # the noise.
        self.assertEqual((h.LIGHT_AB[0][1:], h.LIGHT_AB[-1][1:]), (("", False), ("", False)))
        for label, switches, cold in h.LIGHT_AB:
            self.assertIsInstance(cold, bool, label)
            self.assertLessEqual(len(switches), 512, label)
            for word in (switches.split(" ") if switches else []):
                self.assertTrue(word.startswith("--") and len(word) > 2, (label, word))
                self.assertLessEqual(set(word), allowed, (label, word))
        # Typing is measured after starts that exist and are not cold.
        warm = {label for label, _, cold in h.LIGHT_AB if not cold}
        self.assertLessEqual(h.LIGHT_TYPED, warm)
        self.assertLessEqual({"base", "base-again"}, h.LIGHT_TYPED)

    def test_the_launchers_cache_limit_lets_the_compiled_main_script_in(self):
        # steam-path/taskset as it is in this tree.
        sizes = [int(w.split("=", 1)[1]) for w in h.shim_switches() if w.startswith("--disk-cache-size=")]
        self.assertEqual(len(sizes), 1, h.shim_switches())
        # Chromium keeps no entry larger than an eighth of the limit. The
        # compiled form of sp.js was 34,352,000 bytes (run 47708045298);
        # half as much again for the script growing. The limit is an int.
        self.assertGreaterEqual(sizes[0] // 8, 34352000 * 3 // 2)
        self.assertLess(sizes[0], 2 ** 31)
        self.assertLess(4819040, h.CODE_CACHE_BIG_ENTRY)   # the next largest entry
        self.assertLess(h.CODE_CACHE_BIG_ENTRY, 34352000)

    def test_shim_switches_are_the_fixed_ones_only(self):
        text = ('    set -- "$@" --disk-cache-size=536870912\n'
                '        set -- "$@" "$(printf \'%s\' "$extra" | tr \'+\' \' \')"\n'
                '    set -- "$@" --a=1 --b\n'
                '# set -- "$@" --not-this\n')
        self.assertEqual(h.shim_switches(text), ["--disk-cache-size=536870912", "--a=1", "--b"])
        self.assertEqual(h.shim_switches(""), [])


class SteamTrace(unittest.TestCase):
    def test_trace_switches_are_what_the_agent_accepts(self):
        # guest/agent/steam_ui.cpp, valid_webhelper_args. No "+": the launcher
        # turns it into a space.
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789=,._/:-")
        names, files = [], set()
        for name, categories, seconds, ring, more in h.TRACES:
            names.append(name)
            switches = h.trace_switches(name, categories, seconds, ring, more)
            self.assertLessEqual(len(switches), 512, name)
            words = switches.split(" ") if switches else []
            for word in words:
                self.assertTrue(word.startswith("--") and len(word) > 2, (name, word))
                self.assertLessEqual(set(word), allowed, (name, word))
            self.assertEqual(more in words, bool(more), name)
            if not categories:
                # A start that is only timed.
                self.assertEqual(switches, more, name)
                continue
            self.assertIn(f"--trace-startup-duration={seconds}", words)
            self.assertEqual("--trace-startup-record-mode=record-continuously" in words, ring)
            files.add(h.TRACE_FILE.format(name=name))
        self.assertEqual(len(names), len(set(names)))
        # One file per trace, where the web helper's user may write and
        # where dump_guest_file looks.
        self.assertEqual(len(files), sum(1 for t in h.TRACES if t[1]))
        self.assertTrue(all(f.startswith("/home/deck/") for f in files))

    def test_the_profiler_is_not_in_a_trace_that_is_timed(self):
        self.assertNotIn("cpu_profiler", h.TRACE_START)
        self.assertIn("cpu_profiler", h.TRACE_PROFILED)

    def test_debugfs_listing(self):
        text = ("/2/040755/0/0/.//\n/2/040755/0/0/..//\n"
                "/8193/040700/1000/1000/Code Cache//\n"
                "/8200/100600/1000/1000/3f2a_0/37943400/\n"
                "/8201/100600/1000/1000/index/24/\n"
                "debugfs 1.47.0 (5-Feb-2023)\n")
        self.assertEqual(h.parse_debugfs_ls(text),
                         [("Code Cache", True, 0), ("3f2a_0", False, 37943400), ("index", False, 24)])
        self.assertEqual(h.guest_image_paths("/home/deck/x"), ["/home/deck/x", "/deck/x"])
        self.assertEqual(h.guest_image_paths("/var/lib/x"), ["/var/lib/x"])


class BootAb(unittest.TestCase):
    def test_boot_sets(self):
        labels = [label for label, _, _ in h.BOOT_AB]
        self.assertEqual(len(labels), len(set(labels)))
        # The defaults first, and every set twice: what is compared, and
        # the noise of the comparison.
        self.assertEqual(h.BOOT_AB[0], ("base", [], ""))
        sets = [(tuple(words), cpu) for _, words, cpu in h.BOOT_AB]
        for one in set(sets):
            self.assertEqual(sets.count(one), 2, one)
        self.assertGreater(len(set(sets)), 1)
        allowed = set("abcdefghijklmnopqrstuvwxyz0123456789=._")
        default = core_kernel_cmdline().split()
        for label, words, cpu in h.BOOT_AB:
            for word in words:
                self.assertLessEqual(set(word), allowed, word)
                # Not on the default command line already.
                self.assertNotIn(word.split("=")[0], [w.split("=")[0] for w in default], word)
            # -cpu properties of iDeck's QEMU, "name=value" joined by commas.
            for prop in (cpu.split(",") if cpu else []):
                self.assertRegex(prop, r"^x-[a-z-]+=(on|off|[0-9]+)$", label)

    def test_the_ipad_boots_the_kernel_parameters_ci_measures(self):
        # core's default line is what CI boots; the manifest's is what the
        # app boots. The app sets the console's verbosity itself.
        def tuning(line: str) -> set:
            return {w for w in line.split()
                    if w.split("=")[0] not in ("quiet", "loglevel", "systemd.show_status", "rd.udev.log_level")}
        self.assertEqual(tuning(core_kernel_cmdline()), tuning(make_manifest.KERNEL_CMDLINE))
        for word in ("kpti=0", "mitigations=off", "psi=0", "arm64.nolva"):
            self.assertIn(word, make_manifest.KERNEL_CMDLINE.split())

    def test_disk_delta(self):
        before = {"devices": {"vda": {"reads": 100, "read_sectors": 4096, "read_ms": 50},
                              "vdb": {"reads": 10, "read_sectors": 0, "read_ms": 5}}}
        after = {"devices": {"vda": {"reads": 150, "read_sectors": 8192, "read_ms": 80},
                             "vdb": {"reads": 10, "read_sectors": 0, "read_ms": 5},
                             "vdc": {"reads": 1, "read_sectors": 8, "read_ms": 1}}}
        self.assertEqual(h.disk_delta(before, after),
                         {"vda": {"reads": 50, "read_mb": 2.0, "read_ms": 30},
                          "vdb": {"reads": 0, "read_mb": 0.0, "read_ms": 0}})
        self.assertEqual(h.disk_delta({}, after), {})
        self.assertEqual(h.disk_delta(before, {"error": "unknown op"}), {})

    def test_steam_unit_starts_from_the_journal(self):
        journal = (
            "[   61.506944] ideck systemd[1]: Started ideck-steam.service - Steam (native ARM64 client) for iDeck.\n"
            "[   62.351152] ideck ideck-steam-launch[604]: CProcessEnvironmentManager is ready\n"
            "[  140.179112] ideck systemd[1]: Stopping ideck-steam.service - Steam (native ARM64 client) for iDeck...\n"
            "[  145.221645] ideck systemd[1]: Started ideck-steam.service - Steam (native ARM64 client) for iDeck.\n"
            "garbage Started ideck-steam.service\n"
            "[oops] Started ideck-steam.service\n")
        self.assertEqual(h.steam_service_starts(journal), [61.506944, 145.221645])
        self.assertEqual(h.steam_service_starts(""), [])

    def test_webhelper_launches_of_the_newest_start(self):
        # Run 47715964536: one launch in a normal start, a second one 10 s
        # after the first in the start with an empty file cache.
        one = ("[ 2150.559424] ideck ideck-steam-launch[2905]: [2026-12-07 00:04:10] Startup - updater built Nov 13\n"
               "[ 2153.855110] ideck ideck-steam-launch[2952]: setting LIBGL_KOPPER_DISABLE=true for steamwebhelper"
               " to get store working properly\n")
        two = ("[ 2315.258003] ideck ideck-steam-launch[3161]: [2026-12-07 00:06:55] Startup - updater built Nov 13\n"
               "[ 2320.407765] ideck ideck-steam-launch[3208]: setting LIBGL_KOPPER_DISABLE=true for steamwebhelper"
               " to get store working properly\n"
               "garbage for steamwebhelper to get store working\n"
               "[ 2330.615620] ideck ideck-steam-launch[3337]: setting LIBGL_KOPPER_DISABLE=true for steamwebhelper"
               " to get store working properly\n")
        self.assertEqual(h.webhelper_launches(one), [3.3])
        self.assertEqual(h.webhelper_launches(one + two), [5.1, 15.4])
        self.assertEqual(h.webhelper_launches(two + one), [3.3])
        self.assertEqual(h.webhelper_launches(""), [])
        # A launch line before any start line belongs to a start that is
        # not in this part of the journal.
        self.assertEqual(h.webhelper_launches(one.splitlines()[1]), [])


class SteamWindowSettled(unittest.TestCase):
    def test_static_page_settles(self):
        # Sign-in page through Zink: 34,504 then 34,479 bytes (run 45263787477).
        self.assertTrue(h.steam_window_settled(34504, 34479))
        self.assertTrue(h.steam_window_settled(38088, 38106))

    def test_splash_and_blank_do_not(self):
        # Splash over cover art, then the empty dialog, then the page.
        self.assertFalse(h.steam_window_settled(159021, 55062))
        self.assertFalse(h.steam_window_settled(55062, 6788))
        self.assertFalse(h.steam_window_settled(6788, 34504))
        self.assertFalse(h.steam_window_settled(4319, 4319))
        self.assertFalse(h.steam_window_settled(0, 34504))

    def test_window_is_up_from_the_first_of_the_frames_that_stayed(self):
        # Blank, splash, splash, empty dialog, then the page from t=39.
        frames = [(27.0, 4319), (30.0, 159021), (33.0, 121000), (36.0, 6788), (39.0, 38088)]
        self.assertIsNone(h.settled_since(frames))                      # one frame of the page
        self.assertIsNone(h.settled_since(frames + [(42.0, 38106)]))    # the same for 3 s only
        self.assertEqual(h.settled_since(frames + [(42.0, 38106), (45.0, 38070)]), 39.0)
        # Two splash frames of nearly the same size 3 s apart are not the window ...
        self.assertIsNone(h.settled_since([(30.0, 150000), (33.0, 151000)]))
        # ... and a window that changed in between counts from the change.
        self.assertIsNone(h.settled_since([(30.0, 38000), (36.0, 38050), (39.0, 60000), (42.0, 60100)]))
        self.assertIsNone(h.settled_since([(30.0, 4319), (36.0, 4319), (42.0, 4319)]))
        self.assertIsNone(h.settled_since([]))


if __name__ == "__main__":
    unittest.main()
