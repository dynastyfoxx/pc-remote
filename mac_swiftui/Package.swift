// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "BridgeOneMac",
    platforms: [
        .macOS(.v13)
    ],
    products: [
        .executable(name: "BridgeOne", targets: ["BridgeOne"])
    ],
    targets: [
        .executableTarget(
            name: "BridgeOne",
            path: "Sources/PCRemoteMac",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("WebKit"),
                .linkedFramework("ScreenCaptureKit"),
                .linkedFramework("VideoToolbox"),
                .linkedFramework("CoreMedia"),
                .linkedFramework("AVFoundation")
            ]
        )
    ]
)
