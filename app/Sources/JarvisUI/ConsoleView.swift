import JarvisCore
import SwiftUI

/// The console under the capsule: the design board's blocks in its order (the orb with its state and
/// caption, the cost meter, the scope while a job uses an app, and how far Jarvis may reach), then what
/// Jarvis sees, where its voice plays, and the way out.
public struct ConsoleView: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState
    @AppStorage(BrainSettings.controlKey) private var control: ControlChoice = .off
    @AppStorage(BrainSettings.echoKey) private var echo: EchoChoice = .speakers

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
    }

    public var body: some View {
        // A change restarts the brain, which would end a job that runs or waits for its OK.
        let locked = model.job?.isLive == true
        VStack(alignment: .leading, spacing: 0) {
            // A job's question is answered here, where typing does not bring Jarvis to the front.
            ForEach(model.questions.filter { !$0.answered }) { card in
                QuestionCardView(card: card, model: model, ui: ui, width: Metrics.consoleWidth - 40).padding(.bottom, 12)
            }
            VStack(alignment: .leading, spacing: Metrics.boardGap) {
                OrbBlock(model: model, levels: levels)
                if let usage = model.usage { MeterView(reading: MeterReading(usage)) }
                if let scope = ScopeReading.reading(model, screen: NSScreen.screens.first?.frame.size) { ScopeCard(reading: scope) }
                ReachSlots(selection: control, locked: locked) { choice in
                    guard choice != control else { return }
                    control = choice
                    commands.restartBrain()
                }
            }
            .padding(.bottom, 16)
            divider
            section("I see") { SeeRow(model: model) }
            divider
            section("My voice plays on") {
                VoiceSegments(selection: echo, locked: locked) { choice in
                    guard choice != echo else { return }
                    echo = choice
                    commands.restartBrain()
                }
            }
            if let status = model.brainStatus, LocalStatusSection.shows(status) {
                divider
                LocalStatusSection(status: status, localVoice: model.welcome?.provider == VoiceBackend.local.rawValue).padding(.vertical, 16)
            }
            divider
            HStack(spacing: 4) {
                Button("Transcript") { commands.showTranscript() }.buttonStyle(JarvisButtonStyle(.quiet, height: 30, compact: true)).focusable(false)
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
        .padding(20)
        .frame(width: Metrics.consoleWidth)
        // The board's page colour, so its cards show as drawn.
        .floatingSurface(radius: Radius.permission, fill: Palette.background)
    }

    private var divider: some View { Rectangle().fill(Palette.hairline).frame(height: 1) }

    private func section<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title).sectionLabel()
            content()
        }
        .padding(.vertical, 16)
    }
}

/// The board's orb block: the 220 pt live orb with its glow, the state label, the caption line, and
/// what space and Esc do.
private struct OrbBlock: View {
    let model: SessionModel
    let levels: LiveLevels

    var body: some View {
        let mood = model.capsule.mood
        let heading = ConsoleHeading.of(model)
        VStack(spacing: Metrics.boardGap) {
            VStack(spacing: 30) {
                // The live orb draws its disc at 84 % of its view and the glow around it; the disc is
                // 220 pt and the board keeps 8 pt around it.
                OrbView(mood: mood, level: levels.level(for: mood), size: Metrics.heroOrb / 0.84, live: true)
                    .frame(width: Metrics.heroOrb + 16, height: Metrics.heroOrb + 16)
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
}

/// The shared window, and the button that changes it.
private struct SeeRow: View {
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

/// The board's reach tray: its label, four slots with a mark above each name, the chosen one lit, and
/// the one line that says what the chosen one means.
struct ReachSlots: View {
    let selection: ControlChoice
    let locked: Bool
    let choose: (ControlChoice) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Jarvis can use apps").font(Typeface.label).foregroundStyle(Palette.secondary)
            HStack(spacing: 5) {
                ForEach(ControlChoice.allCases) { choice in
                    let on = choice == selection
                    Button { choose(choice) } label: {
                        VStack(spacing: 5) {
                            Capsule().fill(on ? Palette.accent : Palette.slotMark).frame(width: 14, height: 2)
                            Text(choice.title).font(Typeface.smallStrong).foregroundStyle(on ? Palette.text : Palette.secondary).lineLimit(1)
                        }
                        .frame(maxWidth: .infinity).frame(height: Metrics.slotHeight)
                        .background(on ? Palette.raised : Palette.inset, in: RoundedRectangle(cornerRadius: Radius.slot, style: .continuous))
                        .contentShape(RoundedRectangle(cornerRadius: Radius.slot, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .focusable(false)
                    .disabled(locked)
                    .accessibilityLabel("Jarvis can use apps: \(choice.title)")
                    .accessibilityAddTraits(on ? .isSelected : [])
                }
            }
            .padding(5)
            .card(radius: Radius.tray - 1)
            Text(locked ? "Locked while a job runs or waits. Stop it first." : selection.trayHelp)
                .font(Typeface.body).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
                .frame(minHeight: 36, alignment: .topLeading)
        }
    }
}

/// Where Jarvis's voice plays: three segments and their line.
struct VoiceSegments: View {
    let selection: EchoChoice
    let locked: Bool
    let choose: (EchoChoice) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 4) {
                ForEach(EchoChoice.allCases) { choice in
                    let on = choice == selection
                    Button { choose(choice) } label: {
                        Text(choice.title).font(Typeface.capsule).foregroundStyle(on ? Palette.text : Palette.secondary).lineLimit(1)
                            .frame(maxWidth: .infinity).frame(height: Metrics.stateSlotHeight)
                            .background(on ? Palette.raised : .clear, in: RoundedRectangle(cornerRadius: Radius.slot + 1, style: .continuous))
                            .contentShape(RoundedRectangle(cornerRadius: Radius.slot + 1, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .focusable(false)
                    .disabled(locked)
                    .accessibilityLabel("My voice plays on: \(choice.title)")
                    .accessibilityAddTraits(on ? .isSelected : [])
                }
            }
            .padding(5)
            .card(radius: Radius.tray)
            Text(selection.help).font(Typeface.body).foregroundStyle(Palette.secondary).fixedSize(horizontal: false, vertical: true)
        }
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
