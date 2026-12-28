"""Plan from a bundled board position. Only square and promotion buttons can be pressed."""
from typing import Any

from jarvis.tools.automation import Approve
from jarvis.tools.registry import ToolFailure

# Use the same rules as the board on an independent position. Never read the test prompt or solution.
PLAN = r"""async text => {
    const {Chess} = await import('./rules.js');
    const board = document.querySelector('#board');
    const game = new Chess(board.dataset.fen);
    const position = {fen: game.fen(), turn: game.turn(), legal: game.moves()};
    if (board.dataset.locked === 'true' || document.querySelector('dialog[open]'))
        return {...position, error: 'The board is not accepting moves.'};
    const input = text.replace(/\ben\s+passant\b/gi, 'ep').replace(/\b\d+\.(?:\.\.)?/g, '').trim();
    const moves = input ? input.split(/[\s,]+/) : [];
    const ep = /^e\.?p\.?$/i;
    const promotionNames = {knight:'N', queen:'Q', bishop:'B', rook:'R'};
    const line = [];
    while (moves.length) {
        if (line.length >= 12 || (line.length && board.dataset.computer === 'true'))
            return {...position, error:'Send at most 12 moves, or one when playing the computer.'};
        const raw = moves.shift();
        const token = raw.replace(/[+#]$/, '').replaceAll('0','O')
            .replace(/=(knight|queen|bishop|rook|[nbrq])$/i,
                     (_, piece) => '=' + (promotionNames[piece.toLowerCase()] || piece.toUpperCase()));
        const clean = token.replace(/^([a-h][1-8])[-x]([a-h][1-8])/i, '$1$2')
                           .replace(/^([a-h][1-8][a-h][1-8])=/i, '$1');
        const legal = game.moves({verbose:true});
        const mate = /^([KQRBNP]?)#$/i.exec(raw);
        let choices = mate ? legal.filter(m => m.san.endsWith('#') && (!mate[1] || m.piece === mate[1].toLowerCase())) :
            ep.test(clean) ? legal.filter(m => m.isEnPassant()) :
            legal.filter(m => m.lan === clean.toLowerCase() || m.san.replace(/[+#]$/, '') === clean);
        // Models sometimes split a coordinate move into two square names. Never merge a legal SAN move.
        if (!choices.length && /^[a-h][1-8]$/i.test(clean) && moves.length) {
            const target = moves[0].replace(/[+#]$/, '').replace('=', '');
            choices = legal.filter(m => m.lan === (clean + target).toLowerCase());
            if (choices.length === 1) moves.shift();
        }
        if (raw.endsWith('#')) choices = choices.filter(m => m.san.endsWith('#'));
        if (moves.length && ep.test(moves[0])) {
            choices = choices.filter(m => m.isEnPassant());
            moves.shift();
        }
        if (choices.length !== 1)
            return {...position, error:'Illegal or ambiguous move at step ' + (line.length+1),
                    optionsAtStep:game.moves(), matesAtStep:game.moves().filter(m => m.endsWith('#')),
                    note:'No pieces moved. Check the requested intent against legal moves at this step.'};
        const {from,to,promotion,san,lan,before,after} = choices[0];
        game.move(lan);
        line.push({from,to,promotion,san,lan,before,after});
    }
    return {...position,line};
}"""
MATE_PIECES = {"any": "", "pawn": "P", "rook": "R", "bishop": "B", "knight": "N", "queen": "Q", "king": "K"}
PROMOTION = {"q": "queen", "n": "knight", "b": "bishop", "r": "rook"}


async def play(page: Any, tab: int, text: str, approve: Approve) -> dict[str, Any]:
    result = await page.evaluate(PLAN, text)
    line = result.pop("line", [])
    if not line:
        return {"tab": tab, "played": [], **result}
    detail = f"Play in Jarvis Chess tab {tab}: " + ", ".join(f"{m['san']} ({m['lan']})" for m in line)
    if not await approve("chess_move", detail):
        raise ToolFailure("Chess move declined.")
    board = page.locator("#board")
    played = []
    for m in line:
        try:
            state = await board.evaluate("""b => ({
                fen:b.dataset.fen, locked:b.dataset.locked === 'true' || !!document.querySelector('dialog[open]'),
                selected:b.querySelector('.selected')?.dataset.square
            })""")
            if state["locked"] or state["fen"] != m["before"]:
                break
            if state.get("selected") != m["from"]:
                await board.locator(f'[data-square="{m["from"]}"]').click(timeout=2000)
            # A changed selection must not turn the destination into an unrelated click.
            ready = await board.evaluate("""(b,m) => b.dataset.fen === m.before &&
                b.querySelector('.selected')?.dataset.square === m.from &&
                b.querySelector('[data-square="'+m.to+'"]').classList.contains('target')""", m)
            if not ready:
                break
            await board.locator(f'[data-square="{m["to"]}"]').click(timeout=2000)
            if m.get("promotion"):
                name = "Promote to " + PROMOTION[m["promotion"]]
                await page.get_by_role("button", name=name, exact=True).click(timeout=2000)
            if await board.get_attribute("data-fen", timeout=2000) != m["after"]:
                break
            played.append(m["san"])
        except Exception:
            # Report the verified prefix if the tab vanished or an interaction timed out.
            break
    if len(played) != len(line):
        return {"tab": tab, "verified": False, "played": played,
                "error": "Board changed or move unverified. Do not repeat. Inspect the position."}
    return {"tab": tab, "verified": True, "played": played, "fen": line[-1]["after"]}
