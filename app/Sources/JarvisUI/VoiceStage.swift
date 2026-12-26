import JarvisCore
import SwiftUI

/// A single primary action, including recovery, in both sizes of the voice stage.
struct VoiceStage: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState
    let start: () -> Void
    let expanded: Bool

    private var heading: ConsoleHeading { ConsoleHeading.of(model) }
    private var title: String {
        if model.starting && !model.halted { return "Starting…" }
        if model.orbStarts { return expanded ? "How can I help?" : model.freshChat ? "Continue this chat" : "Session ended" }
        if model.halted { return "Stopped" }
        if model.brainLive == "capped" { return "Spending limit reached" }
        if !model.connected { return model.stateLabel.capitalized }
        if model.brainLive == "thinking" { return "Thinking…" }
        return heading.label
    }

    private var caption: String {
        if model.starting && !model.halted { return "Waiting for the microphone." }
        if model.orbStarts && model.temporaryChat { return "No chat history, saved memories or summaries." }
        if model.orbStarts && model.freshChat {
            return expanded ? "Start a session without loading saved memories." : "Start to share recent text with your voice model."
        }
        if expanded && model.welcome?.caps.onDemand == true && (model.orbStarts || model.capsule == .listening) {
            return model.orbStarts ? "Start talking. Jarvis can look at the current app when you ask." : "Ask about the app in front. No need to share a window."
        }
        if model.orbStarts { return expanded ? "Start a session to talk or send a message." : "Start a new session to continue." }
        if model.halted { return "Sharing is paused. Stopped jobs won’t restart." }
        if model.brainLive == "thinking" { return "" }
        if model.capsule == .listening && heading.line.isEmpty { return expanded ? "Speak or type your question below." : "" }
        return heading.line
    }

    var body: some View {
        if expanded {
            GeometryReader { geo in
                let size = min(270, max(88, geo.size.height - 170))
                VStack(spacing: 0) {
                    Spacer(minLength: 0)
                    face(size: size)
                        .frame(maxWidth: .infinity)
                        .background(SoundWaves().allowsHitTesting(false))
                        .padding(.bottom, geo.size.height < 380 ? 6 : 20)
                    words
                    action.padding(.top, 22)
                    Spacer(minLength: 0)
                }
                .frame(width: geo.size.width, height: geo.size.height)
            }
        } else {
            HStack(spacing: 16) {
                face(size: 84)
                words.frame(maxWidth: .infinity, alignment: .leading)
                action
            }
            .padding(.vertical, 12)
            Hairline()
        }
    }

    @ViewBuilder private func face(size: CGFloat) -> some View {
        let mood = model.capsule.mood
        let orb = OrbView(mood: mood, level: levels.level(for: mood), size: size, live: true)
            .background {
                if expanded {
                    RadialGradient(colors: [Palette.orbDeep.opacity(0.3), .clear], center: .center,
                                   startRadius: 0, endRadius: size * 1.06)
                        .frame(width: size * 2.2, height: size * 2.2)
                }
            }
        if model.orbStarts {
            Button(action: start) { orb.contentShape(Circle()) }
                .buttonStyle(.plain).focusable(false).accessibilityLabel("Start session")
        } else {
            orb
        }
    }

    private var words: some View {
        VStack(alignment: expanded ? .center : .leading, spacing: expanded ? 9 : 4) {
            HStack(spacing: 16) {
                Text(title).font(.system(size: expanded ? 32 : 22, weight: .semibold)).tracking(-0.65)
                if !expanded && model.capsule == .listening { Waveform(levels: levels.micHistory.levels) }
            }
            if !caption.isEmpty {
                Text(caption).font(.system(size: expanded ? 15 : 14))
                    .foregroundStyle(Palette.secondary).lineSpacing(2).lineLimit(2)
                    .multilineTextAlignment(expanded ? .center : .leading)
            }
        }
        .accessibilityElement(children: .combine)
        .padding(.horizontal, expanded ? 24 : 0)
    }

    @ViewBuilder private var action: some View {
        if case .stopped = model.brainProcess {
            Button("Restart brain") { commands.restartBrain() }.buttonStyle(JarvisButtonStyle(.primary))
        } else if case .failed = model.link {
            Button("Reconnect") { commands.reconnect() }.buttonStyle(JarvisButtonStyle(.primary))
        } else if model.showsResume && model.connected {
            Button("Resume") { if model.brainLive == "capped" { ui.askCap = true } else { model.resume() } }
                .buttonStyle(JarvisButtonStyle(.primary))
        } else if model.canStart {
            Button(action: start) {
                Label("Start session", systemImage: "mic.fill").padding(.horizontal, expanded ? 10 : 0)
            }
            .buttonStyle(JarvisButtonStyle(.primary, height: expanded ? 44 : 36))
            .shadow(color: Palette.orbDeep.opacity(0.22), radius: 16, y: 5)
        } else if model.showsWake {
            Button("Wake") { model.wake(reason: "click") }.buttonStyle(JarvisButtonStyle(.primary))
        } else if model.canInterrupt {
            Button { model.interrupt() } label: {
                HStack { Text("Interrupt"); Keycap("space") }
            }
            .buttonStyle(JarvisButtonStyle(.secondary)).help("Cut off this reply (Space)")
        }
    }
}

/// Fine, fading contour lines behind the orb. Static, so only the small Metal surface animates.
private struct SoundWaves: View {
    var body: some View {
        Canvas { context, size in
            let width = size.width, height = size.height
            let ink = GraphicsContext.Shading.linearGradient(
                Gradient(colors: [.clear, Palette.orbHighlight, Palette.accent, Palette.role("vision"), .clear]),
                startPoint: .zero, endPoint: CGPoint(x: width, y: 0)
            )
            for line in 0...28 {
                let t = Double(line) / 28
                var path = Path()
                for point in 0...180 {
                    let x = Double(point) / 180
                    let bend = sin(13 * x + 2.3 * t) * 0.12 + sin(22 * x - 1.6 * t) * 0.07
                    let y = 0.5 + (bend + (t - 0.5) * 0.22) * sin(.pi * x)
                    let p = CGPoint(x: x * width, y: y * height)
                    if point == 0 { path.move(to: p) } else { path.addLine(to: p) }
                }
                context.opacity = 0.10 + 0.27 * pow(sin(.pi * t), 4)
                context.stroke(path, with: ink, lineWidth: 0.8)
            }
        }
        .accessibilityHidden(true)
    }
}
