# CPU engine

## What runs the guest

**QEMU 10.0.12 (utmapp fork), TCG**, multi-threaded (one host thread per vCPU),
started in-process. QEMU is not reimplemented. The prompt said not to write a new
emulator where an existing one achieves the result, and on iPadOS no hypervisor is
available, so a binary translator is the only option.

**Status on the iPad (2026-11-25): not yet run.** Both engine options are
checked in CI on an ARM64 Linux machine only.
- Build 41: two starts with them on froze as QEMU started, and build 42
  switched them off. Those starts stopped while the debugger prepared JIT
  memory, before QEMU reads its CPU options, so the options were not the cause
  ([TEST_RESULTS](TEST_RESULTS.md)).
- Build 43 has them on again. A start counts against them only once QEMU runs
  with them; one such start without Linux coming up switches them off (two
  once they have worked on the build and runtime), and the floating-point
  check in Linux switches native floating point off if it finds a difference.
  From build 44 a crash on a vCPU thread switches both off as well.

From build 38 the sideload edition embeds that QEMU rebuilt with iDeck's engine
patches (`engine/qemu`):
- the guest's floating-point instructions run on the iPad's CPU: see
  [Native floating point](#native-floating-point-build-38);
- a switch between Linux programs no longer empties QEMU's address-translation
  cache: see [Process switches](#process-switches-build-38).

| Requirement | Where it is met |
|---|---|
| ARM64 guest execution, registers, CPU state, exceptions, interrupts (GICv3), timers | QEMU `virt` machine, TCG |
| Guest memory management, virtual address translation | QEMU softmmu (TLB), guest RAM as anonymous memory or a file (`memory-backend-file`, experimental) |
| JIT compilation where permitted | TCG with `split-wx=on` and the TXM debugger protocol ([DISTRIBUTION](DISTRIBUTION.md)) |
| Translation caching | TCG translation-block cache, sized by the core (`tb-size`: 256/384/512 MiB) so it cannot grow to QEMU's 1 GiB default under jetsam |
| Thread management | MTTCG (`thread=multi`), vCPUs per performance profile (2/4/6) |
| System calls | Guest Linux kernel (full system emulation) |
| Interpreter fallback | TCI build of the same QEMU (TestFlight edition) |
| Profiling | `ideck-bench` in the guest, guest CPU metrics from the agent, QEMU log |

### Guest CPU model

Default **`neoverse-n1`** (ARMv8.2: LSE atomics, LRCPC, dot product, FP16):

- The ARM64 Steam client reportedly needs ARMv8.1 LSE in recent builds, so UTM's default `cortex-a72` is unsuitable. The core warns if it is selected.
- FEX selects its v8.2 build on these features.
- It avoids pointer authentication and SVE, which are expensive in TCG and unnecessary here. `max` is offered with `pauth=off,sve=off,sme=off`.
- Research found a reported QEMU issue: TCG may emit wrong CSSC min/max encodings on hosts that have FEAT_CSSC (Apple M5), causing SIGILL with `-cpu max`. This is unverified. If it reproduces on device, the fix belongs in the TCG aarch64 backend (disable CSSC use) as a patch to the QEMU sysroot build.

## Native floating point (build 38)

**The problem.** TCG turns every guest floating-point instruction into a call to a
software routine (softfloat). In CI the guest ran integer code at about a third of
the runner's native speed, but floating point at 3% (`fp_single`: 228 against
8,090 MFLOP/s). Games, Chromium's drawing and JavaScript numbers are floating
point, and x86 games add more: FEX turns their SSE code into ARM floating point.

**What the patch does.** `engine/qemu/0001-host-vfp.patch` applies on top of UTM's
QEMU 10.0.12 and is switched on with `-cpu …,x-host-vfp=on`. Guest and host are
both ARM64, so a guest floating-point instruction can run on the host as it is:
- The translator recognises 189 instruction patterns: scalar and vector arithmetic,
  compares, conversions, rounding, square root, register moves, AES/SHA/PMULL and
  table lookup. `engine/hostvfp_spec.py` is the list; it generates the translator's
  table and the test encodings.
- For each one it emits the same instruction with its registers renumbered to six
  host registers (V8–V13), after loading the guest registers it needs from QEMU's
  CPU state, and stores the result back.
- Within a translation block it tracks which guest register each of the six holds,
  so a chain of scalar operations passes values in registers instead of through
  memory. V8–V13 are callee-saved and never used by TCG; any other instruction may
  call a helper, after which only their low halves are relied on.
- While guest code runs, the host FPCR holds the guest's rounding mode,
  flush-to-zero, default-NaN and alternative-half-precision bits, and the host
  FPSR collects the guest's exception flags.
- Half precision, integer SIMD (TCG already emits host SIMD for it), SVE and all
  memory access stay as QEMU does them.

**Limits chosen for safety.**
- FEAT_AFP is hidden from the guest. It changes what many of these instructions
  do, and the CI host does not have it, so it could not be tested. FEX uses its
  code paths for CPUs without it.
- Every result is stored to the CPU state right away, so the state is exact at
  each instruction boundary whatever happens next.
- The interpreter (TestFlight) edition keeps UTM's unpatched QEMU.
- **Settings › Advanced › Native floating point** turns it off. iDeck turns it
  off by itself when QEMU ran with it and Linux did not come up, or when the
  floating-point check finds a difference (see the status above).

**How it is checked.** `bench/fpcheck.c` is one static binary:
- It runs 5,694 encodings of the 189 patterns with NaNs, infinities, denormals,
  limits and random operands under eight FPCR settings: 1,093,248 runs.
- It runs 30,000 random sequences of up to 32 instructions that mix listed
  instructions with 104 others (every floating-point load and store form,
  structure loads, helper-based operations): 90,000 runs.
- Each run hashes all 32 vector registers, NZCV, a general register and the FPSR
  flags.
- `engine.yml` runs it on the runner's CPU (Neoverse N2, real hardware), in a
  guest with QEMU's helpers and in a guest with native floating point, on the
  same QEMU source the iPad build uses, and fails on any difference.
- The runtime image (0.1.13+) carries the binary with the digests from the build
  host. The agent's `fpcheck.run` compares inside Linux. The app runs it once per
  runtime and build, logs `engine: floating-point check, …` and shows the result
  under Settings › Advanced.

**Results in CI** (`engine.yml` run 45245742398; ARM64 runner, guests with 4
vCPUs; the same binaries in every column):

| | Runner's CPU | Guest, QEMU helpers | Guest, native FP | Gain |
|---|---:|---:|---:|---:|
| fpcheck, 189 patterns | reference | all equal | **all equal** | |
| fpcheck, mixed sequences | reference | equal | **equal** | |
| fp_scalar (8-body simulation, doubles) | 261.8 Mpairs/s | 14.8 | 35.7 | 2.4× |
| fp_convert (fractal: compares, conversions) | 349.0 Miter/s | 35.7 | 115.1 | 3.2× |
| fp_vector (single-precision NEON) | 4,966 Melem/s | 59.1 | 429.3 | 7.3× |
| fp_single (matrix multiply, double NEON) | 8,090 MFLOP/s | 228.4 | 586.1 | 2.6× |
| int_single | 8,345 Mops/s | 2,589 | 2,453 | unchanged |
| syscall | 213 ns | 2,272 | 2,265 | unchanged |

- Register results and FPSR flags were identical to hardware for every pattern
  and every mixed sequence, with helpers and with native floating point.
- The first run (45240386488) had a stray inexact flag on five patterns: GLib
  computes `nnodes * 1.333` when it resizes TCG's constant table, on the vCPU
  thread, while the host FPSR holds the guest's flags. The translator now saves
  and restores the host FPSR around translation (run 45243645133: no difference).
- Before the slot tracking, scalar code gained 1.6× (fp_scalar) and 2.6×
  (fp_convert); loading every operand from memory was the limit.

**What is still slow.** Native floating point is still 7–14 times slower than the
runner's CPU in these loops. Every result is stored, every guest memory access
goes through the soft MMU, and 128-bit values are reloaded after any other
instruction. Integer code, memory access and system calls are unchanged.

**Not known yet.** Nothing here has run on an iPad. How much of a game's or of
Steam's time is floating point decides what the user sees; CI measures loops.

**Building it** (both patches). `ios/scripts/build_qemu.sh` rebuilds only QEMU (aarch64-softmmu)
against UTM's prebuilt sysroot. It runs UTM's own build script up to the point
where that would start building, so the compiler, SDK, flags and UTM's QEMU
patch are the same, applies `engine/qemu/*.patch`, and checks that the result
links the same libraries as UTM's QEMU. The patch changes GPL code and is
GPL-2.0-or-later like the files it touches ([THIRD_PARTY](../THIRD_PARTY.md)).

## Process switches (build 38)

**The problem.** QEMU's soft TLB (its cache of guest address translations) has no
ASID. Linux gives every process an ASID and writes it to TTBR1_EL1 on each
switch; QEMU then empties the whole TLB and its jump cache, the kernel's entries
included, and rebuilds them one page-table walk and one hash lookup at a time.
- `ideck-bench` `ctx_switch` passes a byte between two processes on one CPU
  through pipes. In CI a switch cost 99 µs in the guest and 1.4 µs on the
  runner's CPU: 70 times more, where a system call costs 11 times more.
- Steam's interface is Chromium: a browser process, a GPU process and renderers
  that hand work to each other all the time.

**What the patch does.** `engine/qemu/0002-asid-keep-global.patch`, switched on with
`-cpu …,x-asid-keep-global=on`:
- When the ASID changes, only entries that can belong to an ASID are dropped:
  the lower (TTBR0, user) half of the address space in the EL1&0 translation
  regime. The upper (TTBR1, kernel) half stays, in the TLB and in the jump cache.
- That is correct as long as every upper-half entry is global. The page-table
  walker sets a flag when it meets a non-global mapping in the upper half; while
  the flag is set, an ASID change flushes everything as before, and that flush
  clears the flag.
- Linux maps the kernel global unless page-table isolation (KPTI) is on. iDeck
  boots with `kpti=0` (see [PERFORMANCE](PERFORMANCE.md)); with KPTI the patch
  simply never applies.

**Results in CI** (`engine.yml` run 45253235590; guests with 4 vCPUs):

| | Runner's CPU | Guest, as before | Guest, kernel entries kept | Change |
|---|---:|---:|---:|---:|
| ctx_switch | 1.4 µs | 99.1 µs | 28.7 µs | 3.5× faster |
| ctx_switch_64p (each side then touches 64 pages) | 1.5 µs | 122.0 µs | 48.8 µs | 2.5× faster |
| syscall | 0.21 µs | 2.28 µs | 2.29 µs | unchanged |
| fpcheck (all patterns, mixed sequences) | reference | equal | equal | |

- Keeping only the TLB entries gave 47.3 µs (run 45251783425); keeping the jump
  cache entries of the kernel as well gave 28.7 µs.
- A switch is still 20 times slower than on hardware. The user half is rebuilt
  after every switch; keeping it would need ASID-tagged TLBs in QEMU.

**How it is checked.** A wrong TLB entry corrupts memory, so the evidence that
counts is whole-system: `runtime.yml` boots the image on this QEMU with the option,
installs Steam, starts its interface and runs the benchmark and `fpcheck`
([TEST_RESULTS](TEST_RESULTS.md)). **Settings › Advanced › Fast process switching**
turns it off, and the same guard as native floating point applies.

## Branch targets: the jump cache (measured in CI, not switched on)

**The problem.** After a branch to a computed address (a return, a call through
a pointer), translated code asks QEMU for the translation of the target. QEMU
looks in the vCPU's jump cache, 4,096 entries indexed by the address, and on a
miss in the hash table of all translations.
- About half of the vCPU threads' time is QEMU's own code, not translated guest
  code (host profile with `perf` while Steam runs, run 47667470059: 42% in
  translated code and 49% in QEMU while Steam starts, 44% and 49% while text is
  typed into its sign-in form).
- The largest parts of that half are this lookup (`helper_lookup_tb_ptr`, 13.9%
  of all samples during the start and 9.1% while typing) and the hash table
  behind it (`qht_lookup_custom`, 7.4% and 13.7%).
- Stock QEMU empties jump caches often: the whole cache of every vCPU when one
  translation is invalidated, and the user half at every process switch.

**What the patches do.**
- `engine/qemu/0003-jmp-cache-keep.patch`:
  - Counters in the monitor's `info jit`: lookups, misses, whole-cache flushes,
    and flushes for a process switch. The boot test reads them around each
    Steam start and each typing test.
  - With `x-asid-keep-global=on`, a write to the translation table register
    whose ASID field is not in use no longer flushes. Linux writes such
    registers three times in every process switch; three flushes became one.
    This is part of **Fast process switching** from the next app build on.
  - `x-jmp-cache-keep=on`: the caches stay when a translation is invalidated.
    An entry for an invalidated translation cannot be used: the lookup
    compares the translation's flags, and an invalidated one never matches.
- `engine/qemu/0004-jmp-cache-spaces.patch`, `x-jmp-cache-asid=on` (needs
  `x-asid-keep-global=on`): each vCPU has 16 jump caches, one per process
  (ASID), and the least recently used one is given to a new process. A process
  switch selects the cache of the next process instead of emptying the user
  half. When the guest invalidates a page, the page leaves all 16 caches; a
  large range, or anything the patch does not follow, empties all of them.

**Results in CI** (4 vCPUs, software-drawn Steam UI; each row adds to
`x-host-vfp=on,x-asid-keep-global=on`):

| Options | Whole-cache flushes per Steam restart | Misses, Steam restart | Misses, typing |
|---|---:|---:|---:|
| none (run 47667470059) | 101,480 to 172,416 | 8.6 to 9.1% | 16.5 to 16.7% |
| `x-jmp-cache-keep` (run 47667453709) | 564 to 568 | 8.4 to 8.5% | 16.5 to 16.7% |
| and `x-jmp-cache-asid` (run 47674005137) | | 8.0 to 8.2% | 13.9 to 14.3% |
| the same with 16,384 entries per cache (run 47674008655) | | 5.6 to 5.8% | 9.6 to 9.9% |

One cache of 16,384 entries without `x-jmp-cache-asid` missed 14.1 and 14.6%
while typing (run 47674008655).

Times, with `x-jmp-cache-asid` on and off in boots of the same disks on one
machine, each twice (the two runs differ in machine, so compare within a run):

| Run | `x-jmp-cache-asid` | Steam's start to its window | CPU for typing 150 letters |
|---|---|---|---|
| 47674005137 (4,096 entries) | on | 61.5 and 61.7 s | 34.1 and 32.6 s |
| | off | 61.8 and 59.9 s | 34.3 and 39.6 s |
| 47674008655 (16,384 entries) | on | 33.0 and 32.9 s | 21.8 and 22.6 s |
| | off | 33.2 and 31.9 s | 26.4 and 22.7 s |

- **Fewer misses, and no time gained that this test can show.** The start is the
  same. The typing figures with the option are not above those without it, but
  the two runs of one setting differ by more than the settings do.
- `x-jmp-cache-keep` by itself (two CI runs of one commit, on different
  machines): window after 54.7 and 50.2 s with it, 56.4 and 54.8 s without;
  typing 39.7 and 39.9 against 40.6 and 39.8 CPU-seconds.
- `ctx_switch` with all options: 26.2 µs against 93.0 µs for stock QEMU on the
  same machine (`engine.yml` run 47673952907), 0.28 of stock. With 0002 alone it
  was 0.29.
- All guests pass `fpcheck` equal to hardware, and Steam started and drew the
  typed text in every boot of these runs.

**So neither option is on in the app.** A sixth fewer misses is worth about 2% of
QEMU's time while typing, less than the test resolves, and the iPad has not yet
run the two engine options it already has. The patches stay in the engine:
`engine.yml` tests them as a fourth guest, and the boot test takes them as extra
`-cpu` properties (`engine_debug`, or `BOOT_AB` in `tools/ideck_host.py`).
16,384 entries are one line in the patch (`TB_JMP_CACHE_BITS 14`) and 4 MiB per
vCPU instead of 1 MiB; not adopted.

**What still costs.** Per Steam restart the guest invalidates about 300,000
single pages (each then leaves all 16 caches) and 2,700 ranges that empty every
cache. Refilling the user half of the TLB after each switch is 8 to 9% of QEMU's
time while typing; keeping it would need a TLB per process as well.

## Two layers of translation for x86

x86-64 games run in FEX inside the guest. FEX translates x86 to ARM64 code, and
TCG then translates that ARM64 code again for the host. This is the single
biggest performance cost in iDeck, and the main reason native ARM64 Linux games
and Proton ARM64 (where Wine and DXVK run as native arm64ec code and only the
game's x86 code goes through FEX) are the best case.

## Benchmarks

`bench/ideck_bench.c` (`ideck-bench --json [--quick]`), run in the guest from
**Performance › CPU benchmark** or by the CI boot test:

| Name | Measures |
|---|---|
| `int_single` | integer mix (xorshift, multiply, branches), Mops/s |
| `fp_single` | double-precision matmul, MFLOP/s |
| `int_multi` | the same on N threads, plus scaling factor |
| `mem_bandwidth` / `mem_read` | memcpy and streaming reads over 64 MiB, MB/s |
| `mem_latency` | dependent loads through a random cycle (Sattolo), ns |
| `syscall` | raw `getppid()`, ns/call |
| `ipc` | eight independent add chains, Gops/s |
| `jit_translate` | first call of freshly written code vs second call, µs/block; also measures re-translation after self-modifying code |

Native host numbers and guest numbers are both reported **as measured**. The
iPad figures need a device run ([TEST_RESULTS](TEST_RESULTS.md)).

The benchmark also has `fp_scalar` (an 8-body simulation in doubles: subtract,
multiply, add, square root, divide), `fp_vector` (single-precision NEON),
`fp_convert` (an escape-time fractal: compares and int/double conversions),
`ctx_switch` (two processes on one CPU pass a byte through pipes) and
`ctx_switch_64p` (each then touches 64 pages of its own memory).

## Future work: a faster translator

Henge shows a near-identity ARM64→ARM64 translator, which copies most
instructions unchanged and rewrites only loads/stores (soft-MMU TLB), branches
and system instructions. It can be much faster than TCG's IR round trip for the
same ISA. Adapting that design to QEMU's `virt` machine with virtio-gpu would be
a major project (and GPL-2.0+). It is the most promising route to large CPU gains.
