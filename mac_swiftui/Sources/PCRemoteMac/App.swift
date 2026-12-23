import SwiftUI
import AppKit

@MainActor
final class BackendController: ObservableObject {
    @Published var isRunning: Bool = false
    @Published var statusLine: String = "الخادم متوقف"
    @Published var localURL: String = "http://127.0.0.1:8765"

    private var proc: Process?

    func toggleBackend() {
        if isRunning { stop() } else { start() }
    }

    func start() {
        guard !isRunning else { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        // Prefer bundled Resources/backend inside PCRemote.app; fallback to dev repo folder
        let fm = FileManager.default
        let bundled = Bundle.main.resourceURL?.appendingPathComponent("backend").path ?? ""
        let cwd = fm.currentDirectoryPath
        let parent = URL(fileURLWithPath: cwd).deletingLastPathComponent().path
        let targetDir: String
        if !bundled.isEmpty && fm.fileExists(atPath: bundled + "/server.py") {
            targetDir = bundled
        } else if fm.fileExists(atPath: parent + "/server.py") {
            targetDir = parent
        } else {
            targetDir = cwd
        }
        p.currentDirectoryURL = URL(fileURLWithPath: targetDir)
        p.arguments = ["caffeinate", "-i", "python3", "app.py"]
        do {
            try p.run()
            self.proc = p
            self.isRunning = true
            self.statusLine = "خادم PC Remote 5.0 يعمل (caffeinate -i)"
        } catch {
            self.statusLine = "تعذر تشغيل الخادم: \(error.localizedDescription)"
        }
    }

    func stop() {
        proc?.terminate()
        proc = nil
        isRunning = false
        statusLine = "تم إيقاف الخادم"
    }

    func openAudioMIDISetup() {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        p.arguments = ["-a", "Audio MIDI Setup"]
        try? p.run()
    }

    func openViewerInBrowser() {
        if let url = URL(string: localURL) {
            NSWorkspace.shared.open(url)
        }
    }
}

@main
struct PCRemoteMacApp: App {
    @StateObject private var backend = BackendController()
    @StateObject private var sck = ScreenCaptureEngine()

    var body: some Scene {
        WindowGroup {
            ZStack {
                VisualEffectBackdrop(material: .hudWindow, blendingMode: .behindWindow)
                    .ignoresSafeArea()

                VStack(alignment: .leading, spacing: 14) {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("PC Remote 5.0")
                                .font(.system(size: 24, weight: .bold, design: .rounded))
                            Text("نسخة الماك الزجاجية (SwiftUI + ScreenCaptureKit)")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Circle()
                            .fill(backend.isRunning ? Color.green : Color.orange)
                            .frame(width: 10, height: 10)
                    }

                    GlassCard {
                        VStack(alignment: .leading, spacing: 10) {
                            Label("حالة الخادم", systemImage: "server.rack")
                                .font(.headline)
                            Text(backend.statusLine)
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                            HStack(spacing: 10) {
                                Button(backend.isRunning ? "إيقاف الخادم" : "تشغيل الخادم") {
                                    backend.toggleBackend()
                                }
                                .buttonStyle(.borderedProminent)
                                Button("فتح المتصفح") {
                                    backend.openViewerInBrowser()
                                }
                                .buttonStyle(.bordered)
                                Button("Audio MIDI Setup") {
                                    backend.openAudioMIDISetup()
                                }
                                .buttonStyle(.bordered)
                            }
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
                                Button(sck.isCapturing ? "إيقاف ScreenCaptureKit" : "اختبار ScreenCaptureKit") {
                                    Task {
                                        if sck.isCapturing {
                                            await sck.stopCapture()
                                        } else {
                                            await sck.startCapture(fps: 60, maxWidth: 1920)
                                        }
                                    }
                                }
                                .buttonStyle(.borderedProminent)
                                if sck.isCapturing {
                                    Text("الإطارات: \(sck.framesCaptured)")
                                        .font(.caption.monospacedDigit())
                                        .foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                }
                .padding(20)
            }
            .frame(minWidth: 500, minHeight: 330)
            .environment(\.layoutDirection, .rightToLeft)
        }
        .windowStyle(.hiddenTitleBar)
    }
}
