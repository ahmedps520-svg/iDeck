#include "ideck/memory_planner.hpp"

#include <algorithm>

namespace ideck {

namespace {

// Measured/assumed fixed costs, in MiB. These are deliberately conservative
// and are recorded in PERFORMANCE.md; the in-app memory probe refines them.
constexpr uint64_t kAppUiMb = 220;        // SwiftUI, artwork caches, CocoaSpice
constexpr uint64_t kQemuBaseMb = 180;     // QEMU heap, device models, SPICE
constexpr uint64_t kPerCpuMb = 24;        // per-vCPU thread stacks + TCG state
// Headroom against jetsam spikes. Guest RAM is touched lazily and the
// pressure policy (balloon, cache drops) reacts before the limit, so 384 MiB
// is enough; on a 12 GB M5 with a measured 5120 MiB limit this yields a
// 3 GiB guest instead of 2 GiB. An app limit below 3 GiB (devices with 3 to
// 6 GB) gets an eighth of it: a fixed 384 MiB would leave Linux nothing.
constexpr uint64_t kSafetyMarginMb = 384;
constexpr uint64_t kSafetyMarginMinMb = 128;

uint64_t safety_margin_mb(uint64_t limit_mb) {
    return std::clamp(limit_mb / 8, kSafetyMarginMinMb, kSafetyMarginMb);
}

// Address space kept for what is mapped besides guest RAM and the TCG cache:
// QEMU and its libraries, heaps, Metal.
constexpr uint64_t kAddressReserveMb = 256;

// Guests below this are for devices with 3 to 4 GB (iPhone X): Steam's own
// UI and little else. They run without Vulkan, whose blobs alone would use
// the app limit of such a device.
constexpr uint64_t kVulkanMinGuestMb = 2048;

uint64_t tb_cache_for(uint64_t guest_mb) {
    // QEMU's default code buffer on 64-bit hosts is 1 GiB. Under JIT the
    // cache is touched as it fills, so it grows toward that size; bound it.
    if (guest_mb < 2048) return 128;
    if (guest_mb <= 2048) return 256;
    if (guest_mb <= 4096) return 384;
    return 512;
}

// Larger caches tried once the guest tier is chosen, while they still fit.
// Steam's UI (Chromium) translates far more code than 384 MiB holds: CI boot
// tests (runtime.yml, 2026-11-22, Steam sign-in window and restarts) counted
// full cache flushes of 19 before the window and 35 in total at 384 MiB,
// 5 and 9 at 1024, 2 and 4 at 2048. Every flush stops all vCPUs and the
// code is translated again. The cap is 1024 MiB because split-wx maps the
// buffer twice and iDeck runs without the extended-virtual-addressing
// entitlement; the boot log records the address space to revisit this.
// Steam's client of 2026-12-16 translates less: 79 flushes before the
// sign-in page at 128 MiB, 19 at 256, 9 at 384, 1 at 1024 (runtime.yml run
// 50325188957). There 384 MiB started Steam within 6% of 1024, and 256 beat
// 128 by 13 to 16% with 4 vCPUs, so both small steps are worth taking.
constexpr uint64_t kTbCacheSteps[] = {256, 384, 512, 768, 1024};

uint64_t gpu_budget_for(uint64_t guest_mb, bool vulkan) {
    // Steam's software-drawn UI: the display and a few window buffers.
    if (guest_mb < kVulkanMinGuestMb) return 128;
    if (!vulkan) return 384;
    // Venus allocations (textures, buffers, pipelines) live in host Metal
    // memory and count toward the app footprint. Games at 720p typically
    // need 0.75-1.5 GiB of GPU memory.
    return guest_mb >= 4096 ? 1536 : 768;
}

}  // namespace

const std::vector<uint64_t>& guest_memory_tiers() {
    static const std::vector<uint64_t> tiers = {1024, 1536, 2048, 3072, 4096, 5120, 6144};
    return tiers;
}

uint64_t estimate_app_limit_mb(uint64_t physical_mb, bool increased_memory_limit) {
    // Public measurements (DISTRIBUTION.md, "Memory limits"): a 12 GB iPhone
    // 17 Pro Max reaches ~6144 MB with the increased-memory-limit
    // entitlement; 16 GB M4 iPads report 5.3-6 GB available on iPadOS 27.
    // Use half of RAM with the entitlement and 3/8 without. The real value
    // always comes from os_proc_available_memory() on device.
    if (physical_mb == 0) return 0;
    double frac = increased_memory_limit ? 0.50 : 0.375;
    return static_cast<uint64_t>(static_cast<double>(physical_mb) * frac);
}

Json MemoryPlan::to_json() const {
    Json j = Json::object();
    j.set("guest_mb", guest_mb);
    j.set("tb_cache_mb", tb_cache_mb);
    j.set("gpu_budget_mb", gpu_budget_mb);
    j.set("hostmem_mb", hostmem_mb);
    j.set("vulkan", vulkan);
    j.set("overhead_mb", overhead_mb);
    j.set("limit_mb", limit_mb);
    j.set("fits", fits);
    Json tiers = Json::array();
    for (auto t : allowed_tiers) tiers.push(t);
    j.set("allowed_tiers", std::move(tiers));
    Json n = Json::array();
    for (const auto& s : notes) n.push(s);
    j.set("notes", std::move(n));
    return j;
}

MemoryPlan plan_memory(const MemoryInputs& in) {
    MemoryPlan p;
    uint64_t limit = in.app_limit_mb;
    if (limit == 0) {
        limit = estimate_app_limit_mb(in.physical_mb, in.increased_memory_limit);
        p.notes.push_back("app memory limit unknown; estimated from device RAM");
    }
    p.limit_mb = limit;
    int cpus = in.cpus < 1 ? 1 : in.cpus;
    p.overhead_mb = kAppUiMb + kQemuBaseMb + kPerCpuMb * static_cast<uint64_t>(cpus) + safety_margin_mb(limit);

    auto charged_guest = [&](uint64_t guest) { return in.ram_file ? guest / 4 : guest; };
    auto cost = [&](uint64_t guest) {
        return charged_guest(guest) + tb_cache_for(guest) + gpu_budget_for(guest, in.vulkan) + p.overhead_mb;
    };
    // File-backed guest RAM still needs device RAM to run at full speed:
    // at most ~40% of it (8 GB devices: 3 GiB; 12 GB: 4-5 GiB).
    const uint64_t ram_cap = (in.ram_file && in.physical_mb) ? in.physical_mb * 2 / 5 + 64 : UINT64_MAX;
    // Guest RAM is one mapping; the TCG cache is mapped twice (split-wx).
    auto addressable = [&](uint64_t guest, uint64_t tb) {
        if (in.va_free_mb == 0) return true;
        return guest <= in.va_largest_mb && guest + 2 * tb + kAddressReserveMb <= in.va_free_mb;
    };

    for (auto tier : guest_memory_tiers()) {
        // 6 GiB is only offered with clear headroom (see product spec).
        if (tier >= 6144 && in.physical_mb < 12288) continue;
        if (tier > ram_cap) continue;
        if (!addressable(tier, tb_cache_for(tier))) continue;
        if (cost(tier) <= limit) p.allowed_tiers.push_back(tier);
    }

    uint64_t chosen = 0;
    if (in.user_guest_mb) {
        bool allowed = std::find(p.allowed_tiers.begin(), p.allowed_tiers.end(), in.user_guest_mb) !=
                       p.allowed_tiers.end();
        if (allowed) {
            chosen = in.user_guest_mb;
        } else {
            p.notes.push_back("requested guest size " + std::to_string(in.user_guest_mb) +
                              " MiB does not fit the memory limit; using the largest that does");
        }
    }
    if (!chosen && !p.allowed_tiers.empty()) {
        // Prefer 4 GiB when it fits: Steam (CEF) plus a game under FEX needs
        // it, and larger tiers raise jetsam risk for little gain at 720p.
        chosen = p.allowed_tiers.back();
        if (chosen > 4096 &&
            std::find(p.allowed_tiers.begin(), p.allowed_tiers.end(), 4096) != p.allowed_tiers.end() &&
            !in.increased_memory_limit) {
            chosen = 4096;
            p.notes.push_back("capped at 4096 MiB without the increased-memory-limit entitlement");
        }
    }
    if (!chosen) {
        chosen = guest_memory_tiers().front();
        p.fits = false;
        p.notes.push_back("even the smallest tier exceeds the estimated limit; expect memory pressure");
    } else {
        p.fits = true;
    }
    p.guest_mb = chosen;
    p.tb_cache_mb = tb_cache_for(chosen);
    p.gpu_budget_mb = gpu_budget_for(chosen, in.vulkan);
    if (p.fits) {
        // Spend left-over headroom on the TCG cache (see kTbCacheSteps).
        const uint64_t rest = charged_guest(chosen) + p.gpu_budget_mb + p.overhead_mb;
        for (uint64_t tb : kTbCacheSteps) {
            if (tb > p.tb_cache_mb && rest + tb <= limit && addressable(chosen, tb)) p.tb_cache_mb = tb;
        }
    }
    if (in.tb_cache_max_mb) p.tb_cache_mb = std::min(p.tb_cache_mb, in.tb_cache_max_mb);
    // The hostmem BAR is guest-physical address space for mapping Venus
    // blobs; it is not allocated up front. Kept moderate to limit host VA use.
    p.vulkan = in.vulkan && chosen >= kVulkanMinGuestMb;
    p.hostmem_mb = p.vulkan ? (chosen >= 4096 ? 4096 : 2048) : 0;
    if (in.vulkan && !p.vulkan) p.notes.push_back("Vulkan is off: it needs a larger Linux than fits this device");
    return p;
}

const char* pressure_level_name(PressureLevel l) {
    switch (l) {
        case PressureLevel::Normal: return "normal";
        case PressureLevel::Warning: return "warning";
        case PressureLevel::Critical: return "critical";
    }
    return "normal";
}

PressureLevel headroom_level(uint64_t limit_mb, uint64_t available_mb, PressureLevel current) {
    // With an app limit of 3 GiB or more: warning under 384 MiB, critical
    // under 160 MiB, back to normal above 1 GiB.
    const uint64_t margin = safety_margin_mb(limit_mb);
    if (available_mb < margin * 5 / 12) return PressureLevel::Critical;
    if (available_mb < margin) return PressureLevel::Warning;
    if (available_mb > margin * 8 / 3) return PressureLevel::Normal;
    return current;
}

PressureActions pressure_actions(PressureLevel level, uint64_t guest_mb, uint64_t used_guest_mb) {
    PressureActions a;
    if (level == PressureLevel::Normal) {
        // Return the balloon to the guest.
        a.balloon_target_mb = guest_mb;
        return a;
    }
    a.release_ui_caches = true;
    a.drop_guest_caches = true;
    // Inflate the balloon down to what the guest actually uses plus slack,
    // never below half the configured size.
    uint64_t slack = level == PressureLevel::Warning ? 768 : 256;
    uint64_t floor = guest_mb / 2;
    uint64_t target = used_guest_mb + slack;
    if (target < floor) target = floor;
    if (target > guest_mb) target = guest_mb;
    a.balloon_target_mb = target;
    if (level == PressureLevel::Critical) {
        a.flush_disks = true;
        a.notify_user = true;
        a.throttle_downloads = true;
    }
    return a;
}

}  // namespace ideck
