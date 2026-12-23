import Foundation
import ScreenCaptureKit
import CoreMedia

/// Native macOS ScreenCaptureKit GPU frame capture engine (macOS 12.3+).
@MainActor
final class ScreenCaptureEngine: NSObject, ObservableObject, SCStreamOutput {
    @Published var isCapturing: Bool = false
    @Published var statusText: String = "جاهز لالتقاط الشاشة عبر ScreenCaptureKit"
    @Published var framesCaptured: Int = 0

    private var stream: SCStream?

    func startCapture(fps: Int = 60, maxWidth: Int = 1920) async {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            guard let display = content.displays.first else {
                statusText = "لم يتم العثور على شاشة نشطة"
                return
            }
            let filter = SCContentFilter(display: display, excludingWindows: [])
            let cfg = SCStreamConfiguration()
            let scale = min(1.0, Double(maxWidth) / Double(max(display.width, 1)))
            cfg.width = Int(Double(display.width) * scale)
            cfg.height = Int(Double(display.height) * scale)
            cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(max(15, min(fps, 120))))
            cfg.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
            cfg.showsCursor = true
            cfg.queueDepth = 2

            let sc = SCStream(filter: filter, configuration: cfg, delegate: nil)
            try sc.addStreamOutput(self, type: .screen, sampleHandlerQueue: DispatchQueue(label: "pcr.sck.video"))
            try await sc.startCapture()
            self.stream = sc
            self.isCapturing = true
            self.framesCaptured = 0
            self.statusText = "يعمل عبر ScreenCaptureKit (\(cfg.width)x\(cfg.height) @ \(fps) FPS)"
        } catch {
            self.isCapturing = false
            self.statusText = "تعذر تشغيل ScreenCaptureKit: \(error.localizedDescription)"
        }
    }

    func stopCapture() async {
        guard let sc = stream else { return }
        try? await sc.stopCapture()
        self.stream = nil
        self.isCapturing = false
        self.statusText = "تم إيقاف التقاط ScreenCaptureKit"
    }

    nonisolated func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sampleBuffer.isValid else { return }
        Task { @MainActor in
            self.framesCaptured += 1
        }
    }
}
