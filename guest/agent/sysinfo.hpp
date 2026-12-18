// ideck-agent — guest system information (Linux /proc and /sys).
#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <vector>

#include "ideck/json.hpp"

namespace agent {

struct CpuTimes {
    uint64_t busy = 0;
    uint64_t total = 0;
    uint64_t iowait = 0;  // idle with a disk request under way; not in busy
};

// Aggregate and per-CPU jiffies from /proc/stat (index 0 = aggregate).
std::vector<CpuTimes> read_cpu_times();
// Percent busy between two samples, per entry.
std::vector<double> cpu_usage(const std::vector<CpuTimes>& a, const std::vector<CpuTimes>& b);

struct MemInfo {
    uint64_t total_kb = 0;
    uint64_t available_kb = 0;
    uint64_t free_kb = 0;
    uint64_t cached_kb = 0;
    uint64_t swap_total_kb = 0;
    uint64_t swap_free_kb = 0;
};

// Parses /proc/meminfo-formatted text.
MemInfo parse_meminfo(const std::string& text);
MemInfo read_meminfo();

// The numbers of a /proc file made of "name value" or "name: value kB" lines
// (meminfo, vmstat, smaps_rollup); other lines are skipped.
std::map<std::string, uint64_t> parse_counters(const std::string& text);
// Who holds the guest's memory (CI sizes small guests with it): meminfo,
// swap traffic since boot, what zram holds, and the proportional share of
// every command ("pss": a page shared by n processes counts 1/n in each),
// split into private data, files and shared memory, with what is swapped
// out. Steam's web helper is listed by process type. Walks every page table:
// not for polling.
ideck::Json memory_detail();

struct FsUsage {
    uint64_t size = 0;
    uint64_t used = 0;
    uint64_t avail = 0;
    bool ok = false;
};
FsUsage fs_usage(const char* path);

// pids whose /proc/<pid>/exe or cmdline matches `needle` (substring).
std::vector<int> find_processes(const std::string& needle);

std::string read_text(const std::string& path, size_t max = 1 << 20);
// The last `max` bytes of a file, from the first whole line in them.
std::string read_tail(const std::string& path, size_t max);
// Parses an os-release file into {"ID":..,"VERSION_ID":..,"PRETTY_NAME":..}.
ideck::Json parse_os_release(const std::string& text);
// Feature flags from /proc/cpuinfo "Features" line.
std::vector<std::string> parse_cpu_features(const std::string& cpuinfo);
// The first line of a kernel or text log containing `needle`, without the
// "<level>[timestamp] " prefix; "" if none.
std::string find_log_line(const std::string& log, const std::string& needle);
std::string trimmed(std::string s);
// Boot messages that show which kernel parameters took effect (allocation
// zeroing, audit, security modules, a disabled memory cgroup), one line each
// in this order, lines that are absent left out.
std::vector<std::string> kernel_boot_notes(const std::string& log);

ideck::Json static_info();
// CPU, memory, load and disks. Cheap enough for every 2 s: a few small files
// and two statfs calls, no walk through /proc.
ideck::Json dynamic_status(const std::vector<CpuTimes>& prev, std::vector<CpuTimes>& now);

// What is in a memory file system such as /dev/shm: its size, what is used,
// the number of files and the `limit` largest with the bytes each holds.
// Steam leaves its shared memory there (steam-shm-clean); CI measures it.
ideck::Json shm_usage(const char* dir, size_t limit);

// One whole virtual disk in /proc/diskstats.
struct DiskIo {
    std::string name;  // "vda"
    uint64_t reads = 0, read_sectors = 0, read_ms = 0;
    uint64_t writes = 0, written_sectors = 0, write_ms = 0;
};
// The virtio disks of /proc/diskstats text; partitions and other devices
// (zram, loop) are left out.
std::vector<DiskIo> parse_diskstats(const std::string& text);

struct ProcStat {
    std::string comm;
    int ppid = 0;
    uint64_t ticks = 0;      // utime + stime, in clock ticks
    uint64_t sys_ticks = 0;  // stime alone: the part spent in the kernel
    int nice = 0;
    int threads = 0;
    uint64_t rss_pages = 0;
    uint64_t start_ticks = 0;  // when it started: clock ticks since boot
};
// Parses one /proc/<pid>/stat line. The command name may contain spaces and
// parentheses, so it is the text between the first '(' and the last ')'.
bool parse_proc_stat(const std::string& stat, ProcStat& out);
// The value of "Key:\tvalue" in /proc/<pid>/status text; "" if absent.
std::string status_value(const std::string& status, const std::string& key);
// Processes by CPU use over `interval_ms` (percent of one vCPU), each with
// its nice value, thread count, resident size and allowed CPUs, plus totals
// per command name. Blocks for the interval.
// "cpu_s" is the CPU time a process has used since it started, which for
// Steam right after its window appears is what the start cost; "sys_s" is
// the part of it spent in the kernel (system calls, page faults).
// `threads_of`: processes with one of these command names also list their
// busiest threads by name ("threads_top"), to see what an idle Steam does.
ideck::Json top_processes(int interval_ms, size_t limit, const std::vector<std::string>& threads_of = {});

// Compares an ideck-fpcheck result (bench/fpcheck.c) with one recorded on
// real hardware. "match" is true when every instruction pattern and the
// mixed sequences produced the same register values; exception flags are
// reported separately ("flags_match"). Differing pattern names are listed,
// at most `limit` of each kind.
ideck::Json fpcheck_compare(const ideck::Json& result, const ideck::Json& reference, size_t limit = 24);

}  // namespace agent
