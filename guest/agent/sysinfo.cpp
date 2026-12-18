#include "sysinfo.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <sstream>
#include <thread>

#if defined(__linux__)
#include <dirent.h>
#include <sys/klog.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/utsname.h>
#include <unistd.h>
#endif

namespace agent {

using ideck::Json;

std::string find_log_line(const std::string& log, const std::string& needle) {
    size_t at = log.find(needle);
    if (at == std::string::npos) return {};
    size_t begin = log.rfind('\n', at);
    begin = begin == std::string::npos ? 0 : begin + 1;
    size_t end = log.find('\n', at);
    std::string line = log.substr(begin, end == std::string::npos ? std::string::npos : end - begin);
    // Drop the "<6>[    0.000000] " prefix of kernel ring-buffer records.
    if (!line.empty() && line[0] == '<') {
        size_t gt = line.find('>');
        if (gt != std::string::npos) line.erase(0, gt + 1);
    }
    if (!line.empty() && line[0] == '[') {
        size_t rb = line.find("] ");
        if (rb != std::string::npos) line.erase(0, rb + 2);
    }
    return line;
}

std::vector<std::string> kernel_boot_notes(const std::string& log) {
    std::vector<std::string> out;
    for (const char* needle : {"mem auto-init:", "audit: ", "LSM: ", "AppArmor: ", "Disabling memory control group"}) {
        std::string line = find_log_line(log, needle);
        if (!line.empty()) out.push_back(line.substr(0, 200));
    }
    return out;
}

std::string trimmed(std::string s) {
    while (!s.empty() && (s.back() == '\n' || s.back() == ' ' || s.back() == '\0')) s.pop_back();
    return s;
}

std::string read_text(const std::string& path, size_t max) {
    std::FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) return {};
    std::string out;
    char buf[4096];
    while (out.size() < max) {
        size_t n = std::fread(buf, 1, sizeof(buf), f);
        if (n == 0) break;
        out.append(buf, n);
    }
    std::fclose(f);
    if (out.size() > max) out.resize(max);
    return out;
}

std::string read_tail(const std::string& path, size_t max) {
    std::FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) return {};
    std::string out;
    if (std::fseek(f, 0, SEEK_END) == 0) {
        const long size = std::ftell(f);
        const long from = size > static_cast<long>(max) ? size - static_cast<long>(max) : 0;
        if (size > 0 && std::fseek(f, from, SEEK_SET) == 0) {
            out.resize(static_cast<size_t>(size - from));
            out.resize(std::fread(out.data(), 1, out.size(), f));
            // Begin with a whole line when the start was cut off.
            const size_t line = from > 0 ? out.find('\n') : std::string::npos;
            if (line != std::string::npos) out.erase(0, line + 1);
        }
    }
    std::fclose(f);
    return out;
}

std::vector<CpuTimes> read_cpu_times() {
    std::vector<CpuTimes> out;
    std::istringstream in(read_text("/proc/stat"));
    std::string line;
    while (std::getline(in, line)) {
        if (line.compare(0, 3, "cpu") != 0) break;
        std::istringstream ls(line);
        std::string label;
        ls >> label;
        uint64_t v[10] = {0};
        for (auto& x : v) ls >> x;
        // user nice system idle iowait irq softirq steal guest guest_nice
        uint64_t idle = v[3] + v[4];
        uint64_t total = 0;
        for (int i = 0; i < 8; ++i) total += v[i];
        out.push_back({total - idle, total, v[4]});
    }
    return out;
}

std::vector<double> cpu_usage(const std::vector<CpuTimes>& a, const std::vector<CpuTimes>& b) {
    std::vector<double> out;
    for (size_t i = 0; i < a.size() && i < b.size(); ++i) {
        uint64_t dt = b[i].total - a[i].total;
        uint64_t db = b[i].busy - a[i].busy;
        out.push_back(dt ? 100.0 * static_cast<double>(db) / static_cast<double>(dt) : 0.0);
    }
    return out;
}

MemInfo parse_meminfo(const std::string& text) {
    MemInfo m;
    std::istringstream in(text);
    std::string key;
    uint64_t value = 0;
    std::string unit;
    std::string line;
    while (std::getline(in, line)) {
        std::istringstream ls(line);
        if (!(ls >> key >> value)) continue;
        if (key == "MemTotal:") m.total_kb = value;
        else if (key == "MemAvailable:") m.available_kb = value;
        else if (key == "MemFree:") m.free_kb = value;
        else if (key == "Cached:") m.cached_kb = value;
        else if (key == "SwapTotal:") m.swap_total_kb = value;
        else if (key == "SwapFree:") m.swap_free_kb = value;
    }
    return m;
}

std::map<std::string, uint64_t> parse_counters(const std::string& text) {
    std::map<std::string, uint64_t> out;
    std::istringstream in(text);
    std::string line;
    while (std::getline(in, line)) {
        std::istringstream ls(line);
        std::string key;
        uint64_t value = 0;
        if (!(ls >> key >> value)) continue;
        if (key.back() == ':') key.pop_back();
        out[key] = value;
    }
    return out;
}

Json memory_detail() {
    Json r = Json::object();
    auto pick = [](const std::map<std::string, uint64_t>& from, std::initializer_list<const char*> keys) {
        Json j = Json::object();
        for (const char* k : keys) {
            auto it = from.find(k);
            if (it != from.end()) j.set(k, it->second);
        }
        return j;
    };
    r.set("meminfo_kb", pick(parse_counters(read_text("/proc/meminfo")),
                             {"MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached", "SwapCached", "Active(anon)",
                              "Inactive(anon)", "Active(file)", "Inactive(file)", "AnonPages", "Mapped", "Shmem",
                              "SReclaimable", "SUnreclaim", "KernelStack", "PageTables", "SwapTotal", "SwapFree"}));
    r.set("vmstat", pick(parse_counters(read_text("/proc/vmstat")),
                         {"pswpin", "pswpout", "pgmajfault", "workingset_refault_anon", "workingset_refault_file",
                          "pgscan_direct", "pgsteal_direct", "pgscan_kswapd", "pgsteal_kswapd", "oom_kill",
                          // Programs that had to free memory themselves before they got any.
                          "allocstall_dma", "allocstall_dma32", "allocstall_normal", "allocstall_movable"}));
    // What Linux was told to prefer: 0 never swaps before the file cache is
    // gone, 100 treats both alike, up to 200 swaps first.
    const std::string swappiness = trimmed(read_text("/proc/sys/vm/swappiness", 16));
    if (!swappiness.empty()) r.set("swappiness", static_cast<uint64_t>(std::strtoull(swappiness.c_str(), nullptr, 10)));
    // How early the kernel starts to free memory in the background, in
    // 1/10,000 of RAM between its marks (10 by default).
    const std::string marks = trimmed(read_text("/proc/sys/vm/watermark_scale_factor", 16));
    if (!marks.empty()) r.set("watermark_scale_factor", static_cast<uint64_t>(std::strtoull(marks.c_str(), nullptr, 10)));
    // The multi-generation LRU, where the kernel has it: "0x0007" is all of it.
    const std::string lru_gen = trimmed(read_text("/sys/kernel/mm/lru_gen/enabled", 16));
    if (!lru_gen.empty()) r.set("lru_gen", lru_gen);
    // orig_data_size compr_data_size mem_used_total mem_limit mem_used_max ...
    std::istringstream zram(read_text("/sys/block/zram0/mm_stat"));
    uint64_t orig = 0, compressed = 0, used = 0;
    if (zram >> orig >> compressed >> used) {
        Json z = Json::object();
        z.set("data", orig);
        z.set("compressed", compressed);
        z.set("used", used);
        r.set("zram", std::move(z));
    }
#if defined(__linux__)
    std::map<std::string, std::map<std::string, uint64_t>> groups;
    if (DIR* d = opendir("/proc")) {
        while (dirent* e = readdir(d)) {
            char* end = nullptr;
            if (std::strtol(e->d_name, &end, 10) <= 0 || !end || *end) continue;
            const std::string dir = "/proc/" + std::string(e->d_name);
            // Empty for kernel threads.
            auto m = parse_counters(read_text(dir + "/smaps_rollup"));
            if (m.empty()) continue;
            std::string name = trimmed(read_text(dir + "/comm", 64));
            if (name == "steamwebhelper") {
                // Arguments end in NUL; Chromium may rewrite them with spaces.
                const std::string cmd = read_text(dir + "/cmdline", 8192);
                size_t at = cmd.find("--type=");
                std::string type = at == std::string::npos ? "browser" : cmd.substr(at + 7);
                name += ":" + type.substr(0, type.find_first_of(std::string(" \0", 2)));
            }
            auto& g = groups[name];
            g["processes"] += 1;
            g["pss_kb"] += m["Pss"];
            g["anon_kb"] += m["Pss_Anon"];
            g["file_kb"] += m["Pss_File"];
            g["shmem_kb"] += m["Pss_Shmem"];
            g["swap_kb"] += m["SwapPss"];
        }
        closedir(d);
    }
    using Group = std::pair<std::string, std::map<std::string, uint64_t>>;
    std::vector<Group> rows(groups.begin(), groups.end());
    auto held = [](const Group& g) { return g.second.at("pss_kb") + g.second.at("swap_kb"); };
    std::sort(rows.begin(), rows.end(), [&](const Group& a, const Group& b) { return held(a) > held(b); });
    Json list = Json::array();
    for (const auto& [name, g] : rows) {
        Json j = Json::object();
        j.set("name", name);
        for (const auto& [k, v] : g) j.set(k, v);
        list.push(std::move(j));
    }
    r.set("by_command", std::move(list));
#endif
    return r;
}

MemInfo read_meminfo() { return parse_meminfo(read_text("/proc/meminfo")); }

FsUsage fs_usage(const char* path) {
    FsUsage u;
#if defined(__linux__)
    struct statvfs s;
    if (statvfs(path, &s) == 0) {
        u.size = static_cast<uint64_t>(s.f_blocks) * s.f_frsize;
        u.avail = static_cast<uint64_t>(s.f_bavail) * s.f_frsize;
        u.used = u.size - static_cast<uint64_t>(s.f_bfree) * s.f_frsize;
        u.ok = true;
    }
#else
    (void)path;
#endif
    return u;
}

std::vector<int> find_processes(const std::string& needle) {
    std::vector<int> pids;
#if defined(__linux__)
    DIR* d = opendir("/proc");
    if (!d) return pids;
    while (dirent* e = readdir(d)) {
        char* end = nullptr;
        long pid = std::strtol(e->d_name, &end, 10);
        if (!end || *end || pid <= 0) continue;
        std::string cmd = read_text("/proc/" + std::string(e->d_name) + "/cmdline", 4096);
        // argv[0] only: the first NUL-terminated string.
        std::string argv0 = cmd.substr(0, cmd.find('\0'));
        if (argv0.find(needle) != std::string::npos) pids.push_back(static_cast<int>(pid));
    }
    closedir(d);
#else
    (void)needle;
#endif
    return pids;
}

Json parse_os_release(const std::string& text) {
    Json j = Json::object();
    std::istringstream in(text);
    std::string line;
    while (std::getline(in, line)) {
        size_t eq = line.find('=');
        if (eq == std::string::npos || line[0] == '#') continue;
        std::string k = line.substr(0, eq);
        std::string v = line.substr(eq + 1);
        if (v.size() >= 2 && (v.front() == '"' || v.front() == '\'') && v.back() == v.front()) {
            v = v.substr(1, v.size() - 2);
        }
        if (k == "ID" || k == "VERSION_ID" || k == "PRETTY_NAME" || k == "VERSION_CODENAME") j.set(k, v);
    }
    return j;
}

std::vector<std::string> parse_cpu_features(const std::string& cpuinfo) {
    std::vector<std::string> out;
    std::istringstream in(cpuinfo);
    std::string line;
    while (std::getline(in, line)) {
        if (line.compare(0, 8, "Features") != 0) continue;
        size_t colon = line.find(':');
        if (colon == std::string::npos) continue;
        std::istringstream fs(line.substr(colon + 1));
        std::string f;
        while (fs >> f) out.push_back(f);
        break;  // first CPU is representative
    }
    return out;
}

Json static_info() {
    Json j = Json::object();
#if defined(__linux__)
    struct utsname u;
    if (uname(&u) == 0) {
        j.set("kernel", std::string(u.release));
        j.set("machine", std::string(u.machine));
    }
    j.set("page_size", static_cast<long long>(sysconf(_SC_PAGESIZE)));
    j.set("cpus", static_cast<long long>(sysconf(_SC_NPROCESSORS_ONLN)));
    j.set("cmdline", trimmed(read_text("/proc/cmdline", 4096)));
    // Whether the kernel unmaps itself from user space (KPTI). Under TCG each
    // switch costs a full soft-TLB flush, and on neoverse-n1 KASLR forces it
    // on even with mitigations=off; the meltdown sysfs file does not show
    // this ("Not affected"), the boot message does.
    int size = klogctl(10 /* SYSLOG_ACTION_SIZE_BUFFER */, nullptr, 0);
    if (size > 0) {
        std::string buf(static_cast<size_t>(size), '\0');
        int n = klogctl(3 /* SYSLOG_ACTION_READ_ALL */, &buf[0], size);
        if (n > 0) {
            buf.resize(static_cast<size_t>(n));
            j.set("kpti", find_log_line(buf, "kernel page table isolation"));
            Json notes = Json::array();
            for (const auto& line : kernel_boot_notes(buf)) notes.push(line);
            j.set("kernel_log", std::move(notes));
        }
    }
#endif
    j.set("os", parse_os_release(read_text("/etc/os-release")));
    MemInfo m = read_meminfo();
    j.set("mem_total_kb", m.total_kb);
    Json feats = Json::array();
    for (const auto& f : parse_cpu_features(read_text("/proc/cpuinfo"))) feats.push(f);
    j.set("cpu_features", std::move(feats));
    std::string runtime = read_text("/usr/lib/ideck/runtime-version", 128);
    while (!runtime.empty() && (runtime.back() == '\n' || runtime.back() == ' ')) runtime.pop_back();
    j.set("runtime_version", runtime);
    return j;
}

Json dynamic_status(const std::vector<CpuTimes>& prev, std::vector<CpuTimes>& now) {
    Json j = Json::object();
    now = read_cpu_times();
    auto usage = cpu_usage(prev, now);
    if (!usage.empty()) {
        j.set("cpu_percent", usage[0]);
        Json per = Json::array();
        for (size_t i = 1; i < usage.size(); ++i) per.push(usage[i]);
        j.set("cpu_per_core", std::move(per));
    }
    MemInfo m = read_meminfo();
    j.set("mem_total_kb", m.total_kb);
    j.set("mem_available_kb", m.available_kb);
    j.set("mem_used_kb", m.total_kb > m.available_kb ? m.total_kb - m.available_kb : 0);
    j.set("swap_used_kb", m.swap_total_kb - m.swap_free_kb);
    std::string load = read_text("/proc/loadavg", 128);
    j.set("loadavg", load.substr(0, load.find(' ')));
    std::string up = read_text("/proc/uptime", 128);
    j.set("uptime_s", std::atof(up.c_str()));
    FsUsage root = fs_usage("/");
    FsUsage home = fs_usage("/home");
    Json disks = Json::object();
    if (root.ok) {
        Json r = Json::object();
        r.set("size", root.size);
        r.set("used", root.used);
        r.set("avail", root.avail);
        disks.set("system", std::move(r));
    }
    if (home.ok) {
        Json h = Json::object();
        h.set("size", home.size);
        h.set("used", home.used);
        h.set("avail", home.avail);
        disks.set("library", std::move(h));
    }
    j.set("disks", std::move(disks));
    return j;
}

Json shm_usage(const char* dir, size_t limit) {
    Json j = Json::object();
    FsUsage u = fs_usage(dir);
    if (u.ok) {
        j.set("size", u.size);
        j.set("used", u.used);
    }
    std::vector<std::pair<uint64_t, std::string>> files;
#if defined(__linux__)
    if (DIR* d = opendir(dir)) {
        while (dirent* e = readdir(d)) {
            struct stat st;
            // lstat: a link in a directory anyone can write to is not followed.
            if (lstat((std::string(dir) + "/" + e->d_name).c_str(), &st) != 0 || !S_ISREG(st.st_mode)) continue;
            // Blocks, not length: a sparse file holds less than its length.
            files.emplace_back(static_cast<uint64_t>(st.st_blocks) * 512, e->d_name);
        }
        closedir(d);
    }
#endif
    std::sort(files.begin(), files.end(), [](const auto& a, const auto& b) {
        return a.first != b.first ? a.first > b.first : a.second < b.second;
    });
    j.set("files", static_cast<long long>(files.size()));
    Json largest = Json::array();
    for (size_t i = 0; i < files.size() && i < limit; ++i) {
        Json f = Json::object();
        f.set("name", files[i].second);
        f.set("bytes", files[i].first);
        largest.push(std::move(f));
    }
    j.set("largest", std::move(largest));
    return j;
}

std::vector<DiskIo> parse_diskstats(const std::string& text) {
    std::vector<DiskIo> out;
    std::istringstream in(text);
    std::string line;
    while (std::getline(in, line)) {
        std::istringstream ls(line);
        unsigned major = 0, minor = 0;
        uint64_t merged = 0;
        DiskIo d;
        if (!(ls >> major >> minor >> d.name >> d.reads >> merged >> d.read_sectors >> d.read_ms >> d.writes >>
              merged >> d.written_sectors >> d.write_ms)) {
            continue;
        }
        // "vda", not its partition "vda1".
        if (d.name.size() < 3 || d.name.compare(0, 2, "vd") != 0) continue;
        if (d.name.find_first_of("0123456789") != std::string::npos) continue;
        out.push_back(std::move(d));
    }
    return out;
}

bool parse_proc_stat(const std::string& stat, ProcStat& out) {
    size_t open = stat.find('(');
    size_t close = stat.rfind(')');
    if (open == std::string::npos || close == std::string::npos || close < open || close + 2 > stat.size()) {
        return false;
    }
    out.comm = stat.substr(open + 1, close - open - 1);
    std::istringstream rest(stat.substr(close + 2));
    std::vector<std::string> f;  // f[0] is field 3 (state), so field N is f[N - 3]
    for (std::string w; rest >> w;) f.push_back(w);
    if (f.size() < 22) return false;
    out.ppid = std::atoi(f[1].c_str());
    out.sys_ticks = std::strtoull(f[12].c_str(), nullptr, 10);
    out.ticks = std::strtoull(f[11].c_str(), nullptr, 10) + out.sys_ticks;
    out.nice = std::atoi(f[16].c_str());
    out.threads = std::atoi(f[17].c_str());
    out.start_ticks = std::strtoull(f[19].c_str(), nullptr, 10);
    out.rss_pages = std::strtoull(f[21].c_str(), nullptr, 10);
    return true;
}

std::string status_value(const std::string& status, const std::string& key) {
    const std::string k = key + ":";
    for (size_t at = status.find(k); at != std::string::npos; at = status.find(k, at + 1)) {
        if (at != 0 && status[at - 1] != '\n') continue;
        size_t v = status.find_first_not_of(" \t", at + k.size());
        size_t end = status.find('\n', at);
        if (v == std::string::npos || (end != std::string::npos && v > end)) return {};
        return status.substr(v, end == std::string::npos ? std::string::npos : end - v);
    }
    return {};
}

Json top_processes(int interval_ms, size_t limit, const std::vector<std::string>& threads_of) {
    Json r = Json::object();
#if defined(__linux__)
    struct Sample {
        std::map<int, ProcStat> procs;
        std::map<std::pair<int, int>, ProcStat> threads;  // (pid, tid), for `threads_of` only
    };
    auto numeric = [](const char* name) {
        char* end = nullptr;
        long n = std::strtol(name, &end, 10);
        return (!end || *end || n <= 0) ? 0 : static_cast<int>(n);
    };
    auto sample = [&] {
        Sample s;
        DIR* d = opendir("/proc");
        if (!d) return s;
        while (dirent* e = readdir(d)) {
            int pid = numeric(e->d_name);
            if (!pid) continue;
            const std::string dir = "/proc/" + std::string(e->d_name);
            ProcStat st;
            if (!parse_proc_stat(read_text(dir + "/stat", 4096), st)) continue;
            s.procs[pid] = st;
            if (std::find(threads_of.begin(), threads_of.end(), st.comm) == threads_of.end()) continue;
            DIR* td = opendir((dir + "/task").c_str());
            if (!td) continue;
            while (dirent* te = readdir(td)) {
                int tid = numeric(te->d_name);
                ProcStat ts;
                if (tid && parse_proc_stat(read_text(dir + "/task/" + te->d_name + "/stat", 4096), ts)) {
                    s.threads[{pid, tid}] = ts;
                }
            }
            closedir(td);
        }
        closedir(d);
        return s;
    };
    auto cpu_a = read_cpu_times();
    Sample before = sample();
    std::this_thread::sleep_for(std::chrono::milliseconds(interval_ms));
    auto cpu_b = read_cpu_times();
    Sample after = sample();
    const auto& a = before.procs;
    const auto& b = after.procs;
    const double hz = static_cast<double>(sysconf(_SC_CLK_TCK));
    const double page_mb = static_cast<double>(sysconf(_SC_PAGESIZE)) / (1024.0 * 1024.0);
    const double secs = interval_ms / 1000.0;
    auto round1 = [](double x) { return std::round(x * 10.0) / 10.0; };

    struct Row {
        int pid;
        double cpu;
        const ProcStat* st;
    };
    std::vector<Row> rows;
    struct Group {
        double cpu = 0;
        int processes = 0;
        uint64_t rss_pages = 0;  // RSS counts shared pages in every process
        uint64_t ticks = 0;      // CPU time since each process started
        uint64_t sys_ticks = 0;  // the part of it spent in the kernel
    };
    auto seconds = [&](uint64_t ticks) { return hz > 0 ? round1(static_cast<double>(ticks) / hz) : 0.0; };
    std::map<std::string, Group> by_comm;
    for (const auto& [pid, st] : b) {
        auto it = a.find(pid);
        // A process that started during the interval counts from zero.
        uint64_t d = (it != a.end() && st.ticks >= it->second.ticks) ? st.ticks - it->second.ticks : 0;
        double cpu = hz > 0 ? 100.0 * static_cast<double>(d) / (hz * secs) : 0.0;
        rows.push_back({pid, cpu, &st});
        auto& g = by_comm[st.comm];
        g.cpu += cpu;
        g.processes += 1;
        g.rss_pages += st.rss_pages;
        g.ticks += st.ticks;
        g.sys_ticks += st.sys_ticks;
    }
    std::sort(rows.begin(), rows.end(), [](const Row& x, const Row& y) { return x.cpu > y.cpu; });

    Json procs = Json::array();
    for (size_t i = 0; i < rows.size() && i < limit; ++i) {
        const Row& row = rows[i];
        std::string status = read_text("/proc/" + std::to_string(row.pid) + "/status", 8192);
        Json p = Json::object();
        p.set("pid", row.pid);
        p.set("comm", row.st->comm);
        p.set("cpu", round1(row.cpu));
        p.set("nice", row.st->nice);
        p.set("threads", row.st->threads);
        p.set("rss_mb", round1(static_cast<double>(row.st->rss_pages) * page_mb));
        p.set("cpus", status_value(status, "Cpus_allowed_list"));
        p.set("cpu_s", seconds(row.st->ticks));
        p.set("sys_s", seconds(row.st->sys_ticks));
        // Threads of this process, busiest first (names are cut to 15
        // characters by the kernel; several threads may share one).
        std::vector<std::pair<double, std::string>> threads;
        for (auto it = after.threads.lower_bound({row.pid, 0});
             it != after.threads.end() && it->first.first == row.pid; ++it) {
            auto was = before.threads.find(it->first);
            uint64_t d = (was != before.threads.end() && it->second.ticks >= was->second.ticks)
                             ? it->second.ticks - was->second.ticks : 0;
            if (d > 0) threads.push_back({hz > 0 ? 100.0 * static_cast<double>(d) / (hz * secs) : 0.0, it->second.comm});
        }
        if (!threads.empty()) {
            std::sort(threads.begin(), threads.end(), [](const auto& x, const auto& y) { return x.first > y.first; });
            Json list = Json::array();
            for (size_t t = 0; t < threads.size() && t < 6; ++t) {
                Json e = Json::object();
                e.set("name", threads[t].second);
                e.set("cpu", round1(threads[t].first));
                list.push(std::move(e));
            }
            p.set("threads_top", std::move(list));
        }
        procs.push(std::move(p));
    }
    std::vector<std::pair<std::string, Group>> groups(by_comm.begin(), by_comm.end());
    std::sort(groups.begin(), groups.end(), [](const auto& x, const auto& y) { return x.second.cpu > y.second.cpu; });
    Json g = Json::array();
    for (size_t i = 0; i < groups.size() && i < 10; ++i) {
        Json e = Json::object();
        e.set("comm", groups[i].first);
        e.set("cpu", round1(groups[i].second.cpu));
        e.set("processes", groups[i].second.processes);
        e.set("rss_mb", round1(static_cast<double>(groups[i].second.rss_pages) * page_mb));
        e.set("cpu_s", seconds(groups[i].second.ticks));
        e.set("sys_s", seconds(groups[i].second.sys_ticks));
        g.push(std::move(e));
    }
    auto total = cpu_usage(cpu_a, cpu_b);
    r.set("interval_ms", interval_ms);
    r.set("online_cpus", trimmed(read_text("/sys/devices/system/cpu/online", 64)));
    if (!total.empty()) r.set("cpu_percent", round1(total[0]));
    r.set("processes", std::move(procs));
    r.set("by_command", std::move(g));
#else
    (void)interval_ms;
    (void)limit;
    (void)threads_of;
#endif
    return r;
}

Json fpcheck_compare(const Json& result, const Json& reference, size_t limit) {
    Json out = Json::object();
    Json values = Json::array(), flags = Json::array(), missing = Json::array();
    size_t compared = 0, nvalues = 0, nflags = 0, nmissing = 0;
    const Json& have = result["patterns"];
    const Json& want = reference["patterns"];
    auto note = [limit](Json& list, size_t& n, const std::string& name) {
        if (n++ < limit) list.push(name);
    };
    if (want.is_object()) {
        for (const auto& kv : want.members()) {
            const Json* mine = have.is_object() ? have.find(kv.first) : nullptr;
            if (!mine || !mine->is_array() || mine->size() != 2 || kv.second.size() != 2) {
                note(missing, nmissing, kv.first);
                continue;
            }
            ++compared;
            if (mine->at(0) != kv.second.at(0)) note(values, nvalues, kv.first);
            if (mine->at(1) != kv.second.at(1)) note(flags, nflags, kv.first);
        }
    }
    const bool has_ref = want.is_object() && want.size() > 0;
    const bool mix_values = has_ref && result["mix_values"] == reference["mix_values"];
    const bool mix_flags = has_ref && result["mix_flags"] == reference["mix_flags"];
    const size_t sigill = result["sigill"].is_array() ? result["sigill"].size() : 0;
    out.set("reference", has_ref);
    out.set("patterns", static_cast<int64_t>(compared));
    out.set("values_differ", static_cast<int64_t>(nvalues));
    out.set("flags_differ", static_cast<int64_t>(nflags));
    out.set("missing", static_cast<int64_t>(nmissing));
    out.set("values_differ_names", std::move(values));
    out.set("flags_differ_names", std::move(flags));
    out.set("missing_names", std::move(missing));
    out.set("mix_values_equal", mix_values);
    out.set("mix_flags_equal", mix_flags);
    out.set("sigill", static_cast<int64_t>(sigill));
    out.set("match", has_ref && compared > 0 && nvalues == 0 && nmissing == 0 && mix_values && sigill == 0);
    out.set("flags_match", has_ref && nflags == 0 && mix_flags);
    out.set("runs", result["runs"]);
    out.set("mix_runs", result["mix_runs"]);
    out.set("seconds", result["seconds"]);
    out.set("mix_seconds", result["mix_seconds"]);
    out.set("reference_cpu", reference["cpu"]);
    return out;
}

}  // namespace agent
