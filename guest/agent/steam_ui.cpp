#include "steam_ui.hpp"

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>

#include "sysinfo.hpp"

#if defined(__linux__)
#include <dirent.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

#include "process.hpp"
#endif

namespace agent {

using ideck::Json;

std::vector<std::string> parse_window_ids(const std::string& output) {
    std::vector<std::string> ids;
    size_t pos = 0;
    while (pos < output.size()) {
        size_t end = output.find('\n', pos);
        if (end == std::string::npos) end = output.size();
        std::string line = output.substr(pos, end - pos);
        size_t a = line.find_first_not_of(" \t\r");
        size_t b = line.find_last_not_of(" \t\r");
        line = a == std::string::npos ? std::string() : line.substr(a, b - a + 1);
        if (!line.empty() && line.find_first_not_of("0123456789") == std::string::npos) ids.push_back(line);
        pos = end + 1;
    }
    return ids;
}

bool is_game_launch_cmdline(const std::string& cmdline) {
    bool launch = false, appid = false;
    size_t pos = 0;
    while (pos < cmdline.size()) {
        size_t end = cmdline.find('\0', pos);
        if (end == std::string::npos) end = cmdline.size();
        std::string arg = cmdline.substr(pos, end - pos);
        if (arg == "SteamLaunch") launch = true;
        if (arg.rfind("AppId=", 0) == 0 && arg.size() > 6) appid = true;
        pos = end + 1;
    }
    return launch && appid;
}

bool is_steam_cmdline(const std::string& cmdline) {
    return cmdline.substr(0, cmdline.find('\0')).find("/steam") != std::string::npos;
}

int webhelper_nice_for(const std::string& state, bool game_running, double helper_age_s, int start_nice) {
    if (helper_age_s >= 0 && helper_age_s < kWebhelperStartSeconds) return start_nice;
    return state == "visible" && !game_running ? 0 : 19;
}

double process_age_s(uint64_t start_ticks, long ticks_per_s, double uptime_s) {
    if (ticks_per_s <= 0) return -1;
    const double age = uptime_s - static_cast<double>(start_ticks) / static_cast<double>(ticks_per_s);
    return age < 0 ? 0 : age;
}

std::vector<HelperMain> launched_helpers(const std::vector<HelperMain>& browser_like) {
    std::vector<HelperMain> out;
    for (const HelperMain& h : browser_like) {
        bool forked = false;
        for (const HelperMain& other : browser_like) forked = forked || other.pid == h.ppid;
        if (!forked) out.push_back(h);
    }
    return out;
}

std::vector<std::string> xdotool_chain(const std::string& command, const std::vector<std::string>& ids) {
    std::vector<std::string> argv = {"env", "DISPLAY=:0", "xdotool"};
    for (const auto& id : ids) {
        argv.push_back(command);
        argv.push_back(id);
    }
    return argv;
}

std::string chromium_process_type(const std::string& cmdline) {
    size_t pos = 0;
    while (pos < cmdline.size()) {
        size_t end = cmdline.find('\0', pos);
        if (end == std::string::npos) end = cmdline.size();
        std::string arg = cmdline.substr(pos, end - pos);
        if (arg.rfind("--type=", 0) == 0) return arg.substr(7);
        pos = end + 1;
    }
    return "browser";
}

std::string chromium_switches(const std::string& cmdline, size_t limit) {
    std::string out;
    size_t pos = 0;
    while (pos < cmdline.size()) {
        size_t end = cmdline.find('\0', pos);
        if (end == std::string::npos) end = cmdline.size();
        if (cmdline.compare(pos, 2, "--") == 0 && end - pos > 2) {
            if (!out.empty()) out += ' ';
            out.append(cmdline, pos, end - pos);
        }
        pos = end + 1;
    }
    if (out.size() > limit) out.resize(limit);
    return out;
}

bool valid_option_words(const std::string& args, size_t dashes) {
    if (args.size() > 512) return false;
    size_t word = 0;  // start of the current word
    for (size_t i = 0; i <= args.size(); ++i) {
        if (i == args.size() || args[i] == ' ') {
            if (i == args.size() && args.empty()) return true;
            if (i - word <= dashes || args.compare(word, dashes, std::string(dashes, '-')) != 0) return false;
            word = i + 1;
            continue;
        }
        const char c = args[i];
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')
                        || (c != '\0' && std::strchr("=,._/:+-", c) != nullptr);
        if (!ok) return false;
    }
    return true;
}

namespace {
// The whole text or the old file: written beside it and renamed.
bool replace_file(const std::string& path, const std::string& text) {
    const std::string tmp = path + ".tmp";
    std::FILE* f = std::fopen(tmp.c_str(), "wb");
    if (!f) return false;
    const bool written = std::fwrite(text.data(), 1, text.size(), f) == text.size();
    const bool closed = std::fclose(f) == 0;
    std::error_code ec;
    if (written && closed) std::filesystem::rename(tmp, path, ec);
    if (written && closed && !ec) return true;
    std::filesystem::remove(tmp, ec);
    return false;
}
}  // namespace

std::string save_steam_env(const std::string& env, const std::string& state_dir, const std::string& home_copy_dir) {
    std::error_code ec;
    std::filesystem::create_directories(state_dir, ec);
    const std::string path = state_dir + "/steam.env";
    if (!replace_file(path, env)) return "cannot write " + path;
    if (std::filesystem::is_directory(home_copy_dir, ec)) replace_file(home_copy_dir + "/steam.env", env);
    return "";
}

std::vector<std::string> graphics_libraries(const std::string& maps) {
    static const char* names[] = {"libvulkan_virtio", "libvulkan_lvp", "libvulkan_radeon", "libgallium",
                                  "libGLX_mesa",     "libEGL_mesa",   "libvulkan.so",     "libGLESv2",
                                  "libEGL.so",       "swiftshader",   "libvk_swiftshader"};
    std::vector<std::string> found;
    for (const char* n : names) {
        if (maps.find(n) != std::string::npos) found.push_back(n);
    }
    return found;
}

Json webhelper_report() {
    Json list = Json::array();
#if defined(__linux__)
    DIR* d = opendir("/proc");
    if (!d) return list;
    while (dirent* e = readdir(d)) {
        char* end = nullptr;
        long pid = std::strtol(e->d_name, &end, 10);
        if (!end || *end || pid <= 0) continue;
        const std::string dir = "/proc/" + std::string(e->d_name);
        if (trimmed(read_text(dir + "/comm", 64)) != "steamwebhelper") continue;
        Json p = Json::object();
        p.set("pid", static_cast<int>(pid));
        const std::string cmdline = read_text(dir + "/cmdline", 16384);
        const std::string type = chromium_process_type(cmdline);
        p.set("type", type);
        // What Steam (and steam-path/taskset) started Chromium with.
        if (type == "browser") p.set("switches", chromium_switches(cmdline));
        Json libs = Json::array();
        for (const auto& l : graphics_libraries(read_text(dir + "/maps", 4 << 20))) libs.push(l);
        p.set("graphics", std::move(libs));
        list.push(std::move(p));
    }
    closedir(d);
#endif
    return list;
}

SteamUi::~SteamUi() {
    {
        std::lock_guard<std::mutex> l(m_);
        quit_ = true;
    }
    cv_.notify_all();
    if (thread_.joinable()) thread_.join();
}

void SteamUi::start() {
#if defined(__linux__)
    thread_ = std::thread([this] { loop(); });
#endif
}

Json SteamUi::status() {
    std::lock_guard<std::mutex> l(m_);
    return status_;
}

Json SteamUi::request(const std::string& state, int wait_ms) {
    std::unique_lock<std::mutex> l(m_);
    want_ = state;
    cv_.notify_all();
    cv_.wait_for(l, std::chrono::milliseconds(wait_ms), [&] { return applied_ == state || quit_; });
    return status_;
}

#if defined(__linux__)

namespace {

// Visible top-level Steam windows (WM_CLASS steam or steamwebhelper; the
// session allows root on the X server for this).
std::vector<std::string> visible_windows() {
    RunResult r = run({"env", "DISPLAY=:0", "xdotool", "search", "--onlyvisible", "--class",
                       "^(steam|steamwebhelper)$"},
                      5000, 64 * 1024);
    return parse_window_ids(r.output);
}

struct ProcScan {
    std::vector<int> webhelpers;
    // Seconds since Steam launched the web helper's browser process, the
    // youngest of them; negative with none.
    double helper_age_s = -1;
    bool game = false;
    bool client = false;  // the Steam client itself
    bool steam = false;   // anything of Steam's (is_steam_cmdline)
};

// One walk through /proc for everything the agent wants to know about
// processes while idle. A kernel thread has no command line and is skipped
// after that one read; they are more than half of the entries.
ProcScan scan_processes() {
    ProcScan s;
    DIR* d = opendir("/proc");
    if (!d) return s;
    // A process's start in /proc/<pid>/stat counts from boot, time asleep
    // included, as CLOCK_BOOTTIME does.
    timespec up {};
    clock_gettime(CLOCK_BOOTTIME, &up);
    const double uptime_s = static_cast<double>(up.tv_sec) + static_cast<double>(up.tv_nsec) / 1e9;
    const long ticks_per_s = sysconf(_SC_CLK_TCK);
    std::vector<HelperMain> mains;
    while (dirent* e = readdir(d)) {
        char* end = nullptr;
        long pid = std::strtol(e->d_name, &end, 10);
        if (!end || *end || pid <= 0) continue;
        const std::string dir = "/proc/" + std::string(e->d_name);
        const std::string cmdline = read_text(dir + "/cmdline", 4096);
        if (cmdline.empty()) continue;
        std::string comm = trimmed(read_text(dir + "/comm", 64));
        if (comm == "steamwebhelper") {
            s.webhelpers.push_back(static_cast<int>(pid));
            ProcStat st;
            // One more read, for the browser process alone: the process
            // Steam launches, which starts the other helpers.
            if (chromium_process_type(cmdline) == "browser" && parse_proc_stat(read_text(dir + "/stat", 1024), st)) {
                mains.push_back({static_cast<int>(pid), st.ppid, st.start_ticks});
            }
        }
        if (comm == "steam") s.client = true;
        if (!s.steam && is_steam_cmdline(cmdline)) s.steam = true;
        if (!s.game && is_game_launch_cmdline(cmdline)) s.game = true;
    }
    closedir(d);
    for (const HelperMain& h : launched_helpers(mains)) {
        const double age = process_age_s(h.start_ticks, ticks_per_s, uptime_s);
        if (age >= 0 && (s.helper_age_s < 0 || age < s.helper_age_s)) s.helper_age_s = age;
    }
    return s;
}

// Nice is per thread on Linux: every task of every web helper. It is set
// without reading it first: one system call per thread, where reading
// /proc/<pid>/task/<tid>/stat took an open, two reads and a close.
void set_nice(const std::vector<int>& pids, int nice) {
    for (int pid : pids) {
        const std::string task_dir = "/proc/" + std::to_string(pid) + "/task";
        DIR* d = opendir(task_dir.c_str());
        if (!d) continue;
        while (dirent* e = readdir(d)) {
            char* end = nullptr;
            long tid = std::strtol(e->d_name, &end, 10);
            if (!end || *end || tid <= 0) continue;
            setpriority(PRIO_PROCESS, static_cast<id_t>(tid), nice);
        }
        closedir(d);
    }
}

}  // namespace

void SteamUi::minimize_visible() {
    std::vector<std::string> ids = visible_windows();
    if (ids.empty()) return;
    run(xdotool_chain("windowminimize", ids), 5000);
    for (const auto& id : ids) {
        bool known = false;
        for (const auto& m : minimized_) known = known || m == id;
        if (!known) minimized_.push_back(id);
    }
}

void SteamUi::restore() {
    bool restored = false;
    for (const auto& id : minimized_) {
        // One run per window: a window that closed meanwhile must not stop
        // the others (xdotool ends a chain at the first failing command).
        if (run({"env", "DISPLAY=:0", "xdotool", "windowactivate", id}, 5000).exit_code == 0) restored = true;
    }
    minimized_.clear();
    if (!restored && client_running_ && visible_windows().empty()) {
        spawn_detached({"/usr/lib/ideck/ideck-steam-url", "steam://open/main"});
    }
}

void SteamUi::transition(const std::string& state) {
    if (state == "visible") {
        restore();
    } else {
        minimize_visible();
    }
}

void SteamUi::periodic(const std::string& state, bool check_windows) {
    ProcScan s = scan_processes();
    game_ = s.game;
    client_running_ = s.client;
    steam_seen_ = s.steam;
    webhelpers_ = static_cast<int>(s.webhelpers.size());
    helper_age_s_ = s.helper_age_s;
    nice_ = webhelper_nice_for(state, game_, helper_age_s_, start_nice_.load());
    set_nice(s.webhelpers, nice_);
    if (state == "away" && check_windows) minimize_visible();
}

void SteamUi::loop() {
    // Starts as "visible" without a transition, like the old daemon: at boot
    // Steam may not have opened its window yet, and nothing is minimised.
    std::string applied = "visible";
    int tick = 0;
    for (;;) {
        std::string want;
        {
            std::unique_lock<std::mutex> l(m_);
            cv_.wait_for(l, std::chrono::seconds(1), [&] { return quit_ || want_ != applied; });
            if (quit_) return;
            want = want_;
        }
        bool changed = want != applied;
        if (changed) {
            periodic(want, false);  // game state and nice first, before windows move
            transition(want);
            applied = want;
            tick = 0;
        } else if (tick % 3 == 0) {
            periodic(want, tick % 6 == 0);
        }
        ++tick;
        Json st = Json::object();
        st.set("state", applied);
        st.set("game_running", game_);
        st.set("webhelper_nice", nice_);
        // Under kWebhelperStartSeconds the helper is starting; -1 with none.
        st.set("webhelper_age_s", static_cast<int>(helper_age_s_));
        st.set("webhelpers", webhelpers_);
        st.set("minimized", static_cast<int>(minimized_.size()));
        {
            std::lock_guard<std::mutex> l(m_);
            status_ = std::move(st);
            applied_ = applied;
        }
        cv_.notify_all();
    }
}

#else

// Host builds (tests): no X server or /proc to manage.
void SteamUi::loop() {
    (void)game_;
    (void)nice_;
    (void)webhelpers_;
    (void)helper_age_s_;
    (void)client_running_;
}
void SteamUi::transition(const std::string&) {}
void SteamUi::periodic(const std::string&, bool) {}
void SteamUi::minimize_visible() {}
void SteamUi::restore() {}

#endif

}  // namespace agent
