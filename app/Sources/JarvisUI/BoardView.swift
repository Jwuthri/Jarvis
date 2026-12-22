import JarvisCore
import SwiftUI

/// The main window's content, and Jarvis's only window besides Settings: what is live, nothing to set.
/// On the left the orb with its state, the conversation under it filling the room, and the line to type
/// to Jarvis; on the right the cost meter and the scope. The bar across the bottom holds the microphone,
/// the shared window, More, Interrupt, Settings and STOP.
public struct BoardView: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState
    /// Drives the elapsed times and countdowns of jobs and cards.
    let now: Double
    /// Starts a session; the orb calls it when none runs.
    let start: () -> Void

    /// The narrowest the conversation column gets.
    static let conversationMinimum: CGFloat = 500
    /// The narrowest the window gets: the conversation, the gap, the cards and the margins.
    public static let minimumWidth = conversationMinimum + Metrics.boardColumnGap + Metrics.boardCardColumn + 2 * Metrics.boardPadding
    /// The window's size when it first opens.
    public static let defaultSize = CGSize(width: 1180, height: 820)
    /// The shortest the window gets.
    public static let minimumHeight: CGFloat = 620

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState, now: Double, start: @escaping () -> Void) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
        self.now = now
        self.start = start
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top, spacing: Metrics.boardColumnGap) {
                VStack(alignment: .leading, spacing: 0) {
                    OrbBlock(model: model, levels: levels, start: start).padding(.bottom, 8)
                    Hairline()
                    if let notice = model.notice { NoticeLine(text: notice) { model.clearNotice() }.padding(.top, 12) }
                    if let status = model.brainStatus, let text = status.keyNotice, let provider = status.keysNeeded.first?.provider {
                        KeyLine(text: text) { commands.showKey(provider) }.padding(.top, 12)
                    }
                    if let banner = model.controlBanner { QuietLine(text: banner).padding(.vertical, 10) }
                    Conversation(model: model, ui: ui, now: now)
                    if let status = model.toolStatus(now: now) {
                        Text(status.text).font(Typeface.small).foregroundStyle(status.isNotice ? Palette.stop : Palette.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading).padding(.bottom, 6)
                    }
                    if !model.confirms.isEmpty || !model.questions.isEmpty { Cards(model: model, ui: ui, now: now) }
                    if model.memory.open { MemoryPanel(model: model, ui: ui) }
                    TypeLine(model: model, ui: ui)
                }
                .frame(minWidth: Self.conversationMinimum, maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                VStack(spacing: Metrics.boardGap) {
                    MeterBlock(model: model)
                    ScopeBlock(model: model)
                    // The camera, under Scope in the right column, as wide as the cards.
                    if model.camera.isOn {
                        CameraPreview(session: commands.cameraSession)
                            .frame(width: Metrics.boardCardColumn, height: Metrics.boardCardColumn * 9 / 16)
                            .clipShape(RoundedRectangle(cornerRadius: Radius.insetCard, style: .continuous))
                    }
                    Spacer(minLength: 0)
                }
                .frame(width: Metrics.boardCardColumn)
            }
            .frame(maxHeight: .infinity)
            BoardBar(model: model, commands: commands, ui: ui).padding(.top, 16)
        }
        .padding(.horizontal, Metrics.boardPadding).padding(.top, 28).padding(.bottom, 24)
        .frame(minWidth: Self.minimumWidth, maxWidth: .infinity, minHeight: Self.minimumHeight, maxHeight: .infinity)
        .background(Palette.background)
        .foregroundStyle(Palette.text)
        .confirmationDialog(Display.capQuestion(model.usage), isPresented: ui.binding(\.askCap)) {
            Button("Resume and allow more") { model.resume() }
            Button("Cancel", role: .cancel) {}
        }
    }
}

/// The main window: the board filling it, redrawn each second for the times it shows.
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
