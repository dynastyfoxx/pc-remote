// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "PCRemoteMac",
    platforms: [
        .macOS(.v13)
    ],
    products: [
        .executable(name: "PCRemoteMac", targets: ["PCRemoteMac"])
    ],
    targets: [
        .executableTarget(
            name: "PCRemoteMac",
            path: "Sources/PCRemoteMac",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("ScreenCaptureKit"),
                .linkedFramework("VideoToolbox"),
                .linkedFramework("CoreMedia"),
                .linkedFramework("AVFoundation")
            ]
        )
    ]
)
