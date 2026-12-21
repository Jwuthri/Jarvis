import JarvisCore
import SwiftUI

/// The console under the capsule: Jarvis's face and state, the sonar, what Jarvis sees, how far it may
/// reach, where its voice plays, what it costs, and the way out.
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
            ConsoleTop(model: model, levels: levels).padding(.bottom, 16)
            divider
            section("I see") { SeeRow(model: model) }
            divider
            section("Jarvis can use apps") {
                ReachSlots(selection: control, locked: locked) { choice in
                    guard choice != control else { return }
                    control = choice
                    commands.restartBrain()
                }
            }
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
            if let usage = model.usage {
                divider
                MeterView(reading: MeterReading(usage)).padding(.vertical, 16)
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
        .floatingSurface(radius: Radius.permission)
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

/// The hero orb, the state word and its line, then the sonar.
private struct ConsoleTop: View {
    let model: SessionModel
    let levels: LiveLevels

    var body: some View {
        let capsule = model.capsule
        let heading = ConsoleHeading.of(capsule)
        VStack(spacing: 14) {
            VStack(spacing: 8) {
                OrbView(mood: capsule.mood, level: levels.level(for: capsule.mood), size: Metrics.consoleOrb, live: true)
                Text(heading.word).font(Typeface.cardTitle).tracking(-0.16).foregroundStyle(Palette.text)
                Text(heading.line).font(Typeface.body).foregroundStyle(Palette.secondary).multilineTextAlignment(.center)
                    .lineLimit(2).frame(minHeight: 36, alignment: .top)
            }
            .accessibilityElement(children: .combine)
            SonarPanel(reading: SonarReading.reading(model, screen: NSScreen.screens.first?.frame.size))
        }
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

/// The four reach slots, with the one line that says what the chosen one means.
struct ReachSlots: View {
    let selection: ControlChoice
    let locked: Bool
    let choose: (ControlChoice) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 5) {
                ForEach(ControlChoice.allCases) { choice in
                    let on = choice == selection
                    Button { choose(choice) } label: {
                        VStack(spacing: 6) {
                            Capsule().fill(on ? Palette.accent : Palette.slotMark).frame(width: on ? 18 : 14, height: on ? 3 : 2)
                                .shadow(color: on ? Palette.accent.opacity(0.8) : .clear, radius: 4)
                            Text(choice.title).font(Typeface.smallStrong).foregroundStyle(on ? Palette.text : Palette.secondary).lineLimit(1)
                        }
                        .frame(maxWidth: .infinity).frame(height: Metrics.slotHeight)
                        .background(on ? Palette.raised : Palette.inset, in: RoundedRectangle(cornerRadius: Radius.slot, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: Radius.slot, style: .continuous).strokeBorder(on ? Palette.accent.opacity(0.45) : .clear, lineWidth: 1))
                        .contentShape(RoundedRectangle(cornerRadius: Radius.slot, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .focusable(false)
                    // The chosen slot stays lit while a job runs; only the others dim.
                    .disabled(locked && !on)
                    .accessibilityLabel("Jarvis can use apps: \(choice.title)")
                    .accessibilityAddTraits(on ? .isSelected : [])
                }
            }
            .padding(5)
            .card(radius: Radius.tray - 1)
            Text(locked ? "Locked while a job runs or waits. Stop it first." : selection.help)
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
                        HStack(spacing: 7) {
                            if on { Circle().fill(Palette.accent).frame(width: 5, height: 5).shadow(color: Palette.accent.opacity(0.8), radius: 3) }
                            Text(choice.title).font(Typeface.capsule).foregroundStyle(on ? Palette.text : Palette.secondary).lineLimit(1)
                        }
                        .frame(maxWidth: .infinity).frame(height: Metrics.stateSlotHeight)
                        .background(on ? Palette.raised : .clear, in: RoundedRectangle(cornerRadius: Radius.slot + 1, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: Radius.slot + 1, style: .continuous).strokeBorder(on ? Palette.accent.opacity(0.45) : .clear, lineWidth: 1))
                        .contentShape(RoundedRectangle(cornerRadius: Radius.slot + 1, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .focusable(false)
                    .disabled(locked && !on)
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
