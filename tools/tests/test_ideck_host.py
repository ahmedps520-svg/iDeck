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
    def test_rows_are_what_the_agent_accepts(self):
        # guest/agent/steam_ui.cpp, valid_option_words: Chromium switches
        # start with two dashes, the Steam client's options with one.
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789=,._/:+-")
        dashes = {"webhelper_args": 2, "steam_args": 1}
        labels = [label for label, _, _ in h.LIGHT_AB]
        self.assertEqual(len(labels), len(set(labels)))
        # The control, first and last, from a warm file cache: their
        # difference is the noise.
        self.assertEqual((h.LIGHT_AB[0][1:], h.LIGHT_AB[-1][1:]), (({}, False), ({}, False)))
        for label, options, cold in h.LIGHT_AB:
            self.assertIsInstance(cold, bool, label)
            self.assertLessEqual(set(options), set(dashes), label)
            for key, n in dashes.items():
                words = options.get(key, "")
                self.assertLessEqual(len(words), 512, label)
                for word in (words.split(" ") if words else []):
                    self.assertTrue(word.startswith("-" * n) and len(word) > n, (label, word))
                    self.assertLessEqual(set(word), allowed, (label, word))
        self.assertGreater(h.LIGHT_WINDOW_LIMIT_S, 107 * 2)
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
        # The main script and the next largest entry, with the client of
        # 2026-12-07 and with the one of 2026-12-17 (run 50051272821).
        for main, second in ((34352000, 4819040), (7143816, 1679384)):
            self.assertLess(second, h.CODE_CACHE_BIG_ENTRY)
            self.assertLess(h.CODE_CACHE_BIG_ENTRY, main)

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
    def test_boot_rows(self):
        labels = [row.label for row in h.BOOT_AB]
        self.assertEqual(len(labels), len(set(labels)))
        # The main test's settings first: what the others are compared with.
        self.assertEqual(h.BOOT_AB[0]._replace(restarts=()), h.Boot(h.BOOT_AB[0].label))
        allowed = set("abcdefghijklmnopqrstuvwxyz0123456789=._")
        default = core_kernel_cmdline().split()
        for row in h.BOOT_AB:
            for word in row.words:
                self.assertLessEqual(set(word), allowed, word)
                # Not on the default command line already.
                self.assertNotIn(word.split("=")[0], [w.split("=")[0] for w in default], word)
            # -cpu properties of iDeck's QEMU, "name=value" joined by commas.
            for prop in (row.cpu_extra.split(",") if row.cpu_extra else []):
                self.assertRegex(prop, r"^x-[a-z-]+=(on|off|[0-9]+)$", row.label)
            names = [name for name, _ in row.restarts]
            self.assertEqual(len(names), len(set(names)), row.label)
            # A start behind the app's screens lasts as long as the row's
            # first restart, which must be a plain one.
            if any(options.get("behind_app") for _, options in row.restarts):
                self.assertEqual(row.restarts[0][1], {}, row.label)
        # The agent's own number for a starting web helper.
        hpp = (Path(__file__).resolve().parents[2] / "guest" / "agent" / "steam_ui.hpp").read_text()
        self.assertIn(f"kWebhelperStartSeconds = {h.WEBHELPER_START_S};", hpp)

    def test_cef_helper_starts(self):
        log = "\n".join([
            "[641:641:1218/192148.607580:WARNING:chrome_main_delegate.cc(748)] This is Chrome version 126.0.6478.183 (not a warning)",
            "[641:700:1218/192150.000000:ERROR:object_proxy.cc(576)] Failed to call method",
            "[962:962:1218/235950.000000:WARNING:chrome_main_delegate.cc(748)] This is Chrome version 126.0.6478.183 (not a warning)",
            # A child's own main thread: not a start of the helper.
            "[1005:1005:1219/000010.400000:INFO:child_thread_impl.cc(942)] ChildThreadImpl::EnsureConnected()",
            "[962:962:1219/000013.900000:ERROR:network_service_instance_impl.cc(600)] Network service crashed, restarting service.",
            "[962:962:1219/000020.000000:ERROR:network_service_instance_impl.cc(600)] Network service crashed, restarting service.",
            "[1218/000021.565714:WARNING:crash_reporting.cc(271)] Failed to set crash key: UserID with value: 0",
            "[1072:1072:1219/000050.655693:WARNING:chrome_main_delegate.cc(748)] This is Chrome version 126.0.6478.183 (not a warning)",
            "[1072:1072:1219/000156.000000:ERROR:gpu_process_host.cc(1002)] GPU process exited unexpectedly: exit_code=512",
        ])
        self.assertEqual(h.cef_helper_starts(log), [
            {"pid": 641, "child_gave_up_s": []},
            {"pid": 962, "child_gave_up_s": [20.4], "network_service_crashed_s": 23.9},
            {"pid": 1072, "child_gave_up_s": [], "gpu_exited_s": 65.3},
        ])
        self.assertEqual(h.cef_helper_starts("no such lines\n"), [])

    def test_boot_argv(self):
        argv = ["qemu", "-accel", "tcg,thread=multi,tb-size=1024", "-cpu", "max,sve=off",
                "-smp", "cpus=4,sockets=1,cores=4,threads=1", "-m", "4096M",
                "-device", "virtio-gpu-pci,id=gpu0,xres=1280,yres=720", "-append", "quiet kpti=0"]
        self.assertEqual(h.boot_argv(argv, h.Boot("same")), argv)
        out = h.boot_argv(argv, h.Boot("small", words=("quiet", "audit=0"), cpu_extra="x-a=on",
                                       memory=1024, cpus=2, tb_mb=128, screen=(960, 540)))
        self.assertEqual(out, ["qemu", "-accel", "tcg,thread=multi,tb-size=128", "-cpu", "max,sve=off,x-a=on",
                               "-smp", "cpus=2,sockets=1,cores=2,threads=1", "-m", "1024M",
                               "-device", "virtio-gpu-pci,id=gpu0,xres=960,yres=540", "-append", "quiet kpti=0 audit=0"])
        self.assertEqual(argv[-1], "quiet kpti=0")
        self.assertEqual(h.boot_argv(argv, h.Boot("slow", cpus=2, host_cpus=1))[:5],
                         ["taskset", "-c", "0-0", "qemu", "-accel"])
        self.assertEqual(h.boot_argv(argv, h.Boot("two", host_cpus=2))[:3], ["taskset", "-c", "0-1"])
        # On a machine that is slow already the row runs as it is.
        self.assertEqual(h.boot_argv(argv, h.Boot("two", host_cpus=2)._replace(host_cpus=0)), argv)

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
        launches = lambda journal: h.steam_start_marks(journal)["webhelper_launches"]
        self.assertEqual(launches(one), [3.3])
        self.assertEqual(launches(one + two), [5.1, 15.4])
        self.assertEqual(launches(two + one), [3.3])
        self.assertEqual(launches(""), [])
        # A launch line before any start line belongs to a start that is
        # not in this part of the journal.
        self.assertEqual(launches(one.splitlines()[1]), [])

    def test_start_marks_of_the_newest_start(self):
        # Run 47726352704: the launcher's own time before Steam's first
        # line, and the minidump Steam uploads for its web helper's assert.
        old = ("[ 1137.843707] ideck ideck-steam-launch[1424]: [2026-12-07 01:26:23] Startup - updater built Nov 13\n"
               "[ 1151.237100] ideck assert_20261207012635_5.dmp[1584]: Uploading dump (out-of-process)\n")
        new = ("[ 1211.810000] ideck systemd[1]: Started ideck-steam.service - Steam (native ARM64 client) for iDeck.\n"
               "[ 1213.948569] ideck ideck-steam-launch[1659]: [2026-12-07 01:27:39] Startup - updater built Nov 13\n"
               "[ 1217.754303] ideck ideck-steam-launch[1706]: setting LIBGL_KOPPER_DISABLE=true for steamwebhelper"
               " to get store working properly\n"
               "[ 1222.886359] ideck assert_20261207012747_5.dmp[1816]: Uploading dump (out-of-process)\n"
               "[ 1223.875413] ideck assert_20261207012747_5.dmp[1816]: Finished uploading minidump"
               " (out-of-process): success = yes\n")
        self.assertEqual(h.steam_start_marks(old + new),
                         {"launcher_s": 2.14, "webhelper_launches": [3.8], "dump_uploads": [8.9]})
        # Without systemd's line the launcher's time is not known.
        self.assertEqual(h.steam_start_marks(new.split("\n", 1)[1]),
                         {"launcher_s": None, "webhelper_launches": [3.8], "dump_uploads": [8.9]})
        self.assertEqual(h.steam_start_marks(old),
                         {"launcher_s": None, "webhelper_launches": [], "dump_uploads": [13.4]})
        self.assertEqual(h.steam_start_marks(""),
                         {"launcher_s": None, "webhelper_launches": [], "dump_uploads": []})

    def test_steams_own_start_times(self):
        # Lines of run 47726352704 (logs/webhelper.txt, logs/steamui_html.txt).
        helper = (
            "[2026-12-07 01:27:44] Startup - webhelper launched pid: 1706 commandline: steamwebhelper -lang=en_US\n"
            "[2026-12-07 01:27:44] Starting message loop\n"
            "[2026-12-07 01:27:50] CreateBrowser 701263639 type:12 flags:16777216  (-2147483648, -2147483648) 0x0 \n"
            "[2026-12-07 01:27:50] UB-65536: STARTUP BrowserCreated t=6.659 +0.0ms from create\n"
            "[2026-12-07 01:27:51] SP Shared JS Context: STARTUP FirstPaint t=7.534 +874.5ms from create\n"
            "[2026-12-07 01:27:53] SP Shared JS Context-'SharedJSCo': STARTUP LoadEnd t=9.010 +2351.0ms from create\n"
            "[2026-12-07 01:28:01] SP DesktopLoginWindow_uid0: STARTUP BrowserCreated t=18.981 +0.0ms from create\n"
            "[2026-12-07 01:28:03] SP DesktopLoginWindow_uid0: STARTUP LoadEnd t=19.104 +123.2ms from create\n")
        stopped_early = (
            "[2026-12-07 01:15:13] Startup - webhelper launched pid: 643 commandline: steamwebhelper -lang=en_US\n"
            "[2026-12-07 01:15:24] UB-65536: STARTUP BrowserCreated t=11.640 +0.0ms from create\n"
            "[2026-12-07 01:15:25] Shutdown\n")
        html = ("[2026-12-07 01:15:10] STARTUP SteamUI browser requested at +13816ms\n"
                "[2026-12-07 01:27:40] Started webhelper process 1706\n"
                "[2026-12-07 01:27:40] STARTUP SteamUI browser requested at +9245ms\n")
        self.assertEqual(h.steam_log_starts(stopped_early + helper, html), {
            "browser_requested_s": [13.8, 9.2],
            "helpers": [{"created": 11.6, "shared_loaded": None, "login_created": None},
                        {"created": 6.7, "shared_loaded": 9.0, "login_created": 19.0}]})
        self.assertEqual(h.steam_log_starts("", ""), {"browser_requested_s": [], "helpers": []})

    def test_option_words_of_a_binary(self):
        binary = (b"\x7fELF\x00-cef-disable-breakpad\x00-silent\x00--two-dashes\x00text with -inline\x00"
                  b"-UPPER\x00-x\x00-no_cef-sandbox\x00%s -tail")
        self.assertEqual(h.option_words(binary), {"-cef-disable-breakpad", "-silent", "-no_cef-sandbox"})
        self.assertEqual(h.option_words(b""), set())

    def test_messages_about_the_web_helper(self):
        binary = (b"\x00Started webhelper process %d\x00short\x00unrelated text of some length\x00"
                  b"\x01RetryCreateBrowser: %s\x00Web Helper\x00")
        self.assertEqual(h.helper_messages(binary),
                         {"Started webhelper process %d", "RetryCreateBrowser: %s", "Web Helper"})
        self.assertEqual(h.helper_messages(b""), set())

    def test_steam_steps_that_fail_a_boot_test(self):
        # Run 47746336937: three starts without a window, reported as passed.
        steps = [{"step": "provision", "ok": False}, {"step": "steam-ab-light-base", "ok": True},
                 {"step": "steam-ab-light-perf", "ok": False}, {"step": "steam-ab-zink", "ok": False},
                 {"step": "steam-shm", "ok": False}, {"step": "steam-webhelpers-zink", "ok": False}]
        self.assertEqual(h.failed_steam_steps(steps), ["steam-ab-light-perf", "steam-ab-zink", "steam-shm"])
        self.assertEqual(h.failed_steam_steps([{"step": "provision", "ok": False},
                                               {"step": "steam-shm", "ok": True}]), [])
        # The iPad, build 52 with runtime 0.1.20: Steam's settings were not
        # written on a new system disk.
        self.assertEqual(h.failed_steam_steps([{"step": "steam-configure-at-ready", "ok": False}]),
                         ["steam-configure-at-ready"])
        self.assertEqual(h.failed_steam_steps([{"step": "steam-configure-at-ready", "ok": True}]), [])


class SteamWindow(unittest.TestCase):
    @staticmethod
    def screen(width: int, height: int, box: tuple, colour: tuple) -> bytes:
        x0, y0, x1, y1 = box
        rows = []
        for y in range(height):
            row = bytearray(b"\x1a\x1b\x1e" * width)
            if y0 <= y < y1:
                row[x0 * 3:x1 * 3] = bytes(colour) * (x1 - x0)
            rows.append(bytes(row))
        return b"P6\n%d %d\n255\n" % (width, height) + b"".join(rows)

    def test_sign_in_button(self):
        # 270 x 47 on the page, both ends of its gradient, two screen sizes.
        for colour in ((6, 191, 255), (45, 115, 255)):
            for size in ((1280, 720), (960, 540)):
                n = h.sign_in_button_pixels(self.screen(*size, (385, 425, 655, 472), colour))
                self.assertAlmostEqual(n, 270 * 47, delta=900)

    def test_other_screens(self):
        self.assertEqual(h.sign_in_button_pixels(self.screen(1280, 720, (0, 0, 0, 0), (0, 0, 0))), 0)
        # As many pixels as the ring on the splash, and a white QR code.
        self.assertLess(h.sign_in_button_pixels(self.screen(1280, 720, (600, 260, 640, 280), (26, 159, 255))), 1500)
        self.assertEqual(h.sign_in_button_pixels(self.screen(1280, 720, (749, 264, 949, 464), (255, 255, 255))), 0)
        self.assertEqual(h.sign_in_button_pixels(b""), 0)


class QemuMemory(unittest.TestCase):
    def test_smaps(self):
        smaps = """\
aaaa00000000-aaaa01000000 r-xp 00000000 08:01 4242 /usr/bin/qemu-system-aarch64
Rss:                8192 kB
Pss:                8192 kB
aaab00000000-aaab04000000 rw-p 00000000 00:00 0 [heap]
Rss:               40960 kB
ffff00000000-ffff40000000 rw-p 00000000 00:00 0
Rss:              921600 kB
ffff50000000-ffff57ff0000 rwxp 00000000 00:00 0
Rss:              102400 kB
ffff57ff0000-ffff58000000 ---p 00000000 00:00 0
Rss:                   0 kB
"""
        self.assertEqual(h.qemu_memory(smaps, 1024, 128),
                         {"guest_ram": 900.0, "tcg_cache": 100.0, "files": 8.0, "data": 40.0,
                          "tcg_cache_size": 128, "guest_ram_size": 1024})


class HostCpu(unittest.TestCase):
    def test_arm_and_x86(self):
        arm = "".join(f"processor\t: {n}\nBogoMIPS\t: 50.00\nCPU implementer\t: 0x41\n"
                      f"CPU architecture: 8\nCPU part\t: 0xd49\n\n" for n in range(4))
        self.assertEqual(h.host_cpu(arm), {"cpus": 4, "cpu": "0x41/0xd49"})
        x86 = "".join(f"processor\t: {n}\nmodel name\t: AMD EPYC 7763 64-Core Processor\n\n" for n in range(2))
        self.assertEqual(h.host_cpu(x86), {"cpus": 2, "cpu": "AMD EPYC 7763 64-Core Processor"})
        self.assertEqual(h.host_cpu("")["cpu"], "")


if __name__ == "__main__":
    unittest.main()
