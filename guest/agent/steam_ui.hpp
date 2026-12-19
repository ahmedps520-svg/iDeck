// ideck-agent — keeps Steam's UI from using the emulated CPU while nobody
// looks at it (replaces the steam-ui-daemon shell loop of runtime 0.1.9).
//
// The app reports what the iPad shows (agent op steam.ui):
//   visible  the Linux screen shows Steam
//   game     the Linux screen shows (or is about to show) a game
//   away     the iPad shows iDeck's own screens; nobody sees Linux
//
// - Leaving "visible": Steam's mapped windows are minimised; Chromium stops
//   drawing minimised windows. In "away", windows that appear later are
//   minimised too. In "game" they are left alone, so dialogs a game launch
//   needs (EULA, Proton download, cloud conflicts) stay visible.
// - Back to "visible": the windows minimised here are restored; with none,
//   Steam is asked to open its main window.
// - steamwebhelper threads run at nice 19 unless Steam is visible and no
//   game runs. Not SCHED_IDLE: Steam must keep answering, or it reports
//   "steamwebhelper is not responding".
// - A web helper Steam has just launched is not held back, whatever the
//   state: for its first kWebhelperStartSeconds it runs at
//   kWebhelperStartNice. The app's state is "away" until the Linux screen is
//   opened, so until runtime 0.1.19 a Steam that started behind iDeck's own
//   screens had its helper at nice 19 from the first seconds. Steam does not
//   wait for a slow helper: in CI it launched the helper again, 25 to 32 s
//   after the first launch, in every start of a 768 MiB guest with 2 slow
//   vCPUs, and four times, 21 to 32 s apart, in one start with 1 vCPU (run
//   50345420879, steamui_html.txt: "Restart webhelper process"). That was
//   with the helper at nice 0; what nice 19 does to it there is not measured.
//
// The shell daemon spawned pgrep, runuser and xdotool every 3 s and used
// 7-15% of a vCPU in CI. This runs in the agent: /proc is read directly,
// nice is set with setpriority(), and xdotool only runs on state changes
// (and every 6 s while away, to catch new windows).
//
// The walk through /proc every 3 s is the agent's only one: the "Steam is
// running" flag of the agent's metrics comes from it too (steam_running()).
// Until runtime 0.1.15 the metrics walked /proc themselves every 2 s, and
// the nice of every web helper thread was read back from /proc before it
// was set; together the agent used about 2% of a vCPU doing nothing.
#pragma once

#include <atomic>
#include <condition_variable>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "ideck/json.hpp"

namespace agent {

// Window ids from `xdotool search` output (one decimal id per line).
std::vector<std::string> parse_window_ids(const std::string& output);
// True for a NUL-separated /proc/<pid>/cmdline of Steam's game launcher
// ("reaper SteamLaunch AppId=<n> -- ...").
bool is_game_launch_cmdline(const std::string& cmdline);
// True when argv[0] of a NUL-separated /proc/<pid>/cmdline is a path with a
// "steam..." name in it: Steam's launcher scripts, the client and its
// helpers. One of them alive is what the app shows as "Steam: running".
bool is_steam_cmdline(const std::string& cmdline);
// How long a web helper counts as starting, and its nice value meanwhile.
constexpr double kWebhelperStartSeconds = 120;
constexpr int kWebhelperStartNice = 0;
// Nice value for steamwebhelper in a state. helper_age_s: seconds since
// Steam launched the helper's browser process (the youngest, if Steam
// launched it again); negative when there is none.
int webhelper_nice_for(const std::string& state, bool game_running, double helper_age_s = -1,
                       int start_nice = kWebhelperStartNice);
// Seconds a process has run: its start in /proc/<pid>/stat (clock ticks
// since boot) against the time since boot.
double process_age_s(uint64_t start_ticks, long ticks_per_s, double uptime_s);
// A process with the command line of the web helper's main ("browser")
// process: its pid, its parent's, and its start in clock ticks since boot.
struct HelperMain {
    int pid = 0;
    int ppid = 0;
    uint64_t start_ticks = 0;
};
// Those of them that Steam launched. A child the helper has forked has the
// helper's own command line until it runs its program, which takes long
// enough here to be seen (CI run 50380925244 counted one as a second
// launch): one whose parent is in the list is left out.
std::vector<HelperMain> launched_helpers(const std::vector<HelperMain>& browser_like);
// The argv for one xdotool run that applies `command` to every id
// (xdotool chains commands: "windowminimize 1 windowminimize 2").
std::vector<std::string> xdotool_chain(const std::string& command, const std::vector<std::string>& ids);
// Chromium's process role from a NUL-separated cmdline ("--type=gpu-process"
// -> "gpu-process"; no --type means the browser process).
std::string chromium_process_type(const std::string& cmdline);
// Graphics libraries named in /proc/<pid>/maps text: Mesa's GL/gallium and
// Vulkan drivers (a Vulkan ICD in the GPU process means Zink is in use).
std::vector<std::string> graphics_libraries(const std::string& maps);
// Every steamwebhelper process with its role and graphics libraries.
ideck::Json webhelper_report();
// The Chromium switches (arguments starting with "--") of a /proc cmdline,
// space-separated and cut at `limit` characters. Steam's own single-dash
// arguments are left out: one of them is the account's Steam ID.
std::string chromium_switches(const std::string& cmdline, size_t limit = 3000);
// Extra options as steam.configure accepts them: words separated by single
// spaces, each starting with `dashes` dashes and longer than that, from
// letters, digits and = , . _ / : + - only. The text goes into a shell file
// between double quotes, so nothing the shell expands is allowed. Empty is
// valid: no extra options.
// dashes 2: Chromium switches for steamwebhelper; a "+" stands for a space
// inside one switch (--js-flags=--a+--b). dashes 1: options of the Steam
// client itself (-cef-disable-hang-timeouts).
bool valid_option_words(const std::string& args, size_t dashes);
// Steam's launch preferences as steam.configure writes them: `env` becomes
// <state_dir>/steam.env, which ideck-steam-launch reads, and
// <home_copy_dir>/steam.env where that directory exists. Returns an empty
// text, or what could not be written.
// state_dir is on the system disk, which a runtime update replaces, and is
// made here: the app sends its settings as soon as the agent answers, before
// anything else has made it on a new disk. Until runtime 0.1.20 the write
// failed there and Steam started with whatever copy /home held (on the iPad,
// build 52: one with GPU drawing, weeks old, which crashed iDeck).
// home_copy_dir is on the library disk, which is mounted after the agent
// starts: a copy that cannot be written is no error, because init-home
// copies the file once /home is there.
std::string save_steam_env(const std::string& env, const std::string& state_dir, const std::string& home_copy_dir);

class SteamUi {
public:
    SteamUi() = default;
    ~SteamUi();
    void start();
    // Requests a state; waits up to `wait_ms` until it is applied.
    // Returns the status (same fields as runtime 0.1.9's steam-ui.json).
    ideck::Json request(const std::string& state, int wait_ms);
    ideck::Json status();
    // A process of Steam's was there at the last look (at most 3 s ago).
    bool steam_running() const { return steam_seen_.load(); }
    // The nice value of a starting web helper (steam.configure
    // "webhelper_start_nice": a CI run that measures another one).
    void set_start_nice(int nice) { start_nice_ = nice; }

private:
    void loop();
    void transition(const std::string& state);
    void periodic(const std::string& state, bool check_windows);
    void minimize_visible();
    void restore();

    std::mutex m_;
    std::condition_variable cv_;
    std::string want_ = "visible";
    std::string applied_;  // empty until the thread has applied a state
    ideck::Json status_ = ideck::Json::object();
    bool quit_ = false;
    std::thread thread_;
    // Owned by the thread:
    std::vector<std::string> minimized_;
    bool game_ = false;
    int nice_ = 0;
    int webhelpers_ = 0;
    double helper_age_s_ = -1;
    bool client_running_ = false;  // the client itself (comm "steam")
    std::atomic<bool> steam_seen_{false};
    std::atomic<int> start_nice_{kWebhelperStartNice};
};

}  // namespace agent
