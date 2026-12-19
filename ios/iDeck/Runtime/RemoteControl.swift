import Foundation
import Network
import UIKit

/// Remote control of a test build from the computer the device is plugged
/// into (ios.yml, remote_control; tools/ipad_lab.py on the computer).
///
/// Device tests needed a person at the iPad for every step: start Linux,
/// change a switch, wait, save the Logs folder on the computer. With this the
/// computer does those steps itself, so a session can try several settings
/// and read the results without anyone touching iDeck. What it cannot do is
/// open iDeck or enable JIT: QEMU starts once per launch of the app, and
/// StikDebug has to attach for each one.
///
/// - Only in builds made with remote_control, which are never published.
/// - It listens on the loopback interface, so nothing on the network reaches
///   it. The computer gets there through the USB cable: Apple's USB service
///   on the computer opens a connection to a port on the device itself.
/// - Another app on the device could reach the loopback interface too, so
///   every request carries a token. The first computer to connect sets it.
/// - One JSON object per line each way: {"id", "token", "op", "args"} and
///   {"id", "ok", "result"} or {"id", "ok": false, "error"}.
final class RemoteControl {
    static let enabled = (Bundle.main.object(forInfoDictionaryKey: "IDeckRemoteControl") as? String) == "1"
    static let port: UInt16 = 27100
    private static let tokenKey = "ideck.remoteControlToken"

    struct Failure: LocalizedError {
        let message: String
        init(_ message: String) { self.message = message }
        var errorDescription: String? { message }
    }

    private weak var model: AppModel?
    private let queue = DispatchQueue(label: "ideck.remote-control")
    // Only touched on `queue`.
    private var listener: NWListener?
    private var connections: [ObjectIdentifier: Connection] = [:]
    private var observer: NSObjectProtocol?

    init(model: AppModel) {
        self.model = model
    }

    /// Starts listening, and again each time iDeck comes back to the front:
    /// iOS may take a listening socket away from an app in the background,
    /// and iDeck goes there at every launch while StikDebug attaches.
    func start() {
        queue.async { self.listen() }
        observer = NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification,
                                                          object: nil, queue: nil) { [weak self] _ in
            self?.queue.async { self?.listen() }
        }
    }

    private func listen() {
        listener?.cancel()
        listener = nil
        let parameters = NWParameters.tcp
        parameters.requiredInterfaceType = .loopback
        parameters.allowLocalEndpointReuse = true
        guard let port = NWEndpoint.Port(rawValue: RemoteControl.port),
              let listener = try? NWListener(using: parameters, on: port) else {
            DiagLog.write("remote control: could not open port \(RemoteControl.port)")
            return
        }
        listener.stateUpdateHandler = { state in
            if case .failed(let error) = state {
                DiagLog.write("remote control: stopped listening (\(error))")
            }
        }
        listener.newConnectionHandler = { [weak self] connection in self?.accept(connection) }
        listener.start(queue: queue)
        self.listener = listener
    }

    private func accept(_ connection: NWConnection) {
        let c = Connection(connection) { [weak self] line, reply in self?.handle(line, reply: reply) }
        let id = ObjectIdentifier(c)
        c.onClose = { [weak self] in self?.connections[id] = nil }
        connections[id] = c
        c.start(on: queue)
    }

    /// One client: request lines in, one answer line for each.
    private final class Connection {
        private let connection: NWConnection
        private let handle: (Data, @escaping (Data) -> Void) -> Void
        private var buffer = Data()
        var onClose: (() -> Void)?

        init(_ connection: NWConnection, handle: @escaping (Data, @escaping (Data) -> Void) -> Void) {
            self.connection = connection
            self.handle = handle
        }

        func start(on queue: DispatchQueue) {
            connection.start(queue: queue)
            read()
        }

        private func read() {
            connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [weak self] data, _, done, error in
                guard let self else { return }
                if let data, !data.isEmpty {
                    self.buffer.append(data)
                    self.takeLines()
                }
                // A request is a short line; anything longer is not a client.
                if done || error != nil || self.buffer.count > 1 << 20 {
                    self.connection.cancel()
                    self.onClose?()
                    return
                }
                self.read()
            }
        }

        private func takeLines() {
            while let end = buffer.firstIndex(of: 0x0A) {
                let line = buffer.subdata(in: buffer.startIndex..<end)
                buffer.removeSubrange(buffer.startIndex...end)
                if line.isEmpty { continue }
                handle(line) { [weak self] answer in
                    var out = answer
                    out.append(0x0A)
                    self?.connection.send(content: out, completion: .contentProcessed { _ in })
                }
            }
        }
    }

    private func handle(_ line: Data, reply: @escaping (Data) -> Void) {
        Task { @MainActor [weak self] in
            var out: [String: Any] = ["ok": false, "error": "iDeck is closing"]
            if let self { out = await self.respond(to: line) }
            // JSONSerialization raises an exception, not an error, for a
            // number that JSON cannot hold.
            if !JSONSerialization.isValidJSONObject(out) {
                out = ["id": out["id"] ?? NSNull(), "ok": false, "error": "the answer cannot be written as JSON"]
            }
            reply((try? JSONSerialization.data(withJSONObject: out)) ?? Data("{\"ok\":false}".utf8))
        }
    }

    @MainActor
    private func respond(to line: Data) async -> [String: Any] {
        guard let request = try? JSONSerialization.jsonObject(with: line) as? [String: Any],
              let op = request["op"] as? String else {
            return ["ok": false, "error": "not a request"]
        }
        var out: [String: Any] = ["id": request["id"] ?? NSNull()]
        guard authorised(request["token"] as? String) else {
            out["ok"] = false
            out["error"] = "this iDeck is paired with another computer's token"
            return out
        }
        do {
            out["result"] = try await run(op, request["args"] as? [String: Any] ?? [:])
            out["ok"] = true
        } catch {
            out["ok"] = false
            out["error"] = error.localizedDescription
        }
        return out
    }

    @MainActor
    private func authorised(_ token: String?) -> Bool {
        guard let token, token.count >= 32 else { return false }
        let defaults = UserDefaults.standard
        if let known = defaults.string(forKey: RemoteControl.tokenKey) { return known == token }
        defaults.set(token, forKey: RemoteControl.tokenKey)
        DiagLog.write("remote control: paired with the first computer that connected")
        return true
    }

    private static func json(_ value: Any?) -> Any { value ?? NSNull() }
    /// The answer of an op that only does something.
    private static let done: [String: Any] = [:]

    @MainActor
    private func run(_ op: String, _ a: [String: Any]) async throws -> Any {
        guard let model else { throw Failure("iDeck is closing") }
        let runtime = model.runtime
        // What was done to the device belongs in its log; reads do not.
        if !["status", "settings.get", "file.list", "file.read", "screen.linux", "screen.app", "log"].contains(op) {
            let inner = (a["op"] as? String).map { " " + $0 } ?? ""
            DiagLog.write("remote control: " + op + inner)
        }
        switch op {
        case "status":
            return status(model)
        case "log":
            DiagLog.write("remote: \(String((a["text"] as? String ?? "").prefix(300)))")
            return RemoteControl.done
        case "settings.get":
            return try settingsObject(model.settings)
        case "settings.set":
            var merged = try settingsObject(model.settings)
            for (key, value) in a {
                guard merged[key] != nil else { throw Failure("no setting named \(key)") }
                merged[key] = value
            }
            let changed = try JSONDecoder().decode(Settings.self, from: JSONSerialization.data(withJSONObject: merged))
            model.settings = changed
            // As the Settings screen does: Steam's switches reach Linux now.
            await runtime.applySteamSettings()
            return try settingsObject(model.settings)
        case "linux.start":
            if a["show"] as? Bool == true {
                model.startGaming()
            } else {
                Task { await runtime.startGaming() }
            }
            return RemoteControl.done
        case "linux.shutdown":
            Task { await runtime.shutdown() }
            return RemoteControl.done
        case "ui.game":
            model.showGame = a["show"] as? Bool ?? true
            return ["show": model.showGame]
        case "jit.request":
            runtime.requestJIT()
            return RemoteControl.done
        case "agent":
            guard let agent = runtime.agent else { throw Failure("Linux is not running") }
            guard let name = a["op"] as? String else { throw Failure("agent: no op") }
            return try await agent.request(name, a["args"] as? [String: Any] ?? [:], timeout: a["timeout"] as? Double ?? 30)
        case "qmp":
            guard let name = a["op"] as? String else { throw Failure("qmp: no op") }
            return try await runtime.qmpExecute(name, a["args"] as? [String: Any])
        case "bench.start":
            runtime.startSteamBenchmark(reason: "remote control")
            return RemoteControl.done
        case "bench.cancel":
            runtime.cancelSteamBenchmark()
            return RemoteControl.done
        case "logs.capture":
            await runtime.captureGuestLogs()
            return RemoteControl.done
        case "runtime.check":
            let newer = await model.installer.newerRuntimeAvailable()
            return ["newer": RemoteControl.json(newer)]
        case "runtime.update":
            Task { await model.installer.updateRuntime() }
            return RemoteControl.done
        case "file.list":
            let keys: [URLResourceKey] = [.fileSizeKey, .contentModificationDateKey]
            let urls = (try? FileManager.default.contentsOfDirectory(at: Paths.logs, includingPropertiesForKeys: keys)) ?? []
            let files: [[String: Any]] = urls.map { url in
                let values = try? url.resourceValues(forKeys: Set(keys))
                return ["name": url.lastPathComponent, "bytes": values?.fileSize ?? 0,
                        "modified": Int(values?.contentModificationDate?.timeIntervalSince1970 ?? 0)]
            }
            return files
        case "file.read":
            // The Logs folder only, which has no folders of its own.
            guard let name = a["name"] as? String, !name.isEmpty, !name.contains("/"), !name.hasPrefix(".") else {
                throw Failure("file.read: a file name of the Logs folder")
            }
            let file = try FileHandle(forReadingFrom: Paths.logs.appendingPathComponent(name))
            defer { try? file.close() }
            let offset = max(0, a["offset"] as? Int ?? 0)
            let length = min(max(1, a["length"] as? Int ?? 262_144), 1 << 20)
            try file.seek(toOffset: UInt64(offset))
            let data = try file.read(upToCount: length) ?? Data()
            let part: [String: Any] = ["offset": offset, "bytes": data.count, "base64": data.base64EncodedString()]
            return part
        case "screen.linux":
            guard let spice = runtime.spice else { throw Failure("Linux has no display yet") }
            let url = Paths.logs.appendingPathComponent("remote-linux.png")
            let saved = await withCheckedContinuation { (done: CheckedContinuation<Bool, Never>) in
                spice.saveSnapshot(to: url) { done.resume(returning: $0) }
            }
            guard saved else { throw Failure("the Linux display gave no picture") }
            return ["name": url.lastPathComponent]
        case "screen.app":
            let name = try appPicture()
            return ["name": name]
        default:
            throw Failure("unknown op \(op)")
        }
    }

    @MainActor
    private func settingsObject(_ settings: Settings) throws -> [String: Any] {
        guard let object = try JSONSerialization.jsonObject(with: JSONEncoder().encode(settings)) as? [String: Any] else {
            throw Failure("settings are not an object")
        }
        return object
    }

    @MainActor
    private func status(_ model: AppModel) -> [String: Any] {
        let runtime = model.runtime
        let installer = model.installer
        let metrics = runtime.metrics
        let setup: [String: Any] = ["complete": installer.isComplete, "running": installer.running,
                                    "detail": installer.currentDetail, "needs_jit": installer.needsJIT,
                                    "failure": RemoteControl.json(installer.failure)]
        let guest: [String: Any] = ["cpu_percent": metrics.cpuPercent, "mem_used_kb": metrics.memUsedKB,
                                    "mem_total_kb": metrics.memTotalKB, "steam_running": metrics.steamRunning,
                                    "uptime_s": metrics.uptime]
        return [
            "app_build": RuntimeController.appBuild,
            "runtime": RemoteControl.json(Paths.activeRuntimeVersion),
            "phase": "\(runtime.phase)",
            "jit_available": runtime.jitAvailable,
            "jit_stale": runtime.jitIsStale,
            "qemu_started": IDQemuLauncher.hasStarted,
            "showing_game": model.showGame,
            "display_connected": runtime.displayConnected,
            "steam_update": RemoteControl.json(runtime.steamUpdate?.summary),
            "bench_step": RemoteControl.json(runtime.steamBenchStep),
            "bench_summary": RemoteControl.json(runtime.steamBenchSummary),
            "warnings": runtime.warnings,
            "last_error": RemoteControl.json(runtime.lastError),
            "relaunch_reason": RemoteControl.json(runtime.relaunchReason),
            "thermal": ProcessInfo.processInfo.thermalState.rawValue,
            "installer": setup,
            "guest": guest,
        ]
    }

    /// iDeck's own window as a JPEG in the Logs folder; the Linux screen is
    /// drawn by Metal and comes from screen.linux instead.
    @MainActor
    private func appPicture() throws -> String {
        let windows = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.flatMap { $0.windows }
        guard let window = windows.first(where: { $0.isKeyWindow }) ?? windows.first else {
            throw Failure("iDeck has no window")
        }
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let image = UIGraphicsImageRenderer(bounds: window.bounds, format: format).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: false)
        }
        guard let data = image.jpegData(compressionQuality: 0.7) else { throw Failure("iDeck's window gave no picture") }
        let url = Paths.logs.appendingPathComponent("remote-app.jpg")
        try data.write(to: url, options: .atomic)
        return url.lastPathComponent
    }
}
