# Steam integration

## Which client

iDeck runs Valve's **native ARM64 Linux Steam client** (`linuxarm64`), not x86
Steam under emulation and not a web wrapper.

Facts checked on 2026-11-11:

- The client manifest is public: `https://client-update.steamstatic.com/steam_client_linuxarm64` (stable) and `steam_client_publicbeta_linuxarm64`. iDeck fetched the stable manifest (version `1792618285`, 35 packages, each with `file`, `size` and `sha2`).
- `bins_linuxarm64_linuxarm64` (110,383,070 bytes) was downloaded and its SHA-256 matched the manifest (`a77faaf1…5b85a1`). It contains `steamrtarm64/steam`, an AArch64 ELF, plus `steamclient.so`, `steamwebhelper` and the rest of the client. The zip stores no Unix exec bits.
- `steam_linuxarm64` (the package marked `IsBootstrapperPackage`, 4,552,071 bytes, hash matched) contains the generic `steam.sh` and an i386 `ubuntu12_32/steam`. The ARM64 binaries are only in the `*linuxarm64*` packages.
- Valve's position (steam-for-linux issue #13745, Oct 2026): ARM Linux is not supported. The packages exist for Steam Frame. The CDN layout may change. This is the main external risk to iDeck.

## Bootstrap (`guest/rootfs/usr/lib/ideck/steam_bootstrap.py`)

1. Fetch the manifest and parse KeyValues (with a tested parser).
2. Install the full package set (34 packages; the Android package is downloaded but not extracted). The bootstrapper `steam_linuxarm64` goes first and `bins_linuxarm64_linuxarm64` (client binaries) last. With only those two, the client reported "Nothing to do" and never fetched CEF, SDL3 or the codecs (runtime 0.1.2 boot test).
3. Download each over HTTPS with Range resume, check the size and SHA-256 from the manifest, and reject zip entries that escape the Steam root or would be written through a symlink. A retry keeps the packages the failed run already extracted (same client version, in install order).
   - **Package files are kept for the client (runtime 0.1.9+).** Most packages list a compressed copy next to the plain zip: `zipvz` (`<name>.zip.vz.<sha1>_<size>`) and `sha2vz`. The bootstrap downloads that copy, checks `sha2vz`, decodes it and keeps it in `Steam/package/`. Packages without one (for example `strings_en_all`, `sdl3_steamrt_linuxarm64` on 2026-11-12) keep their plain zip there instead.
   - **Why:** the client's updater checks exactly these names. On the device (2026-11-12) it logged "Package file … missing or incorrect size" for every package, then downloaded 574,010 KB and extracted the whole client again. That happened because the bootstrap had deleted its downloads. With the files present, the first start after setup finds nothing to download. An update should fetch only the packages whose file name (that is, content hash) changed; that part is not yet observed.
   - **The installed version** is read from `package/steam_client_linuxarm64.manifest`, a byte-for-byte copy of the manifest that the client keeps after installing itself (observed in CI on 2026-11-14). The client also writes its own 1.5 MB `.installed` file list. The bootstrap writes the `.manifest` copy after a full install. Without it, the client reported "installed version 0" and re-extracted the whole client on its next restart.
   - **Verified in CI** (runtime 0.1.9, run 44962279654), both on the first start and after a restart: "Download skipped: … version 1794536281, installed version 1794536281". No download, no install.
   - **VZ format,** checked against Valve's CDN files: `VZa`, a 4-byte stamp, 5 LZMA properties, LZMA data ending in an end marker, then the CRC-32 and size of the decoded data and `zv`. The decoded data is a zip with the same files as the plain zip, stored without compression. CI downloads the smallest VZ package and its plain zip from Valve and compares every file (`test_real_vz_package_matches_plain_zip`).
   - Package files from other client versions are removed. The client's own files in `package/` (metrics, host list, `beta`) are left alone.
4. Restore exec bits for ELF files and scripts.
5. Create `~/.steam/{steam,root,sdkarm64}`. The ARM64 client lives in `steamrtarm64/`. The same manifest also ships `steamrt64/` (x86-64: `steamrt64/steam` is an x86-64 ELF, checked from the package) and `steamrt32/` (x86), the client side of `steamclient.so` for x86 games under FEX. Runtimes up to 0.1.3 linked `steamrt64 → steamrtarm64` and set `.steam-enable-steamrt64-client`. A full install then failed ("steamrt64 exists and is a directory", runtime 0.1.3 boot test), and over an existing link it would have written x86-64 files into `steamrtarm64/`. The bootstrap now removes such a link together with `steamrtarm64/` (reinstalled from the packages) and removes the flag, because `steam.sh` would then start the x86-64 `steamrt64/steam`. A full install counts as complete only when `steamrtarm64/steam` is an AArch64 ELF.
6. Launch `LD_LIBRARY_PATH=$STEAMROOT/steamrtarm64 $STEAMROOT/steamrtarm64/steam -noverifyfiles` (the published community recipe). From runtime 0.1.10, Steam's PATH starts with `/usr/lib/ideck/steam-path`. Its `taskset` undoes the `taskset 0x7c` in Steam's `steamwebhelper.sh`, which would pin the UI to CPUs 2–6 (see [PERFORMANCE](PERFORMANCE.md)). From then on the client updates itself, verified by Valve's own updater. When Valve publishes a new client version, the updater downloads the changed packages and restarts the client.

Optional switches (Settings): Big Picture (`-gamepadui`), public beta, and
software-rendered Steam UI (`-cef-disable-gpu`).

## Steam's UI only while it is on screen

Build 29 with runtime 0.1.9.

**Why.** Under emulation, Steam's UI (Chromium, `steamwebhelper`) is the heaviest thing in the VM. It used to keep drawing in two situations where nobody benefits:
- while the iPad showed iDeck's own screens;
- behind a running game, where it competed with the game for the vCPUs.

**What the app tells Linux.** The app sends what the iPad shows to the guest agent (operation `steam.ui`). The agent's `SteamUi` (`guest/agent/steam_ui.cpp`, runtime 0.1.11+) applies it; runtime 0.1.9 and 0.1.10 used a shell daemon, `steam-ui-daemon`:

| State | When | What Linux does |
|---|---|---|
| `visible` | The Linux screen is open and no game was launched from iDeck | Restores the windows it minimised. If there are none, it opens Steam's main window (`steam://open/main`). |
| `game` | You pressed Play in iDeck's library | Minimises Steam's windows before the launch URL is sent. Windows that appear later (EULA, Proton download, cloud conflict) stay on screen. |
| `away` | iDeck's own screens are shown | Minimises Steam's windows, including ones that appear later. |

**Behaviour.**
- Chromium stops drawing minimised windows and slows their timers.
- `steamwebhelper` threads run at nice 19 unless Steam is on screen with no game running. The daemon does not use SCHED_IDLE: under full game load that could starve Steam until it reports "steamwebhelper is not responding".
- When the game process (Steam's `reaper SteamLaunch AppId=…`) ends, the app switches back to `visible`. It does the same if no game process appears within 90 s, so you see whatever Steam is showing.
- You can bring Steam back at any time with **⋯ › Show Steam**. The behaviour can be turned off in Settings › Steam.

**Cost of the bookkeeping.**
- The shell daemon checked every 3 s, starting `pgrep`, `runuser` (a PAM session each time) and `xdotool`. In CI it used 7–15% of a vCPU (agent `top`).
- The agent reads `/proc` directly and sets nice with `setpriority()`. It runs `xdotool` only on a state change, and every 6 s while away, as root: the X session allows `localuser:root`.
- CI run 45183440240, software UI, sign-in window: guest CPU 6.3% shown, 7.3% hidden, 6.3% shown again. Runtime 0.1.10's software-UI run measured 11.6%, 9.6% and 10.3%. The window was minimised and restored as before.

## Steam's own light settings (runtime 0.1.15)

Before each start `steam_prefs.py --light` sets four of Steam's settings for every account that has signed in on this iPad (`userdata/*/config/localconfig.vdf`, block `UserLocalConfigStore`):

| In Steam's Settings | Key | Value |
|---|---|---|
| Library › Low Performance Mode | `LibraryLowPerfMode` | 1 |
| Library › Low Bandwidth Mode | `LibraryLowBandwidthMode` | 1 |
| Accessibility › Reduce Motion | `Accessibility/ReduceMotion` | 1 |
| Interface › Notify me about additions or changes to my games… | `news/NotifyAvailableGames` | 0 |

- The names come from Steam's own settings list (`steammessages_clientsettings.proto` in SteamDatabase/Protobufs). A name with `/` is a block inside a block.
- Only these keys change; every other byte of the file is kept. Settings that follow the account to other computers (Steam's roaming store) are not touched.
- The file exists after the first sign-in, so the settings apply from the second start on.
- **Not verified.** CI has no account, so whether Steam reads the two new keys as written is not known. The first start after the update logs what Steam had stored, for example `steam_prefs: light settings written (… Accessibility/ReduceMotion was absent, news/NotifyAvailableGames was 1)`. A value Steam wrote itself confirms the place.
- Switch: Settings › Steam › Light Steam settings (builds up to 46 call it "Light library").

## Chromium's cache limit (runtime 0.1.17)

`steam-path/taskset` starts `steamwebhelper` with `--disk-cache-size=536870912` after Steam's own switches.

- Steam's pages make Chromium compile every script in full and keep the result in its code cache (`config/htmlcache/Default/Code Cache/js`). For Steam's main script, `sp.js` (16 MB), that is 34 MB of compiled code.
- Chromium keeps no cache entry larger than an eighth of the cache's limit, and it works the limit out from the free space of the disk. Below about 26 GiB free the 34 MB do not fit. The script was then compiled in full at every start.
- With a limit of 512 MiB one entry may be 64 MiB.
- In CI the sign-in window was up in 17.9 to 20.9 s instead of 27.1 to 28.6 s once the code was in the cache ([PERFORMANCE](PERFORMANCE.md#steams-main-script-is-kept-compiled-chromiums-cache-limit-ci-2026-12-07-runtime-0117)).
- The first start after the update is as slow as before: it compiles the script and stores the code. No app build is needed; the switch comes with the runtime.
- **Not verified on the iPad.**

## The launcher's install check (runtime 0.1.18)

`ideck-steam-launch` runs at every start of `ideck-steam.service`, before Steam. It installs the client if the bootstrap did not finish, sets Steam's light settings and starts `steamrtarm64/steam`.

- Up to runtime 0.1.17 it asked `steam_bootstrap.py --check` whether Steam is installed. That started Python with a downloader's imports at every start.
- Now `steam-installed.sh` answers in the launcher's own shell: `steamrtarm64/steam` is there, executable and a little-endian AArch64 ELF file, `steamrt64` is not a link (the layout of early runtimes), and the bootstrap's state file says `"status": "installed"` and `"mode": "full"`.
- It says yes only where `is_installed()` in `steam_bootstrap.py` does. A test runs both on the same cases (Linux only). Where the shell says no, the launcher asks `--check` before it installs anything, so a state file written in another form costs a Python start, not an install.
- In CI the time from the service's start to Steam's first line went from a median of 1.03 s to 0.28 s on machines of the same speed ([PERFORMANCE](PERFORMANCE.md#a-launcher-without-python-and-two-steam-options-that-change-nothing-ci-2026-12-07-runtime-0118)).
- A CI run can give Steam extra options of its own (`steam.configure`, `steam_args`; words that start with one dash). The app does not send any. `-cef-disable-breakpad`, `-cef-disable-hang-timeouts`, `-no-child-update-ui`, `-disablelauncherservice`, `-noipv6`, `-vrskip`, `-nocrashmonitor`, `-noassert` and `-no-shared-textures` were measured this way and are not used: none made the start shorter ([PERFORMANCE](PERFORMANCE.md#steams-shared-memory-fills-devshm-four-more-options-without-gain-ci-2026-12-07)).
- **Not verified on the iPad.**

## Shared memory left by a stopped Steam (runtime 0.1.19)

Steam and its web helper keep their shared memory as files in `/dev/shm`. A Steam that stops does not remove them, and the next one makes new ones.

- `/dev/shm` is memory. With 4 GiB of RAM it was full after 12 starts of Steam in one session (CI run 47746336937).
- With it full the web helper did not come up. Steam launched it again every 10 s, the window took 82 s and did not work, and the starts after that showed no window. See [PERFORMANCE](PERFORMANCE.md#steams-shared-memory-fills-devshm-four-more-options-without-gain-ci-2026-12-07).
- `ideck-steam.service` runs `/usr/lib/ideck/steam-shm-clean` after every stop (`ExecStopPost`), when Steam and everything it started are gone. The script removes the user's own regular files in `/dev/shm` named `u<uid>-…`, the prefix Steam gives its shared memory (`u1000-Shm_…` and `u1000-ValveIPCSharedObj-Steam` in CI). Other programs' files stay.
- The agent operation `shm` reports the size of `/dev/shm`, what is used, and the largest files. The boot test asks at every restart of Steam. After runtime 0.1.19 it also reports the size of `/tmp` and what is used there (memory as well; Steam writes a minidump there at every start).
- Steam restarting itself, as after a client update, does not stop the service. What that leaves is removed at the next stop.
- **Measured in CI (run 47759677488):** 22 starts of Steam in one session, a window and one launch of the web helper in each. After each of the 20 stops `/dev/shm` held 0 bytes. A running Steam held 82 to 344 MB there.
- **In a small guest one running Steam nearly fills it** (CI run 50051272821): 325 MB of the 358 MB that `/dev/shm` takes with 768 MiB of RAM. From runtime 0.1.20 on a guest of up to 1.75 GiB lets `/dev/shm` take as much as its RAM; behind it is a compressed swap of the same size (`zram-swap`). See [PERFORMANCE](PERFORMANCE.md#steam-in-a-small-linux-1-gib-768-and-512-mib-ci-2026-12-17).
- **Not verified on the iPad.**

## Game launch trace (runtime 0.1.15)

On the iPad the game's own code started 50 s after Play, with Linux mostly idle and nothing in Steam's log ([TEST_RESULTS](TEST_RESULTS.md)). `steam_launch_trace.py` runs beside Steam at the lowest priority and looks at new processes every 2 s. When Steam's `reaper SteamLaunch AppId=…` appears it writes a line whenever the chain of programs below it changes, and at least every 10 s:

```
launch-trace AppId=380840 +14s: reaper(S) > steam-launch-wr(S) > FEXInterpreter(S ppoll) [/usr/bin/FEXInterpreter …/teeworlds] | also FEXServer | 5 processes, cpu 0.3s, 12 forks in 2s
```

- The chain follows the newest child at each level. `S` is sleeping, `R` running; the word after it is the system call the last program is blocked in.
- `cpu` is what the launch's living processes used since the previous line, `forks` every process and thread Linux started in that time.
- It stops following after 4 minutes, or once the chain has not changed for 1 minute.
- The lines are in `linux-steam.log`. The app copies the last 400 lines of Steam's journal, so pull the logs soon after the launch.
- Checked with a scripted process list (`guest/tests/test_steam_launch_trace.py`). No real game launch has been traced yet.

## Steam benchmark (runtime 0.1.20)

Linux measures Steam itself, because the app cannot tell Steam's window from its loading picture and nobody times a device by hand. The agent operation `steam.bench` (`guest/agent/steam_bench.hpp`) runs on its own thread and is asked for its state until it is done:

- **Starts.** Steam is stopped and started again, up to 5 times. With `cold_first` Linux's file cache is emptied before the first start, so Steam is read from the disk as after a boot. A Steam that is still starting is first given up to 5 minutes to become quiet.
- **Per start:** how often the web helper was launched and when, Steam's own marks for each of its windows (`BrowserCreated`, `FirstPaint`, `LoadStart`, `LoadEnd` in `webhelper.txt`), `window_s` (the first window's `LoadEnd`, from the start request), `settle_s` (when Steam's processes had averaged under 0.6 CPUs for 10 s), the CPU time Steam's processes took, how long Linux's CPUs were busy or waiting for the disk, and how often a child process of the web helper gave up waiting for it (`child_gave_up`, from Chromium's `cef_log.txt`; in CI that precedes a second launch of the helper).
- **Pages.** Up to 6 `steam://` addresses from the same list `steam.open` accepts are opened one after the other; for each the time until Steam is quiet again and the CPU time it took. A page that changes nothing still takes the 10 quiet seconds.
- **Idle.** What Steam uses when nothing happens: CPUs, processes, memory, and Linux's free memory and swap.
- **What is kept.** Of Steam's logs only its own window names (`SP …`, letters, digits, `_` and spaces) and times. No page titles, addresses or account names.
- **Safety.** It does not begin while Steam's client is being installed or a game runs, shows Steam for its run and then returns to the state it found, and leaves Steam running whatever happened.

In the app: Performance has a **Steam benchmark** card (two starts, the first from disk; Downloads, Library, Store, Library; 30 s idle; then the quick CPU benchmark). Each result is a file `steam-bench-<time>.json` in the Logs folder (the 12 newest are kept) and one line in `ideck.log`. It also holds the device, the memory plan, Steam's settings, the thermal state before and after and the CPU time of QEMU's threads. The file stays on the device and the PC it is copied to.

A build made with `ios.yml`'s `auto_benchmark` runs it by itself when Linux is up and no client update of Steam's is running: once per runtime and configuration (native floating point, code cache, vCPUs, memory, Vulkan and Steam's switches). So a later start with a larger code cache, or one after a Steam switch was changed in Settings, is measured again and can be compared with the first. Such a build is for one device test and is never published.

- The boot test runs the same operation and watches the screen beside it (`steam_bench` in `report.json`, with `screen_window_s`).
- **Checked in CI (run 50380925244, slow machine, 4 GiB, one start from disk):** `window_s` 30.1 s; the sign-in page was on the screen about 37 s after the same request; `settle_s` 47.8 s, so Steam was quiet from 37.8 s. The start took 82.9 CPU-seconds and an idle Steam 0.18 CPUs. So `window_s` is when Steam's window exists and has loaded, and `settle_s` less the 10 quiet seconds is close to when its page is drawn.
  - That run reported two launches of the web helper where there was one: a child the helper had just forked still had the helper's command line. Such a process is no longer counted (`launched_helpers`).
- **Not yet run on a device.** Steam's marks have only been seen for the sign-in window; the main window's name after sign-in is not known yet.

## Restarts and the start limit

`ideck-steam.service` allows 4 starts in 15 minutes, so a crash loop or a failing install ends. systemd counts every start, also the restarts the app asks for, and each changed Steam switch in Settings is one. Up to runtime 0.1.14 the fifth start in 15 minutes was refused (`start-limit-hit`) and Steam stayed stopped until the limit ran out. CI run 47438014152 hit this twice. From runtime 0.1.15 the agent clears the counter (`systemctl reset-failed`) before a start or restart it was asked for; restarts after a crash still count.

## GPU-drawn Steam UI (experimental, build 34+)

Settings › Steam › **GPU-drawn Steam UI** starts Steam without `-cef-disable-gpu`, and gives only `steamwebhelper` `MESA_LOADER_DRIVER_OVERRIDE=zink` (set in `steam-path/taskset`).
- Chromium's OpenGL then runs on Vulkan through Mesa's Zink, which on the iPad means Venus and MoltenVK on Metal, instead of drawing on the emulated CPU.
- Valve's ARM64 `steamwebhelper.sh` sets `LIBGL_KOPPER_DISABLE=true`, a Zink option. That suggests Valve runs Steam's UI on Zink on Steam Frame.
- It needs Vulkan in Linux. Before build 31, long app-group names broke it (see [PERFORMANCE](PERFORMANCE.md)).
- Zink presents through its own Vulkan swapchain ("kopper") from runtime 0.1.12. Valve's script turns kopper off (`LIBGL_KOPPER_DISABLE=true`); iDeck's wrapper removes that in this mode.
  - Without kopper, Zink presents through DRI buffer sharing, which needs a real GPU driver. With Zink on lavapipe the window never drew (CI run 45200353511).
  - With kopper, Steam's sign-in window drew correctly through Zink on lavapipe in 120.8 s (CI run 45209949087). Software drawing took 72.6 s; CI's Vulkan is itself software, so that comparison says nothing about the iPad.
- Off by default; not yet tried on an iPad.
- The agent operation `steam.webhelpers` lists each Chromium process with the graphics libraries it loaded. A Vulkan ICD (`libvulkan_virtio`) in the GPU process means Zink is in use.

## Sign-in

You sign in inside the real Steam window, with Steam Guard (mobile app or email
code) as usual. iDeck never sees credentials. It only reads the client's local
files for the library view (`steam_library.py`).

## Library, downloads, launch

- **Library and downloads** come from `appmanifest_*.acf` (state flags, bytes downloaded/to download, size), `libraryfolders.vdf` and `localconfig.vdf` (last played). Artwork comes from Steam's public CDN by app ID.
- **Play** sends `steam://rungameid/<appid>` and **Install** sends `steam://install/<appid>` to the running client. The agent only accepts an allow-list of `steam://` commands.
- **Pause/resume** happens in Steam's Downloads page, because Steam has no CLI for it. iDeck shows progress, speed and ETA.

## Compatibility layers

- **x86-64 Linux games:** Steam's ARM64 client runs them through its FEX tool, which expects an x86 RootFS at `/usr/share/guestos/fex-mesa`. Provisioning downloads FEX's official Ubuntu 24.04 EroFS image (URL and hash pinned at image build from `rootfs.fex-emu.gg/RootFS_links.json`), verifies it and loop-mounts it from the library disk.
- **Windows games:** Steam installs **Proton ARM64** (Proton 11 has FEX for arm64ec) when you choose it. The Proton README notes that ARM64 Proton cannot be used from x86 Steam under FEX, which is why the native client matters.
- Steam Linux Runtime 4 arm64 (`SteamLinuxRuntime_4-arm64`) containers need unprivileged user namespaces, which the image enables and the self-test checks.

## Requirements the guest provides

glibc ≥ 2.31 (trixie: 2.41), kernel ≥ 5.6 (6.12), user and mount namespaces,
a D-Bus session bus, X11, pipewire-pulse, Mesa GL/Vulkan, 4 KiB pages, and
LSE atomics (neoverse-n1 CPU model).
