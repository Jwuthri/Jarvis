import JarvisCore
import Observation
import SwiftUI

/// The state of the Keys section: each provider's key status, and what the user is typing. A key is
/// never shown again once saved; the typed text is cleared as soon as it is saved.
@MainActor
@Observable
final class KeysModel {
    private(set) var statuses: [String: ProviderKey.Status] = [:]
    var drafts: [String: String] = [:]
    private(set) var message: String?
    /// A key changed since the brain started: it gets the new key only after a restart.
    private(set) var needsRestart = false

    init() { refresh() }

    func refresh() {
        let environment = ProcessInfo.processInfo.environment
        statuses = Dictionary(uniqueKeysWithValues: ProviderKey.all.map {
            ($0.id, $0.status(saved: KeyStore.isSaved($0.variable), environment: environment))
        })
    }

    func save(_ key: ProviderKey) {
        do {
            let value = try ProviderKey.cleaned(drafts[key.id] ?? "")
            try KeyStore.save(value, for: key.variable)
            drafts[key.id] = nil
            message = "\(key.label) key saved."
            needsRestart = true
        } catch {
            message = "\(key.label): \(error.localizedDescription)"
        }
        refresh()
    }

    func remove(_ key: ProviderKey) {
        do {
            try KeyStore.remove(key.variable)
            message = "\(key.label) key removed."
            needsRestart = true
        } catch {
            message = "\(key.label): \(error.localizedDescription)"
        }
        refresh()
    }

    func restarted() { needsRestart = false }

    func draft(_ id: String) -> Binding<String> {
        Binding(get: { self.drafts[id, default: ""] }, set: { self.drafts[id] = $0 })
    }
}

/// The Keys section: one row per provider, with save, replace and remove. Only what a provider needs
/// has to be set; the brain reports a missing key when it needs one.
struct KeysView: View {
    let keys: KeysModel
    let controller: AppController

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Keys").font(.headline)
            Text("Kept in the macOS Keychain and given to the brain when Jarvis starts it. A saved key is never shown again.")
                .font(.caption).foregroundStyle(.secondary)
            ForEach(ProviderKey.all) { key in
                let status = keys.statuses[key.id] ?? .missing
                HStack {
                    Text(key.label).frame(width: 140, alignment: .leading)
                    Text(status.text).font(.caption)
                        .foregroundStyle(status == .missing ? Color.secondary : Color.green)
                        .frame(width: 130, alignment: .leading)
                    SecureField(key.variable, text: keys.draft(key.id)).onSubmit { keys.save(key) }
                    Button(status == .saved ? "Replace" : "Save") { keys.save(key) }
                        .disabled((keys.drafts[key.id] ?? "").isEmpty)
                    Button("Remove") { keys.remove(key) }.disabled(status != .saved)
                }
            }
            if let message = keys.message { Text(message).font(.caption) }
            if keys.needsRestart {
                HStack {
                    Text("The brain gets the change when it starts again; this ends the conversation.").font(.caption)
                    Button("Restart the brain") {
                        controller.restartBrain()
                        keys.restarted()
                    }
                }
            }
        }
    }
}
