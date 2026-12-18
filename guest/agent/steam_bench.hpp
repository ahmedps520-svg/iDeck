// ideck-agent — Steam's start and use, measured in the guest (steam.bench).
//
// On a device nobody stands by with a stopwatch, and the app cannot tell
// Steam's window from its loading picture. So the agent measures: it lets a
// Steam that is still starting finish, then starts Steam (stopping it first
// if it runs) and follows it once a second:
// - the web helper's launches, from /proc (Steam launches a slow helper
//   again, steam_ui.hpp);
// - Steam's own marks in its logs: when it asked for its browser
//   (steamui_html.txt) and each of its windows' BrowserCreated, FirstPaint
//   and LoadEnd (webhelper.txt);
// - the CPU time of Steam's processes, until they are quiet;
// - what the guest's CPUs did meanwhile: busy, or waiting for the disk.
// Then, if asked, steam:// URLs one by one (the library, the downloads
// page), each with the CPU time it cost until Steam was quiet again, and at
// the end what an idle Steam uses.
//
// The run has its own thread: the agent's worker stays free for the app's
// other requests. The report grows as the run goes, so a run that is
// cancelled or fails still leaves what it measured.
//
// Steam's window names are kept only when they are Steam's own ("SP ...",
// letters, digits, "_" and spaces): no page title and no URL reaches the
// report.
#pragma once

#include <cstdint>
#include <mutex>
#include <condition_variable>
#include <string>
#include <thread>
#include <vector>

#include "ideck/json.hpp"

namespace agent {

class SteamUi;

struct StartupMark {
    std::string window;  // "SP DesktopLoginWindow_uid0"
    std::string mark;    // BrowserCreated, FirstPaint, LoadStart or LoadEnd
    double t = 0;        // Steam's clock: seconds since the web helper started
};
// The STARTUP marks in webhelper.txt text of Steam's own windows. A name's
// "-'...'" suffix (Steam adds the page's short name) is dropped.
std::vector<StartupMark> parse_startup_marks(const std::string& text);
// The shared JavaScript context is no window: the first other name with a
// LoadEnd is the window a person sees (the sign-in window, or the library).
bool is_shared_context(const std::string& window);
// "STARTUP SteamUI browser requested at +<n>ms" in steamui_html.txt text:
// the last one, -1 if there is none.
int64_t browser_requested_ms(const std::string& text);
// Lines of `text` that contain `needle`.
int count_lines_with(const std::string& text, const std::string& needle);
// The CPU time (clock ticks) Steam's processes used in one step of a run,
// and how long the step took: about a second, more on a busy guest.
struct CpuSample {
    uint64_t ticks = 0;
    int64_t ms = 0;
};
// True when the newest samples that cover `seconds` average under `cores`
// CPUs. False while the samples cover less.
bool cpu_quiet(const std::vector<CpuSample>& samples, long ticks_per_s, int seconds, double cores);
// The steam:// URLs the agent hands to the client (steam.open, steam.bench):
// a fixed set of commands, no quotes, spaces or backslashes.
bool steam_url_allowed(const std::string& url);

// Steam's processes count as quiet under this many CPUs over kQuietSeconds.
// Its sign-in window, doing nothing, used 0.2 to 0.5 in CI (run
// 50345420879); a start uses one CPU or more.
constexpr double kQuietCores = 0.6;
constexpr int kQuietSeconds = 10;

class SteamBench {
public:
    struct Options {
        int starts = 1;                    // 1 to 5
        // Linux's file cache is emptied before the first start: Steam is read
        // from the disk, as in the first start after a boot.
        bool cold_first = false;
        int idle_s = 30;                   // 5 to 120: the idle sample at the end
        std::vector<std::string> actions;  // steam:// URLs, at most 6
    };

    SteamBench() = default;
    ~SteamBench();
    // Begins a run; false while one is going.
    bool start(const Options& options, SteamUi* ui);
    // Ends the run after its current one-second step; Steam is left running.
    void cancel();
    // {"state": "idle" | "running" | "done" | "cancelled" | "failed",
    //  "step": what it is doing, "elapsed_s", "report": what it has measured}
    ideck::Json status();

private:
    void run(Options options, SteamUi* ui);
    bool wait_s(int seconds);  // false when cancelled
    void set_step(const std::string& step);
    void publish(const ideck::Json& report);

    std::mutex m_;
    std::condition_variable cv_;
    std::thread thread_;
    bool running_ = false;
    bool cancel_ = false;
    std::string state_ = "idle";
    std::string step_;
    int64_t began_ms_ = 0;
    int64_t ended_ms_ = 0;
    ideck::Json report_ = ideck::Json::object();
};

}  // namespace agent
