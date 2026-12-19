# Test results

Every row says where and when it ran. "Not run" means exactly that. No result
here comes from an iPad yet.

## Session 1: 2026-11-11, Windows 11 development PC (Intel i5-14600K), no Mac, no iPad

### Verified here

| What | Result | How |
|---|---|---|
| Core unit tests (native Windows x86-64, Zig clang 19) | **32 tests, 327 checks, 0 failures** | `python tools/build_core.py test` |
| Bugs the tests caught and that were fixed | QMP negotiation id collided with a command queued before the greeting. The journal demoted running steps on every load (broke the C API between calls). | tests in `core/tests/test_vm.cpp` |
| Guest agent unit tests (Windows) | **3 tests, 11 checks, 0 failures** (the uinput mapping test only compiles for Linux; CI runs it on arm64 Linux) | `python tools/build_core.py agent` |
| Cross-compile for the guest | `ideck-agent` (733 KB), `ideck-bench`, core and agent tests: aarch64-linux-musl and x86_64-linux-musl, **no warnings with `-Werror`** | `build_core.py all --target aarch64-linux-musl` |
| Python tests | **11 run, 0 failures, 2 skipped** on Windows (the POSIX symlink/exec-bit install test runs in CI) | `python -m unittest discover -s guest/tests` |
| Steam bootstrapper against Valve's live data | Parsed the real `steam_client_linuxarm64` manifest (version 1792618285); selected `steam_linuxarm64` and `bins_linuxarm64_linuxarm64` | `RealManifestFormatTests` with `IDECK_STEAM_MANIFEST` |
| ARM64 Steam client packages | Downloaded `steam_linuxarm64` (4,552,071 B) and `bins_linuxarm64_linuxarm64` (110,383,070 B); **both SHA-256 matched the manifest**; `steamrtarm64/steam` is ELF AArch64; zip entries carry no exec bits (so the bootstrapper restores them) | curl, sha256sum, Python zipfile |
| Core C API through ctypes (the path the CI boot test uses) | Built the exact desktop-test QEMU command line; `memory.plan` on 12 GiB / 6 GiB limit → **3072 MiB guest, 384 MiB TB cache**; controller packet encoding correct | `ideck_core.dll` + `tools/ideck_host.py` classes |
| Shell scripts | `bash -n` clean for all 10 scripts | Git Bash |
| Python files | `py_compile` clean | |
| Native benchmark baseline (Windows x86-64, not iPad) | int 2344 Mops/s · fp 9692 MFLOP/s · 20-thread int 16110 Mops/s (6.87×) · memcpy 4590 MB/s · read 8710 MB/s · latency 106.7 ns · ipc 9.67 Gops/s | `ideck-bench.exe` |

### Written but not compiled or run here

| Component | Why not | Where it gets verified |
|---|---|---|
| iOS app (Swift, Objective-C, XcodeGen project) | needs Xcode / the iOS SDK | `ios.yml` on a macOS runner |
| UTM sysroot fetch/build | needs macOS | `ios.yml` |
| Linux image (`linux/build-image.sh`) | needs root on arm64 Linux | `runtime.yml` on `ubuntu-24.04-arm` |
| Boot test: agent ready, virtual controller, provisioning, Steam install, benchmark in the guest, screenshots | needs the image | `runtime.yml` |
| Steam client actually starting in the guest | needs the boot test, then a device | `runtime.yml` screenshots, then iPad |
| JIT with StikDebug, Venus over MoltenVK, SPICE display, audio, controllers on iPad | needs an iPad | device |
| Any game | needs all of the above | device |

## Session 2: 2026-11-11, GitHub Actions (repo `ahmedps520-svg/iDeck`)

### CI (`ci.yml`, commit `cbcae63`): all 8 jobs green

Core and agent tests on Windows 2025, Ubuntu 24.04 x64, Ubuntu 24.04 arm64
and macOS 15; core built with AppleClang/CMake; arm64 test binaries and
`ideck-bench --quick` run under qemu-user; shellcheck and `py_compile` lint.
On arm64 Linux this includes the uinput mapping test and the POSIX
end-to-end Steam bootstrap test that are skipped on Windows.

### Linux runtime 0.1.1 boot test (`runtime.yml` run 42999579844, `ubuntu-24.04-arm`, QEMU 8.2 TCG, `-cpu neoverse-n1`, 4 vCPU, 4 GiB)

Not an iPad: this is the same image and agent protocol under TCG on a GitHub
arm64 server core, with no GPU passthrough (`desktop-test` profile).

| Check | Result |
|---|---|
| Image build (mmdebstrap Debian 13 + backports Mesa 26.1.6, kernel 6.12.116) | ✓ about 75 s |
| Boot to agent `ready` | ✓ **34.4 s** |
| Virtual controller from a host packet | ✓ `Microsoft X-Box 360 pad (iDeck 1)` appeared in `/proc/bus/input/devices` |
| Provisioning: Steam ARM64 client bootstrap | ✓ 2 packages, manifest 1792618285, `steamrtarm64/steam` installed |
| Provisioning: FEX RootFS | ✓ Ubuntu 24.04 EroFS downloaded, hash-checked, mounted at `/usr/share/guestos/fex-mesa` |
| Self-test | 14/16. **Failed: opengl and vulkan → llvmpipe** (expected, because the CI profile has no virgl/Venus). Passed: 4 KiB pages, LSE, LRCPC, library disk (ext4 formatted on first boot), DNS, DRM render node, uinput, agent, Steam binary, FEX RootFS, user namespaces |
| Audio | reported "ok" with sink `auto_null`, which is PipeWire's dummy sink (the CI profile has no sound device). The self-test was then fixed to fail on `auto_null`. |
| Steam service | ✓ `ideck-steam` active with Steam processes; the PIDs changed during the run (a self-update restart) |
| Steam window | **not seen** within about 6 minutes of screenshots (the X session background only). The next boot test waits up to 60 minutes and saves Steam's journal. |
| Clean shutdown via agent | ✓ QEMU exit 0 |

Guest CPU benchmark (`ideck-bench`, inside the TCG guest on the runner):

| Benchmark | Result |
|---|---|
| int_single | 2698 Mops/s |
| fp_single | 220 MFLOP/s |
| int_multi (4 vCPU) | 10171 Mops/s (3.77×) |
| mem_bandwidth (memcpy) | 366 MB/s |
| mem_read | 3702 MB/s |
| mem_latency | 523 ns |
| syscall | 25.4 µs |
| ipc | 2.16 Gops/s |
| jit_translate | 14.1 µs per block (warm 0.37 µs) |

What this tells us: integer code translates well. Floating point, memcpy and
syscalls are the TCG bottlenecks (soft-float helpers, byte-wise memory
helpers, full exception round trips). The iPad's M5 will have different
absolute numbers.

### Linux runtime 0.1.2 boot test (run 43004292541): Steam UI did not load

Boot 34.8 s; provisioning, controller, benchmark and shutdown as for 0.1.1.
The new 60-minute Steam-window wait and the saved journal showed the client
**crashing in a loop (296 restarts)**:

```
dlmopen steamui.so failed: libgtk-x11-2.0.so.0: cannot open shared object file
Fatal error: Failed to load steamui.so
```

The updater, manifest check and download hosts all worked under TCG. Two
causes, fixed for 0.1.3:

1. **Missing system libraries.** The `DT_NEEDED` entries of every ELF in the real `bins_linuxarm64_linuxarm64` package were parsed. Added to `linux/packages.txt`: GTK2 (`libgtk2.0-0t64`), OpenAL, libnm, SDL2, libavif, ICE/SM, fontconfig, freetype, libsndfile, libasyncns, libssh2, brotli, OpenSSL 3, libX11-xcb, libpipewire and the X extensions.
2. **Minimal install never completed.** With only the 2 core packages, the client reported "installed version == manifest version … Nothing to do" and never fetched CEF (`libcef.so`), SDL3 or the codecs. The bootstrapper now installs the full set by default (34 packages, 996 MB), and `--check` requires a recorded full install.

A new self-test check (`steam-libs`) runs `ldd` on the client's main binaries
and names any library that does not resolve.

### First device run (iPad17,2 = M5 iPad Pro, iPadOS 27.2, build 9)

| Finding | Fix |
|---|---|
| QEMU exited 36 ms after start: `Property 'virtio-gpu-gl-pci.refresh_rate' not found` | removed the property (build 10) |
| App memory limit measured at **5120 MiB** (5110 MiB available at launch), so the planner chose a 2 GiB guest | planner retuned: 3 GiB at this limit (build 10) |
| `CS_DEBUGGED` true but `P_TRACED` false: StikDebug attached and detached at once (no script assigned to an unknown app) | in-app JIT request with `script-name=legacy.js`, and P_TRACED required on iPadOS 26+ (build 11) |

### Device run, build 15 (iPad17,2, iPadOS 27.2, runtime 0.1.1)

Measured from `ideck.log`, `qemu.log` and `console.log` shared from the device:

- JIT through StikDebug legacy.js: `CS_DEBUGGED` true, `traced` true.
- Linux reached the guest agent **10 s** after QEMU started (guest 3072 MiB, 4 vCPU, TB cache 384 MiB).
- In-guest setup: `install-steam` done (the 0.1.1 minimal client), `install-compat` done (FEX RootFS downloaded, verified and mounted).
- `init-graphics` failed. Every Venus blob creation failed: `virtio_gpu_virgl_process_cmd: ctrl 0x10c, error 0x1200` (RESOURCE_CREATE_BLOB → ERR_UNSPEC), followed by MAP/UNMAP_BLOB and UNREF failing for the missing resource. This happened once per provisioning attempt.
- iPadOS terminated iDeck about 75 s into setup. `crash.log` was empty, so no signal reached the app, which points to a memory kill. The trace showed the app footprint climbing steadily while the guest itself reported only 133–386 MiB used:

  | Time | Footprint | Available |
  |---|---|---|
  | 12:39:21 | 857 MiB | 4262 MiB |
  | 12:40:01 | 2282 MiB | 2837 MiB |
  | 12:40:31 | 3228 MiB | 1891 MiB |

  The growth matches guest RAM being touched by page cache during the Steam and FEX downloads. Guest RAM is anonymous memory, so all of it is charged to the app. The installer's `provision.retry` then restarted provisioning twice, re-running the GPU probes each time.

| Finding | Fix (build 16) |
|---|---|
| Guest page cache charged to the app footprint | guest RAM in a shared file mapping in Caches (`memory-backend-file,share=on`), on by default; no balloon in that mode (QEMU cannot discard file-backed RAM on Darwin) |
| Venus blob memory: UTM's virglrenderer uses `shm_open("<app group>/<hex>")`, which the sandbox allows only for an app group in the code signature | at launch, read the signed entitlements (csops) and probe shm under each candidate group; Vulkan is turned off for the session when none works (OpenGL is unaffected) and the reason is logged |
| A failed graphics check stopped setup and triggered retries | `vulkan` is an optional check; a step with only optional failures ends as `warning` and setup continues; the automatic retry is only for the download steps; step details are logged |
| The device stayed on runtime 0.1.1 | the newer-runtime check now runs until setup completes, not only before the first boot |

### Linux runtime 0.1.3 boot test (run 43015376314): Steam install failed on layout

- Boot to agent in 34 s.
- FEX RootFS mounted (Ubuntu 24.04 EroFS).
- `steam-libs`: "all client libraries resolve", so the 0.1.2 GTK gap is closed.
- The full Steam install (34 packages, 996 MB) extracted every package, then failed with `/home/deck/.local/share/Steam/steamrt64 exists and is a directory`. Checked from the published zips:
  - `steam_steamrt_linuxarm64` ships `steamrt64/steam` as an x86-64 ELF (`e_machine` 0x3e).
  - `bins_steamrt_linuxarm64` puts x86-64 client libraries in `steamrt64/` and x86 ones in `steamrt32/`.
  - The bootstrap's `steamrt64 → steamrtarm64` link collided with that real directory.
- `ideck-steam.service` then re-ran the whole install on every restart: 14 restarts, about 4 min CPU and a 2.4 GB memory peak each.
- `steam_window_seen` was false.
- GL, Vulkan (llvmpipe) and audio (`auto_null`) failed as expected on a CI runner with no GPU or sound device.

### Device run, build 16 (iPad17,2, iPadOS 27.2, runtime 0.1.1 → 0.1.2)

- The code signature has **no app group** (`app groups []`; the group in the logs came from the Info.plist fallback). `shm_open("group.com.ideck.app/…")` failed with EPERM, so Vulkan was turned off for the session as designed.
- Guest RAM was file-backed. The footprint was 610 MiB after QEMU start (857 MiB in build 15) and 1002 MiB with the guest at 514 MiB used. No memory termination in this session.
- OpenGL: `virgl`, OpenGL 2.1, Mesa 26.1.6.
- Runtime 0.1.2 still treats Vulkan as required, so `init-graphics` failed and setup stopped. The guest-side change ships in the runtime, not in the app.
- In the session before that, iDeck was launched with JIT attached, then spent 52 s installing runtime 0.1.2 before starting QEMU. It died with SIGTRAP in `tcg_region_init`: QEMU's `brk #0x69` JIT request was never answered. Boots 1–6 s after StikDebug attached worked.

| Finding | Fix (runtime 0.1.4, build 17) |
|---|---|
| `steamrt64` layout collision; a full install over the old link would mix x86-64 files into `steamrtarm64/` | no link and no `.steam-enable-steamrt64-client` flag; an old link is removed together with `steamrtarm64/`, which is reinstalled; extraction refuses to write through symlinks; a complete install requires an AArch64 `steamrtarm64/steam` |
| Install restarted from scratch on every service restart | a retry keeps the packages already extracted; `ideck-steam.service` waits 20 s between restarts and stops after 4 starts in 15 min |
| JIT request unanswered after a long gap | QEMU is not started when the debugger attached more than 45 s earlier; iDeck asks for a relaunch with JIT instead of crashing |

### Linux runtime 0.1.4 boot test (run 43061237530): the Steam client starts

QEMU 8.2 TCG on `ubuntu-24.04-arm`, no GPU and no sound device.

**Setup and launch**
- Boot to the agent took 34 s.
- `install-steam`: "installed 34 packages" (client version `1792618285`, full set), with no layout error. `install-compat`: FEX RootFS mounted. Provisioning finished at 498 s.
- `ideck-steam.service` started `steamrtarm64/steam` (native ARM64), which ran "Verifying installation…".
- `steam_window_seen: true`, for the first time. `screen-01.png` shows the client's own native dialog:

  ![Steam client dialog in the CI guest](images/ci-runtime-0.1.4-steam-client.png)

**Problems seen**
- The Steam UI did not load. `steamwebhelper` (CEF) logged `Failed creating offscreen shared JS context`, and the client showed "Steamwebhelper is not responding" with its own recovery options. Not yet separated: slowness (TCG with llvmpipe on a CI runner) versus a real CEF problem. The next things to try are the software-UI switch (`-cef-disable-gpu`) and the device's JIT speed.
- The client then started its self-update (667,975 KB): it reported "Package file … missing or incorrect size" for its `package/*.zip.vz.*` cache, which the bootstrap does not keep. At 800 s the main process died with SIGBUS (`status=7/BUS`). The service restarted it 20 s later, and the update resumed (312,428 KB left) when the test ended.
- The client wrote crash dumps and uploaded them to Valve's crash reporter (`CrashID=bp-…`). That is Steam's own behaviour, not iDeck's.
- GL and Vulkan (llvmpipe) and audio (`auto_null`) failed as expected on the runner.

### Device run, build 17 with runtime 0.1.4 (iPad17,2, iPadOS 27.2)

- Reported by the user: setup finished without iDeck closing.
- "Resume Steam" showed a black screen with no mouse pointer. Guest CPU stayed at 8–11%, so Steam was not busy updating.
- `qemu.log`: all SPICE channels opened (main, display, cursor, inputs, playback). No virtio-gpu or GL errors.
- `console.log`: `ideck-session.service` (Xorg) and the deck user session started.
- Nothing in the app recorded the display client's state: no object was registered for its events, so `ideck.log` had no display lines.
- Build 18 adds display diagnostics:
  - display events in the log;
  - a state line (channel, size, frame texture, renderer and view);
  - `display.png`, the last frame received from Linux, included in Share logs;
  - CocoaSpice and spice-gtk debug output for the first two minutes.

Build 18 on the device, from `qemu.log` with SPICE debug on:
- The GPU display path works:
  - First scanout 640x480 (boot console). The user saw the Linux boot text on the iPad.
  - Then Xorg switched the output to 1280x720. CocoaSpice took the new scanouts (one stale fd ignored, as designed) and kept receiving `gl draw 1280x720` updates.
- No pointer, by design so far: `ideck-session.service` starts Xorg with `-nocursor`, and the cursor channel only ever got `set_cursor: flags 1, size 0`.
- The desktop background is `#0b0b0d`. The black screen therefore fits Linux showing an empty desktop with no Steam window. Steam's state is not visible from the app logs.
- Mouse mode switched to client (absolute) once the guest SPICE agent connected.

Build 19 saves the Steam, X session and provisioning journals from Linux (`linux-*.log`) for Share logs, and logs Steam's service state.

### Device run, build 19 with runtime 0.1.4: the Steam client runs on the iPad

From `linux-steam.log`, `ideck.log` and `display.png`:

**Startup**
- Linux took 9 s to the agent. Provisioning took the cached fast path: setup `done`, with graphics and self-test as `warning` (Vulkan llvmpipe only; OpenGL `virgl`, 2.1).
- `steamrtarm64/steam` started 15 s after boot. Its updater checked `steam_client_linuxarm64`: "installed version 1792618285 … Nothing to do". Verification skipped.
- The client reached its UI start: `steamsysinfo` GPU topology (llvmpipe, since Venus is off) and `steamwebhelper` launch. `ideck.log`: `steam: service active, 9 Steam processes`.
- Guest CPU dropped to 0–5% within a minute.

**Problems**
- `steam-runtime-launcher-service: not found`, `steamrtarm32/gldriverquery: not found` and `lspci: not found` once, then `lsof: not found` every few seconds.
- An assert minidump was uploaded by the client, and Valve's server discarded it.
- `display.png`, the frame CocoaSpice received:
  - It shows the desktop with several unpainted light-grey windows stacked at the lower right: Steam's windows, opened but not drawn by `steamwebhelper` (CEF).
  - The PNG is lighter than the real screen: CIImage treats the texture as linear, so the `#0b0b0d` background comes out about `#3c3b40`.

  ![Frame received from Linux on the iPad](images/device-build19-display.png)

- The app's view went black although frames had arrived. `IDSpiceClient` keeps one attached view, and `DisplayViewController.deinit` called `detachFromView()` unconditionally. A controller that SwiftUI tore down after its replacement had attached took the display away from the new view. A re-attached view also kept the renderer's 1:1 scale (`scale 1.000` in the log) until the display size next changed.

| Finding | Fix |
|---|---|
| Old view controller detached the new view | `detach(from:)` only detaches the given view; the view re-attaches in `viewDidAppear`; viewport is recomputed after layout (build 20) |
| No pointer | Xorg no longer runs with `-nocursor`; `xsetroot -cursor_name left_ptr` (runtime 0.1.5) |
| `lsof` / `lspci` missing | `lsof` and `pciutils` added to the image (runtime 0.1.5) |
| Steam windows unpainted | not fixed yet; next test is Settings › Software-rendered Steam UI (`-cef-disable-gpu -cef-disable-gpu-compositing`) |

### Device run, build 21 with runtime 0.1.5: Steam UI usable (user report)

Reported by the user, 2026-11-11; no screenshot or logs from this session yet:
- "ITS WORKING WE ARE IN STEAM": the Steam client UI rendered on the iPad. Settings › Software-rendered Steam UI was on, so CEF ran without GPU (`-cef-disable-gpu -cef-disable-gpu-compositing`), and build 21 restarted Steam for the option to apply.
- The UI was "very laggy and heavy" with no game open.
- Scrolling did not work. In builds up to 21, one-finger drag only moved the pointer, and two-finger drag sent wheel steps derived from finger velocity.
- Supermarket Simulator (a Windows game) installed. Pressing Play showed "Running" but no game window appeared. That path runs Proton (x86-64) under FEX inside TCG, and DXVK on Vulkan llvmpipe, because Venus is off without an app group. Logs from the launch are still needed.

Build 22: one-finger drag scrolls (wheel notches by finger distance), two-finger and trackpad scrolling use the same distance-based mapping, and trackpad click-drag is a left-button drag. Runtime 0.1.7:
- adds Lightweight Steam (`-nofriendsui -nochatui`, on by default);
- makes the agent queue Steam start, stop and restart without blocking.

### CI, Linux runtime 0.1.6 software-UI boot test (run 43081858902): inconclusive

Steam was started with `-cef-disable-gpu -cef-disable-gpu-compositing`
(`--steam-software-ui`), the app's Software-rendered Steam UI path.
- The client started, but `steamwebhelper` restarted about every 10 s.
- The client logged `Failed creating offscreen shared JS context`, wrote assert dumps, and exited with SIGBUS three times. systemd then stopped retrying.
- Every screenshot was blank (4319-byte PNGs).

The same mode shows a working Steam window on the iPad (build 21, above). In
the CI VM (no virgl, llvmpipe only) the Steam UI has never loaded in any mode:
the GPU-mode tests (0.1.4, 0.1.8) only reach Steam's own "Steamwebhelper is
not responding" dialog. This result says nothing about the device.

### Vulkan without app groups (build 24, CI only)

Problem: Sideloadly free-account signing carries no app group, so
virglrenderer's `shm_open("<group>/<hex>")` fails with EPERM and every Venus
blob failed. Builds 16–22 therefore turned Vulkan off.

Build 24 serves those calls from unlinked files in `tmp/ideck-gpu`
(`ios/iDeck/Native/IDSharedMemoryFallback.c`):
- the `shm_open`/`shm_unlink` import slots of the embedded frameworks are pointed at a stand-in;
- the stand-in tries the real call first.

Evidence so far:
- **Static check of the build 22 IPA** (Mach-O indirect symbol tables, `shm_imports.py`): `virglrenderer.1`, `qemu-aarch64-softmmu` and `spice-server.1` import `_shm_open` and `_shm_unlink` through `__DATA_CONST,__got`. All are arm64 (not arm64e) with chained fixups, which is the layout the stand-in rewrites.
- **CI `shm-fallback` job (macos-15, commit `f5b47b4`): PASS in both modes.** A test library repeats anon_file.c's sequence (named `shm_open` with O_EXCL retry, `shm_unlink`, `ftruncate`, two `MAP_SHARED` mappings) at 16 KiB, 1 MiB and 64 MiB, plus the EEXIST case.
  - Plain run: 1 image and 2 slots redirected; 5 of 6 calls answered with files; no file left behind.
  - Under `sandbox-exec` with `(deny ipc-posix-shm*)`: the real `shm_open` fails with "Operation not permitted", as on the iPad. All allocations still succeed through files.
- **On device**, not yet run. At launch the app repeats the sequence and has Metal wrap the file mapping (`newBufferWithBytesNoCopy`, as MoltenVK does for imported host memory), copy it and write into it. The `signature:` log line then reads `GPU shared memory file-backed fallback (...)` and `vm:` shows `vulkan true`. Whether Venus then gives the guest a working Vulkan device is the open question for the next device run (Runtime › Self-test `vulkan` check).

### iPhone and 8 GB devices (build 24, CI only)

- Core tests: 35 tests, 344 checks, 0 failures. New cases:
  - 8 GB device (7680 MiB, 3400 MiB limit): a 3 GiB guest fits only with file-backed guest RAM;
  - 12 GB device with the measured 5120 MiB limit: 4 GiB.
- Not run on an iPhone or an iPad Air yet.

**Build 24 IPA** (`ios.yml` run 43109479420, commit `ca3ca06`, 19.0 MB):
- `UIDeviceFamily` [1, 2] (iPhone and iPad); all 34 needed frameworks are embedded.
- The app binary contains the fallback's strings (`ideck-selftest/%x`, `ideck-metal/%x`) and imports `_dyld_register_func_for_add_image`.
- The three frameworks still import `_shm_open` through `__DATA_CONST,__got`.

### Linux runtime 0.1.8 boot test (run 43109484177): published; Steam UI as in 0.1.4

- Boot 32.3 s. Provisioning ran and the runtime was published as `runtime-0.1.8` (system.img.xz 329,766,164 bytes).
- Steam started with the Lightweight flags: `-noverifyfiles -nofriendsui -nochatui -no-cef-sandbox`.
- At 676 s the first non-blank screen showed Steam's "Steamwebhelper is not responding" dialog. It is byte-identical to the 0.1.4 screenshot, so the CI result has neither improved nor regressed. The UI still does not load in the CI VM.
- zram swap is not created here: the CI guest has 4 GiB, above the 3.5 GiB threshold.

### Device run, build 23 with runtime 0.1.8: sessions end while Steam updates (2026-11-12)

The user reported "It crashed" and shared logs from iPad17,2, iPadOS 27.2.

- **The app was build 23, not 24.** The launch line has no `RAM … cores …` fields (added in build 24). The signature line says "GPU shared memory unavailable" instead of the build 24 file fallback, and the log has `vulkan: off`. The Venus file fallback is therefore still untested on a device.
- Runtime 0.1.8 was active: Steam ran with `-noverifyfiles -nofriendsui -nochatui -no-cef-sandbox`, and the provisioning, zram and self-test steps ran. Self-test passed 16/17; the failing check was Vulkan on llvmpipe, as expected with Vulkan off.
- **Valve published a Steam client update** (installed 1792618285 → 1794424036). Steam downloaded 574,010 KB in about 27 s, then logged "Installing update… Extracting package…". In the CI journal (runtime 0.1.6) the same stage took about 6.5 min under emulation:
  - extracting: 4 min 48 s;
  - installing to cleaning up: 1 min 42 s;
  - then "Update complete, launching Steam…".

  During that time only the small updater window is on screen.
- Three app sessions within four minutes, all launched with JIT (`traced true`). The exact moments the first two ended are not in the logs.
  - **A**, about 04:07: its saved Linux journals end in "Extracting package…" at 04:08:08. The session ended before 04:09:50.
  - **B**, 04:09:50: the last line is at 04:10:29, 37 s after boot started. Footprint was flat at 971–981 MiB with 4.1 GiB of headroom, and memory pressure was "normal".
  - **C**, 04:10:41: still running when the logs were shared. Steam logged "didn't shutdown cleanly" and the update started again.
- `crash.log` had only one entry, from 2026-11-11 13:12 UTC: SIGTRAP in `tcg_region_init`, the unanswered JIT request seen in build 16. Sessions A and B therefore did not end with a signal that the handler sees. That leaves SIGKILL: an iOS memory or watchdog kill, the app switcher, or StikDebug launching iDeck again. The logs cannot tell these apart, because build 23 recorded no app lifecycle, memory-pressure or debugger state.
- The shared `linux-*.log` files came from session A, not from the session in `ideck.log`. The first journal capture was at 60 s, so B never saved its own.
- `display.png` (session C) shows the Steam updater window with grey, unpainted Steam windows around it.

| Finding | Change (build 26) |
|---|---|
| No record of why a session ended | Linux sessions are recorded in `linux-session.json`. At the next launch iDeck logs `previous session: … ended without a crash signal` (or the crash signal), with the last app state. The home screen shows a notice explaining it |
| No lifecycle, pressure or debugger state in the trace | `app: active / inactive / background / foreground / memory-warning / thermal / terminating` lines; `memory pressure from iOS: …` and pressure actions are logged; the 10 s `mem:` line adds `traced`, thermal state and free disk space |
| Leaving the app froze Linux mid-write | On entering the background iDeck takes a background task, runs `fs.sync` in Linux and saves the journals before iOS suspends it |
| Journals from an earlier session were shared | First capture 20 s after the agent is ready, then every 30 s. Each file starts with a `# captured … by iDeck pid …, Linux up since …` header |
| The Steam update looked like a hang | iDeck reads Steam's journal and shows "Steam is downloading a client update: X of Y MB" or "…installing…" over the display (every 6 s while it runs) |
| `StorageManager.decide()` (iOS "important usage" free-space query) ran on the main thread on every 2 s metrics event | Runs off the main thread, at most every 30 s |

Build 26 checks:

- **Build 25 (`ab23159`) failed to compile.** A string literal in `LogParsers.swift` contained a raw line break, and the new CI job caught the same error.
- **Build 26 (`2648d19`, run 43155401363)** produced an IPA of 19,073,733 bytes with CFBundleVersion 26, `UIDeviceFamily` [1, 2] and no `UIBackgroundModes`.
  - The new log strings are present in the binary.
  - All `@rpath` dependencies resolve (37 frameworks embedded, 34 needed).
- **CI `log-parsers` (run 43155390530):** 17 of 17 checks passed. These cover download progress with thousands separators, each stage through to "Verification skipped", and crash.log and trace parsing.

Not run on a device yet:

- the new behaviour;
- what actually ends sessions there (**not yet known**).

### Linux runtime 0.1.9 and builds 27–29 (CI, 2026-11-12 to 2026-11-22)

All of this was measured on GitHub `ubuntu-24.04-arm` runners under Ubuntu's QEMU 8.2 TCG (4 vCPU, 4 GiB, `neoverse-n1`). None of it has been run on a device yet.

**1. Kernel page-table isolation (`kpti=0`).** The A/B benchmark ran in each of the runtime runs below (43218566550, 43223248641, 43577647630, 44962279654). The kernel command lines were identical apart from `kpti=0`.

| Run | KPTI on: syscall / mem latency / memcpy | `kpti=0`: syscall / mem latency / memcpy | Boot to agent (on → off) |
|---|---|---|---|
| 43218566550 | 20,689 ns / 426 ns / 388 MB/s | 2,907 ns / 206 ns / 1,106 MB/s | 33.2 → 21.8 s |
| 43223248641 | 20,282 ns / 423 ns / 363 MB/s | 2,904 ns / 216 ns / 1,013 MB/s | 32.7 → 22.0 s |
| 44962279654 | 21,296 ns / 424 ns / 355 MB/s | 2,865 ns / 219 ns / 997 MB/s | 33.3 → 21.6 s |

The kernel's own messages, reported by the agent:
- without `kpti=0`: `CPU features: kernel page table isolation forced ON by KASLR`;
- with it: `… forced OFF by kpti command line option`.

**2. Steam's package files and installed version.**

| Run | Bootstrap wrote | Steam's first start | After a Steam restart |
|---|---|---|---|
| 0.1.8 device log (2026-11-12) | nothing kept | "Package file … missing" for all 34 packages; 574,010 KB download, then extract | — |
| 43218566550 | VZ copies in `package/` | 0 missing, 0 downloads; "installed version 0", "uninstalled manifest found" | not tested |
| 43223248641 | + manifest copy as `.installed` | same: "installed version 0" | not tested |
| 43577647630 | same | same | Steam restarted and installed itself: extract 2 min 43 s, then install 44 s. Afterwards `package/` held `steam_client_linuxarm64.manifest` (the manifest, 12,393 bytes) and a 1,550,574-byte `.installed`, and all 34 archives (684,921,978 bytes) were still there. |
| 44962279654 | VZ copies + `steam_client_linuxarm64.manifest` | **"Download skipped: … version 1794536281, installed version 1794536281"**, "Nothing to do" | **Same "Download skipped", no install** |

**3. Steam's UI while away** (run 44962279654, build 29's `steam-ui-daemon`, Steam sign-in window):
- Guest CPU, 60 s average across 4 vCPUs:
  - window shown: 22.5%;
  - `away` (1 window minimised, 7 `steamwebhelper` processes at nice 19): 13.5%;
  - shown again: 18.5%.
- Screenshots: the `away` frame is the empty desktop (4,319 bytes). The `visible` frame shows the sign-in window again (34,414 bytes).
- Only the sign-in screen can be measured in CI, since there is no Steam account. On the library page, which animates and loads images, the saving is expected to be larger, but that is not measured.

**Other results.**
- Steam's real UI appeared in every 0.1.9 run, about 2.5 min after Steam started. 0.1.8 showed only "Steamwebhelper is not responding".
- The whole boot test now takes 12 to 25 min, against 1 to 3 hours before.

**Published:** runtime 0.1.9 (run 44965400192, 2026-11-22). The image was rebuilt from the boot-tested commit `6d37c18` with the boot test skipped, so its Debian packages were fetched again on that day. `system.img.xz` is 329,889,656 bytes. `runtime-latest/manifest.json` now names 0.1.9.

**App builds:**
- **Build 27** (run 43217211098): IPA compiled.
- **Build 28** (run 43218571816): 19,079,908 bytes, CFBundleVersion 28; 37 frameworks embedded, none missing; `kpti=0`, the signing-profile and memory-check strings present. Sent to the user on 2026-11-14.
- **Build 29** (run 44962282335): 19,085,630 bytes, CFBundleVersion 29, `UIDeviceFamily` [1, 2]; none missing; the Steam-UI strings present.

**CI checks (runs 43218534695, 43223248162, 43577647716, 44962279257):** every job passed, including:
- the CI test that decodes a real VZ package from Valve's CDN and compares it file by file with the plain zip;
- shellcheck of `steam-ui-daemon`;
- the signing-profile parser checks.

### Build 30: SideStore/AltStore update feed (CI and this PC, 2026-11-22)

`ios.yml` run 45011924870 (commit 0703c75). Both jobs passed: `sideload`, and `publish`, which releases the build and updates the feed.

**IPAs** (release `ios-build-30`):
- `iDeck.ipa`: 19,085,649 bytes, unsigned (no entitlements), for Sideloadly.
- `iDeck-SideStore.ipa`: 19,123,895 bytes, SHA-256 `048b52a0…70007787`. `ldid -e` shows the four entitlements of `iDeck-SideStore.entitlements`, including the app group `group.ideck`.
- Both IPAs: CFBundleShortVersionString `0.1.30` (builds up to 29 were `0.1.0`), CFBundleVersion `30`.
- Both contain the same 198 files. Only the main executable differs. The dependency check finds nothing missing in either.

**Feed** (`ios-feed/source.json`):
- The publish job wrote it from the IPA (no earlier feed existed).
- It then downloaded the feed and the IPA again, as SideStore does, and checked them against each other: version, build, size, SHA-256, four entitlements and two privacy keys all matched.
- The same check (`--verify-url`, `--expect-version 0.1.30`) passed from this PC through GitHub's 302 redirect. The icon downloaded (36,105 bytes).

**Tests:** `tools/tests` ran 20 tests, all passed, on Windows and in CI's lint job (CI run 45011924360, every job passed). They use synthetic signed thin and fat Mach-Os and a local web server that redirects like GitHub.

**Not tried yet on a device:**
- adding the feed and installing from it in SideStore;
- whether SideStore registers `group.ideck.<team ID>` and Venus then uses real shared memory;
- an update from build 30 to 31.

### Device run, build 30 with runtime 0.1.9 (iPad17,2, iPadOS 27.2, paid Apple ID via iloader, 2026-11-22)

Installed with iloader 2.4.2 (Import IPA), together with StikDebug 3.2.2 and SideStore. The logs were copied from the iPad with Apple Devices (Files › iDeck › Logs).

- **Signing:** profile valid until 2027-11-22 (long-lived); increased-memory-limit true; extended-virtual-addressing false. App ID `com.ideck.app.<team ID>`.
- **Boot:** limit 12288 MiB → guest 4096 MiB, TCG cache 384 MiB, 6 vCPUs, Vulkan on with file-backed blob memory. The agent was ready 7 s after QEMU started, with KPTI forced off by the command-line option.
- **User report:** "very very slow". Steam showed its library, signed in. Guest CPU was 60–80% of 6 vCPUs while Steam loaded; footprint about 1.1 GB.
- **Vulkan:** no device in Linux (self-test 16/17). `qemu.log` repeats `APP_SANDBOX_GROUP_ID is 30 chars, at most 28 fit`, followed by failing blob commands. Fixed in build 31.
- **Steam crash:** the main process got SIGSEGV after 155 s; systemd restarted it 20 s later. No cause in the journal.
- Details and what changed: [PERFORMANCE](PERFORMANCE.md#device-run-build-30-ipad172-ipados-272-paid-apple-id-2026-11-22).

### CI, 2026-11-22: Steam UI pinning and TCG cache size

Runtime 0.1.10 candidate (commit 94cc92b), `runtime.yml` boot tests with Steam's sign-in window:
- **Pinning:** Steam's web helper ran on CPUs 2-3 pinned and 0-3 with the `steam-path` taskset (agent `top`). The window after a restart took 90.7 s pinned and 79.0 s unpinned (GPU mode, run 45019076683), and 66.6 s against 66.5 s (software UI, run 45019070085).
- **Cache flushes:** 384 MiB 19 / 35, 1024 MiB 5 / 9, 2048 MiB 2 / 4 (by the window / about 10 min later; runs 45019070085, 45023348581, 45023361147).
- `tools/tests` (24 tests) and the agent's `/proc` parsing test passed.

### CI, 2026-11-23: runtime 0.1.11 candidates (software Steam UI, 1 GiB TCG cache)

- **Steam UI in the agent** (run 45183440240, commit 2ba8b88):
  - `steam-ui-daemon` is gone, and the states still work: the away screenshot is blank (4,319 bytes) and the window is back at 38 KB.
  - Guest CPU on the sign-in screen was 6.3% shown, 7.3% hidden, 6.3% shown again (runtime 0.1.10: 11.6, 9.6, 10.3).
  - TCG cache flushes: 4 by the window, 7 in total.
- **Lean Chromium options:** no gain. 60.5 s against 60.6 s to the window, 7 against 8 processes, 1534 against 1450 MB. Removed again.
- **CPU model, `--bench-only`** (run 45183440240):
  - `mem_copy_glibc` (new): n1 2,698, max 3,843, n1 again 2,732 MB/s.
  - Other results within noise.
- **Full boot tests, n1 against max** (runs 45190915383, 45190934622):
  - On both, Steam's window appeared (621 s and 650 s after start) and the UI states worked.
  - Benchmark, n1 against max: `mem_copy_glibc` 2,630 / 3,225 MB/s, `fp_single` 181 / 224, `mem_latency` 213 / 184 ns.
  - The app uses `max` from build 34.
- **Disk flushes** (QMP `query-blockstats`, run 45190915383):
  - Library disk: 1,119 flushes taking 19.0 s by Steam's window, including the 5.7 GB Steam install.
  - About 1,400 more in the following 20 minutes of Steam restarts.
  - That is on the CI host's fdatasync; the iPad's F_FULLFSYNC is logged from build 34.
- **Zink, first attempt:** the window never drew. The web helper's GPU process loaded the Vulkan loader and `libvulkan_radeon` but had no device, because CI has no GPU and Zink skips CPU Vulkan devices. The next check runs Zink on lavapipe (`zink-cpu`).
- **Tests:** agent 49 checks; `tools/tests` 25; guest Python 26 (including `steam_prefs.py`); all passed.
- **Final 0.1.11 check** (run 45200353511, `max`, light library on, software UI):
  - Steam's window appeared, the UI states worked, and there was no crash.
  - A restart to the default drew the window in 62.6 s.
  - Zink on lavapipe loaded (`libvulkan_lvp`, `libgallium` in the GPU process), but the window never drew.
- **Zink with kopper** (run 45209949087, runtime 0.1.12 candidate):
  - The window drew correctly in 120.8 s; the browser and GPU processes both ran on Zink over lavapipe.
  - CPU in the following 60 s was 20.6%; a restart back to software drew the window in 72.6 s.
- **Published:** runtime 0.1.11 (run 45209862503, commit 14e21d0), runtime 0.1.12 (Zink kopper fix, commit c805838), and app build 34 (run 45200443080, in the SideStore/AltStore feed).

### Engine patches: native floating point and process switches (CI, 2026-11-23)

iDeck's QEMU from this point is UTM's QEMU 10.0.12 plus `engine/qemu/*.patch`
([CPU_ENGINE](CPU_ENGINE.md)). Nothing in this section ran on an iPad.

**Instruction check and benchmarks** (`engine.yml`, ARM64 runner, Neoverse N2; the
same static binaries on the runner's CPU and in guests with 4 vCPUs):

| Run | What | Result |
|---|---|---|
| 45240386488 | first build of the patch; 186 patterns | registers equal to hardware for all; FPSR differed on 5 (a stray inexact flag) |
| 45242298976 | per-run dumps of those 5 | the flag appears only on the first run of a newly translated block |
| 45243645133 | translator's own FP flags kept out of the guest's | registers and flags equal for all 186 |
| 45245742398 | slot cache (values stay in host registers); 189 patterns, 90,000 mixed-sequence runs | all equal; fp_scalar 14.8 to 35.7 Mpairs/s, fp_convert 35.7 to 115.1, fp_vector 59.1 to 429.3, fp_single 228 to 586 |
| 45251783425 | patch 0002, TLB entries of the kernel kept | all equal; ctx_switch 89.9 to 47.3 us |
| 45253235590 | 0002 also keeps the kernel's jump cache entries | all equal; ctx_switch 99.1 to 28.7 us, ctx_switch_64p 122.0 to 48.8 us |

- The check found a real difference in another emulator: Ubuntu's QEMU 8.2, which
  the boot tests used until now, computes `FJCVTZS` differently from hardware
  (`bench-max`, run 45254513225). QEMU 10.0.12 does not.
- A benchmark bug surfaced the same way: `ctx_switch` hung on the runner's CPU
  (run 45249819016) because the child kept its own copy of a pipe end.

**iOS build of the patched QEMU** (`ios.yml` on the `engine-host-vfp` branch):
- Run 45242404771: QEMU compiled, installed and passed UTM's framework fix-up; the
  script's own check then failed on a `grep -q` under `pipefail`.
- Run 45246869561: passed. QEMU (aarch64-softmmu only) builds in 5 minutes against
  UTM's prebuilt sysroot with UTM's script, compiler and flags; it links the same
  set of libraries as UTM's QEMU (the script compares), with VirGL 1.3.0, SPICE,
  slirp, libusb and usbredir found. PNG support is off in this build (pkg-config
  did not find zlib for libpng); the app does not use it. The IPA packaged.

**Whole image on the patched QEMU** (`runtime.yml`, 4 vCPUs, 4 GiB, `max` CPU
model, software-drawn Steam UI as on the iPad):

| | 45255288785: options off (control) | 45246861541: native FP | 45254513225: native FP + kept TLB |
|---|---:|---:|---:|
| Boot to agent | 21.9 s | 22.8 s | 22.4 s |
| fpcheck in the image, against the build host's CPU | all 189 equal | all 189 equal | all 189 equal |
| Steam installed, client started, sign-in window drawn | yes | yes | yes |
| Sign-in window after a Steam restart | 66.6 s | 60.5 s | 60.5 s |
| Guest CPU with the sign-in window shown / hidden | 10.5% / 8.1% | 10.5% / 7.2% | 8.4% / 6.5% |
| fp_scalar, fp_vector, fp_convert | 13.5, 55.4, 32.3 | 33.5, 398.0, 109.8 | 33.6, 353.0, 88.2 |
| ctx_switch, ctx_switch_64p | 131.0, 157.9 us | (not in this image) | 52.3, 73.6 us |
| Steam through Zink on lavapipe (CI-only GPU-UI check) | sign-in page at 120.8 s | splash at 78.6 s, page later (see below) | splash at 73.0 s, page later |

- Benchmark boots without Steam, same run 45254513225: helpers / native FP /
  native FP + kept TLB: fp_scalar 13.8 / 33.9 / 32.3, fp_vector 55.0 / 353.9 /
  375.5, fp_convert 35.3 / 104.3 / 111.2, ctx_switch 109.6 / 106.4 / 39.3 us.
- The sign-in screen itself gains little: starting Steam is mostly translating new
  code, which these patches do not change.
- **The Zink check looked like a defect and was not.** With the options on, the
  screenshot 20 s after the first drawn frame showed an empty dialog, and the
  control with the options off showed the sign-in page.
  - Eleven diagnostic runs (each option alone, the slot cache off, and eight
    with a different eighth of the patterns left to QEMU; runs 45263772871 to
    45264517426) did not line up with any option: native floating point alone
    drew the page, and three unrelated variants showed the empty dialog. Every
    one of those drew the page 18 to 24 s later.
  - The kept frames explain it. Steam first shows a splash, "Waiting for
    network…" over fading cover art, then an empty dialog, then the sign-in page
    at about 118 s. A faster guest reaches the splash at 72 to 79 s, and the test
    took that for the window; the slower control never caught it. All three
    frames are drawn correctly through Zink with the options on.
  - The test now waits until two frames 5 s apart are both drawn and the same
    size (`steam_window_settled`), and keeps the first frame and Steam's journal.
  - The journal of those runs has no web-helper crash or restart.
- `display.set` with a refresh rate failed in these runs. The diagnostic runs
  report why: `cvt: command not found` (Debian 13 no longer ships it with the X
  server). The plain mode also turned out to run at 75 Hz, QEMU's EDID default,
  not 60. Runtime 0.1.13 was published from run 45254513225 with that fault:
  asking for another rate does nothing there. From runtime 0.1.14
  `set-resolution` builds its own modeline and every rate has its own mode.

**Runtime 0.1.14** (run 45356882414, published; the final patches, both options on):
- Boot to agent 22.5 s; Steam installed (33 packages) and started; the updater
  found nothing to download; the sign-in window drew and was minimised and
  restored as before.
- `fpcheck` in the image: all 189 patterns and the mixed sequences equal to the
  build host's CPU, flags included (12.9 s + 4.1 s).
- Refresh rate: `display.set` switched X to `1280x720_120` (xrandr: 120.00) and
  back to `1280x720_60` (60.00).
- Steam restart to the sign-in page: 60.5 s software-drawn; 114.7 s through Zink
  on lavapipe, still drawn 20 s later.
- TCG cache flushes: 1 by Steam's window, 2 after the Zink check.
- Benchmark boots in the same run (helpers / native FP / native FP + kept TLB):
  fp_scalar 13.9 / 34.0 / 33.4 Mpairs/s, fp_vector 54.9 / 360.3 / 372.3 Melem/s,
  fp_convert 35.4 / 102.5 / 108.4 Miter/s, ctx_switch 99.7 / 109.2 / 38.3 us.
  Ubuntu's QEMU 8.2 on the same image: fp_scalar 10.3, fp_vector 37.7,
  fp_convert 24.2, ctx_switch 89.8 us.
- Provisioning reports "failed" in every CI run for the same reason as before:
  the CI guest has software OpenGL and no audio device, which the self-test
  counts as failures (14 of 17 checks pass).

**App builds.** Build 37 (run 45356943725) compiled and packaged the final app code
with both patches; it was a compile check and is not published. Build 38 (run
45364194034) is the published one, in the SideStore/AltStore feed as 0.1.38. Its
IPA was downloaded and checked: the embedded QEMU binary contains the property
names `x-host-vfp`, `x-host-vfp-debug` and `x-asid-keep-global`.

### Device runs, builds 38, 40 and 41 with runtime 0.1.14 (iPad17,2, iPadOS 27.2, 2026-11-24)

Installed with iloader; logs pulled over USB (`dist/device-logs`, not in the repo).

**Build 38 did not start Linux** (two attempts, engine options on, 1 GiB TCG cache):
QMP answered after 3 s, then no console output, no guest agent and a flat 151 MiB
footprint for two minutes.

**Build 40** (diagnostic: boot probe, kernel messages on the console; engine options
switched off by the guard) did not start either. The probe at 20, 45 and 90 s:
- `gen code size 680/1072906240, TB count 1`;
- vCPU 0 at `PC=0000000040000000` (the first guest instruction), its thread at
  100%; the other five waiting.
- So QEMU's translated code never ran: JIT memory, not the engine options.
- On iPadOS 26 and later StikDebug makes the cache executable by writing a byte
  to each 16 KiB page over the debug connection (`legacy.js`, `brk #0x69`).
  StikDebug 3.2.2 encodes those addresses with 36 bits; 1 GiB is 65,536 pages.
  Which of the two limits it hit is not established.

**Build 41** caps the cache at 384 MiB there (the size build 31 ran with):
- Engine options off: Linux up in 7 s (`guest agent ready after 7s`), Steam
  running. `jit memory: executable 0x13a7c0000-0x1527c0000 (384 MiB…)`.
- Engine options on (two starts): the app froze as QEMU started. The log ends at
  `connecting QMP`; no line from the main thread for 80 and 150 s, no crash entry.
  The guard switched the options off and the next start came up. Build 42 has
  them off by default. **Corrected on 2026-11-25: the options were not the
  cause**, see the next section.
- GPU-drawn Steam UI (experimental) on: `SIGSEGV at 0x688` on thread `vkr-ring-6`
  in `MVKCommandBuffer::recordBindPipeline` ← `vkCmdBindPipeline` ←
  `vn_dispatch_vkCmdBindPipeline` (a null pipeline reached MoltenVK). From build
  42 a crash on a Venus thread switches that setting off.
- User report: the pointer works in Steam; in Teeworlds every tap makes the
  cursor jump and nothing is clicked. Taps were sent as absolute positions
  (usb-tablet, 0..32767); a game in SDL relative mode turns those into deltas.
  Build 42 adds the trackpad pointer mode (ARCHITECTURE, Channels); not yet
  tried on the device.
- The floating-point check in Linux has not run on the device (it needs native
  floating point on).

### The frozen starts of build 41, read again (2026-11-25)

Build 42 on the device: the pointer works in Teeworlds (user report; trackpad
mode). Steam's own interface is reported as very slow, the game as smooth.

**The two frozen starts were stopped in JIT preparation, before QEMU read the
engine options.**
- iDeck was stopped as a whole. A running iDeck logs memory every 10 s (build
  40 did, through a boot that never came up) and reports a missing QMP answer
  after 90 s. Neither appears in 80 and 150 s, and the last line comes within
  8 ms of starting QEMU's thread.
- Only a debugger can hold a process like that without a crash entry, and
  StikDebug is attached until it has handled QEMU's `brk #0x69`.
- QEMU reaches that `brk` in `configure_accelerators()` and parses `-cpu`
  after it (`system/vl.c` of `v10.0.12-utm`: lines 3795 and 3837). So the
  options had not been read when the starts stopped.
- While the debugger is attached any stop is silent: `legacy.js` continues
  past every stop that is not `brk #0x69` without passing the signal on, so a
  crash there would also look like a freeze. Which of the two it was (StikDebug
  not finishing the page writes, or another stop) is not known. The starts
  before and after these two, with the same 384 MiB cache, were not stopped.
- What followed from the wrong reading: the guard counted both starts against
  the options, and build 42 switched them off.

**Builds 43 to 46** (not yet run on the device; 46 is the one to install):
- A start counts against the engine options only once QEMU runs with them.
  They are on again, with one failed start as the limit until they have worked.
- The next launch after such a stop says that it happened in JIT preparation
  (`previous session: … stopped in JIT preparation`).
- The TCG cache size is chosen from where QEMU would map it
  ([PERFORMANCE](PERFORMANCE.md#tcg-cache-flushes-measured-in-ci)), and the log
  records the address ranges, what the debugger wrote into the cache, and the
  flush count after 3, 10, 30 and 60 minutes.
- From build 44 a crash on one of QEMU's vCPU threads switches the engine
  options off at the next launch. The guard above only sees starts in which
  Linux never came up; an instruction this processor lacks would crash later,
  at every start.
- A first try with the engine options ends after 45 s without Linux, with a
  message. From build 45 that does not apply when iDeck left the screen
  during the boot, because iOS suspends it then.
- From build 46 a larger cache waits until the engine options have worked or
  are off: one unknown per start.
- CI for build 46 (commit 004b543): the app built and packaged (`ios.yml` run
  45637624632); in `ci.yml` run 45637622679 the Swift checks for the engine
  guard, the start counter and the cache choice pass on macOS, as do the core
  and agent tests on Linux, Windows and macOS. The AppleClang CMake job of
  that run was still waiting for a runner when this was written.
- The IPA of build 46 was checked: version 0.1.46, the patched QEMU with both
  engine options, and the new log lines in the app binary.

**Build 42 logs, pulled 2026-11-25** (kept locally as `Logs-build42`):
- **A third start stopped the same way, with both engine options off** (pid
  1992, 11:19:06Z): the last line comes 14 ms after `connecting QMP`. This is
  the device evidence for the section above.
- The whole process was stopped, not only its main thread: build 42's 12 s
  check runs on a background queue and wrote nothing in the 114 s before the
  relaunch.
- The next start (pid 2009) ran; the debugger held iDeck for 1.26 s while it
  prepared 384 MiB, and the footprint rose from 29 to 423 MiB.
- Recorded starts with a 384 MiB cache: 3 stopped (pids 1901, 1908, 1992), 2
  ran (1912, 2009). With 1 GiB (builds 38, 40) both recorded starts got
  through preparation, in 2.9 s. Too few to say that size matters.
- StikDebug 3.2.2 returns to the app first, then attaches, continues and waits
  for the `brk` (`RunJSView.swift`, `legacy.js`), so it writes the pages from
  the background. Where it stopped is only in StikDebug's own script log,
  which has not been looked at after a stopped start.
- Steam on the device, options off: the guest CPU was busy (24 to 96%)
  until about 70 s after Linux came up and was at 3 to 19% afterwards, the
  same order as the 66.6 s to the sign-in window in CI. With Teeworlds
  running it was 23 to 51%.

**Build 46 was installed with iloader on 2026-11-25** ("Operation completed").
It has not been started yet.

### Steam on the iPad: where its time goes (build 42 logs, read 2026-12-04)

From `Logs-build42` (`linux-steam.log`, `ideck.log`): runtime 0.1.14, 6 vCPUs,
1280×720, engine options off.

- **Every light switch iDeck had was already on.** Steam ran as `steam
  -noverifyfiles -cef-disable-gpu -cef-disable-gpu-compositing -nofriendsui
  -nochatui -no-cef-sandbox steam://open/minigameslist`.
- **Start: 33 s from the service to the window.** Times since Linux booted:
  - 9.2 s: `ideck-steam.service` starts.
  - 14.1 s: Steam starts `steam-runtime-launcher-service`, which is not in the
    ARM64 client's PATH. It ends after 1 s and Steam disables it.
  - 14.8 and 15.3 s: `steamrtarm32/gldriverquery` and `vulkandriverquery` are
    not found (the ARM64 client has no `steamrtarm32`).
  - 15.7 to 18.1 s: Steam uploads an assert minidump to Valve, at every start.
    The answer is `Discarded=1`. What asserts is not in the log.
  - 28.6 s: `xdg-user-dir` not found.
  - 42.1 s: the window (`Desktop state changed`).
- **Game launch: 50 s between Play and the game's own code, mostly idle.**
  - 288.2 s: Steam's `reaper` for Teeworlds (pid 923). By 289.3 s the launch
    wrapper and two more processes run (pids 924 to 926).
  - 338.0 s: the game's first line (pid 1048, `running on unix-linux-amd64`:
    x86-64 through FEX).
  - Steam's log has no line in between. 122 process IDs were used in that time
    (processes and threads).
  - Guest CPU in those 50 s: 15, 11, 8, 6 and 17% of 6 vCPUs. Before Play it
    was 4 to 9%. 15% of 6 vCPUs is 0.9 of one vCPU, Steam's own idle work
    included, so the launch mostly waits. What for is not known. CI cannot
    repeat it: it has no account, and Steam's FEX tool is not part of the
    client package.
  - From runtime 0.1.15, `steam_launch_trace.py` writes `launch-trace` lines
    into `linux-steam.log` for this: the chain of programs below the reaper,
    the system call the last one is blocked in, their CPU time and the number
    of processes started. The app copies the last 400 lines of Steam's
    journal, so pull the logs soon after a launch.

### CI, 2026-12-04: Chromium switches for Steam's UI, and the start limit (run 47438014152)

Runtime 0.1.15 candidate (commit 10265c4), not published. 4 vCPUs, software-drawn
Steam UI, engine options on. The numbers are in
[PERFORMANCE](PERFORMANCE.md#chromium-and-v8-switches-for-steams-ui-none-is-faster-ci-2026-12-04).

- **No switch set was faster than none**: `--js-flags=--jitless`,
  `--in-process-gpu`, and `--disable-lcd-text --force-prefers-reduced-motion
  --disable-smooth-scrolling`. Sign-in window after 56.5 to 66.6 s in all runs;
  the two runs without switches gave 60.9 and 66.6 s.
- **Without V8's JIT the typed text did not appear** within 9 s of the last key
  (`screen-typing-jitless-after.png`: the field has the caret and no text).
- **Typing 150 letters cost 37 to 39 CPU-seconds** beyond idle in the web
  helper, with every switch set that drew the text.
- The switches reached Chromium: the browser process's command line ended with
  them in every run (`browser_switches` in `report.json`).
- **The fifth Steam start in 15 minutes was refused**, twice: the restart for
  `--js-flags=--no-maglev --no-turbofan` and the last restart of the run
  (`ideck-steam.service: Start request repeated too quickly`,
  `start-limit-hit`). Steam stayed stopped until the boot test gave up after
  15 minutes. So that switch set was not measured. The same happens on the
  iPad when Steam's switches in Settings are changed four times within 15
  minutes of the boot. Fixed in the agent of runtime 0.1.15
  ([STEAM](STEAM.md#restarts-and-the-start-limit)).
- Tests at that commit: agent checks and core tests on Linux, Windows and
  macOS (`ci.yml` run 47438010367).

### Linux runtime 0.1.15: published (run 47564480517, 2026-12-05)

Commit c31812f. Release `runtime-0.1.15`; `runtime-latest/manifest.json` names
0.1.15. The app installs it from Runtime › Check for Runtime Update.

What is new in the image:
- Steam's Reduce Motion on and its news window off, next to the two library
  modes ([STEAM](STEAM.md#steams-own-light-settings-runtime-0115)).
- The game launch trace ([STEAM](STEAM.md#game-launch-trace-runtime-0115)).
- Restarts the app asks for no longer count against Steam's start limit.
- The agent's `top` reports CPU time since start and the busiest threads;
  `steam.configure` takes extra Chromium switches for CI A/B runs (none by
  default).

Boot test (4 vCPUs, software-drawn Steam UI, engine options on, 1 GiB TCG cache):
- Linux up in 15.2 s. Steam installed itself and showed its window 380.6 s
  after the boot.
- **Five Steam restarts in 12 minutes all came up** (sign-in window after 36.3,
  36.3, 36.3, 48.3 with Zink, and 36.4 s). In the run before, the fifth start
  within 15 minutes was refused twice. No `start-limit-hit` in the journals.
- `launch-trace: watching for game launches` is in Steam's journal at each of
  the six starts, with no Python error.
- `--js-flags=--no-maglev --no-turbofan`: same start, typing fell behind
  ([PERFORMANCE](PERFORMANCE.md#chromium-and-v8-switches-for-steams-ui-none-is-faster-ci-2026-12-04)).
  Not used.
- Provisioning ends as "failed" in CI as in every run before (14 of 17
  self-test checks: CI has no GPU and no sound device).
- Tests: `ci.yml` run 47564454868 passed (agent and core on Linux, Windows and
  macOS, Swift checks); `tools/tests` 32 and guest Python 45 on this PC.

Not verified:
- Whether Steam honours the two new keys: CI has no account. The first start
  on the iPad logs what Steam had stored (`steam_prefs: light settings written
  (…)`).
- The launch trace on a real game launch.
- Anything on the iPad. Build 46 has not been started there, so the engine
  options and the cache size are still unmeasured on the device.

### CI, 2026-12-06: kernel parameters, cold starts and QEMU's jump cache

Candidates for runtime 0.1.16 and for the engine. Nothing here ran on an iPad.
4 vCPUs, software-drawn Steam UI, engine options on, 1 GiB TCG cache. The
machines CI hands out differed by a factor of two (Linux up in 14.9 to 22.5 s),
so times compare only within one run.

| Run | Commit | What | Result |
|---|---|---|---|
| `runtime.yml` 47658279491 | 851ccba | kernel parameters, one per boot; a Steam start with an empty file cache | four parameters adopted; cold start 34.6 s, warm 28.4 s |
| `runtime.yml` 47665554506 | 46161dd | boot with the four parameters; disk read-ahead 128 to 8,192 KiB | Steam ran (`cgroup: Disabling memory control group subsystem` in the kernel log); no read-ahead was faster |
| `engine.yml` 47666545553 | 994c36a | engine patch 0003 | 189 patterns equal to hardware; `ctx_switch` 26.5 µs |
| `runtime.yml` 47667453709 and 47667470059 | 994c36a | `x-jmp-cache-keep` on and off | whole-cache flushes per Steam restart 564–568 against 101,480–172,416; misses and times the same |
| `engine.yml` 47673952907 | fc91952 | engine patch 0004 | 189 patterns equal to hardware; `ctx_switch` 26.2 µs, stock QEMU 93.0 µs |
| `runtime.yml` 47674005137 | fc91952 | `x-jmp-cache-asid` on and off, two boots each | misses while typing 13.9–14.3% against 16.7–16.9%; times within the spread of a pair |
| `runtime.yml` 47674008655 | 9b21093 (a branch, deleted since) | the same with 16,384 entries per cache | 9.8–9.9% against 14.1–14.6%; times within the spread of a pair |

- The numbers are in [PERFORMANCE](PERFORMANCE.md#four-more-kernel-parameters-ci-2026-12-06-runtime-0116)
  and [CPU_ENGINE](CPU_ENGINE.md#branch-targets-the-jump-cache-measured-in-ci-not-switched-on).
- **Adopted:** `randomize_kstack_offset=off psi=0 arm64.nolva
  cgroup_disable=memory` on the kernel command line. They make single kernel
  operations cheaper in the benchmark; Steam's start did not change with them.
- **Not adopted:** a larger read-ahead, `audit=0`, `init_on_alloc=0`,
  `hardened_usercopy=off`, `apparmor=0`, and both jump cache options (fewer
  misses, no time gained).
- Steam came up and the typed text was drawn in every boot and restart of
  these runs. Provisioning ends as "failed" as in every CI run (no GPU, no
  sound device).

### Linux runtime 0.1.16: published (run 47681427756, 2026-12-06)

Commit 08acab6. Release `runtime-0.1.16`; `runtime-latest/manifest.json` names
0.1.16. The app installs it from Runtime › Check for Runtime Update; no new app
build is needed for it.

What is new in the image:
- Four more kernel parameters: `randomize_kstack_offset=off psi=0 arm64.nolva
  cgroup_disable=memory`. The published manifest's `kernel_cmdline` has them,
  so the iPad boots with them.
- The agent walks through `/proc` once per round while idle, and reports disk
  reads and writes (`disk.io`).

Boot test (4 vCPUs, software-drawn Steam UI, 1 GiB TCG cache; QEMU with engine
patches 0001 to 0004 and the options the app sets, `x-host-vfp=on` and
`x-asid-keep-global=on`):
- Linux up in 21.1 s (one of the slower CI machines). Steam installed itself
  and showed its window 539.0 s after the boot.
- The guest's own command line has the four parameters, and the kernel log
  has `cgroup: Disabling memory control group subsystem`.
- `fpcheck`: 189 patterns and 90,000 mixed sequences equal to hardware.
- Steam restarts: window after 53.2 and 54.7 s with a warm file cache, 65.6 s
  with an empty one. Typing 150 letters: 38.9 and 38.6 CPU-seconds, text drawn
  both times.
- Provisioning ends as "failed" as in every CI run (14 of 17 self-test checks:
  no GPU, no sound device).
- Same commit: `engine.yml` run 47681380378 (four guests, the fourth with the
  jump cache options, all equal to hardware) and `ci.yml` run 47681380411
  passed. On this PC: core 37 tests, agent 7, `tools/tests` 38, engine 16,
  guest Python 45.

Not verified:
- Anything on the iPad. Build 46 has not been started there, and runtime
  0.1.15 and 0.1.16 have not been installed there. The engine options, the
  cache size, the kernel parameters and Steam's light settings are all
  unmeasured on the device.
- Whether the four kernel parameters change anything a person notices: in CI
  they made single kernel operations cheaper and left Steam's start as it was.

### CI, 2026-12-07: Chromium's trace of Steam's start, and its cache limit

Three boot tests of an unpublished 0.1.17 image (4 vCPUs, software-drawn Steam
UI, 1 GiB TCG cache, engine options on). Tables and reasoning are in
[PERFORMANCE](PERFORMANCE.md#what-steams-web-helper-does-chromiums-own-trace-ci-2026-12-07).

Run 47692708871 (commit 9345713): Chromium traced itself during a start and
during the typing test; the files were read out of the disk image after the
shutdown.
- The sign-in page builds its QR code again for every typed letter; its main
  thread was busy 89% of the time while 150 letters went in.
- `sp.js` (16.2 MB) was compiled in full and a 37.9 MB cache made of it. The
  compile times of this trace are not those of a normal start, see the next
  run.

Run 47697252810 (commit 9c380f1, a slower machine: Linux up in 22.6 s):
- `--v8-cache-options=none`: window after 50.2 and 51.6 s, against 54.7 and
  51.7 s without it. Typing 38.6 and 38.1 against 38.0 and 38.3 CPU-seconds.
  The switch was on the browser's command line and the trace still showed
  scripts taken from the cache.
- Two starts traced with V8's CPU profiler took 118.9 and 125.0 s. The
  profiler slows compilation several times over, so the earlier reading "21
  of 47 s of a start are script compilation" was wrong.

Run 47708045298 (commit a49d74b, Linux up in 16.2 s, Steam's window 381.6 s
after the boot):
- Steam restarts in this order: 28.6 s without a switch, 27.1 s with
  `--disk-cache-size=1073741824`, then 19.5 and 20.9 s with it, 27.2 s with it
  and an empty file cache, 17.9 and 19.4 s with a limit of one byte, 17.9 s
  without a switch, 25.5 s without one and an empty file cache, 18.0 s
  without one. The window was drawn after every start and the switch was on
  the command line where one was set.
- Typing 150 letters: 28.7, 25.2 and 28.4 CPU-seconds, text drawn each time.
- Three starts traced without the profiler (21.0, 19.5 and 19.5 s): `sp.js`
  came from the code cache in all three.
- The cache folder after the run: 228 files, 59.5 MB, with one code cache
  entry of 34,352,000 bytes.

On this PC for commit 4ad8396, which makes a 512 MiB limit the launcher's
default: `tools/tests` passed, guest Python 47 tests (12 skipped on Windows,
among them the two that run the launcher's `taskset`).

Not verified:
- Anything on the iPad. Its data disk is small enough for the script to have
  been compiled at every start there too, but nobody has looked.
- The library after sign-in. CI has no account.
- A start with nothing cached at all. The one-byte limit did not empty the
  cache, so those rows measured a full cache.

### Linux runtime 0.1.17: published (run 47715513817, 2026-12-07)

Commit 4ad8396. Release `runtime-0.1.17`; `runtime-latest/manifest.json` names
0.1.17. The app installs it from Runtime › Check for Runtime Update; no new app
build is needed for it.

What is new in the image:
- `steam-path/taskset` starts Steam's web helper with
  `--disk-cache-size=536870912`, so Chromium keeps the compiled form of
  Steam's main script between starts ([STEAM](STEAM.md#chromiums-cache-limit-runtime-0117)).

Boot test (4 vCPUs, software-drawn Steam UI, 1 GiB TCG cache; QEMU with engine
patches 0001 to 0004 and the options the app sets):
- Linux up in 20.7 s (one of the slower CI machines). Steam installed itself
  and showed its window 538.9 s after the boot.
- Steam restarts: window after 33.4 and 31.8 s with a warm file cache, 42.8 s
  with an empty one. Runtime 0.1.16's release run, on a machine as slow, had
  53.2 and 54.7 s, and 65.6 s.
- The switch was on the browser process's command line in all three starts.
  The code cache held one entry of 34,352,000 bytes after the run.
- Typing 150 letters: 38.6 and 36.5 CPU-seconds, text drawn both times.
- `fpcheck`: 189 patterns and the mixed sequences equal to hardware.
- Provisioning ends as "failed" as in every CI run (14 of 17 self-test checks:
  no GPU, no sound device).
- `ci.yml` run 47715513727 passed for the same commit. Its Linux job runs the
  two tests that start the launcher's `taskset` with a stand-in web helper.

Not verified:
- Anything on the iPad. Build 46 has not been started there, and runtimes
  0.1.15, 0.1.16 and 0.1.17 have not been installed there.
- The first Steam start after the update on an existing installation. It
  should compile the script once more and store the code; CI only ever
  starts from a new installation.
- The library after sign-in.

### CI, 2026-12-07: three V8 settings (run 47715964536)

Commit f10fcc4, an unpublished 0.1.18 image that is 0.1.17 with other test
rows. Linux up in 23.7 s, Steam's window 570.5 s after the boot. Table in
[PERFORMANCE](PERFORMANCE.md#three-v8-settings-for-steams-javascript-no-gain-ci-2026-12-07).

- `--js-flags=--no-flush-bytecode`, `--always-sparkplug` and
  `--invocation-count-for-maglev=100`: window after 33.3, 34.9 and 31.9 s
  against 34.8 s without, typing 36.4, 37.4 and 36.7 against 36.6
  CPU-seconds, text drawn each time. None is used.
- The start after each change of the flags compiled everything again (57.8,
  86.7, 57.8 and 56.2 s). The code cache held 178 MB at the end.
- **Failed part.** From the start with an emptied file cache on (47.2 s),
  Steam launched its web helper twice per start. The next starts took 106.6
  and 89.8 s, the typing test after them found no text drawn, the Zink check
  showed no window in its time, and neither did the start after it. The
  cause is not known. Runs 47708045298 and 47715513817, with the launcher's
  switch alone, had one launch per start and no such start.
- In the iPad's logs kept in `dist/device-logs` (builds 30 to 42, four Steam
  starts) the web helper was launched once per start.

### CI, 2026-12-07: runtime 0.1.17 checked again, with Steam's own logs (run 47726352704)

Commit e9e270f, an unpublished 0.1.18 image that is 0.1.17 with the standing
test rows. The slowest kind of CI machine: Linux up in 24.3 s, Steam's
window 603.0 s after the boot. Tables in
[PERFORMANCE](PERFORMANCE.md#a-start-second-by-second-steams-own-logs-ci-2026-12-07).

- Window after 37.9 and 35.0 s warm, 44.3 s with an empty file cache;
  681 to 710 million jump lookups. Typing 38.7 and 38.3 CPU-seconds, text
  drawn.
- All eight Steam starts launched the web helper once. The code cache held
  the 34,352,000-byte entry after the run.
- The boot test now copies Steam's own logs out of the disk image (30 files
  here). They give a start second by second, and the place of the assert
  behind the minidump Steam uploads at every start
  (`CefCrashReportingEnabled()` in the web helper).
- Only `provision` is not ok, as in every CI run.

### CI, 2026-12-07: launcher without Python, two Steam options (run 47734362355)

Commit 61fe028, an unpublished 0.1.18 image. Linux up in 15.4 s, Steam's
window 381.3 s after the boot. Table in
[PERFORMANCE](PERFORMANCE.md#a-launcher-without-python-and-two-steam-options-that-change-nothing-ci-2026-12-07-runtime-0118).

- **Launcher:** 0.22 to 0.65 s from the service's start to Steam's first
  line in the 12 Steam starts (median 0.28 s). Run 47708045298, on a machine
  as fast, had 0.82 to 2.10 s (median 1.03 s) in 19 starts.
- Window after 19.4 and 19.4 s warm, 24.1 s with an empty file cache.
  Typing 28.4 and 28.7 CPU-seconds, text drawn. One launch of the web helper
  in each of the 12 starts.
- `-cef-disable-breakpad`: 18.0 and 16.4 s, the minidump still uploaded.
  Not used.
- `-cef-disable-hang-timeouts` with a web helper started 8 s late: 25.5 s;
  the same without the option: 24.0 s. One launch of the helper in both.
  Not used, and the late start is taken out of the launcher again.
- `ci.yml` for that commit failed in its two Linux jobs (run 47734348003):
  the new test expected the Python install check to refuse a big-endian
  AArch64 binary, which it accepts and the shell check passes on to it.
  The test was wrong, not the launcher. Run 47735148516 (commit 0d7ec89)
  passed on all four systems.

### Linux runtime 0.1.18: published (run 47740656273, 2026-12-07)

Commit 407f5c5. Release `runtime-0.1.18`; `runtime-latest/manifest.json` names
0.1.18. The app installs it from Runtime › Check for Runtime Update; no new app
build is needed for it.

What is new in the image:
- `ideck-steam-launch` checks that Steam is installed without starting
  Python, and `steam_prefs.py` starts with two imports
  ([STEAM](STEAM.md#the-launchers-install-check-runtime-0118)).

Boot test (4 vCPUs, software-drawn Steam UI, 1 GiB TCG cache; QEMU with engine
patches 0001 to 0004 and the options the app sets):
- Linux up in 22.2 s (one of the slower CI machines). Steam installed itself
  and showed its window 545.8 s after the boot.
- From the service's start to Steam's first line: 0.43 to 1.14 s in the 8
  Steam starts. The three runs before the change on machines as slow had
  1.46 to 3.04 s.
- Steam restarts: window after 33.4 and 33.3 s with a warm file cache, 41.2 s
  with an empty one; 649 to 685 million jump lookups. Runtime 0.1.17's
  release run, on a slightly faster machine, had 33.4 and 31.8 s, and 42.8 s.
- One launch of the web helper in each of the 8 starts. The code cache held
  the 34,352,000-byte entry after the run.
- Typing 150 letters: 39.4 and 40.0 CPU-seconds, text drawn both times.
- `fpcheck`: 189 patterns and the mixed sequences equal to hardware.
- Provisioning ends as "failed" as in every CI run (no GPU, no sound device).
- New in the artifact: `steam-options.txt`, the 268 launch options this
  client (1794536281) contains, and the binaries each one is in.
- `ci.yml` run 47740388332 passed for the same commit.

Not verified:
- Anything on the iPad. Build 46 has not been started there, and runtimes
  0.1.15 to 0.1.18 have not been installed there.
- The launcher's check on an installation made by an older runtime. If the
  state file there reads differently, the launcher asks Python as before.
- The library after sign-in.

### CI, 2026-12-07: more Steam options; `/dev/shm` full after 12 starts (run 47746336937)

Commit 0decbad, version 0.1.19 not published, quick Steam test with the
restart rows. Linux up in 21.1 s; Steam's window 598.0 s after the boot.

- Plain starts: window after 31.7, 31.8 and 33.3 s. With
  `-no-child-update-ui -disablelauncherservice -noipv6 -vrskip`: 34.9, 30.2
  and 31.8 s. With `-nocrashmonitor` and with `-noassert`: 31.8 s each, the
  minidump uploaded as before. None is used.
- `-profilestartup`: Steam loaded its interface six times; window after
  98.9 s.
- Start with an empty file cache: 39.6 s. Launcher: 0.40 to 0.98 s in the
  ten restarts before the failure.
- Typing after the first plain start: 39.2 CPU-seconds, text drawn.
- **The 13th start of Steam failed, and the three rows after it showed no
  window.** Web helper launched twice, window after 82.2 s, typed text not
  drawn; then 13 helper launches and no window; then Steam ending after 20 s
  each time. Chromium's log: "Less than 64MB of free space in temporary
  directory for shared memory files: 3".
- The run was reported as passed. The boot test's result did not look at
  restarts without a window.
- `ci.yml` run 47746337246 passed for the same commit.

Written after it: `steam-shm-clean` after every stop of Steam, the agent
operation `shm`, the boot test step `steam-shm`, and a failed boot test for
a restart without a window
([PERFORMANCE](PERFORMANCE.md#steams-shared-memory-fills-devshm-four-more-options-without-gain-ci-2026-12-07)).

### CI, 2026-12-07: 22 starts of Steam in one session with the clean-up (run 47759677488)

Commit b9376b1, version 0.1.19 not published, quick Steam test with 17
plain restart rows. Linux up in 20.9 s; Steam's window 567.7 s after the
boot.

- 20 restarts of Steam, a window in each: 30.3 to 36.4 s with a warm file
  cache (16 rows), 39.7 s with an empty one, 34.9 s for the sampled start,
  71.7 s with zink, 36.5 s back at the default.
- One launch of the web helper in each of the 22 starts. No "Less than 64MB
  of free space" in Chromium's log, no "Restart webhelper process" in
  Steam's.
- `/dev/shm`: 2,053,922,816 bytes. After each of the 20 stops: 0 bytes in 0
  files. With Steam running: 82 to 344 MB in 12 to 22 files named
  `u1000-Shm_…` and `u1000-ValveIPCSharedObj-Steam`.
- Typing 150 letters after the first and after the last row: 37.6 and 38.9
  CPU-seconds, text drawn both times. Launcher: 0.41 to 1.06 s.
- Provisioning ends as "failed" as in every CI run (no GPU, no sound device).
- `ci.yml` run 47759663573 passed for the same commit, with the script's
  tests that only run on Linux.

Not verified:
- Anything on the iPad.
- A stop of Steam while a game runs, and Steam restarting itself more than
  once in a session.

### Linux runtime 0.1.19: published (run 47769812667, 2026-12-07)

Commit 96caa45. Release `runtime-0.1.19`; `runtime-latest/manifest.json` names
0.1.19. The app installs it from Runtime › Check for Runtime Update; no new app
build is needed for it.

What is new in the image:
- `ideck-steam.service` removes the shared memory a stopped Steam leaves in
  `/dev/shm`
  ([STEAM](STEAM.md#shared-memory-left-by-a-stopped-steam-runtime-0119)).
- The agent operation `shm`, which reports what `/dev/shm` holds.

Boot test (4 vCPUs, software-drawn Steam UI, 1 GiB TCG cache; QEMU with engine
patches 0001 to 0004 and the options the app sets). It is the first release
run whose boot test fails on a restart of Steam without a window or on shared
memory left behind:
- Linux up in 23.0 s (one of the slower CI machines). Steam installed itself
  and showed its window 575.6 s after the boot.
- Steam restarts: window after 36.5 and 34.9 s with a warm file cache, 44.3 s
  with an empty one; 665 to 696 million jump lookups. 36.5 s for the sampled
  start, 47.1 s with zink, 34.9 s back at the default.
- One launch of the web helper in each of the 8 starts. `/dev/shm` held 0
  bytes after each of the 6 stops; a running Steam held 82 to 239 MB.
- From the service's start to Steam's first line: 0.48 to 1.17 s in the 6
  restarts.
- Typing 150 letters: 39.3 and 38.6 CPU-seconds, text drawn both times.
- `fpcheck`: 189 patterns and the mixed sequences equal to hardware.
- Provisioning ends as "failed" as in every CI run (no GPU, no sound device).
- `ci.yml` run 47769813065 passed for the same commit.

Not verified:
- Anything on the iPad. Build 46 has not been started there, and runtimes
  0.1.15 to 0.1.19 have not been installed there.
- The library after sign-in.

Written after it: the operation `shm` also reports the size of `/tmp` and
what is used there. `/tmp` is memory in the guest (a quarter of the RAM at
most), and Steam writes a minidump there at every start.

### CI, 2026-12-07: `-no-shared-textures`; what `/tmp` holds (run 47776918651)

Commit 918afc9, version 0.1.20 not published, quick Steam test with the
restart rows. Linux up in 20.5 s; Steam's window 567.2 s after the boot.

- Plain starts: window after 33.4, 31.8 and 30.3 s. With
  `-no-shared-textures`: 30.3 and 30.4 s. Typing 150 letters: 38.6 and 36.7
  CPU-seconds plain, 37.2 with the option, text drawn each time. The option
  is not used.
- The files of 26,218,496 bytes in `/dev/shm` are there with the option as
  without: 4 and 6 against 2, 4 and 10.
- `/tmp`: 1,026,961,408 bytes. With Steam running it held 9.8, 3.6, 11.1,
  11.8, 12.4 and 11.8 MB in the six restarts: nothing builds up that matters.
- Start with an empty file cache: 39.8 s. 33.4 s for the sampled start,
  63.9 s with zink, 34.9 s back at the default.
- One launch of the web helper in each start; `/dev/shm` held 0 bytes after
  each stop.
- `ci.yml` run 47776918239 passed for the same commit.

Not verified: anything on the iPad.

### CI, 2026-12-17: Steam in 4 GiB down to 1 GiB of Linux (run 50040643016)

Commit 6b18800, version 0.1.20 not published, quick Steam test with one boot
of Linux for each size. Linux up in 20.9 s. Steam had updated its client
(package 1797451042).

- Steam's sign-in page came up with 4096, 2048, 1536 and 1024 MiB of RAM
  (2 vCPUs below 4096; at 1024 MiB also with 4 vCPUs and with a code cache of
  128 MiB). Nothing was killed for memory. Available after typing: 3,336,
  1,101, 691 and 504 MB.
- **The times of this run are wrong and not recorded.** The new client shows
  a splash before the page, and the test took it for the finished window. The
  test looks for the Sign in button from commit f9e24a3 on.
- Memory by process and three Chromium options without gain:
  [PERFORMANCE](PERFORMANCE.md#steam-in-a-small-linux-1-gib-768-and-512-mib-ci-2026-12-17).
- The step `steam-htmlcache` failed: the largest entry of Chromium's code
  cache is 7.1 MB with the new client, and the test expected 16 MB from the
  old one's 34 MB. The test's number is 6 MB now.

### CI, 2026-12-17: 1 GiB, 768 and 512 MiB (run 50051272821)

Commit f9e24a3, version 0.1.20 not published, the same test with the fixed
window detection and a compressed swap as large as the RAM.

| Linux | Steam's start to the sign-in page | Restart | Typed text drawn | Web helper launches in a start |
|---|---|---|---|---|
| 4096 MiB, 4 vCPUs, code cache 1024 MiB | 23.4 s | 16.8 s | yes, yes | 1 |
| 1024 MiB, 2 vCPUs, code cache 128 MiB | 52.5 s | 41.8 s | yes, yes | 1 |
| the same with a screen of 960 × 540 | 45.9 s | 36.9 s | yes, yes | 1 |
| 768 MiB, 960 × 540 | 55.0 s | 53.9 s | yes, yes | 1 |
| 512 MiB, 960 × 540 | 63.1 s | 66.4 s | yes, yes | 2 |

- Nothing was killed for memory in any row; `/dev/shm` held 0 bytes after
  each stop of Steam.
- At 768 MiB Steam's window buffers took 325 of the 358 MB that `/dev/shm`
  may hold. From commit 99b88dc on a small guest's `/dev/shm` may take as
  much as its RAM.
- `ci.yml` passed for f9e24a3. The steps `provision` (as in every run) and
  `steam-htmlcache` (see the run above) are marked failed in the report.

Not verified: anything on an iPhone or iPad.

### CI, 2026-12-18: RAM, vCPUs and code cache one at a time (run 50325188957)

Commit 99b88dc, version 0.1.20 not published. Eight boots, each with a first
start of Steam and a restart; the time is from Steam's start to the sign-in
page.

| Linux | vCPUs | Code cache | First start | Restart | Typed text drawn |
|---|---|---|---|---|---|
| 4096 MiB | 4 | 1024 MiB | 41.3 s | 34.3 s | yes, yes |
| 4096 MiB | 4 | 384 MiB | 43.7 s | 34.1 s | yes, yes |
| 4096 MiB | 2 | 1024 MiB | 59.8 s | 43.7 s | yes, yes |
| 4096 MiB | 2 | 128 MiB | 65.3 s | 65.6 s | yes, yes |
| 1024 MiB | 2 | 128 MiB | 108.0 s | 95.6 s | yes, yes |
| 1024 MiB | 2 | 256 MiB | 91.2 s | 59.2 s | yes, yes |
| 1024 MiB | 4 | 128 MiB | 61.8 s | 57.7 s | yes, yes |
| 1024 MiB | 4 | 256 MiB | 53.7 s | 49.8 s | yes, yes |

- This machine was slower than the one of run 50051272821 (41.3 s against
  23.4 s for the first row, for the same work in the guest), so the two
  tables do not compare.
- Nothing was killed for memory. The web helper was launched twice in the
  first starts of both 1 GiB rows with 2 vCPUs and in the restart of the one
  with 128 MiB; once in every other start.
- The steps `provision` and `steam-htmlcache` are marked failed as in the
  runs above; the second is fixed from commit b3a319a on.
- What follows from it is in PERFORMANCE.md, "Steam in a small Linux".

Not verified: anything on an iPhone or iPad.

### CI, 2026-12-18: swappiness 100 against 180 (run 50327268631)

Commit 41713d0, version 0.1.20 not published. 2 vCPUs and a code cache of
256 MiB in the small rows; each row is a boot with a first start of Steam
and a restart.

| Linux | swappiness | First start | Restart | Typed text drawn | Web helper launches (first start, restart) |
|---|---|---|---|---|---|
| 4096 MiB, 4 vCPUs, cache 1024 MiB | 0 (no swap) | 45.2 s | 35.8 s | yes, yes | 1, 1 |
| 1024 MiB | 100 | 102.9 s | 75.1 s | yes, yes | 1, 1 |
| 1024 MiB | 180 | 75.3 s | 75.0 s | yes, yes | 1, 1 |
| 1024 MiB | 100 | 72.7 s | 90.9 s | yes, yes | 1, 2 |
| 768 MiB | 100 | 105.5 s | 101.8 s | yes, yes | 2, 2 |
| 768 MiB | 180 | 104.0 s | 98.8 s | yes, yes | 2, 2 |
| 768 MiB | 100 | 102.5 s | 108.2 s | yes, yes | 2, 2 |

- No gain from 180; the image keeps 100. Nothing was killed for memory.
- Only `provision` is marked failed in the report, as in every run.
- The first image with a `/dev/shm` as large as the RAM of a small guest
  (968 and 717 MB in these rows) and with the agent's `swappiness` field.
- The second launch of the web helper in the slow starts is an open
  question (PERFORMANCE.md, "Swap test").
- `ci.yml` passed for 41713d0 after its macOS job, which had found no
  machine, was run again.

Not verified: anything on an iPhone or iPad.

### CI, 2026-12-18: two options of Steam against the web helper's second launch (run 50345146544)

Commit cfd5e4f, version 0.1.20 not published. Four boots; the two small
ones have four restarts each: plain, `-cef-disable-hang-timeouts`,
`-cef-disable-renderer-restart`, plain. The machine was a fast one
(`0x41/0xd84`, 4 processors).

| Linux | vCPUs | Code cache | First start | Restarts | Typed text drawn | Web helper launches |
|---|---|---|---|---|---|---|
| 4096 MiB | 4 | 1024 MiB | 20.3 s | 16.8 s | yes, yes | 1 in each |
| 1024 MiB | 4 | 256 MiB | 32.4 s | 24.6 s | yes, yes | 1 in each |
| 768 MiB | 2 | 256 MiB | 63.7 s | 40.3, 35.5, 46.6, 37.2 s | yes in all five | 1 in each |
| 768 MiB | 1 | 128 MiB | 104.9 s | 101.4, 137.5, 162.8, 101.3 s | yes, not measured, no, no, yes | 1 in each |

- No start had a second launch, so the run does not say whether either
  option prevents one. Both options reached the helper's command line
  where they add something (`--disable-hang-monitor --disable-gpu-watchdog`
  for the first; the second adds no switch).
- With 1 vCPU the typed text was missing after the two restarts with an
  option: the keys were sent and the account field stayed empty. In the
  plain restart before them the measurement failed (the agent's process
  list did not answer in 30 s). The app never gives Linux fewer than 2
  vCPUs.
- Nothing was killed for memory. Only `provision` is marked failed.
- First run that saves Steam's own logs of every start
  (`steamlog-<start>-<file>`).
- `ci.yml` for cfd5e4f shows as failed: its four macOS jobs were cancelled
  without running a step (no machine). The commit after it, b4c8603, passed
  in every job.

Not verified: anything on an iPhone or iPad.

### CI, 2026-12-18: the same rows on a slow machine (run 50345420879)

Commit b4c8603, version 0.1.20 not published. The rows of run 50345146544;
the machine was the slow kind (`0x41/0xd49`, 4 processors).

| Linux | vCPUs | Code cache | First start | Restarts | Typed text drawn | Web helper launches |
|---|---|---|---|---|---|---|
| 4096 MiB | 4 | 1024 MiB | 39.9 s | 31.0 s | yes, yes | 1, 1 |
| 1024 MiB | 4 | 256 MiB | 65.7 s | 42.0 s | yes, yes | 1, 1 |
| 768 MiB | 2 | 256 MiB | 108.3 s | 100.5, 100.4, 103.6, 108.4 s | yes in all five | 2 in each |
| 768 MiB | 1 | 128 MiB | 318.5 s | no window, 185.1, 203.9, 443.4 s | no, -, no, not measured, yes | 2, 1, 1, 2, 5 |

- **Failed: one start.** With 1 vCPU the plain restart after the first
  start stayed on Steam's loading picture for the 600 s the test waits
  (step `steam-ab-768-1cpu-warm`). The app never gives Linux fewer than 2
  vCPUs. `provision` is marked failed as in every run.
- Neither `-cef-disable-hang-timeouts` nor `-cef-disable-renderer-restart`
  prevented the second launch with 2 vCPUs. Steam's log names its own
  restart of the helper (PERFORMANCE.md, "The same rows on a slow machine").
- With 1 vCPU the typed text was missing after the first start too, where
  no option was set, so it is not the options that lose it (run
  50345146544 had it only in the two restarts with one).
- Nothing was killed for memory.
- First run with the list of messages Steam's programs can log about the
  web helper (`steam-helper-messages.txt`, 100 lines).

Not verified: anything on an iPhone or iPad.

### CI, 2026-12-18: who goes first, Steam or its web helper (runs 50368055763 and 50369379411)

Commits 25a21f0 and 6f91bf1, version 0.1.20 not published. The first run
was on the slow kind of machine (`0x41/0xd49`) with every row on all 4
processors, the second on the fast kind (`0x41/0xd84`) with the small rows
on 1 and 2 processors. Only the second has the start behind the app's
screens. Times from Steam's start to the sign-in page, launches of the web
helper in brackets.

| Linux | Run | First start | Plain | Helper at -10 | Helper at 19 | Behind the app | Plain again |
|---|---|---|---|---|---|---|---|
| 4096 MiB, 4 vCPUs | 50368055763 | 42.4 s (1) | 37.4 s (1) | | | | |
| 4096 MiB, 4 vCPUs | 50369379411 | 23.1 s (1) | 16.9 s (1) | | | 19.2 s (1) | |
| 768 MiB, 2 vCPUs | 50368055763 | 162.9 s (3) | 122.6 s (2) | 78.3 s (1) | 109.7 s (1) | | 119.3 s (2) |
| 768 MiB, 2 vCPUs | 50369379411 | 197.7 s (3) | 113.7 s (2) | 123.5 s (2) | 147.5 s (3) | 116.4 s (1) | 136.1 s (2) |
| 1024 MiB, 4 vCPUs | 50368055763 | 60.2 s (1) | no window (1) | 56.3 s (1) | 73.7 s (2) | | 53.1 s (1) |
| 1024 MiB, 4 vCPUs | 50369379411 | 74.7 s (1) | 37.2 s (1) | 34.1 s (1) | 34.1 s (1) | 40.6 s (1) | 32.6 s (1) |

- **Failed: one start.** The plain restart of the 1024 MiB row in run
  50368055763 showed no window in the 600 s the test waits (step
  `steam-ab-1024-slow-warm`). The workflow run is nevertheless marked as
  passed: the test counted only the main boot's restarts. From the commit
  after 558f7af on, a row's restart without a window fails the run.
  `provision` is marked failed as in every run.
- In the first start of the 768 MiB row in run 50369379411 Steam's own
  process was killed with a bus error (`status=7/BUS`) and systemd started
  it again; the time is from the first of the two starts.
- The starting priority of the helper changed neither the launches nor the
  times in a way that repeats. The start behind the app's screens had one
  launch in each row and its page 1.0 to 1.1 s after the Linux screen
  opened.
- Chromium's log has a child process of the helper giving up after its
  15 s wait for the helper before 18 of the 32 further launches of a
  helper in these runs and run 50345420879 (PERFORMANCE.md, "Who goes
  first").
- Typed text was drawn in all 26 starts that had a window. Nothing was
  killed for memory.

Not verified: anything on an iPhone or iPad.

### CI, 2026-12-18: Chromium's watchdog switches on a machine slowed twice (run 50360479548)

Commit 6ae90b2, version 0.1.20 not published. The slow kind of machine
(`0x41/0xd49`), and the small rows on 1 and 2 of its processors as well
(later commits leave a slow machine's rows on all four).

| Linux | First start | Restarts | Web helper launches |
|---|---|---|---|
| 4096 MiB, 4 vCPUs | 42.0 s | 34.3 s | 1, 1 |
| 768 MiB, 2 vCPUs on 1 processor | no window | no window in all five | 3, then 2, 6, 6, 8, 4 |
| 1024 MiB, 4 vCPUs on 2 processors | 161.9 s | no window in all three | 1 in each |

- **Failed: 9 of the 12 starts of the small rows**, 600 s each without a
  window (steps `steam-boot-768-slow` and eight `steam-ab-…`). The
  workflow run is marked as passed, as run 50368055763 was.
- `--disable-gpu-watchdog`, `--disable-hang-monitor` and Steam's
  `-cef-disable-hang-timeouts` changed nothing: those restarts failed like
  the plain ones.
- In the three restarts with 1024 MiB a child process of the helper gave
  up 21.3 to 22.7 s after the helper's start, and the helper stayed
  (PERFORMANCE.md, "Who goes first").
- Steam's own process was killed with a bus error in several of the
  starts with 768 MiB. Nothing was killed for memory.

Not verified: anything on an iPhone or iPad.

### CI, 2026-12-18: the Steam benchmark beside the screen (run 50380925244)

Commit 4b58b4f, version 0.1.20 not published, slow kind of machine
(`0x41/0xd49`), the main boot (4096 MiB, 4 vCPUs). The agent's `steam.bench`
ran one start with Linux's file cache emptied, opened `steam://open/games`
and sampled 20 s of idle, while the test watched the screen.

| | Agent (`steam.bench`) | Screen |
|---|---|---|
| Sign-in window | 30.1 s (`window_s`, the window's `LoadEnd`) | page drawn about 37 s after the request (35.9 s after the agent began to wait) |
| Steam quiet | from 37.8 s (`settle_s` 47.8 s less the 10 quiet seconds) | |
| CPU time of the start | 82.9 s of Steam's processes; all CPUs busy 90.8 s, waiting for the disk 0.5 s | |
| Idle Steam | 0.18 CPUs, 8 processes | |

- The step passed (`steam-bench`); the whole benchmark took 95 s.
- **Wrong in this run:** it reported two launches of the web helper. Steam's
  and Chromium's logs have one. A child the helper had just forked was seen
  with the helper's command line; fixed in the commit after af87c90.
- The page it opened changes nothing on the sign-in page: 2.2 CPU-seconds.

Not verified: the benchmark on an iPhone or iPad, and with a signed-in
Steam.

### CI, 2026-12-18: a longer connection wait for the web helper's children (runs 50384657816 and 50384681507)

Commit 558f7af, version 0.1.20 not published, both on the slow kind of
machine (`0x41/0xd49`), so the small rows ran on all four processors.
Restarts in turn: plain, `--ipc-connection-timeout=300` for the web helper,
plain, the switch again. Steam's start to the sign-in page, launches of the
web helper in brackets.

| Linux | Run | First start | Plain | 300 s | Plain again | 300 s again |
|---|---|---|---|---|---|---|
| 4096 MiB, 4 vCPUs | 50384657816 | 39.4 s (1) | 32.7 s (1) | | | |
| 4096 MiB, 4 vCPUs | 50384681507 | 38.7 s (1) | 31.1 s (1) | | | |
| 768 MiB, 2 vCPUs | 50384657816 | 138.5 s (3) | 97.2 s (2) | 100.3 s (2) | 98.8 s (2) | 97.2 s (2) |
| 768 MiB, 2 vCPUs | 50384681507 | 111.4 s (2) | 95.7 s (2) | 89.4 s (1) | 100.3 s (2) | 100.4 s (2) |
| 1024 MiB, 4 vCPUs | 50384657816 | 54.8 s (1) | 51.6 s (1) | 45.2 s (1) | 46.8 s (1) | 53.1 s (1) |
| 1024 MiB, 4 vCPUs | 50384681507 | 54.7 s (1) | 53.1 s (1) | 49.8 s (1) | 53.1 s (1) | 49.8 s (1) |

- **The switch reached the helper** (it is in the browser process's command
  line in all 8 starts with it) **and no child gave up with it**: 0 of the
  4 starts with 768 MiB, against 5 of the 6 without (19.2 to 22.9 s after
  the helper's start).
- **Steam still launched a second helper** in 3 of those 4 starts, 26 to 32 s
  after the first; without the switch in all 6. The times are the same.
- With 1024 MiB no start had a give-up or a second launch.
- The large row's start behind the app's screens: 34.4 s in both runs.
- Every start showed its window and drew the typed text. `provision` is
  marked failed, as in every run.

Result: the switch is not made a default
([PERFORMANCE](PERFORMANCE.md), "Who goes first").

Not verified: anything on an iPhone or iPad, and whether the switch
prevents a start without a window (none occurred here).

### Linux runtime 0.1.20: published (run 50399000505, 2026-12-18)

Commit e7d0928. Release `runtime-0.1.20`; `runtime-latest/manifest.json` names
0.1.20. The app installs it from Runtime › Check for Runtime Update.

What is new in the image:
- A guest of up to 1.75 GiB gets a compressed swap as large as its RAM, and
  its `/dev/shm` may take as much as its RAM.
- The agent leaves a starting web helper at normal priority for its first two
  minutes, also while the app shows its own screens.
- The agent operation `steam.bench`
  ([STEAM](STEAM.md#steam-benchmark-runtime-0120)).
- The agent reports the swappiness in use.

Boot test (the slow kind of machine, `0x41/0xd49`; 4 vCPUs, software-drawn
Steam UI, 1 GiB TCG cache):
- Linux up in 22.6 s. Steam installed itself and showed its window 394.2 s
  after the boot.
- Steam restarts: window after 27.9 and 29.5 s with a warm file cache, 39.1 s
  with an empty one; 596 to 624 million jump lookups. 29.6 s for the sampled
  start, 67.1 s with zink, 32.6 s back at the default.
- One launch of the web helper in each restart, and no child of it gave up.
  `/dev/shm` held 0 bytes after each stop; a running Steam held 79 to 192 MB.
- From the service's start to Steam's first line: 0.41 to 1.28 s.
- `steam.bench`, two starts: window 32.6 s from disk and 24.1 s after it,
  Steam quiet from 40.0 and 31.9 s, 89.2 and 70.2 CPU-seconds, one launch of
  the web helper in each (the count that was wrong in run 50380925244). The
  screen had the sign-in page 38.6 and 28.4 s after the agent began to wait.
  Idle Steam: 0.24 CPUs.
- Typing 150 letters: 32.9 CPU-seconds, text drawn.
- `fpcheck`: 189 patterns and the mixed sequences equal to hardware.
- Provisioning ends as "failed" as in every CI run (no GPU, no sound device).
- `ci.yml` run 50398961394 passed for the same commit.

Not verified:
- Anything on the iPad. Builds after 42 have not been started there, and
  runtimes 0.1.15 to 0.1.20 have not been installed there.
- The library after sign-in, and the benchmark on a device.

### Device, 2026-12-19: build 52 and runtime 0.1.20, first start (iPad Pro M5, iPadOS 27.2)

Installed with iloader from `dist/build52` (CI run 50391545896). Logs:
`dist/device-logs/Logs-before-build52` (before the install) and
`Logs-build52-crash1`.

- **Build 52 with runtime 0.1.14:** Linux and Steam came up (user report; that
  session's log was rotated away before the logs were pulled).
- **Runtime update to 0.1.20 in the app:** done. Linux up in 7 s
  (`guest agent ready after 7s`), 4096 MiB, 6 vCPUs, 384 MiB code cache, native
  floating point on, Vulkan on. Steam installed its own client update
  (205 MB, version 1794536281 to 1797451042) in 57 s and restarted.
- **iDeck crashed 13 s after Steam finished that update** (10:35:35 UTC, 77 s
  after Linux was ready, the user on Home): `SIGSEGV at 0x688` on thread `vkr-ring-5` in
  `MVKCommandBuffer::recordBindPipeline` ← `vkCmdBindPipeline` ←
  `vn_dispatch_vkCmdBindPipeline`. The same place as the build 41 crash.
- **What led there (qemu.log):** a Vulkan device with 29 extensions was
  created, and MoltenVK then failed to compile two of its shaders into
  pipelines: a geometry shader (`redefinition of parameter 'gl_PrimitiveID'`,
  `VARYING_SLOT_PRIMITIVE_ID` undeclared) and a vertex shader
  (`uniform_0_32_1BufferSize / 4u`: a pointer divided by a number). The names
  are those of Mesa's Zink (`VARYING_SLOT_*`, `uniform_0@32`) around a shader of
  Chromium's ANGLE (`_uposition`): Steam's web helper was drawing with OpenGL
  on Vulkan. A bind of the pipeline that was never made then reached MoltenVK.
- **Steam had started without its software options:** `Steam Client launched
  with: … '-noverifyfiles' '-nofriendsui' '-nochatui' '-no-cef-sandbox'
  'steam://open/minigameslist'`. Every earlier device session has
  `'-cef-disable-gpu' '-cef-disable-gpu-compositing'` there.
- **The app's settings were right:** *Software-rendered Steam UI* on,
  *GPU-drawn Steam UI* off (screenshot from the user the same day; the guard
  for the GPU switch did not fire at the next launch either).
- **Why Steam did not get them:** the app sends Steam's settings the moment
  the agent answers (10:34:18, 7 s before Steam's unit started). The agent
  writes them to `/var/lib/ideck/steam.env`, and on the new system disk of a
  runtime update nothing had made `/var/lib/ideck` yet: the write failed, and
  build 52 did not log that. `init-home` then restored the copy on `/home`.
  That copy was only written when `/home` was already mounted at the time of
  a write, which it is not when Linux has just come up (the agent starts
  before the local filesystems), so it could be weeks old. The one on this
  iPad had Small Mode on and software drawing off, which fits the *GPU-drawn
  Steam UI* experiment of 2026-11-24 (build 41). This is read from the code
  and the launch line; the file itself was not looked at.
- **The benchmark did not run** (the crash came before Steam was up).
- **Expected for the next start of 0.1.20, not verified:** `/var/lib/ideck`
  exists now, so the app's settings are written and Steam draws in software.

Changed after it (not on the device yet):

- **Runtime 0.1.21:** the agent makes `/var/lib/ideck` itself, a copy on
  `/home` that cannot be written yet is no error, and `init-home` writes that
  copy from the system disk's file at every boot (it restores it only where
  the system disk has none).
- **CI boot test:** sends Steam's settings the moment the agent answers, on
  its new system disk, and fails the run if they are refused
  (`steam-configure-at-ready`). No run sent them that early before.
- **App:** every start logs the Steam options that were sent
  (`steam: options …`) or why they were refused, and a crash on a `vkr-`
  thread logs whether *GPU-drawn Steam UI* was on.

### Linux runtime 0.1.21: published (run 50494063801, 2026-12-19)

Commit 25981a7. Release `runtime-0.1.21`; `runtime-latest/manifest.json` names
0.1.21.

What is new in the image: Steam's settings survive a runtime update. The agent
makes `/var/lib/ideck` itself, and `init-home` keeps the copy on `/home`
current at every boot (the cause of the crash of build 52 above).

Boot test (the fast kind of machine, `0x41/0xd84`, so its times do not compare
with the 0.1.20 release test; 4 vCPUs, software-drawn Steam UI, 1 GiB TCG
cache):
- Linux up in 15.6 s. Steam's settings, sent the moment the agent answered on
  the new system disk, were written (`steam-configure-at-ready`, the step no
  run had before). Steam showed its window 238.4 s after the boot.
- `steam.bench`, two starts: window 18.9 s from disk and 13.3 s after it,
  Steam quiet from 33.4 and 26.3 s, 50.8 and 37.0 CPU-seconds, one launch of
  the web helper in each. Idle Steam: 0.13 CPUs.
- `fpcheck`: 189 patterns and the mixed sequences equal to hardware.
- Provisioning ends as "failed" as in every CI run (no GPU, no sound device).
- `ci.yml` run 50494032466 passed for the same commit.

Not verified: anything on the iPad. It has runtime 0.1.20; the first boot
after an update to 0.1.21 is the real test of this fix.

### iOS app builds (`ios.yml`)

Later builds, none of them published. Of these only 0.1.52 has been started on
a device:

| Run | Commit | Result |
|---|---|---|
| 50041444782 | 0366f26 | IPA built. The app's binary needs iOS 16.0, its 37 libraries 15.0 (read from the Mach-O load commands) |
| 50042823782 | 0529809 | IPA built, with the memory plan for 3 and 4 GB devices |
| 50051536594 | 82ffe86 | IPA built, with the memory watchdog that scales with the app's limit |
| 50360903877 | 8601418 | IPA built, with the code cache step of 384 MiB in the memory plan |
| 50380930549 | 4b58b4f | IPA built with `auto_benchmark`: the Steam benchmark card, and one run of it by itself per runtime |
| 50391545896 | f20918f | IPA built with `auto_benchmark` (version 0.1.52): one benchmark file per run, and one run by itself per runtime and configuration |
| 50478727542 | 485963e | IPA built with `auto_benchmark` (version 0.1.53): a crash on a graphics thread sets Steam back to software drawing, and each start logs Steam's options. Never installed: its guard also switched *Software-rendered Steam UI* on after a Vulkan crash of any kind |
| 50494066727 | 25981a7 | IPA built with `auto_benchmark`: the guard is for the *GPU-drawn Steam UI* switch only again, and a refused write of Steam's options is logged. Not downloaded or installed; build 55 has the same changes |
| 50497163057 | b2ce66b | IPA built with `remote_control` and without `auto_benchmark` (version 0.1.55, `IDeckRemoteControl` = 1 in its Info.plist): the first build with `RemoteControl.swift`, which the computer drives over USB with `tools/ipad_lab.py`. The Swift side has only been compiled; nothing of it has run |

The first attempts:

| Attempt | Result | Fix |
|---|---|---|
| 1 | 9 Swift errors in 3 files | `NS_SWIFT_NAME` for IDSpiceClient (Swift had renamed `sendMouseButton` to `send`); `StatTile` argument order |
| 2 | all sources compiled; link: GStreamer static libs not found | `$(SYSROOT_DIR)`-based paths in the generated xcconfig |
| 3 | link: `framework 'Compression' not found` | link `libcompression.tbd` |
| 4 | link: `GLESv2` "not an allowed client" | skip frameworks with `LC_SUB_CLIENT` when generating link flags |
| 5 | **IPA built** (146 MB): it embedded all 93 UTM frameworks and every QEMU target | embed only the dependency closure |
| 6 (`6a8f9e6`) | **IPA built, 19 MB** (75.7 MB unpacked), 37 frameworks | — |

Static checks on the attempt 6 IPA (Mach-O load commands parsed from the
archive; `tools`-style script, not run on a device):

- Every `@rpath` dependency of the app binary and `qemu-aarch64-softmmu` is present. Nothing is missing.
- The runtime-`dlopen` libraries are embedded: MoltenVK, plus EGL and GLESv2 (ANGLE).
- `vulkan/icd.d/MoltenVK_icd.json` → `../../Frameworks/MoltenVK.framework/MoltenVK` resolves inside the bundle (Vulkan API 1.4.0).
- Info.plist: `com.ideck.app`, edition `jit`, app group `group.com.ideck.app`, manifest URL `…/releases/download/runtime-latest/manifest.json`.

## How to add results

- **CI runs:** the `runtime.yml` boot test writes `out/boot-test/report.json`, `bench.json` and `screen-*.png` (workflow artifact). Copy the key numbers into a new section here with the run URL.
- **Device runs:** record the iPad model, iPadOS version, runtime version, app build, the self-test report (Runtime › Run Self-Test › share), the benchmark JSON (Performance › Share results) and per-game observations ([COMPATIBILITY](COMPATIBILITY.md)).
