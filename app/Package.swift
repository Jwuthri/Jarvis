// swift-tools-version: 6.0
// The native macOS client of the Jarvis brain. JarvisCore holds every piece of logic that needs no
// hardware (protocol, frame codec, audio accounting, pacing, the UI model) and is unit tested; JarvisUI
// holds the look (tokens, the orb, the capsule, the console, the transcript window), rendered to
// pictures by its tests; the Jarvis executable holds the platform parts (audio engine, screen and camera
// capture, the brain process, the socket, the panels and windows). jarvis-speech is the helper the brain
// runs for speech to text on this Mac; the app bundle carries it in Contents/Helpers.
import PackageDescription

let package = Package(
    name: "Jarvis",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "Jarvis", targets: ["Jarvis"]),
        .executable(name: "jarvis-speech", targets: ["jarvis-speech"]),
    ],
    targets: [
        .target(name: "JarvisCore"),
        .target(name: "JarvisUI", dependencies: ["JarvisCore"]),
        .executableTarget(name: "Jarvis", dependencies: ["JarvisCore", "JarvisUI"]),
        .executableTarget(name: "jarvis-speech", dependencies: ["JarvisCore"]),
        .testTarget(name: "JarvisCoreTests", dependencies: ["JarvisCore"]),
        .testTarget(name: "JarvisUITests", dependencies: ["JarvisCore", "JarvisUI"], exclude: ["Fixtures"]),
    ]
)
