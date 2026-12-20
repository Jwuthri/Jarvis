import Carbon.HIToolbox
import os

/// A system-wide shortcut for STOP (Control-Option-Command-period) that works while another app is in
/// front. It uses the Carbon hot-key service, which needs no Accessibility permission: the app sees only
/// this one key combination, never other keys.
@MainActor
final class StopHotKey {
    static let description = "⌃⌥⌘."

    private var hotKey: EventHotKeyRef?
    private var handler: EventHandlerRef?
    private let action: @MainActor () -> Void
    private let log = Logger(subsystem: "dev.jarvis.app", category: "hotkey")

    init(action: @escaping @MainActor () -> Void) {
        self.action = action
    }

    func register() {
        guard hotKey == nil else { return }
        var eventType = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let context = Unmanaged.passUnretained(self).toOpaque()
        let installed = InstallEventHandler(GetApplicationEventTarget(), { _, _, context in
            guard let context else { return noErr }
            let hotKey = Unmanaged<StopHotKey>.fromOpaque(context).takeUnretainedValue()
            MainActor.assumeIsolated { hotKey.action() }
            return noErr
        }, 1, &eventType, context, &handler)
        guard installed == noErr else {
            log.error("the STOP shortcut handler could not be installed (\(installed))")
            return
        }
        let id = EventHotKeyID(signature: OSType(0x4A_52_56_53), id: 1)  // "JRVS"
        let modifiers = UInt32(controlKey | optionKey | cmdKey)
        let status = RegisterEventHotKey(UInt32(kVK_ANSI_Period), modifiers, id, GetApplicationEventTarget(), 0, &hotKey)
        if status != noErr {
            log.error("the STOP shortcut \(Self.description, privacy: .public) is taken by another app (\(status))")
        }
    }

    func unregister() {
        if let hotKey { UnregisterEventHotKey(hotKey) }
        if let handler { RemoveEventHandler(handler) }
        hotKey = nil
        handler = nil
    }
}
