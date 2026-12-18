# Performance

## Targets (from the brief; not achievements)

| | Target |
|---|---|
| Render resolution | 720p (default `1280x720`) |
| Refresh rate | 60 Hz by default; 30 and 120 Hz selectable (120 on ProMotion displays) |
| Baseline | 30 FPS where the game and compatibility layers allow |
| Stretch | 60 FPS |
| Audio | stable, with no underruns |
| Input | responsive. Controller packets travel on their own channel, outside the request path. |

**No iPad measurements exist yet.** Nothing below estimates FPS.

## What iDeck measures

| Metric | Source | Shown in |
|---|---|---|
| Game FPS, frame time | MangoHud inside Linux (Vulkan layer) | over the game (Settings › FPS overlay) |
| Guest CPU %, per core | agent `/proc/stat`, every 2 s | Performance, Runtime |
| Guest memory | agent `/proc/meminfo` | Performance |
| iDeck footprint, headroom | `task_vm_info.phys_footprint`, `os_proc_available_memory()` | Performance |
| Memory pressure and actions taken | DispatchSource memory pressure plus headroom thresholds | Performance |
| Thermal state | `ProcessInfo.thermalState` (exact temperatures are not exposed to apps) | Performance |
| Battery and drain rate | `UIDevice.batteryLevel` over time | Performance |
| GPU utilisation | **not measurable**: iPadOS exposes no API, so iDeck shows none | — |
| CPU micro-benchmarks | `ideck-bench` in the guest | Performance › CPU benchmark |
| Floating-point instructions against hardware | `ideck-fpcheck` in the guest (agent `fpcheck.run`) | Settings › Advanced, `ideck.log` |

## Optimisations implemented

- **Memory:** jetsam-aware guest sizing; a bounded TCG cache; balloon with free-page reporting; on pressure the guest drops caches, the balloon inflates, disks sync and UI caches are released. Journald runs in RAM; `vm.swappiness=0`.
- **Native floating point** (build 38; on again from build 43 behind a guard, not yet run on a device): the embedded QEMU carries iDeck's engine patch. Linux's floating-point and vector math instructions run on the iPad's CPU instead of in QEMU's software routines. In CI, floating-point loops ran 2.4–7.3× faster and all 189 instruction patterns gave the same bits as real hardware. See [CPU_ENGINE](CPU_ENGINE.md#native-floating-point-build-38).
- **Fast process switching** (build 38; on again from build 43 behind a guard, not yet run on a device): QEMU keeps the kernel's address translations when Linux switches between programs instead of rebuilding all of them. In CI a switch went from 99 µs to 29 µs. See [CPU_ENGINE](CPU_ENGINE.md#process-switches-build-38).
- **CPU:** MTTCG; the `neoverse-n1` model avoids PAuth/SVE emulation costs (V1, N2 and A710 start with `pauth=off,sve=off` since build 28); performance profiles set 2, 4 or 6 vCPUs; the agent's input path runs on its own thread.
- **Kernel:** `mitigations=off nowatchdog kpti=0 transparent_hugepage=never`. `kpti=0` (build 28 / runtime 0.1.9) made system calls 7× faster in CI; see below.
- **Steam's UI only while it is on screen** (build 29 / runtime 0.1.9; in the guest agent from runtime 0.1.11, which halved its own overhead, see [STEAM](STEAM.md#steams-ui-only-while-it-is-on-screen)):
  - Steam's windows are minimised while the iPad shows iDeck's screens or a game, so Chromium stops drawing them.
  - `steamwebhelper` runs at nice 19 during games.
  - CI, sign-in window: guest CPU 22.5% shown, 13.5% hidden, 18.5% shown again (4 vCPUs, 60 s averages).
  - Details in [STEAM](STEAM.md#steams-ui-only-while-it-is-on-screen).
- **No second Steam install after setup** (runtime 0.1.9): the bootstrap keeps Steam's package files and its installed-manifest copy. The client's first start now skips the 574 MB re-download and the 5–7 minutes of extraction.
- **TCG cache sized from memory headroom** (build 31): up to 1 GiB instead of 384 MiB, which cut cache flushes about fourfold in CI. See [below](#tcg-cache-flushes-measured-in-ci).
- **Steam's UI on every vCPU** (runtime 0.1.10):
  - Steam's `steamrtarm64/steamwebhelper.sh` runs `taskset 0x7c`, pinning the whole Chromium UI to CPUs 2–6 (Steam Frame's big cores). In the VM that is 2 of 4 vCPUs, 4 of 6, and no CPU at all with 2.
  - `ideck-steam-launch` puts `/usr/lib/ideck/steam-path` first in Steam's PATH. Its `taskset` starts the web helper unpinned and passes every other call to util-linux. This keeps working after Steam updates itself.
  - CI: `Cpus_allowed_list` of the web helper is 2-3 pinned and 0-3 with the override. The sign-in window after a Steam restart took 90.7 s pinned and 79.0 s unpinned in GPU mode, and 66.6 s against 66.5 s with the software UI. The sign-in screen does little work in parallel; the library does more.
- **GPU:** zero-copy SPICE GL scanout into an MTKView, presented at the chosen refresh rate.
- **Refresh rate** (build 38 with runtime 0.1.14): Settings › Display offers 30, 60 and, on ProMotion displays, 120 Hz. Linux's X server paces its programs at that rate and the Metal view presents at it.
  - Until build 36 the setting had no effect: the view always presented at 60 and Linux ran at its default mode. An earlier version of this page said the view presented at 120; the code said 60.
  - 120 Hz lets a game that can draw more than 60 frames a second show them. It does not make anything draw faster, and Steam's own interface then tries to animate at 120, which costs CPU. 60 stays the default.
- **Storage:** raw sparse images with `discard=unmap`, `detect-zeroes=unmap`, `aio=threads`; no qcow2 overhead; APFS clones for snapshots.
- **Background work:** apt/man/fstrim timers are masked, and no desktop environment runs.
- **Thermal:** the profile is user-selectable. Automatic throttling based on `thermalState` is a planned extension, not implemented.

## Host baseline (measured in this session)

`ideck-bench` built natively for Windows x86-64 and run on the development PC
(Intel Core i5-14600K, 20 threads). This **is not iPad data**; it is the native
reference point for the same code.

| Benchmark | Result |
|---|---|
| int_single | 2344 Mops/s |
| fp_single (384×384 matmul) | 9692 MFLOP/s |
| int_multi (20 threads) | 16110 Mops/s (6.87× single) |
| mem_bandwidth (memcpy 64 MiB) | 4590 MB/s |
| mem_read | 8710 MB/s |
| mem_latency (random, 64 MiB) | 106.7 ns |
| ipc | 9.67 Gops/s |
| syscall, jit_translate | not measured on Windows |

## Guest under TCG (measured in CI, not an iPad)

The same benchmark inside the guest under QEMU 8.2 TCG on a GitHub
`ubuntu-24.04-arm` runner (run 42999579844, 4 vCPU, `neoverse-n1` model):

| Benchmark | TCG guest | Note |
|---|---|---|
| int_single | 2698 Mops/s | integer code translates efficiently |
| fp_single | 220 MFLOP/s | soft-float helpers: the main FP bottleneck |
| int_multi (4 vCPU) | 10171 Mops/s (3.77×) | MTTCG scales |
| mem_bandwidth (memcpy) | 366 MB/s | byte-wise helper copies |
| mem_read | 3702 MB/s | |
| mem_latency | 523 ns | softmmu TLB walk on misses |
| syscall | 25.4 µs | full exception round trip |
| ipc | 2.16 Gops/s | |
| jit_translate | 14.1 µs per block cold, 0.37 µs warm | |

Booting to the agent took 34 s. These describe TCG on a Neoverse server
core. An M5 run is needed for iPad figures, and FP/memcpy-heavy games will
feel these costs most.

## Kernel page-table isolation: `kpti=0` (runtime 0.1.9, measured in CI)

**Cause.**
- Linux 6.12 decides KPTI in `unmap_kernel_at_el0()`. When KASLR is active and the CPU lacks E0PD, it forces KPTI on, and only afterwards looks at `mitigations=off`.
- QEMU's `virt` machine passes a KASLR seed, and QEMU's `neoverse-n1` and `neoverse-v1` models have no E0PD.
- With KPTI on, every switch between user and kernel mode changes the ASID in TTBR1. QEMU's TCG does not model ASIDs, so each change flushes its whole soft TLB.
- The `kpti=0` boot parameter overrides this.

**Evidence.** The agent now reports the kernel's own message (on device: the `guest agent ready` line in `ideck.log`):
- without the parameter: `CPU features: kernel page table isolation forced ON by KASLR`;
- with it: `… forced OFF by kpti command line option`.

**A/B run** (`runtime.yml` run 43218566550): GitHub `ubuntu-24.04-arm` runner, Ubuntu's QEMU 8.2 TCG, 4 vCPU, 4 GiB. No provisioning (`ideck.noprovision`). The kernel command line was identical apart from the change, with `mitigations=off nowatchdog` in both, as on the device since build 24. One run each.

| Benchmark | N1, KPTI on (as before) | N1, `kpti=0` | Change | V1 `pauth=off,sve=off`, `kpti=0` |
|---|---|---|---|---|
| Boot to agent | 33.2 s | 21.8 s | −34% | 22.1 s |
| syscall (`getppid`) | 20,689 ns | 2,907 ns | **7.1× faster** | 2,822 ns |
| mem_latency (random, 64 MiB) | 426 ns | 206 ns | 2.1× faster | 195 ns |
| mem_bandwidth (memcpy) | 388 MB/s | 1,106 MB/s | 2.9× | 913 MB/s |
| mem_read | 3,608 MB/s | 4,460 MB/s | +24% | 4,390 MB/s |
| int_single | 2,751 Mops/s | 2,924 Mops/s | +6% | 2,965 Mops/s |
| fp_single | 198 MFLOP/s | 158 MFLOP/s | −20% (see below) | 163 MFLOP/s |
| int_multi (4 threads) | 3,700 Mops/s | 3,160 Mops/s | −15% (see below) | 2,893 Mops/s |

**Reading the numbers.**
- System calls, memory latency and memcpy move the most. With KPTI, the timer interrupts alone flushed the TLB many times a second.
- KPTI has no mechanism that touches `fp_single` or `int_multi`. Their changes look like runner noise: the full boot test of the same image measured `int_multi` at 6,299, and 0.1.8's at 6,673.
- V1 without PAuth/SVE is in the same range as N1, so N1 stays the default.

**Full boot test, same runtime** (0.1.8 → 0.1.9, both with Steam installed during the test):
- syscall: 22,426 → 2,550 ns.
- Boot to agent: 32.3 → 22.7 s.
- Setup (Steam, FEX RootFS, self-test): 485 → 445 s, even though setup now also decodes the VZ packages.
- **Steam UI:**
  - 0.1.8: CI showed only "Steamwebhelper is not responding" while the client re-downloaded and extracted itself.
  - 0.1.9: Steam's real sign-in window was on screen about 156 s after Steam started. Screenshots are 2 min apart, so it may have appeared earlier. The QR code is blanked in the copy below.

![Steam sign-in window in the CI guest, runtime 0.1.9](images/ci-runtime-0.1.9-steam-signin.png)

These are CI numbers on a Neoverse server core. The iPad gets `kpti=0` from build 28 with any runtime, and its `guest agent ready` line shows whether KPTI is off.

## TCG cache flushes (measured in CI)

QEMU translates guest code into a fixed buffer (`-accel tcg,tb-size=`). When the buffer is full, QEMU flushes all of it: every vCPU stops, and all code is translated again (14.9 µs per block cold in `ideck-bench`).

**Counted** with QMP `x-query-jit` in `runtime.yml` boot tests on 2026-11-22: 4 vCPUs, 4 GiB guest, software-rendered Steam UI. Runs 45019070085, 45023348581 and 45023361147.

| Cache | Flushes by Steam's sign-in window | Flushes after the UI test and two Steam restarts (about 10 min later) |
|---|---|---|
| 384 MiB (iPad up to build 30) | 19 | 35 |
| 1024 MiB | 5 | 9 |
| 2048 MiB | 2 | 4 |

**What CI does and does not show.** The CI timings hardly changed: time to the sign-in window was 66.6 s at every size, and the benchmark stayed in its usual range. On the server CPU, a flush is cheap compared with the rest of the work. On the iPad, each flush lands while you use Steam's UI, and its code then has to be translated again. That matches the periodic near-freezes reported on the device.

**Build 31** plans the cache from the memory headroom: 512, 768 or 1024 MiB, whichever still fits the limit. The iPad run of build 30 had 11 GB of headroom (limit 12288 MiB, footprint about 1.1 GB).

**Why not 2 GiB.** The cap is 1024 MiB because split-wx maps the buffer twice, and iDeck runs without the extended-virtual-addressing entitlement. The boot log now records the address space (`address space with Linux running:`), so 2 GiB can be decided on device data.

**On the iPad the cache is 384 MiB (build 41).** With 1 GiB, builds 38 and 40 never ran translated code on iPadOS 27.2: StikDebug has to make the whole cache executable page by page, and that did not work at 1 GiB ([TEST_RESULTS](TEST_RESULTS.md), device runs of 2026-11-24). 384 MiB is the size that ran. The flush counts above therefore apply to the iPad again until a larger size is shown to work there; the log line `jit memory: executable …` records where the cache lands.

**Build 43 picks the size from a measurement.** One cause is known that stops a large cache: StikDebug 3.2.2 writes each page address with nine hex digits (`JSDebugSupport.swift`, `fillAddress`), so a cache mapped at 64 GiB or above is never prepared. Whether that is what stopped 1 GiB is not known, because builds 38 and 40 did not log where the cache was. Before QEMU starts, iDeck now maps and unmaps 1 GiB, 768 and 512 MiB the way QEMU does and looks at the addresses (`JITCachePlan`):
- 1 GiB would be mapped at 64 GiB or above: the address limit explains the failure, and the largest size that stays below is used.
- 1 GiB would be mapped below 64 GiB: something else stopped it, and the cache stays at 384 MiB.
- A larger size that does not run is recorded, and the next start goes back to 384 MiB.
- While the engine options are on their first try the cache stays at 384 MiB, so a start that fails has one possible cause.

The log has the evidence either way: `jit cache: up to …`, `address ranges before QEMU starts: …`, `jit memory: N of M pages carry the debugger's mark`, and `jit after 3 min: … TB flush count N` (also after 10, 30 and 60 minutes), which is the first count of flushes on the device.

## CPU model `max` and glibc `memcpy` (CI, 2026-11-23)

`ideck-bench` is a static musl binary, so its `mem_bandwidth` never measured glibc. The new `mem_copy_glibc` result times a Python buffer copy, which goes through glibc's `memcpy`/`memmove`. With FEAT_MOPS (QEMU's `max` model), glibc 2.41 uses CPYP/CPYM/CPYE, which QEMU implements with a host memmove.

Run 45183440240, `--bench-only` boots, 4 vCPUs, `kpti=0`:

| | n1 | max (PAuth/SVE/SME off) | n1 again |
|---|---|---|---|
| mem_copy_glibc | 2,698 MB/s | **3,843 MB/s** | 2,732 MB/s |
| mem_bandwidth (musl) | 852 | 886 | 891 |
| int_single | 2,902 | 3,070 | 2,597 |
| fp_single | 158 | 182 | 162 |
| mem_latency | 210 ns | 227 ns | 202 ns |

So glibc copies are about 40% faster on `max`. The other differences are within run-to-run noise. Steam on `max` needs a full boot test before it can become the default.

## Lean Chromium options: no gain (CI, 2026-11-23)

Tested: `-cef-disable-site-isolation -cef-force-opaque-backgrounds -cef-disable-js-logging -cef-disable-logging`, all accepted by the ARM64 client.
- In an A/B within one VM (run 45183440240), the sign-in window took 60.5 s without them and 60.6 s with them.
- The web helper used 7 processes and 1534 MB without them, and 8 processes and 1450 MB with them.
- Not used.

## What Steam uses when nothing happens (CI, runtime 0.1.14)

Run 45356882414: 4 vCPUs, software-drawn UI, engine options on, Steam at its sign-in window. Measured by the agent's `top`, in percent of one vCPU:

| Program | CPU | Notes |
|---|---|---|
| `steamwebhelper` (7 processes) | 16.6 to 16.8% | browser process 9.2%, renderer 4.6%, GPU process (the software compositor) 2.8% |
| `steam` (the client, 44 threads) | 10.8 to 14.4% | |
| `ideck-agent` | 4.8 to 5.6% | partly the measurement itself |
| Xorg | 1.0% | |

- All of Linux together: 7.7 to 8.9% of the 4 vCPUs.
- Minimising the window did not lower it: 10.8% while away, 8.8 and 9.0% while visible. At the sign-in window the idle work is not drawing.
- From runtime 0.1.16 the agent walks through `/proc` once per round instead of twice while nothing is asked of it. CI could not show the difference: 1.4 to 2.4% of a vCPU before (run 47658279491) and 2.4 to 3.2% after (run 47665554506), on a machine where Steam's own idle figures were about twice as high. The `top` that measures it is part of the figure.
- The sign-in window came 60.5 s after a restart. By then QEMU had thrown away 129,810 of 893,319 translated blocks (`tb_invalidate`): V8 rewrites the machine code it generates, and each rewrite costs the translations of that page.

## Chromium and V8 switches for Steam's UI: none is faster (CI, 2026-12-04)

Run 47438014152 (4 vCPUs, software-drawn UI, engine options on). `steam-path/taskset` can append extra switches to `steamwebhelper` (`IDECK_STEAM_WEBHELPER_ARGS`, empty by default). The boot test restarted Steam once per switch set and measured:
- the time to the first frame and to the settled sign-in window;
- the CPU time all web helper processes had used shortly after that;
- what typing 150 letters into the account-name field costs: CPU time of `steam`, `steamwebhelper` and Xorg in the 25 s from the first key, less what 25 s cost idle just before. The keys arrive at about 10 per second and nothing is submitted.

| Extra switches | First frame | Window | Web helper CPU since start (measured at) | Typing: extra CPU | Typed text on screen |
|---|---|---|---|---|---|
| none | 54.8 s | 60.9 s | 79.8 s (88.0 s) | 38.7 s | yes |
| `--js-flags=--jitless` | 60.5 s | 66.5 s | 82.2 s (93.6 s) | 35.0 s | **no** |
| `--in-process-gpu` | 56.5 s | 56.5 s | 76.9 s (83.5 s) | 39.1 s | yes |
| `--disable-lcd-text --force-prefers-reduced-motion --disable-smooth-scrolling` | 54.7 s | 60.7 s | 75.0 s (87.8 s) | 39.9 s | yes |
| none, again | 60.5 s | 66.6 s | 81.1 s (93.6 s) | 36.9 s | yes |

- **Noise.** The screen is looked at about every 6 s, so the times come in steps (54.7 or 60.5 s). The two runs without switches are one step apart, and their typing cost differs by 1.8 s. Nothing in the table is outside that.
- **Without V8's JIT compilers** the start was not faster, and the typed letters were still not on screen 9 s after the last key. The JIT stays on.
- **`--in-process-gpu`** saves one process (6 instead of 7) and nothing else.
- **The drawing switches** changed neither the window time nor the typing cost. The web helper had used 6% less CPU by the time the window stood (75.0 s against 79.8 s): one sample each, not enough to act on.
- **`--js-flags=--no-maglev --no-turbofan`** did not run: that restart was the fifth in 15 minutes and systemd refused it (see [STEAM](STEAM.md#restarts-and-the-start-limit)). It ran in the next run, below.
- **One typed letter costs about a quarter of a second of CPU** in the web helper here (37 to 39 s for 150 letters); `steam` and Xorg add 1 to 3 s in total. That is what "Steam is slow" is made of on an emulated CPU.
- Idle, the web helper used 9.6 to 13.3 CPU-seconds per minute and `steam` 6.2 to 6.7.
- Steam's own command line already contains `--enable-smooth-scrolling`, `--disable-gpu-compositing` and `--disable-component-update`.

**Run 47564480517** (commit c31812f, the published runtime 0.1.15). This CI machine was faster (Linux booted in 15.2 s instead of 23.3 s), so compare within one run only.

| Extra switches | Window | Web helper CPU since start (at 63.3 s) | Typing: extra CPU | Typed text on screen |
|---|---|---|---|---|
| none | 36.3 s | 33.9 s | 27.0 s | yes |
| `--js-flags=--no-maglev --no-turbofan` | 36.3 s | 34.2 s | 31.4 s | **the first 5 of 150 letters** |
| none, again | 36.3 s | 34.4 s | 27.6 s | yes |

- **Without V8's optimising compilers** the start cost the same, and typing fell behind: 9 s after the last key the field showed 5 letters. The renderer's main thread was at 98.5% of a vCPU.
- **Where a keystroke goes** (the two runs without switches, sampled for 12 s while 10 letters per second arrive, in percent of one vCPU):

| Process | Thread | CPU |
|---|---|---|
| renderer | main thread (JavaScript, layout, paint) | 65 to 70% |
| renderer | Compositor | 16.5 to 17.8% |
| renderer | pool threads (raster and others) | 23% |
| renderer | IO thread | 10.5 to 10.9% |
| browser process | main thread | 20 to 21% |
| browser process | IO thread | 11.7 to 12.3% |
| GPU process (the software compositor) | VizCompositorThread | 19.8 to 21.1% |
| GPU process | IO thread | 5.4 to 5.5% |
| `steam` | all threads | 6.6 to 10.9% |

  - Together about 1.8 vCPUs for 10 letters per second: 0.18 s of CPU per letter on this machine.
  - A good third of it is the renderer's main thread, a third is drawing (compositor, raster, display compositor), and a quarter is passing each frame between three processes (the IO threads and the browser's main thread).
  - There is no single hot spot for a switch to remove. What all of it scales with is the speed of the emulated CPU: the engine options and the TCG cache size, which have not run on the iPad yet.

No switch became a default.

## Four more kernel parameters (CI, 2026-12-06, runtime 0.1.16)

Run 47658279491 (commit 851ccba; 4 vCPUs, engine options on). The boot test booted the same image once per parameter with only `ideck-bench` running, then with several together. One boot per row unless two values are shown.

| Added to the kernel command line | syscall | page_fault | wake_other_cpu | mem_latency |
|---|---|---|---|---|
| nothing | 1,756 and 1,805 ns | 8,547 and 8,417 ns | 27.8 and 25.5 µs | 166 and 169 ns |
| `randomize_kstack_offset=off` | **1,548** | 8,669 | 25.9 | 170 |
| `psi=0` | 1,738 | 8,412 | **23.5** | 167 |
| `cgroup_disable=memory` | 1,792 | **8,051** | 27.4 | 171 |
| `arm64.nolva` | 1,759 | 8,481 | 26.6 | 163 |
| `audit=0` | 1,795 | 8,488 | 26.8 | 169 |
| `init_on_alloc=0` | 1,747 | 8,795 | 27.2 | 165 |
| `hardened_usercopy=off` | 1,785 | 8,340 | 27.4 | 160 |
| `apparmor=0` | 1,831 | 9,099 | 26.8 | 159 |
| all of these but `cgroup_disable=memory` | 1,584 and 1,588 | 8,153 and 8,436 | 23.0 and 24.0 | 162 and 159 |
| all eight | 1,538 | **7,544** | 24.1 | 157 |

- **`randomize_kstack_offset=off`: a system call is 12% cheaper.** The kernel otherwise moves its stack by a random amount on every system call. Like the mitigations that are already off, this is a protection of the guest kernel against the guest's own programs.
- **`psi=0`: waking a thread on another CPU is about 10% cheaper.** Pressure accounting runs at every sleep and wake-up, and nothing in the runtime reads it.
- **`cgroup_disable=memory`: a page fault is 5 to 10% cheaper.** No unit in the runtime sets a memory limit.
- **`arm64.nolva`** gives programs 48-bit instead of 52-bit addresses, so every page table walk in QEMU has four levels instead of five. The benchmark shows little: 157 to 163 ns per random load with it, 159 to 171 ns without.
- **`audit=0`, `init_on_alloc=0`, `hardened_usercopy=off`:** nothing outside the spread of the two unchanged boots. Not used.
- **`apparmor=0` removes nothing:** the kernel then starts SELinux in AppArmor's place (`LSM: initializing lsm=…,selinux,…`). Not used.

**Steam as a whole did not change.** Whole boots with Steam, same run:

| Kernel command line | Steam start to sign-in window | Typing 150 letters: extra CPU | Of that, in the kernel |
|---|---|---|---|
| as before | 35.3 and 32.3 s | 24.3 and 26.6 s | 5.0 and 3.8 s |
| seven parameters (all but `cgroup_disable=memory`) | 35.6 and 35.4 s | 22.5 and 21.9 s | 3.7 and 3.5 s |
| all eight | 32.9 s | 25.0 s | 4.1 s |

- The screen was looked at every 3 s in this run, so the window times come in steps, and both steps occur on both sides.
- About 15% of the CPU time of typing is spent in the kernel. A kernel that is 10% cheaper per call moves the total by 1 to 2%, which is less than two equal runs differ.

**Default from runtime 0.1.16:** `randomize_kstack_offset=off psi=0 arm64.nolva cgroup_disable=memory`. The words are in the runtime's manifest, so the iPad gets them with the runtime update, without a new app build. `core/src/qemu_args.cpp` (what CI boots) and `tools/make_manifest.py` (what the iPad boots) hold the same list, and a test compares them.

## Steam's first start after a boot, and disk read-ahead: no gain (CI, 2026-12-06)

The boot test restarts Steam with everything still in Linux's file cache. The first start after the iPad boots Linux has nothing in memory, so the test now also empties the file cache once and starts Steam again (`cold` in `light_ab`). The time is from the start request to the settled sign-in window.

| Run | Warm restart | Start with an empty file cache |
|---|---|---|
| 47658279491 | 28.4 and 28.4 s | 34.6 s |
| 47665554506 (a slower machine) | 53.2 and 53.2 s | 61.0 and 62.5 s |

- **A first start costs 6 to 9 s more here.** It reads 464 MiB in 5,969 requests (98 MiB from the system disk, 366 MiB from the data disk with Steam on it).
- **Reading is not the only cost.** QEMU keeps a translation for the memory page the code was in. Once the file cache is emptied, the same code comes back in other pages and is translated again. Run 47667453709 counted the translations QEMU discarded per start: 27,691 to 42,825 in three warm restarts, and 56,565, 1,009,673, 698,425, 653,051 and 303,138 in the five cold ones.

**A larger read-ahead does not help** (run 47665554506; Linux reads ahead 128 KiB by default):

| Read-ahead on both virtual disks | Window | Read requests | Read |
|---|---|---|---|
| 128 KiB (default) | 61.0 and 62.5 s | 5,969 and 5,988 | 464 MiB |
| 512 KiB | 63.9 s | 3,482 | 565 MiB |
| 2,048 KiB | 65.5 s | 2,871 | 682 MiB |
| 8,192 KiB | 60.9 s | 2,917 | 816 MiB |

Fewer and larger requests, more data read that Steam never asked for, and no start outside the two default runs. The read-ahead stays at Linux's default, and the test keeps one cold start.

## Where QEMU's own time goes, and its jump cache: no time gained (CI, 2026-12-06)

A host profile of QEMU (`perf`, run 47667470059) while Steam restarts and while 150 letters are typed into its sign-in form:

| Share of all samples | Steam restart | Typing |
|---|---|---|
| Translated guest code | 42% | 44% |
| QEMU's own code on the vCPU threads | 49% | 49% |
| of that: finding the translation a computed branch goes to (`helper_lookup_tb_ptr`) | 13.9% | 9.1% |
| of that: the hash table behind it (`qht_lookup_custom`) | 7.4% | 13.7% |

- **Half of the CPU is not the guest's code.** The largest single cost is the lookup after every return and every call through a pointer, and the hash table it falls back to when the vCPU's jump cache misses.
- Two engine patches (0003 and 0004) lower the misses: from 16.5–16.7% of lookups to 13.9–14.3% while typing, and to 9.6–9.9% with caches four times the size.
- **Steam did not get faster by it.** Booted on one machine with the per-process caches on and off, twice each: window after 61.5 and 61.7 s against 61.8 and 59.9 s; typing 34.1 and 32.6 against 34.3 and 39.6 CPU-seconds (run 47674005137). With the larger caches: 33.0 and 32.9 s against 33.2 and 31.9 s; 21.8 and 22.6 against 26.4 and 22.7 CPU-seconds (run 47674008655).
- The app does not switch them on. The tables and what the patches do are in [CPU_ENGINE](CPU_ENGINE.md#branch-targets-the-jump-cache-measured-in-ci-not-switched-on).

## What Steam's web helper does: Chromium's own trace (CI, 2026-12-07)

Steam's UI is Chromium (CEF, Chrome 126, V8 12.6). Chromium can record what each of its threads does. The boot test can now make it do so (`runtime.yml`, input `steam_trace`; `TRACES` in `tools/ideck_host.py`):

- Steam is restarted with `--trace-startup=<categories> --trace-startup-file=/home/deck/ideck-trace-<name>.json --trace-startup-duration=<seconds> --trace-startup-format=json`. The switches reach `steamwebhelper` the way every extra switch does (`steam.configure`, `webhelper_args`).
- Chromium writes the file itself. After the shutdown the harness reads it out of the data disk image with `debugfs`, without mounting anything, and keeps it as `trace-<name>.json.gz` in the boot test's artifact.
- The file opens in Chrome's `chrome://tracing` and in the Perfetto UI. The scripts used for the tables below read the JSON directly.

**The CPU profiler changes what it measures.** With the category `disabled-by-default-v8.cpu_profiler` V8 reports every function it compiles or takes from its cache to the profiler and works out source positions for it. On one machine (run 47697252810):

| Start | Sign-in window after |
|---|---|
| not traced, four times | 50.2 to 54.7 s |
| traced with the profiler, twice | 118.9 and 125.0 s |

In the profiled traces script compilation alone adds up to 59 s, more than a whole normal start. A profiled trace tells which JavaScript functions run. It does not tell how long compilation takes, and the first reading of it here ("21 of 47 s of a start are script compilation", run 47692708871) was wrong for that reason. Traces that are timed leave the profiler out.

**Typing into the sign-in form is partly a quirk of that page** (run 47692708871, profiled, 150 letters in 16 s):

- The page's main thread was busy 89% of the time: JavaScript 41%, tasks without a name 12%, event dispatch 8%, layout 6%.
- The page was drawn 292 times, 18 times per second.
- The JavaScript functions with the most time are the ones that build a QR code (`getLostPoint`, and the arithmetic under it). Steam's sign-in window shows a QR code and builds it again for every typed letter.
- So the typing test measures layout and drawing of a form plus a QR code per letter. It is still the same work before and after a change, which is what it is used for, but it says little about the library.

**What a start loads** (the same in four traced starts of two runs):

| Script | JavaScript | What V8 does with it at a start |
|---|---|---|
| `sp.js` | 16.2 MB | compiles all of it and builds a 37.9 MB cache of the result, at every start |
| `libraries~e8c5e5be4.js` | 2.8 MB | takes 4.8 MB of compiled code from Chromium's code cache |
| `libraries~00299a408.js` | 0.7 MB | takes 1.2 MB from the cache |
| `library.js` | 0.5 MB | takes 1.6 MB from the cache |
| three localization files | 1.2 MB | take 2.4 MB from the cache |

- A browser normally compiles a function when it is first called. Steam's pages run with Chromium's setting "compile everything and cache it": in Chromium 126 a full ("eager") compile comes from that setting only (`kFullCodeWithoutHeatCheck` in `v8_code_cache.cc`).
- For `sp.js` the cache was never used. Every one of these starts compiled it in full and built the 37.9 MB cache again. The next section has the reason and the change.
- **`--v8-cache-options=none` does nothing here** (run 47697252810): the window came after 50.2 and 51.6 s with it, 54.7 and 51.7 s without, and typing cost 38.6 and 38.1 against 38.0 and 38.3 CPU-seconds. The switch was on the browser process's command line, and the trace of that start still shows the three scripts taking their code from the cache. In Chromium's own source the switch would stop exactly that, so Steam's build sets the option itself.

## Steam's main script is kept compiled: Chromium's cache limit (CI, 2026-12-07, runtime 0.1.17)

**Why the compiled code was thrown away.** From Chromium 126's source:

- One entry of a disk cache may be an eighth of the cache's limit at most (`kMaxFileRatio` in `net/disk_cache/simple/simple_backend_impl.cc`).
- Without a switch the limit follows the free space of the disk (`PreferredCacheSizeInternal` in `net/disk_cache/cache_util.cc`):

| Free space on the disk | Limit of one cache | Largest entry |
|---|---|---|
| 0.8 to 2 GiB | 80 to 200 MiB | 10 to 25 MiB |
| 2 to 19.5 GiB | 200 MiB | 25 MiB |
| above 19.5 GiB | 1% of it, 320 MiB at most | 25 to 40 MiB |

- The compiled form of `sp.js` is 34,352,000 bytes on disk (32.8 MiB; the profiled traces above made 37.9 MB of it). Chromium's own limit lets that in from about 26 GiB of free space.
- CI's data disk is 24 GB. The iPad's is 24 GiB at first, 8 GiB on a nearly full iPad, and grows in steps when it is 85% full (`core/src/storage.cpp`). So on both the script was compiled at every start and its code thrown away. On a PC with a large disk it is kept.

**Measured** with `--disk-cache-size` added to `steamwebhelper` (run 47708045298, one machine, 4 vCPUs, software-drawn UI). The time is from the start request to the settled sign-in window. Jump lookups are QEMU's count for that start: how much guest code ran, whatever the speed of the machine.

| Start, in this order | Switch | Window | Jump lookups |
|---|---|---|---|
| `base` | none | 28.6 s | 943 million |
| `big` (compiles and keeps the code) | 1 GiB | 27.1 s | 959 million |
| `big-again` | 1 GiB | 19.5 s | 659 million |
| `big-third` | 1 GiB | 20.9 s | 656 million |
| `cold-big` (Linux's file cache emptied) | 1 GiB | 27.2 s | 687 million |
| `none` | 1 byte | 17.9 s | 655 million |
| `none-again` | 1 byte | 19.4 s | 661 million |
| `rewarm` | none | 17.9 s | 645 million |
| `cold` (file cache emptied) | none | 25.5 s | 668 million |
| `base-again` | none | 18.0 s | 657 million |

- **A warm start took 17.9 to 20.9 s instead of 27.1 to 28.6 s**, about a third less. Earlier runs on machines as fast had 25.5 to 28.6 s warm.
- **A start with nothing in memory took 25.5 and 27.2 s.** Earlier runs on machines as fast had 33.2 and 34.6 s.
- **About 30% less guest code runs.** Every start of the six runs before this one counted 934 to 1,043 million jump lookups, on fast and slow machines. With the entry in the cache it is 645 to 687 million.
- **The entry stays once it is in.** Chromium checks the size when it writes an entry, not when it reads one. The starts without the switch after `big` took the code from the cache too, and a limit of one byte did not remove it. That is why the rows after `big-third` say nothing about a cache that is switched off.
- Three traces without the profiler in the same run show `sp.js` taken from the cache each time: 1.0 s on a helper thread to read the code, then 1.5 s to run the script.
- Typing 150 letters cost 28.7, 25.2 and 28.4 CPU-seconds. The cache has no part in it.
- After the run Steam's whole cache folder (`config/htmlcache`) held 228 files and 59.5 MB. The code cache's entries: 34.4 MB, 4.8 MB, 1.7 MB, 1.6 MB, 1.2 MB and smaller ones.

**What is left of a start** (trace `start-big`, no profiler; the web helper starts 3 to 4 s after the start request, and the trace begins there):

| Seconds of the trace | The page's main thread |
|---|---|
| 0 to 2 | not started yet; the browser process sets itself up |
| 2 to 4 | 40% busy: loads the first page |
| 4 to 6 | 83%: reads the scripts, parses the 2.8 MB style sheet |
| 6 to 12 | 98%: runs Steam's JavaScript, which builds the window; layout |
| 11.2 and 11.8 | first paint, and the paint Chromium calls meaningful |
| from 13 | idle |

About 8.7 s of one thread's work, nearly all of it running Steam's JavaScript and laying out the page. The other threads have little to do, so more vCPUs would not shorten it.

**Default from runtime 0.1.17:** `steam-path/taskset` gives `steamwebhelper` `--disk-cache-size=536870912`.

- 512 MiB for each of the two caches (pages, and compiled code), so one entry may be 64 MiB: room for a main script nearly twice the size.
- The caches may grow to 512 MiB each instead of 200 MiB. They held 59.5 MB after the test.
- The first start after the runtime update compiles the script once more and keeps the code. The starts after it take it from the cache.
- The switch comes after Steam's own switches. A CI run's extra switches (`webhelper_args`) come after it, so `--disk-cache-size=0` gives Chromium's own limit back.
- The boot test now lists Steam's cache folder after every run that saw the window (`steam-htmlcache-files.txt`, `htmlcache` in `report.json`) and marks the step failed if the code cache has no entry of 16 MiB or more.

**The release run agrees** (run 47715513817, runtime 0.1.17 as published, a slower machine: Linux up in 20.7 s). Here the switch was on from Steam's very first start, the one that installs it.

| | This run | Six earlier runs on machines as slow (Linux up in 20.4 to 22.6 s) |
|---|---|---|
| Warm start | 33.4 and 31.8 s | 50.2 to 56.4 s |
| Start with an empty file cache | 42.8 s | 57.8 to 67.0 s |
| Jump lookups in a warm start | 667 and 673 million | 977 to 1,007 million |
| Typing 150 letters | 38.6 and 36.5 CPU-seconds | 38.0 to 38.9 |

- `--disk-cache-size=536870912` was on the browser process's command line in every start.
- After the run the code cache held the 34,352,000-byte entry, and the whole cache folder 231 files and 59.4 MB.

**Not measured:** anything on the iPad. Whether the library after sign-in gains as well is not known either: it loads the same script, and CI has no account to sign in with.

## Three V8 settings for Steam's JavaScript: no gain (CI, 2026-12-07)

With the script taken from the cache, what is left of a start is mostly Steam's JavaScript running, and typing is JavaScript too. Run 47715964536 tried three settings of V8 12.6 that change how JavaScript runs (one machine, Linux up in 23.7 s):

| `--js-flags=` | What it changes | Window | Typing 150 letters | Jump lookups in the start |
|---|---|---|---|---|
| none | | 34.8 s | 36.6 CPU-s | 677 million |
| `--no-flush-bytecode` | V8 keeps the bytecode of functions that did not run for six garbage collections, instead of compiling them again when they are called | 33.3 s | 36.4 CPU-s | 678 million |
| `--always-sparkplug` | machine code from the baseline compiler at once, no interpreter first | 34.9 s | 37.4 CPU-s | 676 million |
| `--invocation-count-for-maglev=100` | the first optimizing compiler after 100 calls of a function instead of 400 | 31.9 s | 36.7 CPU-s | 673 million |

- **None is used.** Two equal starts on one machine differ by 1.6 s in the release run above, and typing by 2 CPU-seconds. The amount of guest code that ran is the same in all four.
- **V8 takes nothing from a code cache made with other flags.** The start after each change of `--js-flags` compiled everything again: 56 to 58 s, and 87 s with `--always-sparkplug`, which also makes baseline code for all of it. Each row above is the start after that one.
- **Old entries stay in the cache.** Chromium stores the compiled code under a checksum of its bytes, and the copy made with other flags is not removed. After four sets of flags the code cache held 178 MB, four copies of everything. A Steam client update that changes `sp.js` does the same once. The cache's limit of 512 MiB clears the oldest.

**The end of that run is not usable.** From the start with an emptied file cache on, Steam launched its web helper a second time 10 s after the first. The window then took 107 and 90 s in the next two starts, the Zink check never drew a window (13 launches, 10 s apart), and the start after it did not come up.

- Steam does this when its web helper does not come up in time. It happened once before, in runtime 0.1.16's release run, in the start after the Zink check.
- It did not happen in the runs with the launcher's switch alone (47708045298 with 15 starts, 47715513817 with 5, 47726352704 with 8), and not in the iPad's logs: in the four Steam starts kept from builds 30 to 42 the helper was launched once, 1.5 to 5.1 s after Steam's own start.
- This run was on the slowest kind of CI machine, had changed V8's flags six times, and QEMU's translation buffer was 95% full by then (it is emptied and everything translated again when it fills). The run kept none of Steam's own logs, so which of these it was is not known. A later run made the helper late on purpose and got no second launch (two sections down).
- The boot test now records the launches of the web helper for every start (`webhelper_launches`) and keeps Steam's own log files (`steamlog-*` in the artifact).

## A start, second by second: Steam's own logs (CI, 2026-12-07)

Steam keeps logs of its own in `~/.local/share/Steam/logs`. After the shutdown the boot test copies them out of the disk image (`steamlog-*` in the artifact) and reads Steam's start-up marks from two of them (`steam_starts` in `report.json`).

**Runtime 0.1.17 as published, on the slowest kind of CI machine** (run 47726352704, Linux up in 24.3 s):

| Start | Window | Jump lookups | Launches of the web helper |
|---|---|---|---|
| `base` | 37.9 s | 686 million | 1 |
| `cold` (Linux's file cache emptied) | 44.3 s | 710 million | 1 |
| `base-again` | 35.0 s | 681 million | 1 |
| profiled | 34.9 s | | 1 |

- All eight Steam starts of the run launched the web helper once, 3.5 to 5.6 s after Steam's first line.
- Typing 150 letters cost 38.7 and 38.3 CPU-seconds, and the text was drawn.
- The code cache held the 34,352,000-byte entry afterwards; the whole cache folder 228 files and 59.4 MB.

**One warm start of that run** (`base-again`), in seconds after Steam's first line. The window time in the table also counts stopping the Steam before it (4.7 s) and 3 s in which the picture has to stay the same.

| Second | What happens |
|---|---|
| −2.4 | systemd starts `ideck-steam.service`: iDeck's launcher runs |
| 0 | Steam's first line |
| 0.1 to 1.5 | a second `steam` process for the update window (`-child-update-ui`) starts and ends |
| 2.7 to 3.1 | `steamsysinfo` asks which GPU there is |
| 3.8 | Steam launches the web helper |
| 7.1 to 8.2 | Steam starts `steam-runtime-launcher-service`, which the ARM64 client does not have, and gives it up |
| 8.9 to 9.9 | a minidump is uploaded to Valve (below) |
| 9.2 | Steam asks the web helper for its first browser |
| 10.5 | the helper has it, 6.7 s after its launch |
| 12.8 | the page that holds Steam's JavaScript has loaded |
| 12.8 to 22.8 | that JavaScript runs on one thread: 6 to 9 s until it is connected to the client, then the 2.7 to 3.8 s Steam's log calls "Init - Before Login" (all warm starts of the run) |
| 22.8 | the sign-in window is created |
| about 25 | its first picture |

- Times printed by the web helper itself are exact (`STARTUP BrowserCreated t=6.659`). Lines the client writes are stamped when it writes them out, seconds late at times.
- Four things in a row make the start: Steam until it launches the helper (3.5 to 5.6 s), Chromium until it has a browser (6.3 to 8.4 s), the first page (2.3 to 3.9 s), and Steam's JavaScript (10 to 15 s).

**A minidump at every start.** The iPad's logs of build 42 showed an upload at every start; the answer is always `Discarded=1`.

- Steam's log names the place: `html_chrome.cpp (622) : CefCrashReportingEnabled()`, an assert in the web helper once Chromium is up.
- In CEF's source (`libcef/common/crash_reporting.cc`, branch 6478) crash reporting is on only if a file `crash_reporter.cfg` lies next to the program. Steam for Linux has none there, so the assert fails at every start, and Steam writes a dump of the helper and uploads it: 1.0 s here, 2.4 s on the iPad, at the moment the first browser is asked for.
- iDeck does not put such a file there.

**iDeck's launcher took 1.7 to 2.7 s before Steam's first line** in that run. Most of it was Python starting twice: once to check that Steam is installed (`steam_bootstrap.py --check`, with the imports of a downloader) and once to set Steam's light settings.

## A launcher without Python, and two Steam options that change nothing (CI, 2026-12-07, runtime 0.1.18)

**The launcher** (`ideck-steam-launch`):

- The install check is a shell function now (`steam-installed.sh`): the client binary is there, executable and a little-endian AArch64 ELF file, the layout is the current one, and the bootstrap's state file says "installed" and "full". It says yes only where the Python check does; a test runs both on the same cases on Linux. When it says no, the launcher asks Python before it installs anything.
- `steam_prefs.py` imports `os` and `sys` only and runs without Python's `site` module. It still runs before Steam: Steam reads `localconfig.vdf` at its start and writes it back when it ends.

Seconds from systemd's "Started" line to Steam's first line, every Steam start of a run:

| Run | Linux up in | Launcher | Starts |
|---|---|---|---|
| 47708045298, before | 16.2 s | 0.82 to 2.10 s, median 1.03 s | 19 |
| 47734362355, after | 15.4 s | 0.22 to 0.65 s, median 0.28 s | 12 |
| 47715513817, 47715964536 and 47726352704, before, slower machines | 20.7 to 24.3 s | 1.46 to 3.04 s | 37 |
| 47740656273, after (the release run of 0.1.18), a slower machine | 22.2 s | 0.43 to 1.14 s, median 0.60 s | 8 |

About 0.7 s less on a fast CI machine and somewhat over 1 s on a slow one.

**Run 47734362355** (commit 61fe028, one machine, Linux up in 15.4 s, 4 vCPUs, software-drawn UI). Steam's own options reach it through `steam.configure` (`steam_args`), as Chromium's do.

| Start, in this order | Changed | First picture | Window | Jump lookups |
|---|---|---|---|---|
| `base` | | 17.9 s | 19.4 s | 646 million |
| `cold` | Linux's file cache emptied | 22.6 s | 24.1 s | 675 million |
| `nobreakpad` | `-cef-disable-breakpad` | 16.4 s | 18.0 s | 649 million |
| `nobreakpad-again` | `-cef-disable-breakpad` | 16.4 s | 16.4 s | 631 million |
| `late-nolimit` | the web helper starts 8 s late; `-cef-disable-hang-timeouts` | 22.5 s | 25.5 s | 644 million |
| `late` | the web helper starts 8 s late | 22.5 s | 24.0 s | 634 million |
| `base-again` | | 17.9 s | 19.4 s | 646 million |

The screen is looked at every 1.5 s, so the times come in steps. Typing 150 letters cost 28.4 and 28.7 CPU-seconds, text drawn. All 12 Steam starts of the run launched the web helper once.

- **`-cef-disable-breakpad` is not used.** Steam passes Chromium's `--disable-breakpad` to the web helper for it. The assert still fails and the minidump is still uploaded (4.3 and 4.1 s after Steam's first line, as without the option). The same amount of guest code ran; one step of time is within what two equal starts differ by.
- **`-cef-disable-hang-timeouts` is not used.** Steam passes `--disable-hang-monitor --disable-gpu-watchdog` for it: Chromium's own checks for a page or a GPU process that stopped answering. Nothing in any log here shows one of those checks firing.
- **A web helper that starts 8 s late is not launched a second time**, with the option or without (a `sleep` in `steam-path/taskset` for these two rows; it is removed again).
  - Steam asked for the first browser when the helper answered, 8 s after the launch, asked again 2 to 3 s later (`RetryCreateBrowser` in `steamui_html.txt`) and had the browser 10.2 s after the launch.
  - Steam also asked a second time in both starts with an empty file cache of the two runs that kept the log, and had its answer right after.
  - Less the 8 s, these two starts were 3.4 s shorter than `base`: Steam's own start-up was done before the helper began, and the helper then needed 8.4 and 8.5 s to the sign-in window instead of 9.3 to 12.2 s. In a normal start both work at the same time.
- **What made Steam launch a second helper in the V8 run was not known here.** There the second launches came 10.1 to 10.3 s after the first. A first browser 10.2 s after the launch did not do it here. The next section has the cause: `/dev/shm` was full.

**Default from runtime 0.1.18:** the launcher as above. No option was added to Steam's command line.

**Not measured:** anything on the iPad.

## Steam's shared memory fills /dev/shm; four more options without gain (CI, 2026-12-07)

Run 47746336937, commit 0decbad, a slow machine (Linux up in 21.1 s), runtime 0.1.18's image, 4 GiB of RAM.

**The options** are from the client's own list (`steam-options.txt`). Plain starts and starts with a set of four alternated:

| Start | Window | Sign-in window made, after Steam's first line | Jump lookups |
|---|---|---|---|
| plain, three times | 31.7, 31.8, 33.3 s | 23.4, 21.1, 24.1 s | 659, 674, 661 million |
| `-no-child-update-ui -disablelauncherservice -noipv6 -vrskip`, three times | 34.9, 30.2, 31.8 s | 24.7, 22.2, 22.5 s | 696, 642, 663 million |
| `-nocrashmonitor` | 31.8 s | 21.5 s | 672 million |
| `-noassert` | 31.8 s | 22.3 s | 674 million |
| `-profilestartup` | 98.9 s | 22.5 s, then five more times | 2,123 million |

- **The set of four is not used.** Each option did what it says: no second `steam` process for the update window, no start of `steam-runtime-launcher-service`. The start is as long with it as without.
- **`-nocrashmonitor` and `-noassert` are not used.** The minidump of the web helper's assert is made and uploaded as before.
- **`-profilestartup` is not a setting for use.** With it Steam loaded its interface six times, 13 s apart, and the window stayed after 98.9 s.

**The finding of the run** came after those rows. The 13th start of Steam in the session went wrong, and the three rows after it showed no window:

| Start | What happened |
|---|---|
| 13th (`base-again`) | Web helper launched twice, 10.2 s apart. Window after 82.2 s. Steam's script could not load its parts (`ChunkLoadError`), its connection to the client failed and reconnected for a minute, and the typed text was not drawn |
| 14th (plain, QEMU sampled on the host) | 13 launches of the web helper, 10 s apart, then "Timed out waiting for webhelper init", and Steam ended. systemd started it three more times; each ended after 20 s. No window |
| The two rows after it | Four starts each, until the start limit; every one ended after 20 s. No window |

- **The cause is `/dev/shm`.** Chromium's log of the 13th start says "Less than 64MB of free space in temporary directory for shared memory files: 56", and "3" for the second helper. `/dev/shm` is memory. By Linux's default it may take half of the RAM; the next run read its size as 2,053,922,816 bytes.
- Steam and its web helper keep their shared memory as files there, and a stopped Steam leaves them. 12 starts filled it.
- The V8 run (47715964536) went wrong in the same way from its 11th start on: second helper launches, windows after 90 to 107 s, then none. Its Chromium log was not kept, so the cause there is inferred from this run.
- The three runs with 8 to 12 starts had no such line in Chromium's log and one helper launch per start.

**What it means on the iPad:** one session of the app starts Steam once, and more often only when Steam is restarted from the app, when a Steam switch in Settings is changed, or after a crash. Each of those starts left its shared memory behind until the VM was shut down, and that memory was no longer free for games. In this run that was about 165 MB a start on average (2,054 MB, less the 56 MB still free, in 12 starts and the beginning of the 13th). Whether a session on the iPad ever came to the point where Steam's start broke is not known.

**The change (runtime 0.1.19):** `ideck-steam.service` runs `steam-shm-clean` after every stop of Steam ([STEAM](STEAM.md#shared-memory-left-by-a-stopped-steam-runtime-0119)). The boot test records what `/dev/shm` holds at every restart, and it fails when a stopped Steam leaves more than 16 MB there or when a restart shows no window. Until now a run with such starts was reported as passed, as this one was.

**The check (run 47759677488, commit b9376b1, 2026-12-07):** the same test with 17 plain restart rows, so 22 starts of Steam in one session against the 12 that filled `/dev/shm` before. Linux up in 20.9 s.

| | Result |
|---|---|
| Starts of Steam in the session | 22 (the first start is two, Steam restarts itself after its update), one launch of the web helper in each |
| Restarts with a window | 20 of 20: the 17 rows, the sampled one, the zink one and the one back to the default |
| Window, 16 restarts with a warm file cache | 30.3 to 36.4 s; 655 to 685 million jump lookups |
| Window, empty file cache | 39.7 s |
| `/dev/shm` after each of the 20 stops | 0 bytes in 0 files |
| `/dev/shm` with Steam running, a minute after its start | 82 to 344 MB in 12 to 22 files |
| "Less than 64MB of free space" in Chromium's log | 0 lines (3 in the run before) |
| "Restart webhelper process" in Steam's log | 0 lines |
| Typing 150 letters, after the first and after the last row | 37.6 and 38.9 CPU-seconds, text drawn both times |

- The files are named `u1000-Shm_<8 hex digits>` and `u1000-ValveIPCSharedObj-Steam`, so the prefix the script looks for is the right one.
- **The first restart is as fast as the 17th.** Nothing builds up over the session any more.
- **What a running Steam holds** is nearly all in files of 26,218,496 bytes each: 2 to 12 of them, a different number in starts that are otherwise the same. That is the size of a picture of 2560 × 2560 points at 4 bytes plus one page of 4096 bytes; the screen is 1280 × 720 and only the sign-in window is open. What Steam uses them for was not looked at.
- **Not measured:** how much one stop leaves without the clean-up (a stopped Steam leaves what it held, so 82 to 344 MB by the numbers above), the library after sign-in, and anything on the iPad.

**Runtime 0.1.19 is published with it** (release run 47769812667, commit 96caa45): 8 starts of Steam, a window and one launch of the web helper in each, 0 bytes in `/dev/shm` after each of the 6 stops.

**`/tmp` does not build up** (run 47776918651, commit 918afc9). It is memory in the guest as well, a quarter of the RAM at most (1,027 MB here), and Steam writes a minidump there at every start. With Steam running it held 9.8, 3.6, 11.1, 11.8, 12.4 and 11.8 MB in the six restarts of that run. Nothing to change: even at the 0.7 MB more that two of the rows show, it would take over a thousand starts to fill it.

**`-no-shared-textures` is not used** (same run; the option is in the client's own list). Two starts with it between three plain ones:

| | With `-no-shared-textures` | Plain |
|---|---|---|
| Window | 30.3, 30.4 s | 33.4, 31.8, 30.3 s |
| Jump lookups | 657, 652 million | 657, 666, 667 million |
| Typing 150 letters | 37.2 CPU-seconds | 38.6, 36.7 CPU-seconds |
| Files of 26,218,496 bytes in `/dev/shm` | 4, 6 | 2, 4, 10 |

- The option reached Steam's command line in both starts. The start, the typing and the large files are the same with it.
- While typing, the web helper used 35.8 to 36.2 of the 36.7 to 38.6 CPU-seconds and `steam` itself 0.9 to 1.4. Handing the pictures to Steam is not where the time goes.

## Steam in a small Linux: 1 GiB, 768 and 512 MiB (CI, 2026-12-17)

**Why.** An iPhone X has 3 GB of RAM and two fast cores. The memory plan gives such a device 1 GiB of Linux, and the question was whether Steam's client starts in that at all. Both runs use runtime 0.1.19's image with the changes named here (version label 0.1.20, not published), the software-drawn UI, and one boot of Linux for each row. Between the 0.1.19 runs and these Steam updated its client (package 1794536281 before, 1797451042 now), so the numbers here do not compare with those above.

**First run (50040643016, commit 6b18800): the sign-in page comes up down to 1 GiB.**

| Linux | vCPUs | Code cache | Sign-in page | Available after typing | Killed for memory |
|---|---|---|---|---|---|
| 4096 MiB | 4 | 1024 MiB | yes | 3,336 MB | 0 |
| 2048 MiB | 2 | 256 MiB | yes | 1,101 MB | 0 |
| 1536 MiB | 2 | 256 MiB | yes | 691 MB | 0 |
| 1024 MiB | 2 | 256 MiB | yes | 504 MB | 0 |
| 1024 MiB | 2 | 128 MiB | yes | 583 MB | 0 |
| 1024 MiB | 4 | 256 MiB | yes | 605 MB | 0 |

- **The times and the typing numbers of this run do not count.** The new client shows a splash with a spinner before the sign-in page. The test took the splash for the finished window and began to type into it; the page came up while it typed. From the second run on the test looks for the blue Sign in button: 11,968 sampled points on every sign-in page of the two runs, 304 at most on every splash and empty screen (`sign_in_button_pixels`).
- **Three Chromium options at 1 GiB are not used:** `--enable-low-end-device-mode`, `--in-process-gpu`, and `--renderer-process-limit=1 --disable-site-isolation-trials`, one restart each. Available memory was 450, 445 and 427 MB, against 487 MB for the plain restart before them. Steam held 6, 4 and 4 of its window buffers (below) in those starts and 2 in the plain one, which moves the number more than an option could.

**Where the memory is** (4 GiB, sign-in page open, each process's share, both runs):

| | MB |
|---|---|
| `steamwebhelper`, its five zygote processes | 252 to 309 |
| `steamwebhelper`, browser process | 240 to 245 |
| `steam` | 152 to 156 |
| `steamwebhelper`, utility process | 32 |
| Xorg | 42 to 45 |
| systemd 10, openbox 9, resolved 7, python3 7, pipewire 6, wireplumber 5, networkd 4, the rest | about 70 |

- **Steam is 680 to 730 MB of the 800 to 850 MB in use.** Linux and the desktop under it are about 115 MB. Taking services out of the image can win 20 MB at most; the weight is Steam's.

**Second run (50051272821, commit f9e24a3): below 1 GiB, with times.** The time is from Steam's start to the sign-in page. All small rows have 2 vCPUs and a code cache of 128 MiB.

| Linux, screen | First start | Restart, warm file cache | Typing 150 letters (first start, restart) | Code cache emptied (first start, restart) | Available after typing | Swap in use |
|---|---|---|---|---|---|---|
| 4096 MiB, 4 vCPUs, cache 1024 MiB, 1280 × 720 | 23.4 s | 16.8 s | 18.2, 17.8 CPU-s | 1, 0 times | 3,339 MB | 0 |
| 1024 MiB, 1280 × 720 | 52.5 s | 41.8 s | 28.1, 25.2 CPU-s | 79, 21 times | 510 MB | 232 MB |
| 1024 MiB, 960 × 540 | 45.9 s | 36.9 s | 28.7, 23.6 CPU-s | 78, 19 times | 603 MB | 209 MB |
| 768 MiB, 960 × 540 | 55.0 s | 53.9 s | 24.7, 24.0 CPU-s | 80, 24 times | 325 MB | 444 MB |
| 512 MiB, 960 × 540 | 63.1 s | 66.4 s | 23.7, 24.6 CPU-s | 85, 26 times | 179 MB | 303 MB |

- **The page came up and the typed text was drawn in all ten starts.** Nothing was killed for memory.
- **1 GiB with 2 vCPUs is about twice as slow as the large row.** Three things differ between them: the RAM, the vCPUs and the code cache. Which of them costs the time is what the next run asks.
- **768 MiB worked in this one run.** A restart there is no faster than a first start: about 770 MB of files were read from the disk again between the two (196,000 pages that Linux had dropped).
- **512 MiB is not a size to use.** The page comes up, but Steam launches its web helper twice in every start, 11 s apart, as it does when the helper does not answer in time.
- **A screen of 960 × 540 does not make Steam's window buffers smaller.** The files in `/dev/shm` are 26,218,496 bytes at both sizes, so they do not follow the screen. The 540p row at 1 GiB was 6.6 and 4.9 s faster than the 720p row, one start each; that is no more than two equal starts differ.
- **What Steam swapped compresses to less than a third:** 166 MB of data in 48 MB of zram at 1 GiB, 174 in 51 at 768 MiB, 223 in 68 at 512 MiB.

**Steam's window buffers and `/dev/shm`.** In the 768 MiB row Steam held 12 of the buffers: 325 MB of the 358 MB that `/dev/shm` takes there, since Linux lets it take half of the RAM. A full `/dev/shm` is what ended the web helper in run 47746336937.

- Most of a buffer is zeros. In that row 444 MB of swap were in use while zram held 174 MB of data. Kernel 6.12 notes a swapped-out page of zeros in a bitmap and stores nothing, which would account for the 270 MB between them; this is inferred from the two numbers.
- So the buffers cost little memory once they are swapped out, but they count in full against the limit of `/dev/shm`.
- **The change (for runtime 0.1.20):** a guest of up to 1.75 GiB gets a compressed swap as large as its RAM instead of half of it (it was 484 MB of 968 in the first run), and its `/dev/shm` may take as much as its RAM (`zram-swap`).

**QEMU's own memory on the host** (second run, from `/proc/<pid>/smaps`; the memory plan assumes 180 MiB and 24 MiB for each vCPU):

| | Besides the guest's RAM and the code cache | The plan's number |
|---|---|---|
| 2 vCPUs, code cache 128 MiB, 512 to 1024 MiB of RAM | 169 to 214 MB | 228 MiB |
| 4 vCPUs, code cache 1024 MiB, 4096 MiB of RAM | 324 to 366 MB | 276 MiB, and a margin of 384 MiB |

- Its program files are 22 to 26 MB more. This is CI's QEMU, built for Linux, not the one in the app.

**Third run (50325188957, commit 99b88dc): RAM, vCPUs and code cache, one at a time.** The time is from Steam's start to the sign-in page. The work is what the guest ran, in millions of indirect jumps (QEMU's own counter), which does not depend on the machine's speed.

| Linux | vCPUs | Code cache | First start | Restart | Work (first start, restart) | Code cache emptied | QEMU's own memory |
|---|---|---|---|---|---|---|---|
| 4096 MiB | 4 | 1024 MiB | 41.3 s | 34.3 s | 2,915, 621 | 1, 0 times | 315 to 359 MB |
| 4096 MiB | 4 | 384 MiB | 43.7 s | 34.1 s | 2,883, 609 | 9, 3 times | 241 to 285 MB |
| 4096 MiB | 2 | 1024 MiB | 59.8 s | 43.7 s | 2,780, 621 | 1, 0 times | 273 to 314 MB |
| 4096 MiB | 2 | 128 MiB | 65.3 s | 65.6 s | 2,748, 692 | 68, 22 times | 177 to 197 MB |
| 1024 MiB | 2 | 128 MiB | 108.0 s | 95.6 s | 4,159, 1,138 | 79, 26 times | 169 to 179 MB |
| 1024 MiB | 2 | 256 MiB | 91.2 s | 59.2 s | 3,391, 765 | 19, 7 times | 186 to 219 MB |
| 1024 MiB | 4 | 128 MiB | 61.8 s | 57.7 s | 3,507, 863 | 83, 26 times | 227 to 244 MB |
| 1024 MiB | 4 | 256 MiB | 53.7 s | 49.8 s | 3,477, 783 | 19, 7 times | 273 to 284 MB |

- **Times compare within one run only.** This run's machine needed 41.3 s for the row that took 23.4 s in the second run, for the same work (2,915 against 2,809 million jumps). From the next run on the report names the machine's processors (`host_cpu`).
- **The page came up and the typed text was drawn in all 16 starts.** Nothing was killed for memory. `/dev/shm` could take 968 MB in the 1 GiB rows, all of their RAM, as the change above intends.
- **A second launch of the web helper is in four of these starts.** Both 1 GiB rows with 2 vCPUs launched Steam's web helper twice in their first start, and the one with 128 MiB in its restart as well, there 5.1 and 32.7 s after Steam's start. No row with 4 vCPUs or with 4 GiB did. A second launch adds about 27 s, so the 1 GiB rows with 2 vCPUs show more than the cost of their settings (see the swap test below).
- **The vCPUs cost the most.** With 2 instead of 4 the first start took 45% longer at 4 GiB (59.8 against 41.3 s), where no start had a second launch. At 1 GiB it was 70 to 75% longer with the second launch in it. All cores of the CI machine are alike; an iPhone X has 2 fast and 4 slow ones, so this does not say what 4 vCPUs do there.
- **Then the RAM.** With 2 vCPUs and a cache of 128 MiB, 1 GiB took 65% longer than 4 GiB (108.0 against 65.3 s) and the guest ran 51% more code; part of both is the second launch. The rest is Linux making room: 196 MB went to the compressed swap, and it read 92,000 pages of files a second time in the first start and 245,000 more in the restart. With 4 vCPUs there is no pair of rows that differs in RAM alone.
- **Then the code cache.** At 1 GiB with 4 vCPUs, 256 MiB instead of 128 made the first start 13% shorter and the restart 14%. At 4 GiB, 384 MiB was within 6% of 1024 MiB (43.7 against 41.3 s; the restarts were equal). The memory plan now has 384 MiB as a step between 256 and 512 (`kTbCacheSteps`).
- **The plan for a 3 GB iPhone is the last row:** 1 GiB, 4 vCPUs in Balanced, 256 MiB of cache with an app limit of 1,400 MiB (assumed). It took 30% longer than the large row to the sign-in page and 45% longer in the restart. The "twice as slow" of the second run was the row with 2 vCPUs and 128 MiB.
- **QEMU's memory grows with the vCPUs and with the cache.** Two more vCPUs cost 55 to 98 MB (27 to 49 each, the plan assumes 24); 1024 MiB of cache instead of 384 cost 74 MB. With 4 vCPUs and 256 MiB it was 273 to 284 MB against the plan's 276. The plan's numbers stay: the difference is far inside its margin, and this is not the app's QEMU.

**Swap test (50327268631, commit 41713d0): swapping more eagerly gains nothing.** Linux is told how to weigh swapping against dropping cached files (`vm.swappiness`): 100 counts them alike, 180 swaps first. All rows have 2 vCPUs and a code cache of 256 MiB; the agent reported the value in use in every row.

| Linux | swappiness | First start | Restart | Steam's window buffers | Web helper launches in the restart |
|---|---|---|---|---|---|
| 1024 MiB | 100 | 102.9 s | 75.1 s | 12, 6 | 1 |
| 1024 MiB | 180 | 75.3 s | 75.0 s | 6, 12 | 1 |
| 1024 MiB | 100 again | 72.7 s | 90.9 s | 6, 2 | 2 |
| 768 MiB | 100 | 105.5 s | 101.8 s | 2, 4 | 2 |
| 768 MiB | 180 | 104.0 s | 98.8 s | 4, 2 | 2 |
| 768 MiB | 100 again | 102.5 s | 108.2 s | 2, 4 | 2 |

- **180 is inside the spread of two equal boots,** which is as much as 30 s at 1 GiB (102.9 and 72.7 s). The image keeps 100, and the kernel word the rows used is gone.
- **What makes two equal boots differ is not known.** The slow first start held 12 of Steam's window buffers, 625 MB of `/dev/shm` in a guest of 968 MB, with 649 MB in swap, and the fast one held 6. But the restart that held 12 was as fast as the one with 6.
- **The web helper is launched twice in the slow starts:** in every restart at 768 MiB, in the three first starts there (their journals have two launches each), and in one restart at 1 GiB. With the third run that is all six starts with 2 vCPUs at 768 MiB, four of the ten at 1 GiB, and none with 4 vCPUs. The second launch comes 26 to 28 s after the first in all five restarts of the two runs, and in four of them Steam uploaded a crash dump of that moment (`crash_…_28.dmp`). This is not the full `/dev/shm` of run 47746336937 (there 10 s apart; here `/dev/shm` held 75 to 125 MB after those starts, of the 717 to 968 MB it may take). A time that fixed looks like a timer; the next run asks whether it is one of Chromium's checks for a hung process.
- `/dev/shm` could take all of the RAM in the small rows, and the step `steam-htmlcache` passes again with the new client.

**Timeout test (50345146544, commit cfd5e4f): a slow start alone does not bring the second launch.** The run asked whether one of two options of Steam prevents it: `-cef-disable-hang-timeouts` and `-cef-disable-renderer-restart`, one restart each between two plain ones. It landed on a fast machine (`0x41/0xd84`, 4 processors; 20.3 s for the large row, which took 41.3 s in the third run), and no start launched the web helper twice, so it says nothing about the options. It does say when the helper answers: the test now saves Steam's own logs of every start, and `steamui_html.txt` has the moment Steam asks the helper for its browser and the moment the helper answers (`CreateResponse`).

| Linux | vCPUs | Code cache | First start | Restarts | Helper answers Steam after | Sign-in window made after |
|---|---|---|---|---|---|---|
| 4096 MiB | 4 | 1024 MiB | 20.3 s | 16.8 s | 4 to 6 s | 12 to 15 s |
| 1024 MiB | 4 | 256 MiB | 32.4 s | 24.6 s | 6 to 7 s | 18 to 24 s |
| 768 MiB | 2 | 256 MiB | 63.7 s | 35.5 to 46.6 s | 8 to 12 s | 27 to 53 s |
| 768 MiB | 1 | 128 MiB | 104.9 s | 101.3 to 162.8 s | 15 to 21 s | 73 to 135 s |

- **One launch of the web helper in all 14 starts,** also with 1 vCPU, where the sign-in window came 73 to 135 s after the helper's launch. So it is not the length of a start that brings the second launch.
- **The crash dump of the earlier second launches is stamped 25 to 31 s after the helper's launch:** about 30 s in the two first starts and 25 to 28 s in the four restarts whose journal has the dump (the stamp has whole seconds, so each is known to 2 s or so). In this run the helper's answer to Steam is the one mark that stays under that, 21 s at most. Whether the second launch is the helper answering too late, or one of Chromium's own checks, is what the next run asks, on processors shared between the vCPUs so that the machine cannot be too fast for it.
- **The plan's row for a 3 GB iPhone took 60% longer than the large row in the first start and 46% in the restart** (32.4 against 20.3 s, 24.6 against 16.8 s). In the third run it was 30% and 45%.
- **Typed text was drawn in 11 of the 14 starts.** The three without are restarts with 1 vCPU. In one the measurement itself failed (the agent's process list did not answer in 30 s). In the other two, the two restarts with an option, the keys were sent and the account field stayed empty; in those two the sign-in window had also come 30 and 60 s later than in the plain restarts. Why is not known. The app gives Linux 2 vCPUs at least.

**The same rows on a slow machine (50345420879, commit b4c8603): Steam itself launches the helper again, and neither option prevents it.** This copy of the timeout test landed on the slow kind of machine (`0x41/0xd49`; 39.9 s for the large row).

| Linux | vCPUs | Code cache | First start | Restarts (plain, hang timeouts off, renderer restart off, plain) | Web helper launches |
|---|---|---|---|---|---|
| 4096 MiB | 4 | 1024 MiB | 39.9 s | 31.0 s | 1, 1 |
| 1024 MiB | 4 | 256 MiB | 65.7 s | 42.0 s | 1, 1 |
| 768 MiB | 2 | 256 MiB | 108.3 s | 100.5, 100.4, 103.6, 108.4 s | 2 in each of the five |
| 768 MiB | 1 | 128 MiB | 318.5 s | no window in 600 s, 185.1, 203.9, 443.4 s | 2, 1, 1, 2, 5 |

- **Neither option of Steam changes it.** With 2 vCPUs the restart with `-cef-disable-hang-timeouts` had its second launch like the plain ones (the helper's command line had `--disable-hang-monitor --disable-gpu-watchdog`), and so did the one with `-cef-disable-renderer-restart`. So it is not one of Chromium's checks, and the guess about its GPU watchdog was wrong.
- **Steam's own log says who does it.** `steamui_html.txt` has `Restart webhelper process, counter 2`, then `Shutting down webhelper process`, then the start of a new one, in every start with a second launch. Steam's programs hold the message `PushCommand: Restarting webhelper process due to IPC timeout`; the logs the test saves do not show which message goes with it.
- **It depends on how long Steam takes to ask for its browser.** That moment is in the same log (`STARTUP SteamUI browser requested at +…ms`). In the 20 starts of both runs with one launch, Steam asked 1.8 to 21.0 s after it had launched the helper. In the 8 with more, 25.1 s or more after. With 2 vCPUs the new helper is launched in the same half second as the request.
- **With 1 vCPU it can repeat, and a start can fail.** One start launched the helper five times, 21 to 32 s apart, before Steam asked for its browser at all, and drew its window after 443 s. Another stayed on Steam's loading picture for the 600 s the test waits: there Chromium's log has `Network service crashed, restarting service`, and the page never finished loading.
- **No option for that time** is among the 270 option names in Steam's programs. What is left is the order of the two: Steam's own start and the helper's compete for the vCPUs in those seconds. The run after this one puts the helper ahead of Steam, then behind it, on a machine slowed on purpose.
- **What iDeck did to a starting helper:** its agent puts every web helper at the lowest priority (nice 19) while the app shows its own screens, which is the state from the moment Linux is ready until the Linux screen is opened. So a Steam that started behind the app's screens had its helper held back from its first seconds. From runtime 0.1.20 a helper keeps the normal priority for its first two minutes in every state. With enough free vCPUs the priority changes nothing; what it did with 2 to 4 busy ones is not measured.
- **The plan's row for a 3 GB iPhone took 65% longer than the large row in the first start and 35% in the restart.** Over the three runs with that row: 30, 60 and 65% in the first start, 45, 46 and 35% in the restart.

**Who goes first, Steam or its helper: no rule. What comes before a second launch is a 15 s limit in Chromium (runs 50368055763 and 50369379411).** The agent gave a starting web helper a priority ahead of Steam (nice -10), then behind it (19), between plain restarts (0). The first run landed on the slow kind of machine and ran its rows on all 4 processors; the second on the fast kind, with the small rows on 1 and 2 processors. Times are from Steam's start to the sign-in page; in brackets the launches of the web helper.

| Linux | Run | First start | Plain | Helper ahead | Helper behind | Behind the app's screens | Plain again |
|---|---|---|---|---|---|---|---|
| 4096 MiB, 4 vCPUs | slow machine | 42.4 s (1) | 37.4 s (1) | | | | |
| 4096 MiB, 4 vCPUs | fast machine | 23.1 s (1) | 16.9 s (1) | | | 19.2 s (1) | |
| 768 MiB, 2 vCPUs | slow machine | 162.9 s (3) | 122.6 s (2) | 78.3 s (1) | 109.7 s (1) | | 119.3 s (2) |
| 768 MiB, 2 vCPUs | fast, 1 processor | 197.7 s (3) | 113.7 s (2) | 123.5 s (2) | 147.5 s (3) | 116.4 s (1) | 136.1 s (2) |
| 1024 MiB, 4 vCPUs | slow machine | 60.2 s (1) | **no window in 600 s** (1) | 56.3 s (1) | 73.7 s (2) | | 53.1 s (1) |
| 1024 MiB, 4 vCPUs | fast, 2 processors | 74.7 s (1) | 37.2 s (1) | 34.1 s (1) | 34.1 s (1) | 40.6 s (1) | 32.6 s (1) |

- **The priority decides nothing.** With 768 MiB the helper ahead of Steam had one launch and the fastest start in one run, two launches and no gain in the other. Behind Steam it had one, two and three launches. The agent's value for a starting helper stays 0.
- **A start behind the app's screens works.** The helper kept its starting priority while the app was on its own screens (before runtime 0.1.20 it was held at 19 there), there was one launch in all three rows, and the sign-in page was on the screen 1.0 to 1.1 s after the Linux screen opened.
- **What comes before a second launch.** Chromium's log of the helper (`cef_log.txt`) has the line `ChildThreadImpl::EnsureConnected()` from one of the helper's child processes, 19.4 to 29.1 s after the helper's start. In these two runs and run 50345420879, leaving out each image's first start (its helper is always launched again, for the sandbox), Steam launched a further helper 32 times. 18 of those came 5 to 17 s after that line (29 s once). Of the other 14, 13 replaced a helper that was a replacement itself, and one was the helper ahead of Steam. The fast run 50345146544 has neither the line nor a second launch.
- **The line is a child ending itself.** In Chromium 126's source (`content/child/child_thread_impl.cc`) a child process ends itself if the browser process has not connected to it within 15 s of the child's own start (`kConnectionTimeoutS`). The helper starts its GPU, network and storage processes with itself, so on a slow start one of them gives up about 20 s in. Which one is not in the log; each of the six helpers that lived on logged `Network service crashed, restarting service` 1.5 to 5.3 s later. Why Steam then launches a new helper is its own rule: its programs hold the message `Restarting webhelper process due to IPC timeout`.
- **It can end a start.** Six helpers had the line and were not replaced. One of those starts, the plain restart of the 3 GB plan's row on the slow machine, stayed without a window for the 600 s the test waits: its shared page was created and painted once and never finished loading.
- **Steam itself can die at the relaunch.** In three starts (two with 1 vCPU in run 50345420879, one first start with 768 MiB here) Steam's own process was killed with a bus error 29 to 43 s after a crash dump written while its helpers were being relaunched. systemd started Steam again and that start drew its page. The 197.7 s above is such a start: two helpers under the first Steam, one under the second.
- **Slowed far enough, Steam does not come up at all (run 50360479548).** That run landed on the slow kind of machine and still put the small rows on 1 and 2 of its processors. With 768 MiB none of the six starts showed a window in 600 s; the helper was launched up to 8 times in one. With 1024 MiB and 4 vCPUs the first start took 161.9 s and the three restarts showed no window: each had one launch, a child that gave up 21.3 to 22.7 s after it, and a helper that was not replaced. The large row had 42.0 and 34.3 s. The restarts with `--disable-gpu-watchdog`, `--disable-hang-monitor` and `-cef-disable-hang-timeouts` failed like the plain ones. No device is known to be that slow; it shows where the 15 s limit leads.
- **Lifting the limit does not stop the second launch (runs 50384657816 and 50384681507).** Chromium has a switch for the limit, `--ipc-connection-timeout=<seconds>`, which the browser process passes on to its children (`browser_child_process_host_impl.cc`). Two runs on the slow kind of machine gave the helper 300 s against none, twice each in turn. With 768 MiB the switch was in the helper's command line and no child gave up (0 of 4 starts, against 5 of 6 without it), and Steam still launched a second helper in 3 of the 4, 26 to 32 s after the first, as in all 6 without. The sign-in page took 89.4 to 100.4 s with the switch and 95.7 to 100.3 s without. With 1024 MiB and 4 vCPUs no start of either kind had a give-up or a second launch (45.2 to 53.1 s against 46.8 to 53.1 s). So the child's give-up and the second launch both come from a slow start, and the second launch is Steam's own: it replaces a helper whose start takes about 25 s or more. The switch is not a default: it changed no time and no launch count, and whether it prevents the starts without a window above was not tested (none occurred in these two runs).
- Typed text was drawn in every start that had a window.

**Not measured:** anything on an iPhone or iPad, the library after sign-in, a game, and what iOS gives the app on a 3 GB device.

## Logged on the iPad from build 34

The questions above can only be answered on the device. `ideck.log` now records:
- `address space with Linux running:` (TASK_VM_INFO), which decides whether the TCG cache can go to 2 GiB.
- `vCPU threads (base priority):` for each QEMU `CPU n/TCG` thread. A thread below user-interactive (47) gets a QoS override, so iOS prefers the performance cores; the line shows whether that was needed.
- `disks after 3 min` / `after 10 min:` flush operations and their total time from QMP `query-blockstats`.
  - Correction (2026-11-23): an earlier version of this page said each flush is an `F_FULLFSYNC`. QEMU 10.0.12 calls `fdatasync()` or `fsync()` (`util/osdep.c`), which on Apple systems does not force the flash to flush. The counters will show whether flushes cost anything on the iPad; nothing suggests they do.
- `engine: native floating point on (x-host-vfp)` and, about 90 s after Linux is ready, `engine: floating-point check, …` (build 38 with runtime 0.1.13).

## Device run, build 30 (iPad17,2, iPadOS 27.2, paid Apple ID, 2026-11-22)

From `ideck.log`, `linux-steam.log` and `qemu.log`, copied from the iPad over USB:

- **Memory:** limit 12288 MiB with increased-memory-limit. Guest 4096 MiB (file-backed), TCG cache 384 MiB, 6 vCPUs (Performance). Footprint about 1.1 GB; guest used at most 1.4 GB. No memory pressure.
- **CPU:** guest CPU was 60–80% of 6 vCPUs while Steam started and loaded the library, and 2–6% when idle.
- **Vulkan: no device in Linux.**
  - The app group from iloader is 30 characters, `group.com.ideck.app.<team ID>`.
  - UTM's virglrenderer refuses names longer than 28 characters before it calls `shm_open`: `APP_SANDBOX_GROUP_ID is 30 chars, at most 28 fit`. So the file fallback never ran, and every Venus blob failed (`ctrl 0x10c, error 0x1200`).
  - Games would have run on llvmpipe. Fixed in build 31 (`ShmGroup`).
- **Steam crashed once:** the main process got SIGSEGV 2.5 min after start, and systemd restarted it 20 s later. Runtime 0.1.10 restarts it after 5 s. The cause is unknown: the minidump went to Valve, and the journal shows nothing before the crash.
- **Steam's UI pinning:** at that point Steam's web helper still ran on CPUs 2–5 of 6 (`taskset 0x7c`).

## Lighter Linux and Steam: research of 2026-11-12, not yet done

Ordered by expected gain. None of these has been measured yet.

1. **FEX settings for x86 games** (`~/.fex-emu`, per game via `AppConfig/`):
   - `X87ReducedPrecision` for x87-era games;
   - per-game `TSOEnabled=0`, which FEX itself calls unstable;
   - `DiskCache`, FEX's code cache (FEX 2609; Valve enabled it for Proton Experimental ARM).
   - Open question: whether the FEX that Steam's ARM64 client runs reads these files. Needs a game test on the device.
2. **Steam launch flags.** `-cef-disable-hang-timeouts`, `-cef-in-process-gpu`, `-cef-disable-site-isolation` and `-cef-disable-js-logging` exist in the client's option list. In CI none of them changed anything, and neither did `-cef-disable-breakpad` or Chromium's `--in-process-gpu` (the sections on switches and on Steam's options above). From runtime 0.1.18's release run the boot test lists the options the installed client contains (`steam-options.txt` in the artifact).
3. ~~Keep Steam's UI idle while a game runs.~~ Done in build 29 by minimising Steam's windows and running `steamwebhelper` at nice 19 (see above). Not done: starting Steam with `-silent` once signed in. That would skip building the library window at startup, but CI cannot test it without an account.
   - Steam's own **Low Performance Mode** (Settings › Library) turns off the library's animations and blur. In the client it is the setting `library_low_perf_mode`, which also turns on with `accessibility_reduce_motion`; steamclient stores it as `LibraryLowPerfMode`. It is per account, so CI cannot test it. iDeck sets it before each start, with Low Bandwidth Mode (build 34) and, from runtime 0.1.15, Reduce Motion and no news window ([STEAM](STEAM.md#steams-own-light-settings-runtime-0115)).
4. **`-noshaders` / no shader pre-caching.** Fossilize already runs at idle priority. Under MoltenVK the host compiles shaders anyway, so pre-caching is probably wasted work.
5. **`-cpu max,pauth=off,sve=off,sme=off`.** It has E0PD and FEAT_MOPS, and glibc 2.41 uses MOPS `memcpy`, which QEMU implements with host `memmove`. It could raise memcpy further. Risk: many more CPU features under emulation.
6. **Smaller kernel options:** `audit=0`, `init_on_alloc=0`. Probably small gains.

Not recommended:
- gamescope: needs Vulkan compositing, which UTM reports as broken.
- Dropping PipeWire: Steam needs pipewire-pulse.
- Turning transparent huge pages back on: QEMU's softmmu handles them badly.

## Benchmark plan for games

Measure separately at 720p:

1. **2D:** a native ARM64 or GL title
2. **Moderate 3D:** an older D3D9/GL title
3. **Demanding 3D:** a recent D3D11/12 title

For each, record average FPS, 1% lows (MangoHud), guest CPU %, iDeck footprint,
thermal state after 30 minutes, and battery drain. Write results to
[TEST_RESULTS](TEST_RESULTS.md) and `compat.json`.
