import Carbon.HIToolbox
import os

/// Register just two shortcuts with Carbon. No keyboard monitoring or Accessibility permission needed.
/// Dispatch by ID so the Talk shortcut can never intercept STOP, even if just one registration succeeded.
@MainActor
final class StopHotKey {
    static let description = "⌃⌥⌘."

    private var hotKey: EventHotKeyRef?
    private var talkKey: EventHotKeyRef?
    var talkAvailable: Bool { talkKey != nil }
    var stopAvailable: Bool { hotKey != nil }
    private let talk: @MainActor () -> Void
    private var handler: EventHandlerRef?
    private let action: @MainActor () -> Void
    private let log = Logger(subsystem: "dev.jarvis.app", category: "hotkey")

    init(stop: @escaping @MainActor () -> Void, talk: @escaping @MainActor () -> Void) {
        self.action = stop
        self.talk = talk
    }

    func register() {
        guard handler == nil else { return }
        var eventType = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let context = Unmanaged.passUnretained(self).toOpaque()
        let installed = InstallEventHandler(GetApplicationEventTarget(), { _, event, context in
            guard let event, let context else { return OSStatus(eventNotHandledErr) }
            var key = EventHotKeyID()
            guard GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID),
                                    nil, MemoryLayout<EventHotKeyID>.size, nil, &key) == noErr,
                  key.signature == 0x4A_52_56_53, key.id == 1 || key.id == 2 else { return OSStatus(eventNotHandledErr) }
            let stop = key.id == 1
            let hotKey = Unmanaged<StopHotKey>.fromOpaque(context).takeUnretainedValue()
            MainActor.assumeIsolated { if stop { hotKey.action() } else { hotKey.talk() } }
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
        let talkID = EventHotKeyID(signature: id.signature, id: 2)
        let talkStatus = RegisterEventHotKey(UInt32(kVK_ANSI_J), modifiers, talkID, GetApplicationEventTarget(), 0, &talkKey)
        if talkStatus != noErr { log.error("Talk shortcut unavailable (\(talkStatus))") }
    }

    func unregister() {
        if let talkKey { UnregisterEventHotKey(talkKey) }
        talkKey = nil
        if let hotKey { UnregisterEventHotKey(hotKey) }
        if let handler { RemoveEventHandler(handler) }
        hotKey = nil
        handler = nil
    }
}
