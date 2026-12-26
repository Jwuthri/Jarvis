import JarvisCore
import SwiftUI

/// The voice stage contracts above the first message. The composer, STOP and session controls
/// stay put while the transcript and the details on the right scroll independently.
public struct BoardView: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState
    let now: Double
    let start: () -> Void
    @State private var confirmNewChat = false

    public static let minimumWidth: CGFloat = 930
    public static let defaultSize = CGSize(width: 1180, height: 820)
    public static let minimumHeight: CGFloat = 620

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState, now: Double, start: @escaping () -> Void) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
        self.now = now
        self.start = start
    }

    private var empty: Bool { model.transcript.isEmpty && model.confirms.isEmpty && model.questions.isEmpty }

    public var body: some View {
        HStack(spacing: 0) {
            VStack(spacing: 0) {
                header
                notices
                let stage = VoiceStage(model: model, levels: levels, commands: commands, ui: ui, start: start, expanded: empty)
                if empty {
                    stage
                } else {
                    stage.padding(.horizontal, Metrics.boardPadding)
                    Conversation(model: model, ui: ui)
                        .padding(.horizontal, Metrics.boardPadding)
                }
                if let status = model.toolStatus(now: now) {
                    Text(status.text).font(Typeface.small).foregroundStyle(status.isNotice ? Palette.warning : Palette.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, Metrics.boardPadding).padding(.bottom, 6)
                }
                if !model.confirms.isEmpty || !model.questions.isEmpty {
                    ViewThatFits(in: .vertical) {
                        Cards(model: model, ui: ui, now: now).fixedSize(horizontal: false, vertical: true)
                        ScrollView { Cards(model: model, ui: ui, now: now) }
                    }
                    .frame(maxHeight: 220).padding(.horizontal, Metrics.boardPadding)
                }
                VStack(spacing: 14) {
                    TypeLine(model: model, ui: ui, suggestions: empty)
                    BoardBar(model: model, ui: ui)
                }
                .padding(.horizontal, Metrics.boardPadding).padding(.bottom, 22)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            Rectangle().fill(Palette.hairline).frame(width: 1)
            SessionDetails(model: model, commands: commands, ui: ui, now: now)
        }
        .frame(minWidth: Self.minimumWidth, maxWidth: .infinity, minHeight: Self.minimumHeight, maxHeight: .infinity)
        .background(Palette.background)
        .foregroundStyle(Palette.text)
        .tint(Palette.accent)
        .sheet(item: ui.binding(\.preview)) { ChatPictureSheet(picture: $0) }
        .alert("Start a new chat?", isPresented: $confirmNewChat) {
            Button("Cancel", role: .cancel) {}
            Button("New chat", role: .destructive) { commands.newChat() }
        } message: {
            Text("This ends the session and clears messages, images and drafts. The next session skips saved memories. Your memories, files and settings stay on this Mac.")
        }
        .confirmationDialog(Display.capQuestion(model.usage), isPresented: ui.binding(\.askCap)) {
            Button("Resume and allow more") { model.resume() }
            Button("Cancel", role: .cancel) {}
        }
    }

    private var header: some View {
        HStack(spacing: 10) {
            Image(systemName: "waveform").font(.system(size: 23, weight: .bold))
                .foregroundStyle(LinearGradient(colors: [Palette.orbHighlight, Palette.role("vision")], startPoint: .topLeading, endPoint: .bottomTrailing))
                .accessibilityHidden(true)
            Text("Jarvis").font(.system(size: 21, weight: .semibold)).tracking(-0.4)
            Button { confirmNewChat = true } label: {
                Label("New chat", systemImage: "square.and.pencil")
            }
            .buttonStyle(JarvisButtonStyle(.secondary, height: 30, compact: true))
            .keyboardShortcut("n", modifiers: .command)
            .disabled(model.starting || model.job?.isLive == true)
            .help(model.job?.isLive == true ? "Finish or stop the current job first" : "Start a new conversation (⌘N)")
            Spacer()
            if !model.transcript.isEmpty {
                TranscriptTools(finder: ui.finder)
                Rectangle().fill(Palette.boundary).frame(width: 1, height: 16).padding(.horizontal, 4)
            }
            HStack(spacing: 7) {
                Circle().fill(model.connected ? Palette.done : Palette.role("control")).frame(width: 7, height: 7)
                Text(model.connected ? "Connected" : model.stateLabel.capitalized)
                    .font(Typeface.body).foregroundStyle(Palette.secondary)
            }
            .accessibilityElement(children: .combine)
            IconAction("Settings", symbol: "gearshape") { commands.showSettings() }
        }
        .padding(.horizontal, Metrics.boardPadding).frame(height: 72)
    }

    @ViewBuilder private var notices: some View {
        if model.notice != nil || model.brainStatus?.keyNotice != nil {
            ViewThatFits(in: .vertical) {
                messages.fixedSize(horizontal: false, vertical: true)
                ScrollView { messages }
            }
            .frame(maxHeight: 120)
            .padding(.horizontal, Metrics.boardPadding)
        }
        if let banner = model.controlBanner {
            QuietLine(text: banner).padding(.horizontal, Metrics.boardPadding).padding(.vertical, 8)
        }
    }

    private var messages: some View {
        VStack(spacing: 8) {
            if let notice = model.notice { NoticeLine(text: notice) { model.clearNotice() } }
            if let status = model.brainStatus, let text = status.keyNotice, let provider = status.keysNeeded.first?.provider {
                KeyLine(text: text) { commands.showKey(provider) }
            }
        }
    }
}

struct IconAction: View {
    let label: String
    let symbol: String
    let action: () -> Void

    init(_ label: String, symbol: String, action: @escaping () -> Void) {
        self.label = label
        self.symbol = symbol
        self.action = action
    }

    var body: some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: 15, weight: .medium)).frame(width: 16)
        }
        .buttonStyle(JarvisButtonStyle(.quiet, height: 32, compact: true))
        .accessibilityLabel(label).help(label)
    }
}

public struct BoardWindow: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState
    let start: () -> Void

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState, start: @escaping () -> Void) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
        self.start = start
    }

    public var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            BoardView(model: model, levels: levels, commands: commands, ui: ui, now: context.date.timeIntervalSince1970, start: start)
        }
    }
}
