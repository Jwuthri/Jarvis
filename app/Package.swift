// swift-tools-version: 6.0
// The native macOS client of the Jarvis brain. JarvisCore holds every piece of logic that needs no
// hardware (protocol, frame codec, audio accounting, pacing, the UI model) and is unit tested; JarvisUI
// holds the look (tokens, the orb, the capsule, the console, the transcript window), rendered to
// pictures by its tests; the Jarvis executable holds the platform parts (audio engine, screen and camera
// capture, the brain process, the socket, the panels and windows).
import PackageDescription

let package = Package(
    name: "Jarvis",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "Jarvis", targets: ["Jarvis"]),
    ],
    targets: [
        .target(name: "JarvisCore"),
        .target(name: "JarvisUI", dependencies: ["JarvisCore"]),
        .executableTarget(name: "Jarvis", dependencies: ["JarvisCore", "JarvisUI"]),
        .testTarget(name: "JarvisCoreTests", dependencies: ["JarvisCore"]),
        .testTarget(name: "JarvisUITests", dependencies: ["JarvisCore", "JarvisUI"]),
    ]
)
