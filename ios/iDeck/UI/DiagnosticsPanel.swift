import SwiftUI

/// Live boot diagnostics: JIT/memory state, guest serial console and QEMU
/// log tails, and one-tap log sharing. Shown during setup and on Runtime.
struct DiagnosticsPanel: View {
    @EnvironmentObject var runtime: RuntimeController
    @EnvironmentObject var model: AppModel
    private let tick = Timer.publish(every: 1, on: .main, in: .common).autoconnect()
    @State private var now = Date()

    var body: some View {
        Card {
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Label("Diagnostics", systemImage: "stethoscope").font(.headline).foregroundStyle(.white)
                    Spacer()
                    // Includes the previous session's trace and crash.log,
                    // which explain a session that closed.
                    ShareLink(items: Paths.allLogs) {
                        Label("Share logs", systemImage: "square.and.arrow.up")
                    }
                    .buttonStyle(SecondaryButtonStyle())
                }
                if let crash = lastCrash {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("LAST CRASH").font(.caption2.weight(.semibold)).tracking(0.8).foregroundStyle(Theme.danger)
                        Text(crash).font(.system(size: 11, design: .monospaced)).foregroundStyle(Theme.textSecondary)
                            .textSelection(.enabled)
                    }
                }
                if let previous = previousSessionTail {
                    logBox("Previous session (last lines)", previous, empty: "")
                }
                Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 4) {
                    row("Linux", runtime.phase.traceLabel + elapsed)
                    row("JIT", IDPlatform.isDebuggerAttached
                        ? "enabled (debugger \(IDPlatform.isTraced ? "attached" : "detached"))"
                        : "NOT enabled (" + (Device.runsStikDebug ? "open StikDebug › Enable JIT › iDeck)"
                                                     : "enable it from a computer: AltStore › My Apps › hold iDeck)"))
                    row("Memory", "\(IDPlatform.availableMemory >> 20) MiB available · footprint \(IDPlatform.physFootprint >> 20) MiB"
                        + (runtime.plan.map { " · guest \($0.guestMb) MiB" } ?? ""))
                    row("Signing", "\(IDPlatform.signingKind) · app group \(IDPlatform.applicationGroupIdentifier ?? "none")"
                        + (SigningProfile.current.map {
                            " · expires " + DateFormatter.localizedString(from: $0.expires, dateStyle: .short, timeStyle: .short)
                        } ?? ""))
                }
                .font(.caption.monospaced())
                Toggle("Safe graphics for the next start (no GPU acceleration)", isOn: $model.settings.safeGraphics)
                    .font(.caption)
                    .tint(Theme.warning)
                logBox("Linux console", runtime.consoleTail, empty: "No output yet. The kernel has not printed anything.")
                logBox("QEMU", runtime.qemuLogTail, empty: "No QEMU messages.")
                Text("Logs are also in the Files app: On My \(Device.name) › iDeck › Logs.")
                    .font(.caption2).foregroundStyle(Theme.textTertiary)
            }
        }
        .onReceive(tick) { now = $0 }
        .onAppear {
            runtime.refreshTails()
            // Fresh Linux journals for Share logs.
            Task { await runtime.captureGuestLogs() }
        }
    }

    /// Header line plus the first frames of the most recent crash.log entry.
    private var lastCrash: String? {
        let lines = DiagLog.tail(Paths.crashLog, lines: 80)
        guard let start = lines.lastIndex(where: { $0.hasPrefix("=== iDeck") }) else { return nil }
        return lines[start...].prefix(8).joined(separator: "\n")
    }

    /// The end of the previous session's trace (where it was when it ended).
    private var previousSessionTail: [String]? {
        let lines = DiagLog.tail(Paths.previousAppLog, lines: 8)
        guard lines.count > 1 else { return nil }
        return lines
    }

    private var elapsed: String {
        guard let s = runtime.bootStartedAt else { return "" }
        let t = Int(now.timeIntervalSince(s))
        return " · \(t / 60):\(String(format: "%02d", t % 60)) since start"
    }

    private func row(_ k: String, _ v: String) -> some View {
        GridRow {
            Text(k).foregroundStyle(Theme.textTertiary)
            Text(v).foregroundStyle(Theme.textSecondary).textSelection(.enabled)
        }
    }

    private func logBox(_ title: String, _ lines: [String], empty: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title.uppercased()).font(.caption2.weight(.semibold)).tracking(0.8).foregroundStyle(Theme.textTertiary)
            Text(lines.isEmpty ? empty : lines.joined(separator: "\n"))
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(lines.isEmpty ? Theme.textTertiary : Theme.textSecondary)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(10)
                .background(Color.black.opacity(0.45), in: RoundedRectangle(cornerRadius: 10))
        }
    }
}
