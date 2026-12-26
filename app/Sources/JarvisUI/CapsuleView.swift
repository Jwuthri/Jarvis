import JarvisCore
import SwiftUI

/// The everyday surface: one capsule under the menu bar that shows what Jarvis does. It opens into the
/// permission card when Jarvis asks, and a click on it opens the console.
public struct CapsuleRoot: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState
    @Environment(\.jarvisAnimates) private var animates

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
    }

    public var body: some View {
        let state = model.capsule
        TimelineView(.periodic(from: .now, by: needsClock(state) ? 0.5 : 3600)) { context in
            CapsuleView(
                state: state, level: levels.level(for: state.mood), history: levels.micHistory,
                now: context.date.timeIntervalSince1970, connected: model.connected,
                stopJob: { model.stopJob() },
                answer: { id, yes, session in model.answerConfirm(id, yes: yes, via: "click", forSession: session) },
                perform: { perform($0, model: model, commands: commands, ui: ui) },
                open: { commands.toggleConsole() },
                close: { ui.capsuleClosed = true }
            )
        }
        .animation(animates ? .easeInOut(duration: 0.3) : .easeInOut(duration: 0.2), value: state.kind)
    }

    private func needsClock(_ state: CapsuleState) -> Bool {
        switch state {
        case .working, .asking: true
        default: false
        }
    }
}

/// One capsule state, drawn. Everything it shows comes in; it reads no clock and no model.
public struct CapsuleView: View {
    let state: CapsuleState
    let level: Double
    let history: LevelHistory
    let now: Double
    let connected: Bool
    let stopJob: () -> Void
    let answer: (_ id: String, _ yes: Bool, _ session: Bool) -> Void
    let perform: (CapsuleAction) -> Void
    let open: () -> Void
    let close: () -> Void
    @Environment(\.jarvisAnimates) private var animates

    public init(
        state: CapsuleState, level: Double, history: LevelHistory, now: Double, connected: Bool,
        stopJob: @escaping () -> Void, answer: @escaping (String, Bool, Bool) -> Void,
        perform: @escaping (CapsuleAction) -> Void, open: @escaping () -> Void,
        close: @escaping () -> Void = {}
    ) {
        self.state = state
        self.level = level
        self.history = history
        self.now = now
        self.connected = connected
        self.stopJob = stopJob
        self.answer = answer
        self.perform = perform
        self.open = open
        self.close = close
    }

    public var body: some View {
        Group {
            if case .asking(let card) = state {
                PermissionCard(card: card, now: now, connected: connected, answer: answer)
            } else {
                pill
            }
        }
        .transition(animates ? .opacity.combined(with: .scale(scale: 0.96, anchor: .top)) : .opacity)
        .id(state.kind)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(state.announcement)
    }

    private var pill: some View {
        HStack(spacing: 12) {
            OrbView(mood: state.mood, level: level, size: Metrics.miniOrb)
            content
            if !state.needsAnswer {
                RoundIconButton(label: "Close this bar. The Jarvis menu shows it again.", size: 24, fill: .clear, action: close) {
                    Image(systemName: "xmark").font(.system(size: 10, weight: .semibold)).foregroundStyle(Palette.secondary)
                }
                .padding(.leading, -4)
            }
        }
        .padding(.leading, 11)
        .padding(.trailing, state.needsAnswer ? 7 : 9)
        .frame(width: width, height: height, alignment: .leading)
        .floatingSurface(radius: height / 2)
        .contentShape(Capsule())
        .onTapGesture(perform: open)
        .accessibilityAddTraits(.isButton)
        .accessibilityAction(named: "Open the console", open)
    }

    @ViewBuilder private var content: some View {
        switch state {
        case .standby(let text):
            Text(text).font(Typeface.body).foregroundStyle(Palette.secondary).lineLimit(1)
        case .listening:
            Waveform(levels: history.levels).frame(maxWidth: .infinity)
            Text("Listening").font(Typeface.bodyStrong).foregroundStyle(Palette.text)
        case .speaking(let caption):
            Text(caption).font(Typeface.capsule).foregroundStyle(Palette.text).lineLimit(1).truncationMode(.head)
                .frame(maxWidth: .infinity, alignment: .leading)
            Keycap("space").accessibilityLabel("Press space to cut Jarvis off")
        case .working(_, let app, let step, let startedAt, _, let stopping):
            if let app { AppTag(name: app) }
            Text(step).font(Typeface.capsule).foregroundStyle(Palette.text).lineLimit(1).truncationMode(.tail)
                .frame(maxWidth: .infinity, alignment: .leading)
            Text(TimeText.elapsed(now - startedAt)).font(Typeface.small).monospacedDigit().foregroundStyle(Palette.secondary)
            RoundIconButton(label: stopping ? "Stopping this job" : "Stop this job", size: 30, action: stopJob) { StopGlyph() }
                .disabled(stopping || !connected)
        case .paused(let text, let action):
            Text(text).font(Typeface.body).foregroundStyle(Palette.secondary).lineLimit(1)
            if let action {
                Button(action.title) { perform(action) }.buttonStyle(JarvisButtonStyle(.secondary, height: 28, compact: true))
            }
        case .asking:
            EmptyView()
        }
    }

    private var height: CGFloat {
        switch state {
        case .standby, .paused: 40
        default: Metrics.capsuleHeight
        }
    }

    private var width: CGFloat? {
        switch state {
        case .listening: 300
        case .speaking, .working: Metrics.permissionWidth
        default: nil
        }
    }
}

/// The microphone level as bars, newest on the right.
struct Waveform: View {
    let levels: [Double]

    var body: some View {
        HStack(alignment: .center, spacing: 3) {
            ForEach(Array(levels.enumerated()), id: \.offset) { _, level in
                RoundedRectangle(cornerRadius: 1.5).fill(Palette.text).frame(width: 3, height: 4 + 18 * level)
            }
        }
        .frame(height: 22)
        .accessibilityHidden(true)
    }
}

/// The capsule opened into a question: the brain's question, the answers it offers, and the time left.
public struct PermissionCard: View {
    let card: ConfirmCard
    let now: Double
    let connected: Bool
    let answer: (_ id: String, _ yes: Bool, _ session: Bool) -> Void

    public init(card: ConfirmCard, now: Double, connected: Bool, answer: @escaping (String, Bool, Bool) -> Void) {
        self.card = card
        self.now = now
        self.connected = connected
        self.answer = answer
    }

    public var body: some View {
        let open = card.answer == nil && connected
        let armed = open && now >= card.armedAt
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top, spacing: 12) {
                OrbView(mood: .asking, size: Metrics.cardOrb)
                VStack(alignment: .leading, spacing: 3) {
                    // The title is the app's; the question is the brain's words, shown as sent.
                    Text(card.title ?? card.question).font(Typeface.cardTitle).tracking(-0.16).foregroundStyle(Palette.text)
                        .fixedSize(horizontal: false, vertical: true)
                    if card.title != nil {
                        Text(card.question).font(Typeface.body).foregroundStyle(Palette.secondary)
                            .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                    }
                }
            }
            HStack(spacing: 8) {
                if card.answer == nil {
                    // The buttons never take the focus, so a key press meant for something else cannot answer.
                    Button(card.allowLabel) { answer(card.id, true, false) }
                        .buttonStyle(JarvisButtonStyle(.primary)).disabled(!armed).focusable(false)
                    if card.offersSession {
                        Button("For this session") { answer(card.id, true, true) }
                            .buttonStyle(JarvisButtonStyle(.secondary)).disabled(!armed).focusable(false)
                    }
                    Button("No") { answer(card.id, false, false) }
                        .buttonStyle(JarvisButtonStyle(.quiet)).disabled(!open).focusable(false)
                } else {
                    Text(card.status(now: now)).font(Typeface.body).foregroundStyle(Palette.secondary)
                }
                Spacer(minLength: 8)
                if card.answer == nil {
                    CountdownRing(fraction: TimeText.countdownFraction(card, now: now)).frame(width: 18, height: 18)
                    Text(TimeText.countdown(card, now: now)).font(Typeface.label).monospacedDigit().foregroundStyle(Palette.secondary)
                        .accessibilityLabel("\(card.secondsLeft(now: now)) seconds left")
                }
            }
        }
        .padding(Metrics.cardPadding)
        .frame(width: Metrics.permissionWidth, alignment: .leading)
        .floatingSurface(radius: Radius.permission)
    }
}

/// The time left as a ring that empties.
struct CountdownRing: View {
    let fraction: Double

    var body: some View {
        ZStack {
            Circle().stroke(Palette.raised, lineWidth: 2.4)
            Circle().trim(from: 0, to: fraction).stroke(Palette.accent, style: StrokeStyle(lineWidth: 2.4, lineCap: .round))
                .rotationEffect(.degrees(-90))
        }
        .accessibilityHidden(true)
    }
}
