import AppKit
import JarvisUI
import Observation
import os
import Speech

/// Apple's speech recognition for the voice on this Mac, as the app sees it: whether the model for the
/// language is on this Mac and, before macOS 26, whether Jarvis may use speech recognition. Installing
/// the model is the app's job, on the user's click; the speech helper never downloads anything.
@MainActor
@Observable
final class SpeechSetupModel {
    private(set) var setup: SpeechSetup?
    private var installing = false
    private var failure: String?
    private let log = Logger(subsystem: "dev.jarvis.app", category: "speech")

    /// Read the state for `language` (a BCP 47 tag such as "en-US"). Reading asks the user nothing.
    func refresh(language: String) async {
        let locale = Locale(identifier: language)
        let name = Locale.current.localizedString(forIdentifier: language) ?? language
        #if compiler(>=6.2)
        if #available(macOS 26, *) {
            setup = SpeechSetup(language: name, model: await analyzerModel(locale), permission: .notNeeded)
            return
        }
        #endif
        let recognizer = SFSpeechRecognizer(locale: locale)
        let permission: SpeechSetup.Permission = switch SFSpeechRecognizer.authorizationStatus() {
        case .authorized: .allowed
        case .notDetermined: .notAsked
        default: .denied
        }
        let model: SpeechSetup.Model = recognizer.map { .system(onDevice: $0.supportsOnDeviceRecognition) } ?? .unsupported
        setup = SpeechSetup(language: name, model: model, permission: permission)
    }

    func perform(_ action: SpeechSetup.Action, language: String) {
        switch action {
        case .installModel:
            install(language: language)
        case .allowRecognition:
            // The system asks the user once; the usage description is in the app's Info.plist.
            SFSpeechRecognizer.requestAuthorization { [weak self] _ in
                Task { @MainActor in await self?.refresh(language: language) }
            }
        case .openPrivacySettings:
            NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_SpeechRecognition")!)
        }
    }

    private func install(language: String) {
        #if compiler(>=6.2)
        guard #available(macOS 26, *), !installing else { return }
        installing = true
        failure = nil
        Task {
            await refresh(language: language)
            do {
                let locale = Locale(identifier: language)
                guard let supported = await SpeechTranscriber.supportedLocale(equivalentTo: locale) else {
                    throw SetupError.unsupported(language)
                }
                let transcriber = SpeechTranscriber(locale: supported, preset: .transcription)
                if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
                    try await request.downloadAndInstall()
                }
                log.info("Apple's speech model for \(language, privacy: .public) is installed")
            } catch {
                failure = error.localizedDescription
                log.error("installing Apple's speech model for \(language, privacy: .public) failed: \(error.localizedDescription, privacy: .public)")
            }
            installing = false
            await refresh(language: language)
        }
        #endif
    }

    #if compiler(>=6.2)
    @available(macOS 26, *)
    private func analyzerModel(_ locale: Locale) async -> SpeechSetup.Model {
        if installing { return .installing }
        if let failure { return .failed(failure) }
        guard let supported = await SpeechTranscriber.supportedLocale(equivalentTo: locale) else { return .unsupported }
        let transcriber = SpeechTranscriber(locale: supported, preset: .transcription)
        switch await AssetInventory.status(forModules: [transcriber]) {
        case .installed: return .installed
        case .downloading: return .installing
        case .supported: return .notInstalled
        case .unsupported: return .unsupported
        @unknown default: return .unsupported
        }
    }
    #endif

    private enum SetupError: LocalizedError {
        case unsupported(String)

        var errorDescription: String? {
            switch self {
            case .unsupported(let language): "Apple speech does not support \(language)"
            }
        }
    }
}
