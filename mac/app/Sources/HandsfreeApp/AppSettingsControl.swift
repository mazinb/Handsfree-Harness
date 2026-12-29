import Foundation
import HandsfreeCore

/// Local control socket so MCP can read and change the settings this app owns.
/// The phone Remote tab reaches the same settings through that MCP server.
final class AppSettingsControl {
    static let shared = AppSettingsControl()
    static let socketPath = (NSHomeDirectory() as NSString).appendingPathComponent(".handsfree-harness/app-settings.sock")

    private var listenFD: Int32 = -1
    private var state: AppState?

    func start(state: AppState) {
        self.state = state
        let dir = (Self.socketPath as NSString).deletingLastPathComponent
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        unlink(Self.socketPath)
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return }
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let path = Self.socketPath
        let copied = path.withCString { src -> Bool in
            let max = MemoryLayout.size(ofValue: addr.sun_path)
            guard strlen(src) < max else { return false }
            withUnsafeMutablePointer(to: &addr.sun_path) { ptr in
                ptr.withMemoryRebound(to: CChar.self, capacity: max) { dst in
                    _ = strcpy(dst, src)
                }
            }
            return true
        }
        guard copied else { close(fd); return }
        let size = socklen_t(MemoryLayout<sockaddr_un>.size)
        let bound = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, size) }
        }
        guard bound == 0, listen(fd, 8) == 0 else { close(fd); return }
        chmod(Self.socketPath, 0o600)
        listenFD = fd
        let thread = Thread { [weak self] in self?.serve() }
        thread.name = "handsfree-app-settings"
        thread.start()
    }

    private func serve() {
        while listenFD >= 0 {
            let client = accept(listenFD, nil, nil)
            if client < 0 { continue }
            handle(client)
            close(client)
        }
    }

    private func handle(_ client: Int32) {
        var data = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        while data.count < 16_384 {
            let n = read(client, &buf, buf.count)
            if n <= 0 { break }
            data.append(buf, count: n)
            if data.contains(0x0A) { break }
        }
        let reply = answer(data)
        reply.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            _ = write(client, base, reply.count)
        }
    }

    private func answer(_ data: Data) -> Data {
        let line = String(data: data, encoding: .utf8)?.split(separator: "\n", maxSplits: 1).first.map(String.init) ?? ""
        guard let raw = line.data(using: .utf8),
              let req = (try? JSONSerialization.jsonObject(with: raw)) as? [String: Any] else {
            return encode(["error": "expected a JSON settings request"])
        }
        let op = req["op"] as? String ?? "get"
        var result: [String: Any] = [:]
        var failure: String?
        DispatchQueue.main.sync {
            guard let state else {
                failure = "Handsfree settings are not ready"
                return
            }
            if op == "set" {
                failure = apply(req, to: state)
            } else if op != "get" {
                failure = "unknown settings request"
            }
            if failure == nil { result = snapshot(state) }
        }
        if let failure { return encode(["error": failure]) }
        return encode(["settings": result])
    }

    private func snapshot(_ state: AppState) -> [String: Any] {
        [
            "mode": state.mode.rawValue,
            "drive_consent": state.driveConsent,
            "confirm_risky": state.confirmRisky,
            "countdown": state.countdown,
            "speed": state.speed,
            "live": state.live,
            "muted": state.muted,
            "show_bar": state.showBuddy,
            "drawing": state.drawingOn,
            "modes": InputMode.allCases.map(\.rawValue),
        ]
    }

    private func apply(_ req: [String: Any], to state: AppState) -> String? {
        if let consent = req["drive_consent"] as? Bool {
            state.driveConsent = consent
        }
        if let modeRaw = req["mode"] as? String {
            guard let mode = InputMode(rawValue: modeRaw) else { return "unknown mode" }
            if mode == .drive && !state.driveConsent {
                return "Drive needs Allow Drive mode on this Mac"
            }
            state.mode = mode
        }
        if let confirm = req["confirm_risky"] as? Bool { state.confirmRisky = confirm }
        if let countdown = intValue(req["countdown"]) { state.countdown = countdown }
        if let speed = doubleValue(req["speed"]) { state.speed = min(1, max(0, speed)) }
        if let show = req["show_bar"] as? Bool { state.showBuddy = show }
        if let drawing = req["drawing"] as? Bool { state.drawingOn = drawing }
        if let live = req["live"] as? Bool { state.setLive(live) }
        if req["live"] as? Bool == true && !state.live {
            return "Live did not start. Check Live consent on this Mac."
        }
        if let muted = req["muted"] as? Bool {
            if muted && !state.live { state.setLive(true) }
            if !state.live { return "Live did not start, so there is nothing to mute." }
            state.setMuted(muted)
        }
        return nil
    }

    private func intValue(_ value: Any?) -> Int? {
        if let n = value as? Int { return n }
        if let n = value as? Double { return Int(n) }
        if let n = value as? NSNumber { return n.intValue }
        return nil
    }

    private func doubleValue(_ value: Any?) -> Double? {
        if let n = value as? Double { return n }
        if let n = value as? Int { return Double(n) }
        if let n = value as? NSNumber { return n.doubleValue }
        return nil
    }

    private func encode(_ body: [String: Any]) -> Data {
        var data = (try? JSONSerialization.data(withJSONObject: body)) ?? Data("{\"error\":\"settings reply failed\"}".utf8)
        data.append(0x0A)
        return data
    }
}
