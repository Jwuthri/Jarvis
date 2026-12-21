import JarvisCore
import JarvisUI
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

    /// The keys as the agreement shows them.
    var rows: [KeyRow] {
        ProviderKey.all.map { key in
            let status = statuses[key.id] ?? .missing
            return KeyRow(label: key.label, status: status == .missing ? "Not added yet" : status.text, ready: status != .missing)
        }
    }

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
        VStack(alignment: .leading, spacing: 12) {
            Text("Keys").sectionLabel()
            Text("Kept in your Keychain and given to my brain when it starts. A saved key is never shown again.")
                .font(Typeface.body).foregroundStyle(Palette.secondary)
            VStack(spacing: 10) {
                ForEach(ProviderKey.all) { key in
                    let status = keys.statuses[key.id] ?? .missing
                    HStack(spacing: 10) {
                        Text(key.label).font(Typeface.bodyStrong).frame(width: 130, alignment: .leading)
                        HStack(spacing: 6) {
                            Circle().fill(status == .missing ? Palette.slotMark : Palette.done).frame(width: 7, height: 7)
                            Text(status.text).font(Typeface.small).foregroundStyle(status == .missing ? Palette.secondary : Palette.done)
                        }
                        .frame(width: 130, alignment: .leading)
                        SecureField(key.variable, text: keys.draft(key.id)).textFieldStyle(.plain).font(Typeface.body)
                            .padding(.horizontal, 12).frame(height: 32)
                            .background(Palette.inset, in: RoundedRectangle(cornerRadius: Radius.button, style: .continuous))
                            .onSubmit { keys.save(key) }
                        Button(status == .saved ? "Replace" : "Save") { keys.save(key) }
                            .buttonStyle(JarvisButtonStyle(.secondary, height: 32)).disabled((keys.drafts[key.id] ?? "").isEmpty)
                        Button("Remove") { keys.remove(key) }
                            .buttonStyle(JarvisButtonStyle(.quiet, height: 32)).disabled(status != .saved)
                    }
                }
            }
            .padding(14)
            .card(radius: Radius.insetCard)
            if let message = keys.message { Text(message).font(Typeface.small).foregroundStyle(Palette.secondary) }
            if keys.needsRestart {
                HStack(spacing: 10) {
                    Text("My brain gets the change when it starts again; this ends the conversation.").font(Typeface.small).foregroundStyle(Palette.secondary)
                    Button("Restart my brain") {
                        controller.restartBrain()
                        keys.restarted()
                    }
                    .buttonStyle(JarvisButtonStyle(.secondary, height: 28))
                }
            }
        }
    }
}
