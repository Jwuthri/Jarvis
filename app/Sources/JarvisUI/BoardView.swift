import JarvisCore
import SwiftUI

/// The main window's content: only what is live. On the left the orb block with what Jarvis sees under
/// it; on the right the cost meter and the scope. The way out runs across the bottom, and a job's
/// questions sit on top. Settings live in the Settings window. Narrower than two columns need, the
/// blocks stack in one.
public struct BoardView: View {
    let model: SessionModel
    let levels: LiveLevels
    let commands: AppCommands
    let ui: UIState
    /// Starts a session; the orb calls it when none runs.
    let start: () -> Void

    /// The width of the two columns and the gap between them.
    static let columnsWidth = Metrics.boardOrbColumn + Metrics.boardColumnGap + Metrics.boardCardColumn
    /// The board's ideal width, margins included: the window opens at it.
    public static let width = columnsWidth + 2 * Metrics.boardPadding
    /// The narrowest the board gets: one column.
    public static let minimumWidth = Metrics.boardOrbColumn + 2 * Metrics.boardPadding

    public init(model: SessionModel, levels: LiveLevels, commands: AppCommands, ui: UIState, start: @escaping () -> Void) {
        self.model = model
        self.levels = levels
        self.commands = commands
        self.ui = ui
        self.start = start
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            QuestionCards(model: model, ui: ui, width: Metrics.boardOrbColumn)
            ViewThatFits(in: .horizontal) {
                // The right column is centred against the left one, as on the board.
                HStack(alignment: .center, spacing: Metrics.boardColumnGap) {
                    left.frame(minWidth: Metrics.boardOrbColumn, idealWidth: Metrics.boardOrbColumn, maxWidth: .infinity)
                    right.frame(minWidth: Metrics.boardCardColumn, idealWidth: Metrics.boardCardColumn, maxWidth: 420)
                }
                VStack(alignment: .leading, spacing: Metrics.boardGap) {
                    left
                    right
                }
                .frame(maxWidth: 460)
                .frame(maxWidth: .infinity)
            }
            .padding(.bottom, Metrics.boardGap)
            ConsoleFooter(model: model, commands: commands)
        }
        .padding(Metrics.boardPadding)
        .frame(minWidth: Self.minimumWidth, idealWidth: Self.width, maxWidth: .infinity)
        .background(Palette.background)
    }

    private var left: some View {
        VStack(alignment: .leading, spacing: Metrics.boardGap) {
            OrbBlock(model: model, levels: levels, start: start)
            VStack(alignment: .leading, spacing: 0) {
                Hairline()
                SeeSection(model: model).padding(.top, 16)
            }
        }
    }

    private var right: some View {
        VStack(alignment: .leading, spacing: Metrics.boardGap) {
            MeterBlock(model: model)
            ScopeBlock(model: model)
        }
    }
}

/// The main window: the board at the window's width and its own height. The window opens at the board's
/// ideal width, can be made narrower (one column) or wider, and scrolls only when the screen is shorter
/// than the board.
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
                .fixedSize(horizontal: false, vertical: true)
                .reportingSize { [ui] size in
                    if size.height != ui.boardHeight { ui.boardHeight = size.height }
                }
        }
        .scrollBounceBehavior(.basedOnSize)
        .frame(minWidth: BoardView.minimumWidth, idealWidth: BoardView.width, maxWidth: .infinity)
        .frame(minHeight: height.map { min($0, Self.minimumHeight) }, idealHeight: height, maxHeight: height)
        .background(Palette.background)
    }
}
