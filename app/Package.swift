// swift-tools-version: 6.0
// The native macOS client of the Jarvis brain. JarvisCore holds every piece of logic that needs no
// hardware (protocol, frame codec, audio accounting, pacing, the UI model) and is unit tested; the Jarvis
// executable holds the platform parts (audio engine, screen and camera capture, the brain process, the
// socket, the windows).
import PackageDescription

let package = Package(
    name: "Jarvis",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "Jarvis", targets: ["Jarvis"]),
    ],
    targets: [
        .target(name: "JarvisCore"),
        .executableTarget(name: "Jarvis", dependencies: ["JarvisCore"]),
        .testTarget(name: "JarvisCoreTests", dependencies: ["JarvisCore"]),
    ]
)
