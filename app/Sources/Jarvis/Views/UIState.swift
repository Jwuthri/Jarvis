import JarvisCore
import Observation
import SwiftUI

/// What the placeholder views remember between redraws: typed text and which question dialog is open.
/// It is an observable object rather than SwiftUI @State, because @State needs a compiler plugin that
/// only ships with Xcode, and the app builds with the Command Line Tools alone.
@MainActor
@Observable
final class UIState {
    var typed = ""
    var answers: [String: String] = [:]
    var askCap = false
    var askUndo = false
    var memoryToDelete: MemoryItem?

    func binding<Value>(_ keyPath: ReferenceWritableKeyPath<UIState, Value>) -> Binding<Value> {
        Binding(get: { self[keyPath: keyPath] }, set: { self[keyPath: keyPath] = $0 })
    }

    func answer(_ id: String) -> Binding<String> {
        Binding(get: { self.answers[id, default: ""] }, set: { self.answers[id] = $0 })
    }
}
