import SwiftUI
import AppKit
import WebKit
import Foundation

enum BridgeTab: String, CaseIterable, Identifiable {
    case home = "الرئيسية"
    case viewer = "التحكم"
    case audio = "الصوت والشاشة"
    case logs = "السجل"
    var id: String { rawValue }
    var icon: String {
        switch self {
        case .home: return "house.fill"
        case .viewer: return "display"
        case .audio: return "speaker.wave.2.fill"
        case .logs: return "terminal.fill"
        }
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
        guard let url = URL(string: urlString) else { return }
        if wv.url?.absoluteString != url.absoluteString {
            wv.load(URLRequest(url: url))
        }
    }
}

@MainActor
final class BackendController: ObservableObject {
    @Published var isListening: Bool = false
    @Published var isStarting: Bool = false
    @Published var statusLine: String = "الخادم متوقف"
    @Published var pairCode: String = "------"
    @Published var tailscaleURL: String = "http://127.0.0.1:8765"
    @Published var pythonPath: String = "غير معروف"
    @Published var blackHoleInstalled: Bool = false
    @Published var logText: String = ""
    @Published var viewerURL: String = "http://127.0.0.1:8765"

    private var proc: Process?
    private var pollTimer: Timer?
    private var backendDir: String = ""

    init() {
        resolveBackendDir()
        refreshConfigAndBlackHole()
        startHealthPoll()
    }

    private func appendLog(_ s: String) {
        let clean = s.trimmingCharacters(in: .newlines)
        guard !clean.isEmpty else { return }
        logText = (logText + "\n" + clean).suffix(6000).description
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

    func refreshConfigAndBlackHole() {
        let fm = FileManager.default
        blackHoleInstalled = fm.fileExists(atPath: "/Library/Audio/Plug-Ins/HAL/BlackHole2ch.driver")
            || fm.fileExists(atPath: "/Library/Audio/Plug-Ins/HAL/BlackHole16ch.driver")
        let cfgPath = (NSHomeDirectory() as NSString).appendingPathComponent(".config/PCRemote/config.json")
        if let data = fm.contents(atPath: cfgPath),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let pk = obj["pair_key"] as? String, !pk.isEmpty {
                pairCode = pk
            }
            let port = (obj["port"] as? Int) ?? 8765
            if let ip = detectTailscaleIP() {
                tailscaleURL = "http://\(ip):\(port)/?p=\(pairCode)"
            } else {
                tailscaleURL = "http://127.0.0.1:\(port)/?p=\(pairCode)"
            }
        }
    }

    private func detectTailscaleIP() -> String? {
        for bin in ["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale"] {
            guard FileManager.default.isExecutableFile(atPath: bin) else { continue }
            let p = Process()
            p.executableURL = URL(fileURLWithPath: bin)
            p.arguments = ["ip", "-4"]
            let pipe = Pipe()
            p.standardOutput = pipe
            p.standardError = Pipe()
            do {
                try p.run()
                p.waitUntilExit()
                let txt = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
                if let first = txt.split(separator: "\n").first, first.hasPrefix("100.") {
                    return String(first).trimmingCharacters(in: .whitespacesAndNewlines)
                }
            } catch { }
        }
        return nil
    }

    func startHealthPoll() {
        pollTimer?.invalidate()
        pollTimer = Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                await self?.checkPort8765()
            }
        }
        Task { await checkPort8765() }
    }

    func checkPort8765() async {
        guard let url = URL(string: "http://127.0.0.1:8765/api/changelog") else { return }
        var req = URLRequest(url: url, timeoutInterval: 1.2)
        req.httpMethod = "GET"
        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                if !isListening {
                    isListening = true
                    isStarting = false
                    statusLine = "الخادم يعمل فعلياً ويستقبل على المنفذ 8765 ✓"
                    refreshConfigAndBlackHole()
                }
                return
            }
        } catch { }
        isListening = false
        if !isStarting {
            statusLine = "الخادم متوقف (المنفذ 8765 لا يستجيب)"
        }
    }

    func toggleBackend() {
        if isListening || proc != nil { stop() } else { start() }
    }

    func start() {
        guard let py = findPython() else {
            pythonPath = "غير مثبّت"
            statusLine = "لم يتم العثور على Python 3 على هذا الماك"
            appendLog("ERROR: python3 not found in /opt/homebrew/bin or /usr/local/bin")
            return
        }
        pythonPath = py
        resolveBackendDir()
        isStarting = true
        statusLine = "جاري تشغيل خادم BridgeOne..."
        appendLog("Starting: \(py) app.py in \(backendDir)")

        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/caffeinate")
        p.arguments = ["-i", py, "app.py"]
        p.currentDirectoryURL = URL(fileURLWithPath: backendDir)
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"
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
                self?.appendLog("Process exited with code \(pr.terminationStatus)")
            }
        }
        do {
            try p.run()
            self.proc = p
            Task {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                await checkPort8765()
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

    func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    func openAudioMIDISetup() {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        p.arguments = ["-a", "Audio MIDI Setup"]
        try? p.run()
    }

    func openInBrowser() {
        if let u = URL(string: tailscaleURL) { NSWorkspace.shared.open(u) }
    }
}

@main
struct BridgeOneApp: App {
    @StateObject private var backend = BackendController()
    @StateObject private var sck = ScreenCaptureEngine()
    @State private var tab: BridgeTab = .home
    @State private var customURL: String = "http://100.98.89.85:8765"

    private let accent = Color(red: 0.22, green: 0.74, blue: 0.97) // #38bdf8

    var body: some Scene {
        WindowGroup("BridgeOne") {
            ZStack {
                VisualEffectBackdrop(material: .hudWindow, blendingMode: .behindWindow)
                    .ignoresSafeArea()

                HStack(spacing: 0) {
                    // Sidebar (Liquid Glass)
                    VStack(alignment: .leading, spacing: 8) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("BridgeOne")
                                .font(.system(size: 20, weight: .bold, design: .rounded))
                            Text("الإصدار 6.0 · macOS Glass")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }
                        .padding(.bottom, 12)

                        ForEach(BridgeTab.allCases) { item in
                            Button {
                                tab = item
                            } label: {
                                HStack(spacing: 10) {
                                    Image(systemName: item.icon)
                                        .frame(width: 18)
                                    Text(item.rawValue)
                                        .font(.system(size: 13, weight: tab == item ? .semibold : .regular))
                                    Spacer()
                                }
                                .padding(.horizontal, 12)
                                .padding(.vertical, 9)
                                .background(
                                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                                        .fill(tab == item ? accent.opacity(0.22) : Color.clear)
                                )
                                .foregroundStyle(tab == item ? .white : .secondary)
                            }
                            .buttonStyle(.plain)
                        }

                        Spacer()

                        HStack(spacing: 6) {
                            Circle()
                                .fill(backend.isListening ? Color.green : (backend.isStarting ? Color.orange : Color.red))
                                .frame(width: 8, height: 8)
                            Text(backend.isListening ? "متصل · 8765" : (backend.isStarting ? "جاري التشغيل..." : "متوقف"))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    .padding(16)
                    .frame(width: 190)
                    .background(Color.black.opacity(0.18))

                    Divider().opacity(0.2)

                    // Main Content
                    ScrollView {
                        VStack(alignment: .leading, spacing: 14) {
                            switch tab {
                            case .home:
                                homeView
                            case .viewer:
                                viewerView
                            case .audio:
                                audioView
                            case .logs:
                                logsView
                            }
                        }
                        .padding(20)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .frame(minWidth: 780, minHeight: 500)
            .environment(\.layoutDirection, .rightToLeft)
        }
        .windowStyle(.hiddenTitleBar)
    }

    private var homeView: some View {
        VStack(alignment: .leading, spacing: 14) {
            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Label("حالة خادم BridgeOne", systemImage: "server.rack")
                            .font(.headline)
                        Spacer()
                        Circle()
                            .fill(backend.isListening ? Color.green : (backend.isStarting ? Color.orange : Color.red))
                            .frame(width: 10, height: 10)
                    }
                    Text(backend.statusLine)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    HStack(spacing: 10) {
                        Button(backend.isListening ? "إيقاف الخادم" : "تشغيل الخادم") {
                            backend.toggleBackend()
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(backend.isListening ? .red : accent)

                        Button("فتح في المتصفح") { backend.openInBrowser() }
                            .buttonStyle(.bordered)
                        Button("تحديث الحالة") {
                            backend.refreshConfigAndBlackHole()
                            Task { await backend.checkPort8765() }
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }

            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    Label("الاقتران السريع", systemImage: "link")
                        .font(.headline)
                    HStack {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("رمز الاقتران (6 أرقام)")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Text(backend.pairCode)
                                .font(.system(size: 28, weight: .bold, design: .monospaced))
                                .foregroundStyle(accent)
                        }
                        Spacer()
                        Button("نسخ الرمز") { backend.copy(backend.pairCode) }
                            .buttonStyle(.bordered)
                    }
                    Divider().opacity(0.2)
                    HStack {
                        Text(backend.tailscaleURL)
                            .font(.system(.caption, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                        Spacer()
                        Button("نسخ الرابط") { backend.copy(backend.tailscaleURL) }
                            .buttonStyle(.bordered)
                    }
                }
            }
        }
    }

    private var viewerView: some View {
        VStack(alignment: .leading, spacing: 12) {
            GlassCard {
                HStack(spacing: 8) {
                    TextField("رابط الجهاز (PC أو Mac)", text: $customURL)
                        .textFieldStyle(.roundedBorder)
                    Button("فتح") { backend.viewerURL = customURL }
                        .buttonStyle(.borderedProminent)
                        .tint(accent)
                    Button("PC") {
                        customURL = "http://100.98.89.85:8765"
                        backend.viewerURL = customURL
                    }.buttonStyle(.bordered)
                    Button("Mac") {
                        customURL = "http://127.0.0.1:8765"
                        backend.viewerURL = customURL
                    }.buttonStyle(.bordered)
                }
            }
            EmbeddedWebView(urlString: backend.viewerURL)
                .frame(minHeight: 380)
                .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
    }

    private var audioView: some View {
        VStack(alignment: .leading, spacing: 14) {
            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    Label("صوت الماك (BlackHole 2ch)", systemImage: "speaker.wave.3.fill")
                        .font(.headline)
                    Text(backend.blackHoleInstalled ? "BlackHole مثبّت ✓ — تأكد من اختيار Multi-Output Device (48.0 kHz)" : "BlackHole غير مثبّت")
                        .font(.subheadline)
                        .foregroundStyle(backend.blackHoleInstalled ? .green : .orange)
                    Button("فتح Audio MIDI Setup") { backend.openAudioMIDISetup() }
                        .buttonStyle(.bordered)
                }
            }
            GlassCard {
                VStack(alignment: .leading, spacing: 10) {
                    Label("بث ScreenCaptureKit (GPU)", systemImage: "display")
                        .font(.headline)
                    Text(sck.statusText)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    HStack(spacing: 10) {
                        Button(sck.isCapturing ? "إيقاف ScreenCaptureKit" : "تشغيل ScreenCaptureKit") {
                            Task {
                                if sck.isCapturing { await sck.stopCapture() }
                                else { await sck.startCapture(fps: 60, maxWidth: 1920) }
                            }
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(accent)
                        if sck.isCapturing {
                            Text("الإطارات: \(sck.framesCaptured)")
                                .font(.caption.monospacedDigit())
                        }
                    }
                }
            }
        }
    }

    private var logsView: some View {
        GlassCard {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Label("سجل الخادم المباشر", systemImage: "terminal")
                        .font(.headline)
                    Spacer()
                    Button("نسخ") { backend.copy(backend.logText) }.buttonStyle(.bordered)
                    Button("مسح") { backend.logText = "" }.buttonStyle(.bordered)
                }
                Text("Python: \(backend.pythonPath)")
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
                ScrollView {
                    Text(backend.logText.isEmpty ? "لا توجد سجلات بعد — اضغط تشغيل الخادم من الرئيسية." : backend.logText)
                        .font(.system(.caption, design: .monospaced))
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                }
                .frame(minHeight: 280)
                .padding(8)
                .background(Color.black.opacity(0.32))
                .clipShape(RoundedRectangle(cornerRadius: 10))
            }
        }
    }
}
