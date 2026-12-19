// Host-runnable tests for the agent's pure parsing and mapping logic.
#include "../../core/tests/testing.hpp"
#include "gamepad.hpp"
#include "steam_bench.hpp"
#include "steam_ui.hpp"
#include "sysinfo.hpp"

#include <cstdio>
#include <filesystem>
#include <fstream>

using namespace agent;

TEST("agent: the end of a log file") {
    const std::string path = (std::filesystem::temp_directory_path() / "ideck-read-tail-test.txt").string();
    {
        std::ofstream f(path, std::ios::binary);
        f << "first line\nsecond line\nthird\n";
    }
    CHECK_EQ(read_tail(path, 1000), std::string("first line\nsecond line\nthird\n"));
    // The last 10 bytes begin inside "second line": whole lines only.
    CHECK_EQ(read_tail(path, 10), std::string("third\n"));
    CHECK_EQ(read_tail(path + ".missing", 10), std::string());
    std::remove(path.c_str());
}

TEST("agent: meminfo parsing") {
    MemInfo m = parse_meminfo(
        "MemTotal:        4018412 kB\nMemFree:          112000 kB\nMemAvailable:    2900000 kB\n"
        "Buffers:            1000 kB\nCached:          1500000 kB\nSwapTotal:             0 kB\n"
        "SwapFree:              0 kB\n");
    CHECK_EQ(m.total_kb, 4018412u);
    CHECK_EQ(m.available_kb, 2900000u);
    CHECK_EQ(m.cached_kb, 1500000u);
}

TEST("agent: counters of proc files") {
    // smaps_rollup: its first line is an address range, not a counter.
    auto m = parse_counters(
        "aaaad0000000-ffffe0000000 ---p 00000000 00:00 0                          [rollup]\n"
        "Rss:              466000 kB\nPss:              301234 kB\nPss_Anon:         250000 kB\n"
        "SwapPss:            1200 kB\n");
    CHECK_EQ(m.size(), 4u);
    CHECK_EQ(m["Pss"], 301234u);
    CHECK_EQ(m["SwapPss"], 1200u);
    auto v = parse_counters("pswpin 12\npswpout 3456\nActive(anon):   77 kB\n\n");
    CHECK_EQ(v["pswpout"], 3456u);
    CHECK_EQ(v["Active(anon)"], 77u);
}

TEST("agent: os-release and cpu features") {
    ideck::Json os = parse_os_release(
        "PRETTY_NAME=\"Debian GNU/Linux 13 (trixie)\"\nNAME=\"Debian GNU/Linux\"\nVERSION_ID=\"13\"\n"
        "VERSION_CODENAME=trixie\nID=debian\n");
    CHECK_EQ(os["ID"].as_string(), std::string("debian"));
    CHECK_EQ(os["VERSION_ID"].as_string(), std::string("13"));
    CHECK_EQ(os["PRETTY_NAME"].as_string(), std::string("Debian GNU/Linux 13 (trixie)"));
    auto f = parse_cpu_features(
        "processor\t: 0\nBogoMIPS\t: 125.00\nFeatures\t: fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics "
        "fphp asimdhp cpuid asimdrdm lrcpc dcpop asimddp\nCPU implementer\t: 0x41\n");
    CHECK_EQ(f.size(), 16u);
    CHECK_EQ(f[8], std::string("atomics"));
}

TEST("agent: kernel log line lookup") {
    std::string klog =
        "<6>[    0.000000] Booting Linux on physical CPU 0x0000000000 [0x414fd0c1]\n"
        "<6>[    0.000000] CPU features: kernel page table isolation forced ON by KASLR\n"
        "<6>[    0.012000] smp: Bringing up secondary CPUs ...\n";
    CHECK_EQ(find_log_line(klog, "kernel page table isolation"),
             std::string("CPU features: kernel page table isolation forced ON by KASLR"));
    CHECK_EQ(find_log_line("[    0.1] last line without newline", "last line"),
             std::string("last line without newline"));
    CHECK(find_log_line(klog, "not there").empty());
    CHECK_EQ(trimmed("root=/dev/vda kpti=0\n"), std::string("root=/dev/vda kpti=0"));

    // What the boot parameters did, in a fixed order; absent lines left out.
    CHECK(kernel_boot_notes(klog).empty());
    auto notes = kernel_boot_notes(
        "<6>[    0.000000] AppArmor: AppArmor disabled by boot time parameter\n"
        "<6>[    0.000000] mem auto-init: stack:all(zero), heap alloc:off, heap free:off\n"
        "<6>[    0.010000] audit: disabled (until reboot)\n"
        "<6>[    0.020000] cgroup: Disabling memory control group subsystem\n"
        "<5>[    4.000000] audit: type=1400 audit(1.0:2): later line\n");
    CHECK_EQ(notes.size(), 4u);
    CHECK_EQ(notes[0], std::string("mem auto-init: stack:all(zero), heap alloc:off, heap free:off"));
    CHECK_EQ(notes[1], std::string("audit: disabled (until reboot)"));
    CHECK_EQ(notes[2], std::string("AppArmor: AppArmor disabled by boot time parameter"));
    CHECK_EQ(notes[3], std::string("cgroup: Disabling memory control group subsystem"));
}

TEST("agent: cpu usage between samples") {
    std::vector<CpuTimes> a = {{100, 1000}, {50, 500}};
    std::vector<CpuTimes> b = {{150, 1100}, {50, 600}};
    auto u = cpu_usage(a, b);
    CHECK_EQ(u.size(), 2u);
    CHECK_EQ(u[0], 50.0);
    CHECK_EQ(u[1], 0.0);
}

TEST("agent: /proc/<pid>/stat and status parsing") {
    ProcStat st;
    // A command name with spaces and parentheses (fields after it as in Linux 6.12).
    CHECK(parse_proc_stat(
        "1234 (Web Content (x)) S 1 1234 1234 0 -1 4194560 5000 0 12 0 750 250 0 0 20 5 31 0 900 "
        "123456789 2048 18446744073709551615 1 1 0 0 0 0 0 4096 0 0 0 0 17 2 0 0 0 0 0",
        st));
    CHECK_EQ(st.comm, std::string("Web Content (x)"));
    CHECK_EQ(st.ppid, 1);
    CHECK_EQ(st.ticks, 1000u);
    CHECK_EQ(st.sys_ticks, 250u);
    CHECK_EQ(st.nice, 5);
    CHECK_EQ(st.threads, 31);
    CHECK_EQ(st.rss_pages, 2048u);
    CHECK_EQ(st.start_ticks, 900u);
    CHECK(!parse_proc_stat("1234 (truncated) S 1 2", st));
    CHECK(!parse_proc_stat("garbage", st));

    // /proc/diskstats: whole virtio disks only.
    auto disks = parse_diskstats(
        " 254       0 vda 5123 811 402938 3712 950 1204 51234 880 0 2912 4592 0 0 0 0 0 0\n"
        " 254      16 vdb 80 0 6200 41 12 3 240 9 0 60 50 0 0 0 0 0 0\n"
        " 254      17 vdb1 70 0 6000 40 12 3 240 9 0 60 50\n"
        " 253       0 zram0 300 0 2400 2 100 0 800 1 0 4 3\n"
        "   7       0 loop0 0 0 0 0 0 0 0 0 0 0 0\n"
        "short line\n");
    CHECK_EQ(disks.size(), 2u);
    CHECK_EQ(disks[0].name, std::string("vda"));
    CHECK_EQ(disks[0].reads, 5123u);
    CHECK_EQ(disks[0].read_sectors, 402938u);
    CHECK_EQ(disks[0].read_ms, 3712u);
    CHECK_EQ(disks[0].writes, 950u);
    CHECK_EQ(disks[0].written_sectors, 51234u);
    CHECK_EQ(disks[0].write_ms, 880u);
    CHECK_EQ(disks[1].name, std::string("vdb"));
    CHECK(parse_diskstats("").empty());

    std::string status = "Name:\tsteamwebhelper\nCpus_allowed:\t0c\nCpus_allowed_list:\t2-3\nThreads:\t40\n";
    CHECK_EQ(status_value(status, "Cpus_allowed_list"), std::string("2-3"));
    CHECK_EQ(status_value(status, "Cpus_allowed"), std::string("0c"));
    CHECK_EQ(status_value(status, "Name"), std::string("steamwebhelper"));
    CHECK(status_value(status, "Missing").empty());
}

TEST("agent: Steam UI helpers") {
    auto ids = parse_window_ids("12582913\n12582919\n\nnot-an-id\n 4194305 \n");
    CHECK_EQ(ids.size(), 3u);
    CHECK_EQ(ids[0], std::string("12582913"));
    CHECK_EQ(ids[2], std::string("4194305"));
    CHECK(parse_window_ids("").empty());

    using namespace std::string_literals;
    CHECK(is_game_launch_cmdline("/home/deck/.local/share/Steam/steamrtarm64/reaper\0SteamLaunch\0AppId=1794680\0--\0game\0"s));
    CHECK(!is_game_launch_cmdline("/usr/bin/pgrep\0-f\0SteamLaunch AppId=\0"s));  // the pattern as one argument
    CHECK(!is_game_launch_cmdline("reaper\0SteamLaunch\0AppId=\0"s));             // no app id
    CHECK(!is_game_launch_cmdline("steamwebhelper\0--type=renderer\0"s));

    // "Steam is running" for the app: argv[0] alone decides.
    CHECK(is_steam_cmdline("/home/deck/.local/share/Steam/steamrtarm64/steam\0-srt-logger-opened\0"s));
    CHECK(is_steam_cmdline("/home/deck/.local/share/Steam/steamrtarm64/steamwebhelper\0--type=renderer\0"s));
    CHECK(!is_steam_cmdline("/usr/bin/python3\0/usr/lib/ideck/steam-path\0"s));
    CHECK(!is_steam_cmdline("/usr/lib/systemd/systemd\0--user\0"s));
    CHECK(!is_steam_cmdline(""s));

    CHECK_EQ(webhelper_nice_for("visible", false), 0);
    CHECK_EQ(webhelper_nice_for("visible", true), 19);
    CHECK_EQ(webhelper_nice_for("away", false), 19);
    CHECK_EQ(webhelper_nice_for("game", false), 19);
    // A helper Steam has just launched is not held back, whatever the
    // screen shows: Steam launches a slow one again.
    CHECK_EQ(webhelper_nice_for("away", false, 0.0), 0);
    CHECK_EQ(webhelper_nice_for("game", true, 119.0), 0);
    CHECK_EQ(webhelper_nice_for("away", false, 120.0), 19);
    CHECK_EQ(webhelper_nice_for("visible", false, 120.0), 0);
    // A CI run's own value for that time.
    CHECK_EQ(webhelper_nice_for("away", false, 5.0, -10), -10);
    CHECK_EQ(webhelper_nice_for("visible", false, 5.0, 19), 19);
    CHECK_EQ(webhelper_nice_for("visible", false, 300.0, 19), 0);
    // 1000 ticks of 1/100 s after boot, 25 s after boot.
    CHECK_EQ(process_age_s(1000, 100, 25.0), 15.0);
    CHECK_EQ(process_age_s(1000, 100, 9.0), 0.0);  // the clock read before the process started
    CHECK_EQ(process_age_s(1000, 0, 25.0), -1.0);
    // Steam (pid 500) launched helpers 600 and 900; 650 is a child 600 has
    // forked that still has 600's command line.
    const std::vector<HelperMain> launched = launched_helpers({{600, 500, 1000}, {650, 600, 1600}, {900, 500, 4000}});
    CHECK_EQ(launched.size(), 2u);
    CHECK_EQ(launched[0].pid, 600);
    CHECK_EQ(launched[1].pid, 900);
    CHECK_EQ(launched_helpers({}).size(), 0u);

    auto argv = xdotool_chain("windowminimize", {"1", "2"});
    CHECK_EQ(argv.size(), 7u);
    CHECK_EQ(argv[1], std::string("DISPLAY=:0"));
    CHECK_EQ(argv[3], std::string("windowminimize"));
    CHECK_EQ(argv[6], std::string("2"));

    CHECK_EQ(chromium_process_type("/home/deck/.local/share/Steam/steamrtarm64/steamwebhelper\0--type=gpu-process\0--no-sandbox\0"s),
             std::string("gpu-process"));
    CHECK_EQ(chromium_process_type("steamwebhelper\0-lang=en_US\0"s), std::string("browser"));
    // Only Chromium's switches are reported: Steam's own arguments hold the account's ID.
    CHECK_EQ(chromium_switches("steamwebhelper\0-lang=en_US\0-steamid=76561190000000000\0--disable-gpu\0--\0--js-flags=--jitless\0"s),
             std::string("--disable-gpu --js-flags=--jitless"));
    CHECK_EQ(chromium_switches("steamwebhelper\0--disable-gpu\0--no-sandbox\0"s, 13), std::string("--disable-gpu"));
    CHECK(valid_option_words("", 2));
    CHECK(valid_option_words("--in-process-gpu", 2));
    CHECK(valid_option_words("--js-flags=--no-maglev+--no-turbofan --disable-lcd-text", 2));
    CHECK(!valid_option_words("--a  --b", 2));  // an empty word
    CHECK(!valid_option_words("--a ", 2));
    CHECK(!valid_option_words("-single-dash", 2));
    CHECK(!valid_option_words("--", 2));
    CHECK(!valid_option_words("--x=$(reboot)", 2));  // nothing the shell expands
    CHECK(!valid_option_words("--x=\"quoted\"", 2));
    CHECK(!valid_option_words("--x=`id`", 2));
    CHECK(!valid_option_words("--x=a\0b"s, 2));
    CHECK(!valid_option_words(std::string(600, '-'), 2));
    // The Steam client's own options start with one dash.
    CHECK(valid_option_words("", 1));
    CHECK(valid_option_words("-cef-disable-hang-timeouts -cef-disable-breakpad", 1));
    CHECK(!valid_option_words("-", 1));
    CHECK(!valid_option_words("steam://open/console", 1));  // a word that is not an option
    CHECK(!valid_option_words("-a b", 1));
    CHECK(!valid_option_words("-a;reboot", 1));
    auto libs = graphics_libraries(
        "ffff8000-ffff9000 r-xp 00000000 fe:00 1 /usr/lib/aarch64-linux-gnu/libgallium-26.1.6-1~bpo13+1.so\n"
        "ffff9000-ffffa000 r-xp 00000000 fe:00 2 /usr/lib/aarch64-linux-gnu/libvulkan_virtio.so\n");
    CHECK_EQ(libs.size(), 2u);
    CHECK_EQ(libs[0], std::string("libvulkan_virtio"));
    CHECK(graphics_libraries("ffff0000-ffff1000 r-xp 0 fe:00 3 /usr/lib/libc.so.6\n").empty());

    // Steam's launch preferences on a new system disk: nothing has made the
    // state directory yet, and /home (with the copy's directory) is not
    // mounted when the app's first steam.configure arrives.
    namespace fs = std::filesystem;
    const fs::path tmp = fs::temp_directory_path() / "ideck-agent-steam-env";
    fs::remove_all(tmp);
    const std::string state = (tmp / "var" / "lib" / "ideck").string();
    const std::string home = (tmp / "home" / ".ideck").string();
    auto text = [](const std::string& path) {
        std::ifstream in(path, std::ios::binary);
        return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
    };
    fs::create_directories(tmp / "var");
    CHECK_EQ(save_steam_env("A=1\n", state, home), std::string());
    CHECK_EQ(text(state + "/steam.env"), std::string("A=1\n"));
    CHECK(!fs::exists(home));  // no copy on the system disk under the mount point
    // With /home mounted the copy follows every write, and nothing is left behind.
    fs::create_directories(home);
    CHECK_EQ(save_steam_env("A=2\n", state, home), std::string());
    CHECK_EQ(text(state + "/steam.env"), std::string("A=2\n"));
    CHECK_EQ(text(home + "/steam.env"), std::string("A=2\n"));
    CHECK(!fs::exists(state + "/steam.env.tmp"));
    CHECK(!fs::exists(home + "/steam.env.tmp"));
    // A state directory that cannot be made is the one error.
    { std::ofstream(tmp / "file") << "x"; }
    CHECK(!save_steam_env("A=3\n", (tmp / "file" / "ideck").string(), home).empty());
    CHECK_EQ(text(home + "/steam.env"), std::string("A=2\n"));
    fs::remove_all(tmp);

    // Without its thread (not started here) a request returns the last status.
    SteamUi ui;
    CHECK(ui.request("away", 10).is_object());
}

TEST("agent: Steam benchmark helpers") {
    // webhelper.txt of a restart in CI (run 50345420879): the shared context
    // first under its browser's number, then two windows of Steam's own.
    const std::string log =
        "[2026-12-18 17:40:28] UB-65536: STARTUP BrowserCreated t=6.679 +0.0ms from create\n"
        "[2026-12-18 17:40:28] UB-65536: SetName: SP Shared JS Context\n"
        "[2026-12-18 17:40:30] SP Shared JS Context: STARTUP ResourceHandler slow 9.5ms "
        "request:https://steamloopback.host/index.html?LOCAL_HOSTNAME=ideck\n"
        "[2026-12-18 17:40:30] SP Shared JS Context: STARTUP FirstPaint t=8.094 +1415.1ms from create\n"
        "[2026-12-18 17:40:32] SP Shared JS Context-'SharedJSCo': STARTUP LoadEnd t=10.493 +3813.9ms from create\n"
        "[2026-12-18 17:40:32] SP Shared JS Context-'SharedJSCo': STARTUP ResourceHandler calls=10 total=19.3ms\n"
        "[2026-12-18 17:40:45] SP DesktopLoginWindow_uid0: AfterCreated handle:131073 type:4: (0, 0) 700x440\n"
        "[2026-12-18 17:40:45] SP DesktopLoginWindow_uid0: STARTUP BrowserCreated t=26.983 +0.0ms from create\n"
        "[2026-12-18 17:40:49] SP DesktopLoginWindow_uid0: STARTUP LoadEnd t=27.569 +586.3ms from create\n"
        "[2026-12-18 17:40:50] Someone's page title: STARTUP LoadEnd t=30.0 +1.0ms from create\n"
        "[2026-12-18 17:40:50] SP https://example.com/a: STARTUP LoadEnd t=31.0 +1.0ms from create\n";
    const std::vector<StartupMark> marks = parse_startup_marks(log);
    CHECK_EQ(marks.size(), 4u);
    CHECK_EQ(marks[0].window, std::string("SP Shared JS Context"));
    CHECK_EQ(marks[0].mark, std::string("FirstPaint"));
    CHECK_EQ(marks[0].t, 8.094);
    CHECK_EQ(marks[1].window, std::string("SP Shared JS Context"));  // without the page's short name
    CHECK_EQ(marks[1].mark, std::string("LoadEnd"));
    CHECK_EQ(marks[2].window, std::string("SP DesktopLoginWindow_uid0"));
    CHECK_EQ(marks[2].mark, std::string("BrowserCreated"));
    CHECK_EQ(marks[3].mark, std::string("LoadEnd"));
    CHECK_EQ(marks[3].t, 27.569);
    CHECK(is_shared_context(marks[1].window));
    CHECK(!is_shared_context(marks[3].window));
    CHECK(parse_startup_marks("").empty());
    CHECK(parse_startup_marks("SP X: STARTUP LoadEnd t=1.0\n").empty());  // no time stamp before the name

    // steamui_html.txt: the newest request counts; Steam's restart of the helper.
    const std::string html =
        "[2026-12-18 17:44:05] STARTUP SteamUI browser requested at +9413ms\n"
        "[2026-12-18 17:47:39] Started webhelper process 886\n"
        "[2026-12-18 17:47:39] Restart webhelper process, counter 2\n"
        "[2026-12-18 17:47:39] Shutting down webhelper process 886\n"
        "[2026-12-18 17:47:39] STARTUP SteamUI browser requested at +32368ms\n";
    CHECK_EQ(browser_requested_ms(html), static_cast<int64_t>(32368));
    CHECK_EQ(browser_requested_ms("no such line\n"), static_cast<int64_t>(-1));
    CHECK_EQ(browser_requested_ms("STARTUP SteamUI browser requested at +soon"), static_cast<int64_t>(-1));
    CHECK_EQ(count_lines_with(html, "Restart webhelper process"), 1);
    CHECK_EQ(count_lines_with(html, "webhelper process"), 3);
    CHECK_EQ(count_lines_with(html, "x x"), 0);
    CHECK_EQ(count_lines_with("a a a", "a"), 1);  // lines, not occurrences

    // 100 ticks a second. Ten seconds at half a CPU are quiet under 0.6,
    // not under 0.5; nine seconds are too few to say.
    std::vector<CpuSample> samples(10, CpuSample{50, 1000});
    CHECK(cpu_quiet(samples, 100, 10, 0.6));
    CHECK(!cpu_quiet(samples, 100, 10, 0.5));
    samples.pop_back();
    CHECK(!cpu_quiet(samples, 100, 10, 0.6));
    // A busy start before the quiet seconds does not count against them.
    samples.assign(5, CpuSample{200, 1000});
    samples.insert(samples.end(), 10, CpuSample{20, 1000});
    CHECK(cpu_quiet(samples, 100, 10, 0.6));
    samples.push_back(CpuSample{900, 1000});
    CHECK(!cpu_quiet(samples, 100, 10, 0.6));
    // Steps of two seconds on a busy guest: 100 ticks in each are half a CPU.
    samples.assign(5, CpuSample{100, 2000});
    CHECK(cpu_quiet(samples, 100, 10, 0.6));
    samples.assign(5, CpuSample{130, 2000});
    CHECK(!cpu_quiet(samples, 100, 10, 0.6));
    CHECK(!cpu_quiet(samples, 0, 10, 0.6));

    CHECK(steam_url_allowed("steam://open/games"));
    CHECK(steam_url_allowed("steam://url/StoreFrontPage"));
    CHECK(!steam_url_allowed("steam://open/games; reboot"));
    CHECK(!steam_url_allowed("steam://run/70"));
    CHECK(!steam_url_allowed("https://example.com/"));
    CHECK(!steam_url_allowed("steam://open/'x'"));

    // Without a run its status is "idle"; a host build has no Steam to start.
    SteamBench bench;
    CHECK_EQ(bench.status()["state"].as_string(), std::string("idle"));
}

TEST("agent: fpcheck comparison with the hardware reference") {
    using ideck::Json;
    Json ref, same, other, none;
    CHECK(Json::parse(R"({"patterns": {"FADD_s": ["a1", "f1"], "FCMP": ["a2", "f2"]},
        "mix_values": "m", "mix_flags": "g", "cpu": "Neoverse-N2"})", ref));
    CHECK(Json::parse(R"({"patterns": {"FADD_s": ["a1", "f1"], "FCMP": ["a2", "f2"]},
        "mix_values": "m", "mix_flags": "g", "sigill": [], "runs": 10, "seconds": 1.5})", same));
    Json r = agent::fpcheck_compare(same, ref);
    CHECK(r["match"].as_bool());
    CHECK(r["flags_match"].as_bool());
    CHECK_EQ(r["patterns"].as_int(), 2);
    CHECK_EQ(r["reference_cpu"].as_string(), std::string("Neoverse-N2"));
    // A different value digest fails the match; a flag digest only flags_match.
    CHECK(Json::parse(R"({"patterns": {"FADD_s": ["XX", "f1"], "FCMP": ["a2", "YY"]},
        "mix_values": "m", "mix_flags": "g", "sigill": []})", other));
    r = agent::fpcheck_compare(other, ref);
    CHECK(!r["match"].as_bool());
    CHECK(!r["flags_match"].as_bool());
    CHECK_EQ(r["values_differ"].as_int(), 1);
    CHECK_EQ(r["values_differ_names"].at(0).as_string(), std::string("FADD_s"));
    CHECK_EQ(r["flags_differ_names"].at(0).as_string(), std::string("FCMP"));
    // A pattern that did not run, a SIGILL, or no reference: no match.
    CHECK(Json::parse(R"({"patterns": {"FADD_s": ["a1", "f1"]}, "mix_values": "m", "mix_flags": "g"})", other));
    CHECK(!agent::fpcheck_compare(other, ref)["match"].as_bool());
    CHECK(Json::parse(R"({"patterns": {"FADD_s": ["a1", "f1"], "FCMP": ["a2", "f2"]},
        "mix_values": "m", "mix_flags": "g", "sigill": ["FCMP"]})", other));
    CHECK(!agent::fpcheck_compare(other, ref)["match"].as_bool());
    r = agent::fpcheck_compare(same, none);
    CHECK(!r["match"].as_bool());
    CHECK(!r["reference"].as_bool());
}

#if defined(__linux__)
#include <linux/input.h>
TEST("agent: gamepad state maps to evdev events") {
    ideck::InputPacket a, b;
    b.buttons = ideck::kBtnA | ideck::kBtnDpadUp;
    b.ly = 32767;   // stick fully up on the host
    b.lt = 65535;
    auto ev = pad_events(a, b);
    bool saw_a = false, saw_up = false, saw_y = false, saw_lt = false;
    for (const auto& e : ev) {
        if (e.type == EV_KEY && e.code == BTN_SOUTH && e.value == 1) saw_a = true;
        if (e.type == EV_ABS && e.code == ABS_HAT0Y && e.value == -1) saw_up = true;
        if (e.type == EV_ABS && e.code == ABS_Y && e.value == -32767) saw_y = true;
        if (e.type == EV_ABS && e.code == ABS_Z && e.value == 255) saw_lt = true;
    }
    CHECK(saw_a);
    CHECK(saw_up);
    CHECK(saw_y);
    CHECK(saw_lt);
    CHECK(pad_events(b, b).empty());
}
#endif
