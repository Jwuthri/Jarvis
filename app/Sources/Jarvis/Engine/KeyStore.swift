import Foundation
import JarvisCore
import Security

/// Provider keys in the macOS Keychain, one generic-password item per key (service `dev.jarvis.app.keys`,
/// account = the environment variable name), readable only while the Mac is unlocked and never synced.
/// Values are read only to start the brain; the presence check reads attributes, never the secret.
enum KeyStore {
    static let service = "\(BrainSettings.defaultsDomain).keys"

    struct Failure: LocalizedError {
        let action: String
        let status: OSStatus

        var errorDescription: String? {
            let reason = SecCopyErrorMessageString(status, nil) as String? ?? "error \(status)"
            return "The key could not be \(action) in the Keychain: \(reason)"
        }
    }

    private static func query(_ variable: String) -> [CFString: Any] {
        [kSecClass: kSecClassGenericPassword, kSecAttrService: service, kSecAttrAccount: variable]
    }

    /// Save or replace a key.
    static func save(_ value: String, for variable: String) throws {
        let data = Data(value.utf8)
        let update = SecItemUpdate(query(variable) as CFDictionary, [kSecValueData: data] as CFDictionary)
        if update == errSecSuccess { return }
        guard update == errSecItemNotFound else { throw Failure(action: "replaced", status: update) }
        var item = query(variable)
        item[kSecValueData] = data
        item[kSecAttrAccessible] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        item[kSecAttrLabel] = "Jarvis: \(variable)"
        let added = SecItemAdd(item as CFDictionary, nil)
        guard added == errSecSuccess else { throw Failure(action: "saved", status: added) }
    }

    static func remove(_ variable: String) throws {
        let status = SecItemDelete(query(variable) as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw Failure(action: "removed", status: status) }
    }

    /// Whether a key is saved, from the item's attributes only.
    static func isSaved(_ variable: String) -> Bool {
        var item = query(variable)
        item[kSecReturnAttributes] = true
        item[kSecMatchLimit] = kSecMatchLimitOne
        return SecItemCopyMatching(item as CFDictionary, nil) == errSecSuccess
    }

    /// Every saved key by variable name, for the brain's environment, and the names of saved keys that
    /// could not be read (the user refused macOS's request to let Jarvis read them, which it may make
    /// once after each rebuild of an ad-hoc signed app).
    static func savedValues() -> (values: [String: String], unreadable: [String]) {
        var values: [String: String] = [:]
        var unreadable: [String] = []
        for key in ProviderKey.all where isSaved(key.variable) {
            var item = query(key.variable)
            item[kSecReturnData] = true
            item[kSecMatchLimit] = kSecMatchLimitOne
            var result: CFTypeRef?
            if SecItemCopyMatching(item as CFDictionary, &result) == errSecSuccess, let data = result as? Data {
                values[key.variable] = String(decoding: data, as: UTF8.self)
            } else {
                unreadable.append(key.variable)
            }
        }
        return (values, unreadable)
    }
}
