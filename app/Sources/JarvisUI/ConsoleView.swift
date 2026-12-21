import JarvisCore
import SwiftUI

/// The quick panel under the capsule. The capsule already shows Jarvis's state and the main window
/// has the orb, the cost and the scope, so the panel keeps only what needs a hand now: a job's
/// questions, the scope while a job uses an app, what Jarvis sees with Share, and the way out (the main
/// window, Settings, STOP).
public struct ConsoleView: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            QuestionCards(model: model, ui: ui, width: Metrics.consoleWidth - 40)
            if let scope = ScopeReading.reading(model, screen: NSScreen.screens.first?.frame.size) {
                ScopeCard(reading: scope).padding(.bottom, 4)
            }
            SeeSection(model: model).padding(.top, 12).padding(.bottom, 16)
            ConsoleFooter(model: model, commands: commands, main: true)
        }
        .padding(20)
        .frame(width: Metrics.consoleWidth)
        // The board's page colour, so its cards show as drawn.
        .floatingSurface(radius: Radius.permission, fill: Palette.background)
    }
}

/// A job's questions, each answered here, where typing does not bring Jarvis to the front.
struct QuestionCards: View {
    let model: SessionModel
    let ui: UIState
    let width: CGFloat

    var body: some View {
        ForEach(model.questions.filter { !$0.answered }) { card in
            QuestionCardView(card: card, model: model, ui: ui, width: width).padding(.bottom, 12)
        }
    }
}

/// The board's orb block: the 220 pt live orb with its glow, the state label, the caption line, and
/// what space and Esc do. With `start`, the orb is a button that starts a session when none runs.
struct OrbBlock: View {
    let model: SessionModel
    let levels: LiveLevels
    var start: (() -> Void)?

    var body: some View {
        let mood = model.capsule.mood
        let heading = ConsoleHeading.of(model, orbStarts: start != nil)
        VStack(spacing: Metrics.boardGap) {
            VStack(spacing: 30) {
                orb(mood)
                VStack(spacing: 8) {
                    Text(heading.label).font(Typeface.smallStrong).tracking(0.96).textCase(.uppercase).foregroundStyle(Palette.secondary)
                    Text(heading.line).font(Typeface.caption).tracking(-0.3).lineSpacing(2).multilineTextAlignment(.center)
                        .foregroundStyle(Palette.text).fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: 360, minHeight: 96, alignment: .top)
                .accessibilityElement(children: .combine)
            }
            HStack(spacing: 8) {
                Keycap("space", font: Typeface.smallStrong)
                Text("cuts Jarvis off")
                Keycap("esc", font: Typeface.smallStrong).padding(.leading, 10)
                Keycap("esc", font: Typeface.smallStrong)
                Text("stops everything")
            }
            .font(Typeface.small).foregroundStyle(Palette.secondary)
            // One line as on the board: about 342 pt, a little wider than the console's column.
            .lineLimit(1).fixedSize()
            .accessibilityElement(children: .combine)
        }
        .padding(.top, 6)
        .frame(maxWidth: .infinity)
    }

    @ViewBuilder
    private func orb(_ mood: OrbMood) -> some View {
        // The live orb draws its disc at 84 % of its view and the glow around it; the disc is 220 pt and
        // the board keeps 8 pt around it.
        let face = OrbView(mood: mood, level: levels.level(for: mood), size: Metrics.heroOrb / 0.84, live: true)
            .frame(width: Metrics.heroOrb + 16, height: Metrics.heroOrb + 16)
        if let start {
            // A click while a session runs, or while the brain is not connected, does nothing: the orb
            // keeps its look, so it is not disabled.
            Button {
                guard model.orbStarts else { return }
                start()
            } label: {
                face.contentShape(Circle())
            }
            .buttonStyle(.plain)
            .focusable(false)
            .accessibilityLabel(model.orbStarts ? "Start session" : "Jarvis")
        } else {
            face
        }
    }
}

/// The cost meter: the brain's usage, or the same card at zero before the brain has sent any.
struct MeterBlock: View {
    let model: SessionModel
    @AppStorage(BrainSettings.dayCapKey) private var dayCap: Double?

    var body: some View {
        MeterView(reading: model.usage.map(MeterReading.init) ?? .beforeUsage(dayCap: DayCap.stored(dayCap)))
    }
}

/// The scope: the control job's radar, or the idle one while no job uses an app.
struct ScopeBlock: View {
    let model: SessionModel

    var body: some View {
        ScopeCard(reading: ScopeReading.card(model, screen: NSScreen.screens.first?.frame.size))
    }
}

/// What Jarvis sees, under its label.
struct SeeSection: View {
    let model: SessionModel

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("I see").sectionLabel()
            SeeRow(model: model)
        }
    }
}

/// The way out: Transcript (in the panel, the main window), Settings, the esc esc keys and STOP, under
/// a hairline.
struct ConsoleFooter: View {
    let model: SessionModel
    let commands: AppCommands
    var main = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Hairline()
            HStack(spacing: 4) {
                if main {
                    Button("Open Jarvis") { commands.showMainWindow() }.buttonStyle(JarvisButtonStyle(.quiet, height: 30, compact: true)).focusable(false)
                } else {
                    Button("Transcript") { commands.showTranscript() }.buttonStyle(JarvisButtonStyle(.quiet, height: 30, compact: true)).focusable(false)
                }
                Button("Settings") { commands.showSettings() }.buttonStyle(JarvisButtonStyle(.quiet, height: 30, compact: true)).focusable(false)
                Spacer()
                HStack(spacing: 3) { Keycap("esc"); Keycap("esc") }.accessibilityHidden(true)
                Button("STOP") { model.halt(reason: "console") }
                    .buttonStyle(JarvisButtonStyle(.stop, height: 30, compact: true)).focusable(false)
                    .accessibilityLabel("Stop everything")
                    .help("Stops speech, tools and jobs. Also Esc twice.")
            }
            .padding(.top, 14)
        }
    }
}

/// The 1 pt line between the console's sections.
struct Hairline: View {
    var body: some View { Rectangle().fill(Palette.hairline).frame(height: 1) }
}

/// The shared window, and the button that changes it.
struct SeeRow: View {
    let model: SessionModel

    var body: some View {
        HStack(spacing: 10) {
            WindowGlyph().stroke(Palette.secondary, lineWidth: 1.6).frame(width: 16, height: 14).accessibilityHidden(true)
            Text(label).font(Typeface.capsule).foregroundStyle(model.share.isOn ? Palette.text : Palette.secondary).lineLimit(1)
                .frame(maxWidth: .infinity, alignment: .leading)
            switch model.share {
            case .on:
                Button("Change") { Task { model.stopSharing(); await model.startSharing() } }
                    .buttonStyle(JarvisButtonStyle(.secondary, height: 28, compact: true)).focusable(false).disabled(!model.canStartSource)
                    .help(model.canStartSource ? "Share another window" : "Not while a job uses your apps or no session runs")
                Button("Stop") { model.stopSharing() }.buttonStyle(JarvisButtonStyle(.quiet, height: 28, compact: true)).focusable(false)
            case .starting:
                Text("Choosing…").font(Typeface.small).foregroundStyle(Palette.secondary)
            case .off:
                Button("Share a window") { Task { await model.startSharing() } }
                    .buttonStyle(JarvisButtonStyle(.secondary, height: 28, compact: true)).focusable(false).disabled(!model.canStartSource)
            }
        }
    }

    private var label: String {
        if case .on(let name) = model.share { return "\(name) window" }
        return "Nothing: no window shared"
    }
}

/// A window, drawn as a rounded frame with a title bar.
struct WindowGlyph: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path(roundedRect: rect, cornerRadius: rect.height * 0.18)
        path.move(to: CGPoint(x: rect.minX, y: rect.minY + rect.height * 0.32))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.minY + rect.height * 0.32))
        return path
    }
}
