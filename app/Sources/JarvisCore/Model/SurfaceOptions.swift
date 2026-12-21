import Foundation

/// Two options of the capsule and the console, read from the app's defaults when the app starts. Both are
/// off unless set, with `defaults write dev.jarvis.app KEY -bool true` or for one start as a launch
/// argument: `Jarvis.app/Contents/MacOS/Jarvis -JarvisConsoleAtLaunch YES`.
public struct SurfaceOptions: Sendable, Equatable {
    /// Opens the console when the app starts.
    public static let consoleAtLaunchKey = "JarvisConsoleAtLaunch"
    /// Lets the capsule and the console appear in screen captures; by default they ask to be left out.
    public static let panelsInCapturesKey = "JarvisPanelsInCaptures"

    public var consoleAtLaunch: Bool
    public var panelsInCaptures: Bool

    public init(consoleAtLaunch: Bool = false, panelsInCaptures: Bool = false) {
        self.consoleAtLaunch = consoleAtLaunch
        self.panelsInCaptures = panelsInCaptures
    }

    /// Reads both options the way the defaults read a switch, so a launch argument works as well as a
    /// stored value: true, a number other than 0, or the text YES or true turns an option on.
    public static func load(_ defaults: UserDefaults) -> SurfaceOptions {
        SurfaceOptions(
            consoleAtLaunch: defaults.bool(forKey: consoleAtLaunchKey),
            panelsInCaptures: defaults.bool(forKey: panelsInCapturesKey)
        )
    }
}
