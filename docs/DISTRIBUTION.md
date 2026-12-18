# Distribution: TestFlight vs sideload

## Verdict

| | Sideload edition (primary) | TestFlight edition |
|---|---|---|
| Signing | Development (your Apple ID, free or paid) | Distribution (paid Apple Developer account) |
| `get-task-allow` | yes, so a debugger can attach | stripped by distribution signing |
| JIT | yes, through StikDebug (debugger-assisted, TXM protocol) | **no** |
| QEMU build | TCG JIT (`sysroot-iOS-arm64`) | TCI interpreter (`sysroot-iOS-TCI-arm64`) |
| Games | the target | not realistic: the interpreter is orders of magnitude slower |
| Validity | 7 days (free Apple ID) or 1 year (paid) | 90 days per build |
| Built by | `ios.yml` → `sideload` job (unsigned IPA, plus the SideStore/AltStore IPA and feed) | `ios.yml` → `testflight` job (needs App Store Connect API secrets) |

Why TestFlight cannot have JIT (as of November 2026):

- Executable memory needs either the `dynamic-codesigning` entitlement (Apple grants it to nobody outside its own apps), BrowserEngineKit's JIT (EU only, browsers only), or a debugger attached to a `get-task-allow` process. Distribution signing removes `get-task-allow`. (Sources are in the research notes in [ARCHITECTURE](ARCHITECTURE.md). UTM ships the same split: "UTM SE" on the App Store and TestFlight, full UTM sideloaded.)
- App Review guideline 4.7 allows emulators but grants no JIT.
- Hypervisor.framework and Virtualization.framework are macOS-only. UTM-HV uses a private entitlement through TrollStore, which iDeck does not use.

The TestFlight edition is built so that the claim can be checked rather than
assumed, and because it can still install and inspect the runtime. It is not a
gaming configuration and the app says so.

## JIT on iPadOS 26/27 (TXM devices, including M5)

iDeck uses the utmapp/qemu fork's TCG region allocator (`tcg/region.c`,
`alloc_code_gen_buffer_splitwx_vmremap`). On iOS 26+ it:

1. maps the code buffer RX,
2. creates a RW alias with `mach_vm_remap` (`split-wx=on`, set by `core/qemu_args`),
3. if the process is being traced, executes `brk #0x69` with x0=address and x1=size, so the attached debugger can make the region executable under TXM.

StikDebug implements the debugger side with its `legacy.js` script, verified
in StikDebug's source (StikDebug/StikDebug @ 0393dca):

- legacy.js attaches, continues past every stop until the first `brk #0x69`, writes to each 16 KiB page of the RX range through debugserver (which makes it usable for JIT under TXM), then detaches. It services one region per attach, and QEMU allocates one code buffer per process.
- StikDebug chooses scripts per app: first a script the user assigned (long-press › Assign Script), else an automatic match on the **app name** (e.g. "UTM" → legacy.js). For an unknown app it attaches and detaches immediately. That sets `CS_DEBUGGED` but leaves `P_TRACED` false, so QEMU skips the `brk` and JIT memory is never prepared. This is what the first device run showed.
- `universal.js` must **not** be used: it rejects `brk #0x69` and never prepares the region.
- Until that `brk` is handled the debugger is attached, and every stop is silent: legacy.js continues past any other stop without passing the signal on, so a crash before the `brk`, or page writes that never finish, leave iDeck frozen with nothing in its logs. QEMU reaches the `brk` before it reads its CPU options (`system/vl.c`). Two starts of build 41 froze this way ([TEST_RESULTS](TEST_RESULTS.md)).
- StikDebug 3.2.2 writes each page address with nine hex digits (`fillAddress`), so it cannot prepare a cache mapped at 64 GiB or above. iDeck measures where the cache would be mapped before it picks a size ([PERFORMANCE](PERFORMANCE.md)).

iDeck therefore:

1. requests JIT itself with StikDebug's `stikdebug://enable-jit?bundle-id=…&pid=…&script-name=legacy.js` URL (`RuntimeController.requestJIT`);
2. refuses to start QEMU on iPadOS 26+ unless the debugger is still attached (`P_TRACED`, `IDPlatform.isTraced`), not merely `CS_DEBUGGED`;
3. continues automatically when StikDebug returns it to the foreground with the debugger attached.

Possible improvement: embed StikJIT (MPL-2.0) in an app extension, as Henge does,
so that on iPadOS 27 JIT can be enabled from inside iDeck with on-device
pairing. Not implemented.

## Entitlements

`ios/iDeck/Support/iDeck.entitlements`:

| Entitlement | Purpose | Free Apple ID |
|---|---|---|
| `get-task-allow` | debugger attach → JIT | yes (development signing) |
| `com.apple.developer.kernel.increased-memory-limit` | larger jetsam limit | per Henge's signing notes, yes. SideStore drops it for free accounts: its allow-list for free teams is app groups and inter-app audio (`SideSign` `Feature.freeFeatures`, checked 2026-11-22). |
| `com.apple.developer.kernel.extended-virtual-addressing` | more VA for guest RAM + dual JIT mapping | **no**, so sideloaders drop it |
| `com.apple.security.application-groups` | lets virglrenderer `shm_open` Venus blob memory in the sandbox | depends on the sideloading tool: Sideloadly with a free account signs **none** (seen on device: `signature: app groups []`) |

Without the app group, POSIX shared memory is refused (EPERM). In that case
iDeck (build 24+) gives Venus file-backed blob memory instead; see
[GRAPHICS](GRAPHICS.md). Builds 16–22 turned Vulkan off. OpenGL (virgl) works
either way.

## Supported devices

iDeck needs iOS/iPadOS 16 or later and JIT: through StikDebug from 17.4 on,
from a computer running AltServer before that. Games need 8 GB of RAM. Sizing
comes from the measured RAM, memory limit and core count, not from a model
list:

| Class | Devices | Guest RAM (file-backed) | vCPUs Balanced / Performance |
|---|---|---|---|
| 3 GB | iPhone X, iPhone 8 Plus (at most iOS 16) | 1 GiB, no Vulkan, with lz4 zram swap; **not run on any device** | 4 / 5 |
| 4 GB | iPhone 11, 12 | 1.5 GiB, no Vulkan, with lz4 zram swap; **not run on any device** | 4 / 5 |
| 8 GB | iPhone 16 Pro, 16 Pro Max; iPad Air M3 | 3 GiB, with lz4 zram swap in Linux | 4 / 5 on iPhone, 4 / 6 on M3 |
| 12 GB+ | iPhone 17 Pro / Pro Max / Air, iPhone 18 Pro; M4/M5 iPad Pro | 4 GiB | 4 / 5 on iPhone, 4 / 6 on iPad |

On iPhone, Steam opens in Small Mode by default, and the display can be
pinch-zoomed. Only the M5 iPad Pro has been tested on a device so far.

Since build 27, setup measures the per-app limit (`os_proc_available_memory()`
plus the footprint) and runs the same memory plan a boot uses. If not even the
1 GB tier fits, setup stops before anything is downloaded. The `setup:` line
in `ideck.log` records the limit and the planned guest size.

Free Apple ID signatures last 7 days. iDeck reads its embedded provisioning
profile, logs the expiry (`signing profile:`), shows it in setup and in
Diagnostics, and warns on Home from 2 days before it expires.

### What a 3 GB iPhone is up against

- **App memory limit: not measured by iDeck.** The core tests assume 1400 MiB.
  A developer reports crashes at 1.52 GB on 3 GB devices, which Apple's engineer
  attributes to address space, adding that the memory really available is
  generally well below 1 GB (Apple Developer Forums, thread 826949).
- **Address space.** In the kernel of iOS 16 (XNU 8792, `pmap_max_64bit_offset`)
  a device with 3 GB or less gives an app a map that ends at 11.4 GiB, most of
  it taken by the system libraries. The `increased-memory-limit` or
  `extended-virtual-addressing` entitlement lifts that to 63 GiB
  (`proc_apply_jit_and_jumbo_va_policies`). Guest RAM needs one gap, and the
  code cache is mapped twice, so the memory plan takes the free address space
  into account.
- **Linux of that size, in CI only.** In a Linux of 1 GiB with 2 vCPUs and a
  code cache of 128 MiB Steam's sign-in page came up 46 to 53 s after Steam's
  start and took typed text, on a CI machine (run 50051272821,
  [PERFORMANCE](PERFORMANCE.md#steam-in-a-small-linux-1-gib-768-and-512-mib-ci-2026-12-17)).
  That says nothing about the speed of an A11.
- **JIT.** StikDebug needs iOS 17.4. On iOS 16 AltServer, on a computer in the
  same Wi-Fi network, attaches the debugger from AltStore's My Apps, once per
  start of iDeck. Untested with iDeck.

## Memory limits

Public measurements, none taken on an M5 iPad:

- 12 GB iPhone 17 Pro Max with the increased-memory-limit entitlement: about 6144 MB (Apple Developer Forums, thread 834805).
- 16 GB M4 iPad Pro on iPadOS 27: 5.3–6 GB available (NomadSculpt forum).

Measured on an M5 iPad Pro (iPad17,2, iPadOS 27.2, Sideloadly free account):
5120 MiB limit.

The core estimates the limit as 50% of RAM with the entitlement and 37.5%
without, but always prefers `os_proc_available_memory()` measured at runtime.
Guest RAM is file-backed by default (`memory-backend-file,share=on`). On the
M5, the footprint stayed near 1 GiB with 780 MiB of guest RAM in use. The
planner therefore charges a quarter of guest RAM to the limit and caps guest
RAM at about 40% of device RAM:
- 8 GB devices get 3 GiB;
- 12 GB devices get 4 GiB.

## Update feed for SideStore and AltStore (build 30+)

Feed URL (add it in SideStore under Sources › +):

    https://github.com/ahmedps520-svg/iDeck/releases/download/ios-feed/source.json

On the iPad, `sidestore://source?url=` followed by that URL opens SideStore's
add-source dialog.

**What is published.** Every `ios.yml` run with *publish* (on by default,
bundle `com.ideck.app`, from `main`):
1. creates the release `ios-build-<N>` with two IPAs;
2. replaces `source.json` and `icon.png` in the `ios-feed` release (the feed keeps the 20 newest builds);
3. downloads the published feed and its IPA again, as SideStore does, and checks them against each other.

| IPA | For | Signature |
|---|---|---|
| `iDeck-SideStore.ipa` | SideStore, AltStore (the feed points here) | main executable ad-hoc signed with `ios/iDeck/Support/iDeck-SideStore.entitlements`, so the store requests the app group |
| `iDeck.ipa` | Sideloadly | unsigned, as before |

**How the feed is built** (`tools/make_altsource.py`). SideStore and AltStore refuse an IPA that differs from its feed entry, so every checked value is read from the IPA itself:
- `version` and `buildVersion` from Info.plist;
- the file's size and SHA-256;
- `appPermissions`: the entitlements in the code signature, and every `*UsageDescription` key.

**Version numbers.** SideStore offers an update only when `version` (CFBundleShortVersionString) increases; it compares major.minor.patch, not the build number. Builds up to 29 were all `0.1.0`. From build 30 the version is `0.1.<build>`.

**What changes when SideStore installs iDeck.** Read from SideStore's source (`develop`, 2026-11-22); not yet tried on a device:
- **Bundle ID:** SideStore appends your team ID (`com.ideck.app.<team ID>`). The result is a second app next to a Sideloadly install, with its own data. Linux, the Steam sign-in and installed games are not shared, so setup runs again.
- **App group:** registered, because the IPA declares `group.ideck`. SideStore renames it to `group.ideck.<team ID>` (22 characters). Shared-memory names allow at most 28 characters for the group, so Venus can use real POSIX shared memory instead of the file fallback. `group.com.ideck.app` would have become 30 characters and failed that check.
- **Memory entitlements:** requested only with a paid account. A free account gets neither `increased-memory-limit` nor `extended-virtual-addressing` from SideStore.
- **JIT:** unchanged. SideStore signs with a development profile, which carries `get-task-allow`. iDeck's StikDebug link uses the app's actual bundle ID.
- **Refresh:** SideStore re-signs its apps on the iPad before the 7 days run out. No PC is needed after SideStore itself is installed, but SideStore needs its pairing file and VPN set up.
- **Free Apple ID limits** (Apple's): 3 sideloaded apps at a time per device, and SideStore itself is one of them; 10 new App IDs per 7 days.

## Building without a Mac

Everything Apple-specific runs on GitHub's macOS runners ([BUILD](BUILD.md)).
You download an IPA from the workflow run or the `ios-build-<N>` release and
sign and install it from Windows with Sideloadly. Or you add the update feed
to SideStore or AltStore on the device (see above).
