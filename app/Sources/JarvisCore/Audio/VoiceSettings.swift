import Foundation

/// The app's own audio settings, read from its defaults.
public enum VoiceSettings {
    /// Automatic gain control of Apple's voice processing: off unless this default is true
    /// (`defaults write dev.jarvis.app JarvisVoiceAGC -bool true`).
    public static let agcKey = "JarvisVoiceAGC"

    public static func agcEnabled(defaults: [String: Any]) -> Bool { defaults[agcKey] as? Bool ?? false }
}
