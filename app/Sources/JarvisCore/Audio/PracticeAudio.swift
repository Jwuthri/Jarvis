import Foundation

/// A practice session without audio devices, for checking the app on a Mac that has no microphone and no
/// speaker. Off unless set, with `defaults write dev.jarvis.app JarvisPracticeAudio -bool true` or for one
/// start as a launch argument: `Jarvis.app/Contents/MacOS/Jarvis -JarvisPracticeAudio YES`.
///
/// While it is on, a session asks for no microphone and opens no device. The microphone hears silence and
/// one tone that stands for speech: `toneHz` for `toneSeconds`, beginning `toneStart` seconds after each
/// start of the audio, loud enough for an energy voice detector (0.3 of full scale is about 6950 in RMS on
/// 16-bit samples). The timeline here gives the samples; the app keeps it in real time.
public enum PracticeAudio {
    public static let key = "JarvisPracticeAudio"
    public static let toneHz = 440.0
    public static let toneStart = 2.0
    public static let toneSeconds = 3.0
    public static let amplitude: Float = 0.3

    /// Reads the option the way the defaults read a switch, so a launch argument works as well as a
    /// stored value: true, a number other than 0, or the text YES or true turns it on.
    public static func enabled(_ defaults: UserDefaults) -> Bool {
        defaults.bool(forKey: key)
    }

    /// The samples due `elapsed` seconds after the start at `rate`: every sample whose time has come.
    public static func samplesDue(after elapsed: Double, rate: Double) -> Int {
        guard elapsed > 0, rate > 0 else { return 0 }
        return Int((elapsed * rate).rounded(.down))
    }

    /// The microphone's `count` samples from sample `position` on (0 is the start), at `rate`.
    public static func samples(at position: Int, count: Int, rate: Double) -> [Float] {
        precondition(position >= 0 && count >= 0 && rate > 0, "position, count and rate must not be negative, and rate not 0")
        let first = Int((toneStart * rate).rounded())
        let end = first + Int((toneSeconds * rate).rounded())
        let step = 2 * Double.pi * toneHz / rate
        return (position..<position + count).map { n in
            guard n >= first, n < end else { return 0 }
            return amplitude * Float(sin(step * Double(n - first)))
        }
    }
}
