import AppKit
import CoreImage
import CoreImage.CIFilterBuiltins
import Darwin
import Foundation

/// Full-screen photo wall for the living-room Samsung TV, plus a Handsfree
/// overlay. Handsfree keeps listening while this is up. The bridge writes
/// `~/.handsfree-harness/tv-wall.json`; this app shows the wall and overlay.

private let photosDir = URL(fileURLWithPath: NSString(string: "~/tvwall/photos").expandingTildeInPath)
private let stateFile = URL(fileURLWithPath: NSString(string: "~/.handsfree-harness/tv-wall.json").expandingTildeInPath)
private let slideEvery: TimeInterval = 14
private let bridgeURL = URL(string: "http://127.0.0.1:8788/activity")!

enum ActivityPing {
    private static var last = 0.0

    static func note() {
        let now = Date().timeIntervalSince1970
        guard now - last > 0.35 else { return }
        last = now
        var req = URLRequest(url: bridgeURL)
        req.httpMethod = "POST"
        req.httpBody = Data()
        URLSession.shared.dataTask(with: req).resume()
    }
}

final class WallView: NSView {
    private let imageA = NSImageView()
    private let imageB = NSImageView()
    private let clock = NSTextField(labelWithString: "--:--")
    private let date = NSTextField(labelWithString: "")
    private var photos: [URL] = []
    private var index = 0
    private var frontIsA = true
    private var slideTimer: Timer?
    private var clockTimer: Timer?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor.black.cgColor
        for view in [imageA, imageB] {
            view.imageScaling = .scaleAxesIndependently
            view.translatesAutoresizingMaskIntoConstraints = false
            view.alphaValue = 0
            addSubview(view)
            NSLayoutConstraint.activate([
                view.leadingAnchor.constraint(equalTo: leadingAnchor),
                view.trailingAnchor.constraint(equalTo: trailingAnchor),
                view.topAnchor.constraint(equalTo: topAnchor),
                view.bottomAnchor.constraint(equalTo: bottomAnchor),
            ])
        }
        clock.font = NSFont.systemFont(ofSize: 96, weight: .ultraLight)
        clock.textColor = .white
        clock.alignment = .right
        clock.isBezeled = false
        clock.drawsBackground = false
        date.font = NSFont.systemFont(ofSize: 28, weight: .light)
        date.textColor = NSColor.white.withAlphaComponent(0.85)
        date.alignment = .right
        date.isBezeled = false
        date.drawsBackground = false
        let hud = NSStackView(views: [clock, date])
        hud.orientation = .vertical
        hud.alignment = .trailing
        hud.spacing = 6
        hud.translatesAutoresizingMaskIntoConstraints = false
        addSubview(hud)
        NSLayoutConstraint.activate([
            hud.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -64),
            hud.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -56),
        ])
        shadow(clock)
        shadow(date)
        tick()
        clockTimer = Timer.scheduledTimer(withTimeInterval: 10, repeats: true) { [weak self] _ in self?.tick() }
        reloadPhotos()
        slideTimer = Timer.scheduledTimer(withTimeInterval: slideEvery, repeats: true) { [weak self] _ in self?.next() }
    }

    required init?(coder: NSCoder) { nil }

    override func mouseDown(with event: NSEvent) { ActivityPing.note() }
    override func mouseMoved(with event: NSEvent) { ActivityPing.note() }
    override func scrollWheel(with event: NSEvent) { ActivityPing.note() }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        for area in trackingAreas { removeTrackingArea(area) }
        let area = NSTrackingArea(
            rect: bounds,
            options: [.activeAlways, .inVisibleRect, .mouseMoved, .mouseEnteredAndExited],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
    }

    private func shadow(_ field: NSTextField) {
        field.wantsLayer = true
        field.shadow = NSShadow()
        field.shadow?.shadowBlurRadius = 18
        field.shadow?.shadowOffset = NSSize(width: 0, height: -2)
        field.shadow?.shadowColor = NSColor.black.withAlphaComponent(0.7)
    }

    private func tick() {
        let now = Date()
        let time = DateFormatter()
        time.dateFormat = "H:mm"
        clock.stringValue = time.string(from: now)
        let day = DateFormatter()
        day.dateFormat = "EEEE d MMMM"
        date.stringValue = day.string(from: now)
    }

    func reloadPhotos() {
        let files = (try? FileManager.default.contentsOfDirectory(at: photosDir, includingPropertiesForKeys: nil)) ?? []
        photos = files.filter { ["jpg", "jpeg", "png"].contains($0.pathExtension.lowercased()) }.sorted { $0.lastPathComponent < $1.lastPathComponent }
        if photos.isEmpty { return }
        index = Int.random(in: 0..<photos.count)
        next()
    }

    private func next() {
        guard !photos.isEmpty else { return }
        index = (index + 1) % photos.count
        guard let image = NSImage(contentsOf: photos[index]) else { return }
        let incoming = frontIsA ? imageB : imageA
        let outgoing = frontIsA ? imageA : imageB
        incoming.image = image
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = 2.5
            incoming.animator().alphaValue = 1
            outgoing.animator().alphaValue = 0
        }
        frontIsA.toggle()
    }
}

private func lanIPv4() -> String {
    var addr: UnsafeMutablePointer<ifaddrs>?
    guard getifaddrs(&addr) == 0 else { return "192.168.1.113" }
    defer { freeifaddrs(addr) }
    var fallback = "192.168.1.113"
    var ptr = addr
    while let current = ptr {
        let ifa = current.pointee
        if let sa = ifa.ifa_addr, sa.pointee.sa_family == UInt8(AF_INET) {
            let name = String(cString: ifa.ifa_name)
            var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            getnameinfo(sa, socklen_t(sa.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST)
            let ip = String(cString: host)
            if ip.hasPrefix("192.168.") || ip.hasPrefix("10.") {
                if name == "en1" || name == "en0" { return ip }
                fallback = ip
            }
        }
        ptr = ifa.ifa_next
    }
    return fallback
}

private func remoteURL() -> String {
    "http://\(lanIPv4()):8792/tv"
}

private func qrImage(_ text: String, side: CGFloat) -> NSImage? {
    let filter = CIFilter.qrCodeGenerator()
    filter.message = Data(text.utf8)
    filter.correctionLevel = "M"
    guard let output = filter.outputImage else { return nil }
    let scale = side / output.extent.width
    let scaled = output.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
    let rep = NSCIImageRep(ciImage: scaled)
    let image = NSImage(size: NSSize(width: side, height: side))
    image.addRepresentation(rep)
    return image
}

final class OverlayView: NSView {
    private let title = NSTextField(labelWithString: "Handsfree")
    private let detail = NSTextField(labelWithString: "Listening")
    private let card = NSView()
    private let qrCard = NSView()
    private let qrView = NSImageView()
    private let qrCaption = NSTextField(labelWithString: "Same Wi‑Fi")

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor
        title.font = NSFont.systemFont(ofSize: 28, weight: .semibold)
        title.textColor = .white
        title.isBezeled = false
        title.drawsBackground = false
        detail.font = NSFont.systemFont(ofSize: 20, weight: .regular)
        detail.textColor = NSColor.white.withAlphaComponent(0.88)
        detail.isBezeled = false
        detail.drawsBackground = false
        let stack = NSStackView(views: [title, detail])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 4
        stack.translatesAutoresizingMaskIntoConstraints = false
        card.wantsLayer = true
        card.layer?.backgroundColor = NSColor.black.withAlphaComponent(0.55).cgColor
        card.layer?.cornerRadius = 22
        card.translatesAutoresizingMaskIntoConstraints = false
        card.addSubview(stack)
        addSubview(card)

        qrView.image = qrImage(remoteURL(), side: 92)
        qrView.imageScaling = .scaleNone
        qrView.translatesAutoresizingMaskIntoConstraints = false
        qrCaption.font = NSFont.systemFont(ofSize: 13, weight: .medium)
        qrCaption.textColor = NSColor.white.withAlphaComponent(0.9)
        qrCaption.alignment = .center
        qrCaption.isBezeled = false
        qrCaption.drawsBackground = false
        let qrStack = NSStackView(views: [qrView, qrCaption])
        qrStack.orientation = .vertical
        qrStack.alignment = .centerX
        qrStack.spacing = 6
        qrStack.translatesAutoresizingMaskIntoConstraints = false
        qrCard.wantsLayer = true
        qrCard.layer?.backgroundColor = NSColor.black.withAlphaComponent(0.55).cgColor
        qrCard.layer?.cornerRadius = 18
        qrCard.translatesAutoresizingMaskIntoConstraints = false
        qrCard.addSubview(qrStack)
        addSubview(qrCard)

        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: card.leadingAnchor, constant: 22),
            stack.trailingAnchor.constraint(equalTo: card.trailingAnchor, constant: -22),
            stack.topAnchor.constraint(equalTo: card.topAnchor, constant: 16),
            stack.bottomAnchor.constraint(equalTo: card.bottomAnchor, constant: -16),
            card.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 48),
            card.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -48),
            qrView.widthAnchor.constraint(equalToConstant: 92),
            qrView.heightAnchor.constraint(equalToConstant: 92),
            qrStack.leadingAnchor.constraint(equalTo: qrCard.leadingAnchor, constant: 10),
            qrStack.trailingAnchor.constraint(equalTo: qrCard.trailingAnchor, constant: -10),
            qrStack.topAnchor.constraint(equalTo: qrCard.topAnchor, constant: 10),
            qrStack.bottomAnchor.constraint(equalTo: qrCard.bottomAnchor, constant: -10),
            qrCard.leadingAnchor.constraint(equalTo: card.trailingAnchor, constant: 16),
            qrCard.bottomAnchor.constraint(equalTo: card.bottomAnchor),
        ])
        shadow(title)
        shadow(detail)
        shadow(qrCaption)
    }

    required init?(coder: NSCoder) { nil }

    private func shadow(_ field: NSTextField) {
        field.wantsLayer = true
        field.shadow = NSShadow()
        field.shadow?.shadowBlurRadius = 12
        field.shadow?.shadowOffset = NSSize(width: 0, height: -1)
        field.shadow?.shadowColor = NSColor.black.withAlphaComponent(0.7)
    }

    func apply(live: Bool, muted: Bool, busy: Bool, wallpaper: Bool, watching: String, overlay: Bool) {
        card.isHidden = !overlay
        qrCard.isHidden = !wallpaper
        qrView.image = qrImage(remoteURL(), side: 92)
        if watching.isEmpty == false {
            title.stringValue = watching.capitalized
            detail.stringValue = "On the TV"
            return
        }
        if busy {
            title.stringValue = "Handsfree"
            detail.stringValue = "Working"
            return
        }
        if live && muted {
            title.stringValue = "Handsfree muted"
            detail.stringValue = wallpaper ? "Photo wall · say unmute on the phone" : "Say unmute, or use the phone"
            return
        }
        if live {
            title.stringValue = muted ? "Handsfree muted" : "Handsfree listening"
            detail.stringValue = "Say Handsfree, open Netflix, pause, or wallpaper"
            return
        }
        title.stringValue = wallpaper ? "Photo wall" : "TV"
        detail.stringValue = "Handsfree idle · start it from the phone"
    }
}

final class OverlayWindow: NSWindow {
    init(screen: NSScreen) {
        super.init(contentRect: screen.frame, styleMask: .borderless, backing: .buffered, defer: false)
        setFrame(screen.frame, display: true)
        isOpaque = false
        backgroundColor = .clear
        level = NSWindow.Level(rawValue: NSWindow.Level.screenSaver.rawValue + 1)
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        isReleasedWhenClosed = false
        ignoresMouseEvents = true
        contentView = OverlayView(frame: screen.frame)
        hasShadow = false
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

final class WallWindow: NSWindow {
    init(screen: NSScreen) {
        super.init(contentRect: screen.frame, styleMask: .borderless, backing: .buffered, defer: false)
        setFrame(screen.frame, display: true)
        isOpaque = true
        backgroundColor = .black
        level = .screenSaver
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        isReleasedWhenClosed = false
        ignoresMouseEvents = false
        contentView = WallView(frame: screen.frame)
        hasShadow = false
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

@main
enum WallMain {
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let delegate = WallDelegate()
        app.delegate = delegate
        app.run()
    }
}

final class WallDelegate: NSObject, NSApplicationDelegate {
    private var window: WallWindow?
    private var overlay: OverlayWindow?
    private var timer: Timer?
    private var shown = false
    private var overlayShown = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        place()
        apply()
        timer = Timer.scheduledTimer(withTimeInterval: 0.3, repeats: true) { [weak self] _ in
            self?.apply()
        }
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in
            self?.place()
        }
        let mask: NSEvent.EventTypeMask = [.keyDown, .leftMouseDown, .rightMouseDown, .scrollWheel, .mouseMoved]
        NSEvent.addLocalMonitorForEvents(matching: mask) { event in
            ActivityPing.note()
            return event
        }
        NSEvent.addGlobalMonitorForEvents(matching: mask) { _ in
            ActivityPing.note()
        }
    }

    private func tvScreen() -> NSScreen {
        NSScreen.screens.first { $0.localizedName.localizedCaseInsensitiveContains("samsung") }
            ?? NSScreen.main
            ?? NSScreen.screens[0]
    }

    private func place() {
        let screen = tvScreen()
        if window == nil {
            window = WallWindow(screen: screen)
        } else {
            window?.setFrame(screen.frame, display: true)
        }
        if overlay == nil {
            overlay = OverlayWindow(screen: screen)
        } else {
            overlay?.setFrame(screen.frame, display: true)
        }
    }

    private func state() -> [String: Any] {
        guard let data = try? Data(contentsOf: stateFile),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return [:] }
        return obj
    }

    private func apply() {
        let obj = state()
        let want = obj["visible"] as? Bool ?? false
        if want != shown {
            shown = want
            if want {
                (window?.contentView as? WallView)?.reloadPhotos()
                window?.setFrame(tvScreen().frame, display: true)
                window?.level = .screenSaver
                NSApp.presentationOptions = [.hideDock, .hideMenuBar]
                window?.orderFrontRegardless()
            } else {
                window?.orderOut(nil)
                NSApp.presentationOptions = []
            }
        }
        let watching = obj["watching"] as? String ?? ""
        let live = obj["live"] as? Bool ?? false
        let muted = obj["muted"] as? Bool ?? false
        let busy = obj["busy"] as? Bool ?? false
        let wantOverlay = obj["overlay"] as? Bool ?? false
        let wantChrome = wantOverlay || want
        (overlay?.contentView as? OverlayView)?.apply(
            live: live, muted: muted, busy: busy, wallpaper: want, watching: watching, overlay: wantOverlay
        )
        if wantChrome != overlayShown {
            overlayShown = wantChrome
            if wantChrome {
                overlay?.orderFrontRegardless()
            } else {
                overlay?.orderOut(nil)
            }
        } else if wantChrome {
            overlay?.orderFrontRegardless()
        }
    }
}
