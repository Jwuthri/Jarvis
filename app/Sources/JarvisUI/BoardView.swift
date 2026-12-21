import JarvisCore
import SwiftUI

/// The main window's content, laid out as the design board draws it: two columns on the board's page
/// colour. On the left the orb block, with what Jarvis sees, where its voice plays and the work on this
/// Mac under it; on the right the cost meter, the scope and how far Jarvis may reach. The way out runs
/// across the bottom, and a job's questions sit on top. The blocks are the console's.
public struct BoardView: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState
    /// Starts a session; the orb calls it when none runs.
    let start: () -> Void

    /// The width of the two columns and the gap between them.
    static let columnsWidth = Metrics.boardOrbColumn + Metrics.boardColumnGap + Metrics.boardCardColumn
    /// The board's width, margins included.
    public static let width = columnsWidth + 2 * Metrics.boardPadding

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState, start: @escaping () -> Void) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
        self.start = start
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            QuestionCards(model: model, ui: ui, width: Self.columnsWidth)
            // The right column is centred against the left one, as on the board.
            HStack(alignment: .center, spacing: Metrics.boardColumnGap) {
                VStack(alignment: .leading, spacing: Metrics.boardGap) {
                    OrbBlock(model: model, levels: levels, start: start)
                    SessionRows(model: model, commands: commands)
                }
                .frame(width: Metrics.boardOrbColumn)
                VStack(alignment: .leading, spacing: Metrics.boardGap) {
                    MeterBlock(model: model)
                    ScopeBlock(model: model)
                    ReachBlock(model: model, commands: commands)
                }
                .frame(width: Metrics.boardCardColumn)
            }
            ConsoleFooter(model: model, commands: commands)
        }
        .padding(Metrics.boardPadding)
        .frame(width: Self.width)
        .background(Palette.background)
    }
}

/// The main window: the board at its own size. The window takes that size, and the board scrolls only
/// when the screen is shorter than it.
public struct BoardWindow: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState
    let start: () -> Void

    /// The shortest the window gets on a screen shorter than the board.
    static let minimumHeight: CGFloat = 400

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState, start: @escaping () -> Void) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
        self.start = start
    }

    public var body: some View {
        let height = ui.boardHeight > 0 ? ui.boardHeight : nil
        ScrollView(.vertical) {
            BoardView(model: model, levels: levels, commands: commands, ui: ui, start: start)
                .fixedSize()
                .reportingSize { [ui] size in
                    if size.height != ui.boardHeight { ui.boardHeight = size.height }
                }
        }
        .scrollBounceBehavior(.basedOnSize)
        .frame(width: BoardView.width)
        .frame(minHeight: height.map { min($0, Self.minimumHeight) }, idealHeight: height, maxHeight: height)
        .background(Palette.background)
    }
}
