#include "steam_bench.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>

#include "steam_ui.hpp"
#include "sysinfo.hpp"

#if defined(__linux__)
#include <dirent.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "process.hpp"
#endif

using ideck::Json;

namespace agent {

namespace {

// A name Steam gives its own windows: "SP Desktop_uid0". Anything else (a
// page's title, a browser's number) is not kept.
bool own_window_name(const std::string& name) {
    if (name.size() < 4 || name.size() > 48 || name.compare(0, 3, "SP ") != 0) return false;
    for (char c : name) {
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' ||
                        c == ' ';
        if (!ok) return false;
    }
    return true;
}

int64_t steady_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

}  // namespace

std::vector<StartupMark> parse_startup_marks(const std::string& text) {
    static const char* kMarks[] = {"BrowserCreated", "FirstPaint", "LoadStart", "LoadEnd"};
    std::vector<StartupMark> out;
    size_t pos = 0;
    while (pos < text.size()) {
        size_t end = text.find('\n', pos);
        if (end == std::string::npos) end = text.size();
        const std::string line = text.substr(pos, end - pos);
        pos = end + 1;
        // "[2026-12-18 17:40:45] SP DesktopLoginWindow_uid0: STARTUP LoadEnd t=27.569 +586.3ms from create"
        const size_t stamp = line.find("] ");
        const size_t tag = line.find(": STARTUP ");
        if (stamp == std::string::npos || tag == std::string::npos || stamp + 2 > tag) continue;
        std::string name = line.substr(stamp + 2, tag - stamp - 2);
        const size_t suffix = name.find("-'");
        if (suffix != std::string::npos) name.erase(suffix);
        if (!own_window_name(name)) continue;
        const std::string rest = line.substr(tag + 10);
        const std::string word = rest.substr(0, rest.find(' '));
        bool known = false;
        for (const char* m : kMarks) known = known || word == m;
        const size_t t = rest.find(" t=");
        if (!known || t == std::string::npos) continue;
        out.push_back({name, word, std::strtod(rest.c_str() + t + 3, nullptr)});
    }
    return out;
}

bool is_shared_context(const std::string& window) { return window == "SP Shared JS Context"; }

int64_t browser_requested_ms(const std::string& text) {
    static const char kTag[] = "STARTUP SteamUI browser requested at +";
    const size_t at = text.rfind(kTag);
    if (at == std::string::npos) return -1;
    const char* from = text.c_str() + at + sizeof(kTag) - 1;
    char* end = nullptr;
    const long long ms = std::strtoll(from, &end, 10);
    return end != from && std::strncmp(end, "ms", 2) == 0 ? ms : -1;
}

int count_lines_with(const std::string& text, const std::string& needle) {
    int n = 0;
    size_t pos = 0;
    while (!needle.empty() && (pos = text.find(needle, pos)) != std::string::npos) {
        ++n;
        pos = text.find('\n', pos);
        if (pos == std::string::npos) break;
    }
    return n;
}

bool cpu_quiet(const std::vector<CpuSample>& samples, long ticks_per_s, int seconds, double cores) {
    if (seconds <= 0 || ticks_per_s <= 0) return false;
    uint64_t ticks = 0;
    int64_t ms = 0;
    for (size_t i = samples.size(); i > 0 && ms < seconds * 1000LL; --i) {
        ticks += samples[i - 1].ticks;
        ms += samples[i - 1].ms;
    }
    if (ms < seconds * 1000LL) return false;
    return static_cast<double>(ticks) / static_cast<double>(ticks_per_s) / (static_cast<double>(ms) / 1000) < cores;
}

bool steam_url_allowed(const std::string& url) {
    static const char* allowed[] = {"steam://rungameid/", "steam://open/", "steam://nav/", "steam://install/",
                                    "steam://store/", "steam://url/", "steam://validate/"};
    bool ok = false;
    for (const char* p : allowed) ok = ok || url.rfind(p, 0) == 0;
    for (char ch : url) ok = ok && ch > 0x20 && ch != '\'' && ch != '"' && ch != '`' && ch != '\\';
    return ok;
}

SteamBench::~SteamBench() {
    cancel();
    if (thread_.joinable()) thread_.join();
}

bool SteamBench::start(const Options& options, SteamUi* ui) {
    {
        std::lock_guard<std::mutex> l(m_);
        if (running_) return false;
    }
    // The thread of the run before has left its last locked section.
    if (thread_.joinable()) thread_.join();
    std::lock_guard<std::mutex> l(m_);
    running_ = true;
    cancel_ = false;
    state_ = "running";
    step_ = "starting";
    report_ = Json::object();
    began_ms_ = steady_ms();
    thread_ = std::thread([this, options, ui] { run(options, ui); });
    return true;
}

void SteamBench::cancel() {
    {
        std::lock_guard<std::mutex> l(m_);
        cancel_ = true;
    }
    cv_.notify_all();
}

Json SteamBench::status() {
    std::lock_guard<std::mutex> l(m_);
    Json st = Json::object();
    st.set("state", state_);
    st.set("step", step_);
    if (began_ms_) st.set("elapsed_s", ((running_ ? steady_ms() : ended_ms_) - began_ms_) / 1000);
    st.set("report", report_);
    return st;
}

bool SteamBench::wait_s(int seconds) {
    std::unique_lock<std::mutex> l(m_);
    cv_.wait_for(l, std::chrono::seconds(seconds), [&] { return cancel_; });
    return !cancel_;
}

void SteamBench::set_step(const std::string& step) {
    std::lock_guard<std::mutex> l(m_);
    step_ = step;
}

void SteamBench::publish(const Json& report) {
    std::lock_guard<std::mutex> l(m_);
    report_ = report;
}

#if defined(__linux__)

namespace {

constexpr const char* kUnit = "ideck-steam.service";
constexpr const char* kLogs = "/home/deck/.local/share/Steam/logs/";
// A start without a window after this long has failed (CI's slowest start
// that still came up took 443 s, with 1 vCPU).
constexpr double kWindowLimitS = 600;
// After its window, Steam gets this long to become quiet; a library that
// never does is reported as such.
constexpr double kSettleLimitS = 180;
constexpr double kActionLimitS = 120;
// A Steam found running gets this long to finish its own start first.
constexpr int64_t kFirstWaitMs = 300 * 1000;

double round1(double v) { return std::round(v * 10) / 10; }

double boot_s() {
    timespec ts{};
    clock_gettime(CLOCK_BOOTTIME, &ts);
    return static_cast<double>(ts.tv_sec) + static_cast<double>(ts.tv_nsec) / 1e9;
}

struct SteamProcs {
    std::map<int, uint64_t> ticks;     // CPU time of every process of Steam's
    std::map<int, uint64_t> browsers;  // the web helper's browser processes: when each started
    uint64_t rss_pages = 0;
    bool game = false;
};

SteamProcs scan_steam() {
    SteamProcs s;
    DIR* d = opendir("/proc");
    if (!d) return s;
    std::vector<HelperMain> mains;
    while (dirent* e = readdir(d)) {
        char* end = nullptr;
        const long pid = std::strtol(e->d_name, &end, 10);
        if (!end || *end || pid <= 0) continue;
        const std::string dir = "/proc/" + std::string(e->d_name);
        const std::string cmdline = read_text(dir + "/cmdline", 4096);
        if (cmdline.empty() || !is_steam_cmdline(cmdline)) continue;
        if (is_game_launch_cmdline(cmdline)) s.game = true;
        ProcStat st;
        if (!parse_proc_stat(read_text(dir + "/stat", 1024), st)) continue;
        s.ticks[static_cast<int>(pid)] = st.ticks;
        s.rss_pages += st.rss_pages;
        if (st.comm == "steamwebhelper" && chromium_process_type(cmdline) == "browser") {
            mains.push_back({static_cast<int>(pid), st.ppid, st.start_ticks});
        }
    }
    closedir(d);
    for (const HelperMain& h : launched_helpers(mains)) s.browsers[h.pid] = h.start_ticks;
    return s;
}

// The CPU time Steam's processes used between two looks. What a process
// used after the first look and before it ended is not in it.
uint64_t cpu_between(const SteamProcs& before, const SteamProcs& now) {
    uint64_t sum = 0;
    for (const auto& [pid, ticks] : now.ticks) {
        const auto it = before.ticks.find(pid);
        const uint64_t had = it == before.ticks.end() ? 0 : it->second;
        if (ticks > had) sum += ticks - had;
    }
    return sum;
}

// The whole lines a log has gained since the last look. A log that became
// shorter is a new file (Steam moves a long one aside): read from its start.
struct LogTail {
    std::string path;
    long offset = 0;

    void skip_to_end() {
        struct stat st{};
        offset = stat(path.c_str(), &st) == 0 ? static_cast<long>(st.st_size) : 0;
    }

    std::string more() {
        std::string out;
        std::FILE* f = std::fopen(path.c_str(), "rb");
        if (!f) return out;
        if (std::fseek(f, 0, SEEK_END) == 0) {
            const long size = std::ftell(f);
            if (size < offset) offset = 0;
            if (size > offset && std::fseek(f, offset, SEEK_SET) == 0) {
                out.resize(static_cast<size_t>(std::min<long>(size - offset, 1 << 20)));
                out.resize(std::fread(out.data(), 1, out.size(), f));
                const size_t line = out.rfind('\n');
                out.resize(line == std::string::npos ? 0 : line + 1);
                offset += static_cast<long>(out.size());
            }
        }
        std::fclose(f);
        return out;
    }
};

struct WindowTimes {
    std::string name;
    std::map<std::string, double> at;  // mark -> seconds after the start request
    double seen_s = -1;                // when the agent read its LoadEnd
};

Json seconds_or_null(double v) { return v < 0 ? Json() : Json(round1(v)); }

}  // namespace

void SteamBench::run(Options o, SteamUi* ui) {
    const long hz = sysconf(_SC_CLK_TCK);
    const double page_mb = static_cast<double>(sysconf(_SC_PAGESIZE)) / (1 << 20);
    Json report = Json::object();
    report.set("cpus", static_cast<long>(sysconf(_SC_NPROCESSORS_ONLN)));
    report.set("mem_total_mb", static_cast<long long>(read_meminfo().total_kb / 1024));
    report.set("uptime_s", round1(boot_s()));
    report.set("quiet_cores", kQuietCores);
    report.set("quiet_seconds", kQuietSeconds);
    publish(report);

    // Steam on the screen for the whole run: a minimised window is not
    // drawn, and a web helper in the background runs at nice 19.
    const std::string ui_before = ui ? ui->status()["state"].string_or("visible") : "visible";
    if (ui) ui->request("visible", 3000);

    // A Steam that is still starting finishes first: the app asks for a run
    // as soon as Linux is up, and Steam starts with Linux.
    if (!scan_steam().ticks.empty()) {
        set_step("waiting for the running Steam to be quiet");
        std::vector<CpuSample> samples;
        SteamProcs procs = scan_steam();
        const int64_t t0 = steady_ms();
        int64_t last = t0;
        while (wait_s(1) && last - t0 < kFirstWaitMs) {
            const int64_t now = steady_ms();
            SteamProcs cur = scan_steam();
            samples.push_back({cpu_between(procs, cur), now - last});
            last = now;
            procs = std::move(cur);
            if (cpu_quiet(samples, hz, kQuietSeconds, kQuietCores)) break;
        }
        report.set("waited_s", round1(static_cast<double>(last - t0) / 1000));
        publish(report);
    }

    std::string error;
    LogTail webhelper{std::string(kLogs) + "webhelper.txt"};
    LogTail html{std::string(kLogs) + "steamui_html.txt"};
    LogTail cef{std::string(kLogs) + "cef_log.txt"};  // Chromium's own log
    Json starts = Json::array();

    for (int i = 0; i < o.starts && error.empty(); ++i) {
        const std::string label = "start " + std::to_string(i + 1) + " of " + std::to_string(o.starts);
        Json s = Json::object();
        SteamProcs procs = scan_steam();
        if (procs.game) {
            error = "a game is running";
            break;
        }
        s.set("was_running", !procs.ticks.empty());
        if (!procs.ticks.empty()) {
            set_step(label + ": stopping Steam");
            const int64_t t = steady_ms();
            agent::run({"systemctl", "stop", kUnit}, 90000);
            for (int k = 0; k < 30 && !scan_steam().ticks.empty(); ++k) {
                if (!wait_s(1)) break;
            }
            s.set("stop_s", round1(static_cast<double>(steady_ms() - t) / 1000));
        }
        if (!wait_s(0)) break;

        if (i == 0 && o.cold_first) {
            sync();
            if (std::FILE* f = std::fopen("/proc/sys/vm/drop_caches", "w")) {
                std::fputs("3", f);
                std::fclose(f);
                s.set("cold", true);
            }
        }
        webhelper.skip_to_end();
        html.skip_to_end();
        cef.skip_to_end();
        const std::vector<CpuTimes> cpu0 = read_cpu_times();
        agent::run({"systemctl", "reset-failed", kUnit}, 5000);
        const int64_t t0 = steady_ms();
        const double boot0 = boot_s();
        const RunResult begun = agent::run({"systemctl", "--no-block", "start", kUnit}, 15000);
        if (begun.exit_code != 0) {
            error = "systemctl start failed: " + begun.output.substr(0, 300);
            break;
        }
        set_step(label + ": waiting for Steam's window");

        procs = SteamProcs();  // every process of this Steam is new
        std::vector<CpuSample> samples;
        std::map<int, double> launches;  // browser process -> seconds after the request
        std::vector<WindowTimes> windows;
        std::string html_text;
        int gave_up = 0, network_crashes = 0;
        uint64_t steam_ticks = 0;
        double window_s = -1, settle_s = -1, at = 0;
        int64_t last = t0;
        while (wait_s(1)) {
            const int64_t now = steady_ms();
            at = static_cast<double>(now - t0) / 1000;
            SteamProcs cur = scan_steam();
            const uint64_t used = cpu_between(procs, cur);
            steam_ticks += used;
            samples.push_back({used, now - last});
            last = now;
            double newest = -1;
            for (const auto& [pid, began] : cur.browsers) {
                const double launched = static_cast<double>(began) / static_cast<double>(hz) - boot0;
                if (!launches.count(pid)) launches[pid] = launched;
                newest = std::max(newest, launched);
            }
            procs = std::move(cur);
            for (const StartupMark& m : parse_startup_marks(webhelper.more())) {
                auto w = std::find_if(windows.begin(), windows.end(),
                                      [&](const WindowTimes& x) { return x.name == m.window; });
                if (w == windows.end()) {
                    if (windows.size() >= 12) continue;
                    w = windows.insert(windows.end(), WindowTimes{m.window, {}, -1});
                }
                // Steam's clock counts from the web helper's start: the
                // newest one's, if Steam launched it again.
                w->at[m.mark] = newest >= 0 ? newest + m.t : at;
                if (m.mark == "LoadEnd") {
                    w->seen_s = at;
                    if (window_s < 0 && !is_shared_context(m.window)) {
                        window_s = w->at[m.mark];
                        set_step(label + ": waiting for Steam to be quiet");
                    }
                }
            }
            html_text += html.more();
            const std::string cef_text = cef.more();
            gave_up += count_lines_with(cef_text, "ChildThreadImpl::EnsureConnected");
            network_crashes += count_lines_with(cef_text, "Network service crashed");
            if (window_s >= 0 && cpu_quiet(samples, hz, kQuietSeconds, kQuietCores)) {
                settle_s = at;
                break;
            }
            if (window_s < 0 ? at > kWindowLimitS : at > window_s + kSettleLimitS) break;
        }
        const std::vector<CpuTimes> cpu1 = read_cpu_times();

        Json launch_times = Json::array();
        std::vector<double> sorted;
        for (const auto& [pid, launched] : launches) sorted.push_back(launched);
        std::sort(sorted.begin(), sorted.end());
        for (double v : sorted) launch_times.push(round1(v));
        s.set("helper_launches", static_cast<int>(sorted.size()));
        s.set("helper_launch_s", std::move(launch_times));
        s.set("helper_restarts_logged", count_lines_with(html_text, "Restart webhelper process"));
        // A child process of the helper that ended itself because the helper
        // had not connected to it in Chromium's 15 s; what precedes a second
        // launch in CI (tools/ideck_host.py, cef_helper_starts).
        s.set("child_gave_up", gave_up);
        s.set("network_service_crashes", network_crashes);
        const int64_t requested = browser_requested_ms(html_text);
        s.set("browser_requested_ms", requested < 0 ? Json() : Json(static_cast<long long>(requested)));
        Json ws = Json::array();
        for (const WindowTimes& w : windows) {
            Json j = Json::object();
            j.set("name", w.name);
            for (const auto& [mark, when] : w.at) j.set(mark, round1(when));
            if (w.seen_s >= 0) j.set("load_end_seen_s", round1(w.seen_s));
            ws.push(std::move(j));
        }
        s.set("windows", std::move(ws));
        // window_s: LoadEnd of the first window that is not the shared
        // context. settle_s: when Steam's processes had averaged under
        // quiet_cores for quiet_seconds. Both from the start request.
        s.set("window_s", seconds_or_null(window_s));
        s.set("settle_s", seconds_or_null(settle_s));
        s.set("measured_s", round1(at));
        s.set("steam_cpu_s", round1(static_cast<double>(steam_ticks) / static_cast<double>(hz)));
        if (!cpu0.empty() && !cpu1.empty()) {
            // Summed over the CPUs: 2 CPUs busy for 10 s are 20.
            s.set("guest_busy_s", round1(static_cast<double>(cpu1[0].busy - cpu0[0].busy) / static_cast<double>(hz)));
            s.set("guest_iowait_s",
                  round1(static_cast<double>(cpu1[0].iowait - cpu0[0].iowait) / static_cast<double>(hz)));
        }
        if (ui) s.set("ui", ui->status());
        starts.push(std::move(s));
        report.set("starts", starts);
        publish(report);
        if (window_s < 0 && wait_s(0)) {
            error = "Steam's window did not come in " + std::to_string(static_cast<int>(at)) + " s";
        }
    }

    if (error.empty() && wait_s(0) && !o.actions.empty()) {
        Json actions = Json::array();
        for (const std::string& url : o.actions) {
            set_step("opening " + url);
            Json a = Json::object();
            a.set("url", url);
            SteamProcs procs = scan_steam();
            const int64_t t0 = steady_ms();
            a.set("accepted", agent::run({"/usr/lib/ideck/ideck-steam-url", url}, 30000).exit_code == 0);
            std::vector<CpuSample> samples;
            uint64_t ticks = 0;
            double settle_s = -1, at = 0;
            int64_t last = t0;
            while (wait_s(1)) {
                const int64_t now = steady_ms();
                at = static_cast<double>(now - t0) / 1000;
                SteamProcs cur = scan_steam();
                const uint64_t used = cpu_between(procs, cur);
                ticks += used;
                samples.push_back({used, now - last});
                last = now;
                procs = std::move(cur);
                if (cpu_quiet(samples, hz, kQuietSeconds, kQuietCores)) {
                    settle_s = at;
                    break;
                }
                if (at > kActionLimitS) break;
            }
            // An URL that changes nothing still takes quiet_seconds and
            // what an idle Steam uses in them ("idle" below).
            a.set("settle_s", seconds_or_null(settle_s));
            a.set("measured_s", round1(at));
            a.set("steam_cpu_s", round1(static_cast<double>(ticks) / static_cast<double>(hz)));
            actions.push(std::move(a));
            report.set("actions", actions);
            publish(report);
            if (!wait_s(0)) break;
        }
    }

    if (error.empty() && wait_s(0)) {
        set_step("idle Steam for " + std::to_string(o.idle_s) + " s");
        const SteamProcs a = scan_steam();
        const std::vector<CpuTimes> cpu0 = read_cpu_times();
        const int64_t t0 = steady_ms();
        if (wait_s(o.idle_s)) {
            const SteamProcs b = scan_steam();
            const std::vector<double> busy = cpu_usage(cpu0, read_cpu_times());
            const double dt = static_cast<double>(steady_ms() - t0) / 1000;
            const MemInfo mem = read_meminfo();
            Json idle = Json::object();
            idle.set("seconds", round1(dt));
            idle.set("steam_cores",
                     std::round(static_cast<double>(cpu_between(a, b)) / static_cast<double>(hz) / dt * 100) / 100);
            if (!busy.empty()) idle.set("guest_busy_percent", round1(busy[0]));
            idle.set("steam_processes", static_cast<int>(b.ticks.size()));
            idle.set("steam_rss_mb", round1(static_cast<double>(b.rss_pages) * page_mb));
            idle.set("mem_available_mb", static_cast<long long>(mem.available_kb / 1024));
            idle.set("swap_used_mb", static_cast<long long>((mem.swap_total_kb - mem.swap_free_kb) / 1024));
            report.set("idle", std::move(idle));
        }
    }

    // Steam is left running, whatever happened above.
    if (scan_steam().ticks.empty()) {
        agent::run({"systemctl", "reset-failed", kUnit}, 5000);
        agent::run({"systemctl", "--no-block", "start", kUnit}, 15000);
    }
    if (ui) ui->request(ui_before, 3000);

    std::lock_guard<std::mutex> l(m_);
    if (!error.empty()) report.set("error", error);
    report_ = std::move(report);
    state_ = !error.empty() ? "failed" : (cancel_ ? "cancelled" : "done");
    step_.clear();
    ended_ms_ = steady_ms();
    running_ = false;
}

#else

// Host builds (tests): no Steam to measure.
void SteamBench::run(Options, SteamUi*) {
    std::lock_guard<std::mutex> l(m_);
    report_.set("error", "only on Linux");
    state_ = "failed";
    step_.clear();
    ended_ms_ = steady_ms();
    running_ = false;
}

#endif

}  // namespace agent
