import SwiftUI
import AppKit
import WebKit
import Foundation
import CoreImage
import CoreImage.CIFilterBuiltins

enum BridgeTab: String, CaseIterable, Identifiable {
    case home = "الرئيسية"
    case viewer = "التحكم"
    case devices = "الأجهزة والأمان"
    case settings = "الإعدادات"
    var id: String { rawValue }
    var icon: String {
        switch self {
        case .home: return "house.fill"
        case .viewer: return "display"
        case .devices: return "shield.checkered"
        case .settings: return "gearshape.fill"
        }
    }
}

struct ConnectedClient: Identifiable, Decodable {
    let dev: String
    let ip: String
    let name: String
    let control: Bool
    let since: Double
    var id: String { dev.isEmpty ? ip : dev }
}

struct PairedDevice: Identifiable, Decodable {
    let id: String
    let name: String
    let role: String
    let ip: String
    let last_seen: Double
}

struct PendingPair: Identifiable, Decodable {
    let rid: String
    let ip: String
    let name: String
    let ts: Double
    var id: String { rid }
}

struct UpdateInfo: Decodable {
    let ok: Bool?
    let has_update: Bool?
    let latest: String?
    let url: String?
    let page_url: String?
}

struct DesktopStateResp: Decodable {
    let ok: Bool
    let version: String
    let enabled: Bool
    let port: Int
    let pair_code: String
    let tailscale_ip: String
    let tailscale_url: String
    let lan_ip: String
    let lan_url: String
    let best_url: String
    let mac_addr: String
    let clients: [ConnectedClient]
    let paired: [PairedDevice]
    let pending: [PendingPair]
    let pin_set: Bool
    let autostart: Bool
    let start_hidden: Bool
    let auto_update: Bool
    let stream_preset: String
    let share_dir: String
    let blackhole: Bool
    let ffmpeg: Bool
    let update: UpdateInfo?
}

struct QRCodeView: View {
    let text: String
    private let context = CIContext()
    private let filter = CIFilter.qrCodeGenerator()

    var body: some View {
        if let img = makeQR(text) {
            Image(nsImage: img)
                .interpolation(.none)
                .resizable()
                .scaledToFit()
                .frame(width: 148, height: 148)
                .padding(8)
                .background(Color.white)
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        } else {
            RoundedRectangle(cornerRadius: 12)
                .fill(Color.white.opacity(0.08))
                .frame(width: 148, height: 148)
                .overlay(Text("QR").foregroundStyle(.secondary))
        }
    }

    private func makeQR(_ string: String) -> NSImage? {
        guard !string.isEmpty else { return nil }
        filter.message = Data(string.utf8)
        filter.correctionLevel = "M"
        guard let output = filter.outputImage else { return nil }
        let scaled = output.transformed(by: CGAffineTransform(scaleX: 8, y: 8))
        guard let cg = context.createCGImage(scaled, from: scaled.extent) else { return nil }
        return NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
    }
}

struct EmbeddedWebView: NSViewRepresentable {
    let urlString: String
    func makeNSView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.mediaTypesRequiringUserActionForPlayback = []
        let wv = WKWebView(frame: .zero, configuration: cfg)
        wv.setValue(false, forKey: "drawsBackground")
        return wv
    }
    func updateNSView(_ wv: WKWebView, context: Context) {
        guard !urlString.isEmpty, let url = URL(string: urlString) else { return }
        if wv.url?.absoluteString != url.absoluteString {
            wv.load(URLRequest(url: url))
        }
    }
}

@MainActor
final class BackendController: ObservableObject {
    @Published var isListening: Bool = false
    @Published var isStarting: Bool = false
    @Published var enabled: Bool = true
    @Published var statusLine: String = "جاري الاتصال بالخادم..."
    @Published var version: String = "6.1"
    @Published var pairCode: String = "------"
    @Published var bestURL: String = ""
    @Published var tailscaleIP: String = ""
    @Published var lanIP: String = ""
    @Published var macAddr: String = ""
    @Published var pythonPath: String = "غير معروف"
    @Published var blackHoleInstalled: Bool = false
    @Published var ffmpegInstalled: Bool = false
    @Published var pinSet: Bool = false
    @Published var autostart: Bool = false
    @Published var startHidden: Bool = false
    @Published var autoUpdate: Bool = false
    @Published var streamPreset: String = "balanced"
    @Published var shareDir: String = ""
    @Published var clients: [ConnectedClient] = []
    @Published var paired: [PairedDevice] = []
    @Published var pending: [PendingPair] = []
    @Published var updateAvailable: UpdateInfo? = nil
    @Published var lastPingMs: Int = 0
    @Published var logText: String = ""
    @Published var viewerURL: String = "http://100.98.89.85:8765"
    @Published var toast: String = ""

    private var proc: Process?
    private var pollTimer: Timer?
    private var backendDir: String = ""
    private var didCheckUpdate: Bool = false
    private var failCount: Int = 0

    init() {
        resolveBackendDir()
        blackHoleInstalled = FileManager.default.fileExists(atPath: "/Library/Audio/Plug-Ins/HAL/BlackHole2ch.driver")
            || FileManager.default.fileExists(atPath: "/Library/Audio/Plug-Ins/HAL/BlackHole16ch.driver")
        startHealthPoll()
        Task {
            await fetchState()
            if !isListening && proc == nil {
                start()
            }
        }
    }

    private func showToast(_ msg: String) {
        toast = msg
        Task {
            try? await Task.sleep(nanoseconds: 2_200_000_000)
            if toast == msg { toast = "" }
        }
    }

    private func appendLog(_ s: String) {
        let clean = s.trimmingCharacters(in: .newlines)
        guard !clean.isEmpty else { return }
        logText = String((logText + "\n" + clean).suffix(8000))
    }

    private func findPython() -> String? {
        let candidates = [
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3",
            "/usr/bin/python3"
        ]
        let fm = FileManager.default
        for c in candidates where fm.isExecutableFile(atPath: c) {
            return c
        }
        return nil
    }

    private func resolveBackendDir() {
        let fm = FileManager.default
        let bundled = Bundle.main.resourceURL?.appendingPathComponent("backend").path ?? ""
        let cwd = fm.currentDirectoryPath
        let parent = URL(fileURLWithPath: cwd).deletingLastPathComponent().path
        if !bundled.isEmpty && fm.fileExists(atPath: bundled + "/server.py") {
            backendDir = bundled
        } else if fm.fileExists(atPath: parent + "/server.py") {
            backendDir = parent
        } else {
            backendDir = cwd
        }
    }

    func startHealthPoll() {
        pollTimer?.invalidate()
        pollTimer = Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                await self?.fetchState()
            }
        }
    }

    func fetchState() async {
        guard let url = URL(string: "http://127.0.0.1:8765/api/desktop/state") else { return }
        var req = URLRequest(url: url, timeoutInterval: 1.5)
        req.httpMethod = "GET"
        req.setValue("1", forHTTPHeaderField: "X-Bridge-Local")
        let t0 = Date()
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let ms = Int(Date().timeIntervalSince(t0) * 1000)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                let s = try JSONDecoder().decode(DesktopStateResp.self, from: data)
                failCount = 0
                isListening = true
                isStarting = false
                lastPingMs = max(1, ms)
                version = s.version
                enabled = s.enabled
                pairCode = s.pair_code
                tailscaleIP = s.tailscale_ip
                lanIP = s.lan_ip
                bestURL = s.tailscale_url.isEmpty ? (s.lan_url.isEmpty ? s.best_url : s.lan_url) : s.tailscale_url
                macAddr = s.mac_addr
                clients = s.clients
                paired = s.paired
                pending = s.pending
                pinSet = s.pin_set
                autostart = s.autostart
                startHidden = s.start_hidden
                autoUpdate = s.auto_update
                streamPreset = s.stream_preset
                shareDir = s.share_dir
                blackHoleInstalled = s.blackhole
                ffmpegInstalled = s.ffmpeg
                if let u = s.update, (u.has_update ?? false) {
                    updateAvailable = u
                }
                statusLine = s.enabled ? "يعمل · المنفذ 8765" : "متوقف مؤقتاً (Kill Switch)"
                if !didCheckUpdate {
                    didCheckUpdate = true
                    Task { await sendAction(["action": "check_update"]) }
                }
                return
            }
        } catch {
            // Smart reconnect backoff: only flip offline after 2 consecutive failures
        }
        failCount += 1
        if failCount >= 2 {
            isListening = false
            if !isStarting {
                statusLine = "الخادم متوقف"
            }
        }
    }

    @discardableResult
    func sendAction(_ payload: [String: Any]) async -> [String: Any]? {
        guard let url = URL(string: "http://127.0.0.1:8765/api/desktop/action") else { return nil }
        var req = URLRequest(url: url, timeoutInterval: 4.0)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("1", forHTTPHeaderField: "X-Bridge-Local")
        req.httpBody = try? JSONSerialization.data(withJSONObject: payload)
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
                if let u = obj?["update"] as? [String: Any], (u["has_update"] as? Bool) == true {
                    updateAvailable = UpdateInfo(
                        ok: true,
                        has_update: true,
                        latest: u["latest"] as? String,
                        url: u["url"] as? String,
                        page_url: u["page_url"] as? String
                    )
                }
                Task { await fetchState() }
                return obj
            }
        } catch { }
        return nil
    }

    func toggleBackend() {
        if isListening || proc != nil { stop() } else { start() }
    }

    func start() {
        guard let py = findPython() else {
            pythonPath = "غير مثبّت"
            statusLine = "لم يتم العثور على Python 3"
            appendLog("ERROR: python3 not found")
            return
        }
        pythonPath = py
        resolveBackendDir()
        isStarting = true
        statusLine = "جاري تشغيل خادم BridgeOne..."
        appendLog("Starting headless: \(py) app.py --headless in \(backendDir)")

        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/caffeinate")
        p.arguments = ["-i", py, "app.py", "--headless"]
        p.currentDirectoryURL = URL(fileURLWithPath: backendDir)
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"
        env["BRIDGEONE_HEADLESS"] = "1"
        p.environment = env

        let outPipe = Pipe()
        let errPipe = Pipe()
        p.standardOutput = outPipe
        p.standardError = errPipe
        outPipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            if !d.isEmpty, let s = String(data: d, encoding: .utf8) {
                Task { @MainActor in self?.appendLog(s) }
            }
        }
        errPipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            if !d.isEmpty, let s = String(data: d, encoding: .utf8) {
                Task { @MainActor in self?.appendLog("[ERR] " + s) }
            }
        }
        p.terminationHandler = { [weak self] pr in
            Task { @MainActor in
                self?.isStarting = false
                self?.isListening = false
                self?.proc = nil
                self?.appendLog("Backend exited with code \(pr.terminationStatus)")
            }
        }
        do {
            try p.run()
            self.proc = p
            Task {
                try? await Task.sleep(nanoseconds: 1_200_000_000)
                await fetchState()
            }
        } catch {
            isStarting = false
            statusLine = "تعذر تشغيل الخادم: \(error.localizedDescription)"
            appendLog("LAUNCH ERROR: \(error.localizedDescription)")
        }
    }

    func stop() {
        proc?.terminate()
        proc = nil
        isListening = false
        isStarting = false
        statusLine = "تم إيقاف الخادم"
        appendLog("Stopped by user.")
    }

    func copy(_ text: String, label: String = "تم النسخ") {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        showToast(label)
    }

    func shareFiles() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        if panel.runModal() == .OK {
            let destDir = shareDir.isEmpty ? (NSHomeDirectory() + "/PCRemote") : shareDir
            try? FileManager.default.createDirectory(atPath: destDir, withIntermediateDirectories: true)
            var count = 0
            for url in panel.urls {
                let dst = URL(fileURLWithPath: destDir).appendingPathComponent(url.lastPathComponent)
                try? FileManager.default.removeItem(at: dst)
                if (try? FileManager.default.copyItem(at: url, to: dst)) != nil {
                    count += 1
                }
            }
            showToast("تمت مشاركة \(count) ملف")
        }
    }

    func openShareFolder() {
        let dest = shareDir.isEmpty ? (NSHomeDirectory() + "/PCRemote") : shareDir
        try? FileManager.default.createDirectory(atPath: dest, withIntermediateDirectories: true)
        NSWorkspace.shared.open(URL(fileURLWithPath: dest))
    }

    func openAudioMIDISetup() {
        NSWorkspace.shared.open(URL(fileURLWithPath: "/System/Applications/Utilities/Audio MIDI Setup.app"))
    }

    func openInBrowser(_ urlStr: String? = nil) {
        let s = (urlStr ?? bestURL)
        if !s.isEmpty, let u = URL(string: s) { NSWorkspace.shared.open(u) }
    }
}

@main
struct BridgeOneApp: App {
    @StateObject private var backend = BackendController()
    @StateObject private var sck = ScreenCaptureEngine()
    @State private var tab: BridgeTab = .home
    @State private var customURL: String = "http://100.98.89.85:8765"
    @State private var sendURLText: String = ""
    @State private var pinInput: String = ""
    @State private var showAdvanced: Bool = false

    private let accent = Color(red: 0.22, green: 0.74, blue: 0.97) // #38bdf8

    var body: some Scene {
        WindowGroup("BridgeOne") {
            ZStack {
                VisualEffectBackdrop(material: .hudWindow, blendingMode: .behindWindow)
                    .ignoresSafeArea()

                HStack(spacing: 0) {
                    sidebar
                    Divider().opacity(0.2)

                    VStack(spacing: 0) {
                        if let u = backend.updateAvailable, (u.has_update ?? false) {
                            updateBanner(u)
                        }
                        if !backend.toast.isEmpty {
                            Text(backend.toast)
                                .font(.caption.weight(.semibold))
                                .padding(.horizontal, 14)
                                .padding(.vertical, 6)
                                .background(accent.opacity(0.22))
                                .clipShape(Capsule())
                                .padding(.top, 8)
                        }

                        ZStack {
                            // Persistent WKWebView stays alive — instant tab switches!
                            viewerView
                                .padding(18)
                                .opacity(tab == .viewer ? 1 : 0)
                                .allowsHitTesting(tab == .viewer)

                            ScrollView {
                                VStack(alignment: .leading, spacing: 14) {
                                    switch tab {
                                    case .home: homeView
                                    case .viewer: EmptyView()
                                    case .devices: devicesView
                                    case .settings: settingsView
                                    }
                                }
                                .padding(20)
                            }
                            .opacity(tab == .viewer ? 0 : 1)
                            .allowsHitTesting(tab != .viewer)
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                }
            }
            .frame(minWidth: 860, minHeight: 580)
            .environment(\.layoutDirection, .rightToLeft)
        }
        .windowStyle(.hiddenTitleBar)

        MenuBarExtra {
            Text(backend.isListening ? (backend.enabled ? "BridgeOne يعمل ✓" : "متوقف مؤقتاً") : "BridgeOne متوقف")
            Divider()
            Button("نسخ رمز الاقتران (\(backend.pairCode))") { backend.copy(backend.pairCode, label: "تم نسخ الرمز") }
            Button("فتح الرابط في المتصفح") { backend.openInBrowser() }
            Button("مشاركة ملف سريع") { backend.shareFiles() }
            Divider()
            Button("⏯ تشغيل / إيقاف الميديا") { Task { await backend.sendAction(["action": "media", "key": "playpause"]) } }
            Button("⏭ التالي") { Task { await backend.sendAction(["action": "media", "key": "next"]) } }
            Button("⏮ السابق") { Task { await backend.sendAction(["action": "media", "key": "prev"]) } }
            Divider()
            Button("إيقاف التحكم فوراً (Kill Switch)") {
                Task { await backend.sendAction(["action": "kill_switch"]) }
            }
            Divider()
            Button("إنهاء BridgeOne") {
                backend.stop()
                NSApplication.shared.terminate(nil)
            }
        } label: {
            Image(systemName: backend.isListening ? (backend.enabled ? "link.circle.fill" : "pause.circle.fill") : "link.circle")
        }
    }

    private func updateBanner(_ u: UpdateInfo) -> some View {
        HStack {
            Image(systemName: "arrow.down.circle.fill").foregroundStyle(accent)
            Text("متوفر إصدار جديد: BridgeOne \(u.latest ?? "")")
                .font(.subheadline.weight(.semibold))
            Spacer()
            Button("تحديث الآن") {
                backend.openInBrowser(u.page_url ?? u.url ?? "https://github.com/dynastyfoxx/pc-remote/releases/latest")
            }
            .buttonStyle(.borderedProminent)
            .tint(accent)
            Button("إخفاء") { backend.updateAvailable = nil }
                .buttonStyle(.bordered)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
        .background(accent.opacity(0.14))
    }

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: 6) {
            VStack(alignment: .leading, spacing: 2) {
                Text("BridgeOne")
                    .font(.system(size: 20, weight: .bold, design: .rounded))
                Text("الإصدار \(backend.version) · Liquid Glass")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            .padding(.bottom, 12)

            ForEach(BridgeTab.allCases) { item in
                Button {
                    tab = item
                } label: {
                    HStack(spacing: 10) {
                        Image(systemName: item.icon).frame(width: 18)
                        Text(item.rawValue)
                            .font(.system(size: 13, weight: tab == item ? .semibold : .regular))
                        Spacer()
                        if item == .home && !backend.pending.isEmpty {
                            Text("\(backend.pending.count)")
                                .font(.caption2.bold())
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(Color.orange)
                                .foregroundStyle(.white)
                                .clipShape(Capsule())
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle()) // Fixes missed clicks on empty space!
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(tab == item ? accent.opacity(0.24) : Color.clear)
                    )
                    .foregroundStyle(tab == item ? .white : .secondary)
                }
                .buttonStyle(.plain)
            }

            Spacer()

            if backend.isListening {
                HStack(spacing: 6) {
                    Text("\(backend.lastPingMs)ms")
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.secondary)
                    Spacer()
                    Circle()
                        .fill(backend.enabled ? Color.green : Color.orange)
                        .frame(width: 8, height: 8)
                    Text(backend.enabled ? "متصل" : "موقوف")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            } else {
                HStack(spacing: 6) {
                    Circle().fill(Color.red).frame(width: 8, height: 8)
                    Text("متوقف").font(.caption).foregroundStyle(.secondary)
                }
            }
        }
        .padding(16)
        .frame(width: 205)
        .background(Color.black.opacity(0.18))
    }

    private var homeView: some View {
        VStack(alignment: .leading, spacing: 14) {
            // Pending Pairing Approvals
            ForEach(backend.pending) { req in
                GlassCard(accent: .orange) {
                    HStack {
                        VStack(alignment: .leading, spacing: 3) {
                            Text("طلب اقتران جديد: \(req.name)").font(.headline)
                            Text(req.ip).font(.caption.monospaced()).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button("كامل") { Task { await backend.sendAction(["action": "approve", "rid": req.rid, "role": "full"]) } }
                            .buttonStyle(.borderedProminent).tint(.green)
                        Button("محدود") { Task { await backend.sendAction(["action": "approve", "rid": req.rid, "role": "limited"]) } }
                            .buttonStyle(.bordered)
                        Button("رفض") { Task { await backend.sendAction(["action": "deny", "rid": req.rid]) } }
                            .buttonStyle(.bordered).tint(.red)
                    }
                }
            }

            // Status & Quick Controls
            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Label("حالة الخادم", systemImage: "server.rack").font(.headline)
                        Spacer()
                        Button(backend.enabled ? "إيقاف طوارئ (Kill)" : "استئناف التحكم") {
                            Task {
                                if backend.enabled {
                                    await backend.sendAction(["action": "kill_switch"])
                                } else {
                                    await backend.sendAction(["action": "toggle_enabled", "on": true])
                                }
                            }
                        }
                        .buttonStyle(.bordered)
                        .tint(backend.enabled ? .red : .green)
                    }
                    Text(backend.statusLine).font(.subheadline).foregroundStyle(.secondary)
                    HStack(spacing: 10) {
                        Button(backend.isListening ? "إيقاف الخادم" : "تشغيل الخادم") { backend.toggleBackend() }
                            .buttonStyle(.borderedProminent)
                            .tint(backend.isListening ? .red : accent)
                        Button("فتح في المتصفح") { backend.openInBrowser() }.buttonStyle(.bordered)
                        Button("تحديث") { Task { await backend.fetchState() } }.buttonStyle(.bordered)
                        Button("مشاركة ملف") { backend.shareFiles() }.buttonStyle(.bordered)
                    }
                }
            }

            // QR Code & Real Tailscale URL
            GlassCard {
                HStack(alignment: .top, spacing: 16) {
                    VStack(alignment: .leading, spacing: 10) {
                        Label("الاقتران السريع", systemImage: "qrcode").font(.headline)
                        HStack(spacing: 10) {
                            Text("رمز الاقتران").font(.caption).foregroundStyle(.secondary)
                            Text(backend.pairCode)
                                .font(.system(size: 26, weight: .bold, design: .monospaced))
                                .foregroundStyle(accent)
                            Button("نسخ") { backend.copy(backend.pairCode, label: "تم نسخ الرمز") }.buttonStyle(.bordered)
                            Button("تغيير") { Task { await backend.sendAction(["action": "rotate_pair"]) } }.buttonStyle(.bordered)
                        }
                        if !backend.tailscaleIP.isEmpty {
                            Label("Tailscale متصل (\(backend.tailscaleIP))", systemImage: "checkmark.seal.fill")
                                .font(.caption).foregroundStyle(.green)
                        } else if !backend.lanIP.isEmpty {
                            Label("الشبكة المحلية (\(backend.lanIP))", systemImage: "wifi")
                                .font(.caption).foregroundStyle(.orange)
                        }
                        HStack {
                            Text(backend.bestURL.isEmpty ? "—" : backend.bestURL)
                                .font(.system(.caption, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                            Spacer()
                            Button("نسخ الرابط") { backend.copy(backend.bestURL, label: "تم نسخ الرابط") }
                                .buttonStyle(.bordered)
                        }
                    }
                    Spacer()
                    QRCodeView(text: backend.bestURL)
                }
            }

            // Connected Devices & Quick Tools
            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    Label("المتصلون الآن (\(backend.clients.count))", systemImage: "antenna.radiowaves.left.and.right")
                        .font(.headline)
                    if backend.clients.isEmpty {
                        Text("لا يوجد جهاز متصل حالياً").font(.subheadline).foregroundStyle(.secondary)
                    } else {
                        ForEach(backend.clients) { c in
                            HStack {
                                Circle().fill(c.control ? Color.green : accent).frame(width: 8, height: 8)
                                Text(c.name).font(.subheadline.weight(.medium))
                                Text("(\(c.ip))").font(.caption.monospaced()).foregroundStyle(.secondary)
                                Spacer()
                                Text(c.control ? "يتحكم" : "يشاهد").font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                    Divider().opacity(0.2)
                    HStack(spacing: 8) {
                        Text("ريموت ميديا:").font(.caption).foregroundStyle(.secondary)
                        Button("⏮") { Task { await backend.sendAction(["action": "media", "key": "prev"]) } }.buttonStyle(.bordered)
                        Button("⏯") { Task { await backend.sendAction(["action": "media", "key": "playpause"]) } }.buttonStyle(.bordered)
                        Button("⏭") { Task { await backend.sendAction(["action": "media", "key": "next"]) } }.buttonStyle(.bordered)
                        Spacer()
                        Button("جلب الحافظة") {
                            Task {
                                if let r = await backend.sendAction(["action": "clip_get"]), let t = r["text"] as? String {
                                    backend.copy(t, label: "تم نسخ الحافظة")
                                }
                            }
                        }.buttonStyle(.bordered)
                    }
                    HStack(spacing: 8) {
                        TextField("أرسل رابطاً لفتحه هنا (https://...)", text: $sendURLText)
                            .textFieldStyle(.roundedBorder)
                        Button("فتح") {
                            let u = sendURLText
                            sendURLText = ""
                            Task { await backend.sendAction(["action": "open_url", "url": u]) }
                        }.buttonStyle(.borderedProminent).tint(accent)
                    }
                }
            }

            // Setup Checklist
            GlassCard {
                VStack(alignment: .leading, spacing: 6) {
                    Label("فحص الجاهزية", systemImage: "checklist").font(.headline)
                    HStack(spacing: 16) {
                        checkPill("Tailscale", ok: !backend.tailscaleIP.isEmpty)
                        checkPill("BlackHole 2ch", ok: backend.blackHoleInstalled)
                        checkPill("FFmpeg", ok: backend.ffmpegInstalled)
                        checkPill("المنفذ 8765", ok: backend.isListening)
                    }
                }
            }
        }
    }

    private func checkPill(_ title: String, ok: Bool) -> some View {
        HStack(spacing: 5) {
            Image(systemName: ok ? "checkmark.circle.fill" : "exclamationmark.circle")
                .foregroundStyle(ok ? .green : .orange)
            Text(title).font(.caption)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .background(Color.white.opacity(0.06))
        .clipShape(Capsule())
    }

    private var viewerView: some View {
        VStack(alignment: .leading, spacing: 10) {
            GlassCard {
                VStack(spacing: 8) {
                    HStack(spacing: 8) {
                        Button("PC (100.98.89.85)") {
                            customURL = "http://100.98.89.85:8765"
                            backend.viewerURL = customURL
                        }.buttonStyle(.bordered)
                        Button("Mac (محلي)") {
                            customURL = "http://127.0.0.1:8765"
                            backend.viewerURL = customURL
                        }.buttonStyle(.bordered)
                        TextField("رابط الجهاز", text: $customURL).textFieldStyle(.roundedBorder)
                        Button("فتح") { backend.viewerURL = customURL }
                            .buttonStyle(.borderedProminent).tint(accent)
                    }
                    HStack(spacing: 8) {
                        Text("وضع البث:").font(.caption).foregroundStyle(.secondary)
                        presetBtn("سرعة 60fps", key: "fast")
                        presetBtn("متوازن", key: "balanced")
                        presetBtn("دقة عالية", key: "sharp")
                        Spacer()
                        Text("Ping: \(backend.lastPingMs)ms").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    }
                }
            }
            EmbeddedWebView(urlString: backend.viewerURL)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
    }

    private func presetBtn(_ title: String, key: String) -> some View {
        Button(title) {
            Task { await backend.sendAction(["action": "set_stream_preset", "preset": key]) }
        }
        .buttonStyle(.bordered)
        .tint(backend.streamPreset == key ? accent : nil)
    }

    private var devicesView: some View {
        VStack(alignment: .leading, spacing: 14) {
            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Label("الأجهزة المقترنة (\(backend.paired.count))", systemImage: "laptopcomputer.and.iphone")
                            .font(.headline)
                        Spacer()
                        if !backend.paired.isEmpty {
                            Button("إلغاء الكل") {
                                Task { await backend.sendAction(["action": "revoke_all"]) }
                            }.buttonStyle(.bordered).tint(.red)
                        }
                    }
                    if backend.paired.isEmpty {
                        Text("لا توجد أجهزة مقترنة بعد").font(.subheadline).foregroundStyle(.secondary)
                    } else {
                        ForEach(backend.paired) { d in
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(d.name).font(.subheadline.weight(.medium))
                                    Text(d.ip).font(.caption.monospaced()).foregroundStyle(.secondary)
                                }
                                Spacer()
                                Button(d.role == "full" ? "كامل ← محدود" : "محدود ← كامل") {
                                    let next = d.role == "full" ? "limited" : "full"
                                    Task { await backend.sendAction(["action": "set_role", "dev_id": d.id, "role": next]) }
                                }.buttonStyle(.bordered)
                                Button("حذف") {
                                    Task { await backend.sendAction(["action": "revoke", "dev_id": d.id]) }
                                }.buttonStyle(.bordered).tint(.red)
                            }
                        }
                    }
                }
            }

            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    Label("رمز PIN للعمليات الخطرة", systemImage: "lock.fill").font(.headline)
                    Text(backend.pinSet ? "PIN مفعّل حالياً ✓" : "غير مفعّل (موصى بتفعيله لحماية الإطفاء وحذف الملفات)")
                        .font(.caption).foregroundStyle(backend.pinSet ? .green : .secondary)
                    HStack {
                        SecureField("أدخل PIN جديد (4-8 أرقام)", text: $pinInput).textFieldStyle(.roundedBorder)
                        Button("حفظ PIN") {
                            let val = pinInput
                            pinInput = ""
                            Task { await backend.sendAction(["action": "set_pin", "pin": val]) }
                        }.buttonStyle(.borderedProminent).tint(accent)
                    }
                }
            }

            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    Label("الملفات والمشاركة السريعة", systemImage: "folder.fill").font(.headline)
                    HStack(spacing: 10) {
                        Button("مشاركة ملفات الآن") { backend.shareFiles() }
                            .buttonStyle(.borderedProminent).tint(accent)
                        Button("فتح مجلد المشاركة") { backend.openShareFolder() }
                            .buttonStyle(.bordered)
                    }
                }
            }
        }
    }

    private var settingsView: some View {
        VStack(alignment: .leading, spacing: 14) {
            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    Label("التشغيل والتحديثات", systemImage: "power").font(.headline)
                    Toggle("تشغيل BridgeOne تلقائياً مع بدء الماك", isOn: Binding(
                        get: { backend.autostart },
                        set: { val in Task { await backend.sendAction(["action": "set_autostart", "on": val]) } }
                    ))
                    Toggle("البدء مصغّراً في شريط القوائم", isOn: Binding(
                        get: { backend.startHidden },
                        set: { val in Task { await backend.sendAction(["action": "set_start_hidden", "on": val]) } }
                    ))
                    Toggle("فحص وتنبيه التحديثات تلقائياً عند التشغيل", isOn: Binding(
                        get: { backend.autoUpdate },
                        set: { val in Task { await backend.sendAction(["action": "set_auto_update", "on": val]) } }
                    ))
                    Button("فحص التحديثات الآن") {
                        Task { await backend.sendAction(["action": "check_update"]) }
                    }.buttonStyle(.bordered)
                }
            }

            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    Label("الصوت (BlackHole 2ch)", systemImage: "speaker.wave.3.fill").font(.headline)
                    Text(backend.blackHoleInstalled ? "BlackHole مثبّت ✓ — تأكد من Multi-Output Device (48.0 kHz)" : "BlackHole غير مثبّت")
                        .font(.subheadline).foregroundStyle(backend.blackHoleInstalled ? .green : .orange)
                    Button("فتح Audio MIDI Setup") { backend.openAudioMIDISetup() }.buttonStyle(.bordered)
                }
            }

            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    Label("مؤقّت السكون", systemImage: "moon.zzz.fill").font(.headline)
                    HStack(spacing: 8) {
                        Button("30 دقيقة") { Task { await backend.sendAction(["action": "sleep_timer", "minutes": 30]) } }.buttonStyle(.bordered)
                        Button("ساعة") { Task { await backend.sendAction(["action": "sleep_timer", "minutes": 60]) } }.buttonStyle(.bordered)
                        Button("إلغاء المؤقّت") { Task { await backend.sendAction(["action": "sleep_timer", "minutes": 0]) } }.buttonStyle(.bordered)
                    }
                }
            }

            GlassCard {
                DisclosureGroup("خيارات متقدمة (السجل و ScreenCaptureKit)", isExpanded: $showAdvanced) {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("ScreenCaptureKit: \(sck.statusText)").font(.caption).foregroundStyle(.secondary)
                        Button(sck.isCapturing ? "إيقاف اختبار ScreenCaptureKit" : "تشغيل اختبار ScreenCaptureKit") {
                            Task {
                                if sck.isCapturing { await sck.stopCapture() }
                                else { await sck.startCapture(fps: 60, maxWidth: 1920) }
                            }
                        }.buttonStyle(.bordered)
                        Divider().opacity(0.2)
                        HStack {
                            Text("سجل الخادم").font(.caption.weight(.semibold))
                            Spacer()
                            Button("نسخ") { backend.copy(backend.logText, label: "تم نسخ السجل") }.buttonStyle(.bordered)
                            Button("مسح") { backend.logText = "" }.buttonStyle(.bordered)
                        }
                        ScrollView {
                            Text(backend.logText.isEmpty ? "لا توجد سجلات بعد." : backend.logText)
                                .font(.system(.caption2, design: .monospaced))
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .textSelection(.enabled)
                        }
                        .frame(minHeight: 160)
                        .padding(8)
                        .background(Color.black.opacity(0.3))
                        .clipShape(RoundedRectangle(cornerRadius: 8))
                    }
                    .padding(.top, 8)
                }
            }
        }
    }
}
