// iDeck — platform queries: JIT availability, memory limits, signing.
#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

@interface IDPlatform : NSObject

/// The kernel marked this process CS_DEBUGGED: a debugger (StikDebug, Xcode)
/// attached, which is what makes JIT possible for sideloaded apps.
@property (class, nonatomic, readonly) BOOL isDebuggerAttached;
/// A debugger is attached right now (P_TRACED).
@property (class, nonatomic, readonly) BOOL isTraced;
/// iOS/iPadOS 26 or later: TXM devices need the debugger-assisted JIT
/// protocol implemented by the utmapp/qemu fork (split-wx + brk #0x69).
@property (class, nonatomic, readonly) BOOL needsTXMJITProtocol;

/// os_proc_available_memory(): bytes the app may still allocate before
/// iPadOS terminates it.
@property (class, nonatomic, readonly) uint64_t availableMemory;
/// task_vm_info.phys_footprint: what jetsam charges this app.
@property (class, nonatomic, readonly) uint64_t physFootprint;
/// "virtual 9.8 GiB, range 61.0 GiB (0x...-0x...)" from TASK_VM_INFO.
@property (class, nonatomic, readonly) NSString *addressSpaceSummary;
/// QEMU's vCPU threads ("CPU n/TCG"): their scheduling priority, and raises
/// any below user-interactive with a QoS override, so iOS prefers the
/// performance cores for them. Returns a line for the log.
+ (NSString *)raiseVCPUThreadQoS;
/// Each thread that used CPU time (and every vCPU thread): name, run state,
/// current CPU use and total CPU seconds. Shows whether QEMU's vCPU threads
/// are executing or blocked when Linux shows nothing.
+ (NSString *)threadActivitySummary;
/// One line per thread: name, run state, CPU seconds, and the code it is
/// in and was called from (image and nearest symbol). For a start that
/// hangs; safe to call from any thread.
+ (NSString *)threadStackSummary;
/// Runs of executable memory of 64 MiB or more (QEMU's TCG cache), e.g.
/// "0x2a0000000-0x2b8000000 (384 MiB in 1 entry)".
@property (class, nonatomic, readonly) NSString *jitRegionSummary;
/// Start and end of the largest of those runs; NO when there is none.
+ (BOOL)jitRegionStart:(uint64_t *)start end:(uint64_t *)end;
/// What the first byte of each 16 KiB page in that range holds. On iPadOS
/// 26 and later the debugger makes QEMU's cache executable by writing 0x69
/// there, so pages that still read zero were never prepared. Returns
/// @[pages, pages reading 0x69, pages reading zero, offset in MiB of the
/// first page reading zero or -1].
+ (NSArray<NSNumber *> *)jitPageMarksFrom:(uint64_t)start to:(uint64_t)end;
/// Where QEMU's TCG cache of this size would be mapped right now. QEMU
/// maps the buffer and then a second view of it, each where the kernel
/// finds room; this does the same with address space only and frees it
/// again. Returns @[buffer address, view address], or nil when either
/// mapping fails.
+ (nullable NSArray<NSNumber *> *)jitPlacementForMegabytes:(NSUInteger)megabytes;
/// Free address space in gaps of 64 MiB or more, and the largest gap, in
/// bytes: @[total, largest]. Both 0 when the range is unknown.
@property (class, nonatomic, readonly) NSArray<NSNumber *> *freeAddressSpace;
/// Free address ranges of 256 MiB or more and mapped runs of 8 GiB or more,
/// lowest first: "free 0x12a000000-0x180000000 (1376 MiB), mapped ...".
@property (class, nonatomic, readonly) NSString *addressRangesSummary;
@property (class, nonatomic, readonly) uint64_t physicalMemory;
/// e.g. "iPad17,1"
@property (class, nonatomic, readonly) NSString *modelIdentifier;

/// Entitlements from embedded.mobileprovision (nil if absent, e.g. unsigned).
@property (class, nonatomic, readonly, nullable) NSDictionary<NSString *, id> *provisionedEntitlements;
/// Entitlements in this binary's code signature (what the kernel and the
/// sandbox enforce), read with csops(CS_OPS_ENTITLEMENTS_BLOB). A sideloading
/// tool may sign with fewer or renamed app groups than the build asked for.
@property (class, nonatomic, readonly, nullable) NSDictionary<NSString *, id> *signedEntitlements;
/// First com.apple.security.application-groups entry; needed by
/// virglrenderer's shm_open() for Venus blob memory. Taken from the code
/// signature, else the provisioning profile, else Info.plist.
@property (class, nonatomic, readonly, nullable) NSString *applicationGroupIdentifier;
/// Where applicationGroupIdentifier came from: "signature", "profile",
/// "Info.plist" or "none".
@property (class, nonatomic, readonly) NSString *applicationGroupSource;
/// Every app group worth trying, in order: code signature, provisioning
/// profile, Info.plist (duplicates removed).
@property (class, nonatomic, readonly) NSArray<NSString *> *applicationGroupCandidates;
/// Creates, sizes, maps and removes a POSIX shared memory object named the
/// way UTM's virglrenderer names Venus blob memory ("<group>/<hex>").
/// Returns nil when that works, else why it failed.
+ (nullable NSString *)sharedMemoryProblemForGroup:(nullable NSString *)group;
/// For the GPU shared memory fallback (IDSharedMemoryFallback): wraps an
/// unlinked-file mapping in a Metal buffer the way MoltenVK imports Venus
/// host memory (newBufferWithBytesNoCopy), has the GPU read it and write into
/// it, and compares. Returns nil when that works, else what failed.
+ (nullable NSString *)fileBackedGPUMemoryProblem;
/// com.apple.developer.kernel.increased-memory-limit, from the code signature
/// (else the provisioning profile).
@property (class, nonatomic, readonly) BOOL hasIncreasedMemoryLimit;
@property (class, nonatomic, readonly) BOOL hasExtendedVirtualAddressing;
/// Performance and efficiency CPU cores (hw.perflevel0/1.physicalcpu); 0 if
/// unknown. iPhones have 2 performance cores, M-series iPads 3-4.
@property (class, nonatomic, readonly) NSInteger performanceCores;
@property (class, nonatomic, readonly) NSInteger efficiencyCores;
/// "development", "testflight/app-store", "unsigned" — from the profile.
@property (class, nonatomic, readonly) NSString *signingKind;

@end

NS_ASSUME_NONNULL_END
