import AppKit
import JarvisCore
import JarvisUI
import SwiftUI

@main
struct JarvisApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    var body: some Scene {
        Window("Jarvis", id: "main") {
            TranscriptWindow(model: delegate.controller.model, levels: delegate.controller.levels, commands: delegate.controller, ui: delegate.controller.ui)
                .frame(minWidth: 760, minHeight: 560)
                .jarvisRoot()
        }
        .defaultSize(width: 1000, height: 760)

        MenuBarExtra {
            MenuBarView(controller: delegate.controller, model: delegate.controller.model)
        } label: {
            MenuBarLabel(controller: delegate.controller, model: delegate.controller.model)
        }

        Settings {
            SettingsView(keys: delegate.keys, controller: delegate.controller).jarvisRoot()
        }
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    let controller = AppController()
    let keys = KeysModel()
    private var quitting = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        controller.launch()
    }

    /// Quit in order: end the live run, close the devices, stop the brain, then let the app go.
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !quitting else { return .terminateLater }
        quitting = true
        Task {
            await controller.shutdown()
            sender.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        // After shutdown this finds nothing to stop; it matters only when the orderly path was skipped.
        controller.shutdownNow()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
}
