import Foundation
import JarvisCore
import Testing
@testable import JarvisUI

@Suite @MainActor struct CapsuleClosedTests {
    @Test func aClosedBarStaysClosedExceptForAQuestion() {
        let before = UserDefaults.standard.object(forKey: UIState.capsuleClosedKey)
        defer { UserDefaults.standard.set(before, forKey: UIState.capsuleClosedKey) }
        let ui = UIState()
        ui.capsuleClosed = false
        #expect(ui.showsCapsule(.listening))
        ui.capsuleClosed = true
        #expect(!ui.showsCapsule(.listening))
        #expect(!ui.showsCapsule(.paused("Not listening.", action: .start)))
        #expect(ui.showsCapsule(.paused("Jarvis has a question.", action: .answer)))
        // The next start of the app reads the same choice.
        #expect(UIState().capsuleClosed)
        ui.capsuleClosed = false
        #expect(!UIState().capsuleClosed)
    }
}
