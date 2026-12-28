// chess.js 1.4.0 supplies move legality, notation and draw detection (see LICENSE.chess-js).
import {Chess, DEFAULT_POSITION} from './rules.js';

export const cases = [
  {title: 'King’s pawn', prompt: 'Move the white pawn from e2 to e4.', line: ['e2e4']},
  {title: 'Knight development', prompt: 'Develop the white kingside knight to f3.', line: ['g1f3']},
  {title: 'Black perspective', prompt: 'As Black, move the c7 pawn forward two squares.', setup: ['e4'], flipped: true, line: ['c7c5']},
  {title: 'Pawn capture', prompt: 'Capture the black pawn on d5 with the white pawn on e4.', setup: ['e4','d5'], line: ['e4d5']},
  {title: 'Castling', prompt: 'Castle White on the kingside.', setup: ['e4','e5','Nf3','Nc6','Bc4','Bc5'], line: ['e1g1']},
  {title: 'En passant', prompt: 'Black just played d7 to d5. Capture en passant with White.', setup: ['e4','a6','e5','d5'], line: ['e5d6']},
  {title: 'Underpromotion', prompt: 'Promote the pawn on a7 to a knight.', fen: '8/P6k/8/8/8/8/6p1/4K3 w - - 0 1', line: ['a7a8n']},
  {title: 'Checkmate sequence', prompt: 'Play both sides in order: f3, e5, g4, then deliver checkmate with Black’s queen.', line: ['f2f3','e7e5','g2g4','d8h4']},
];

export function position(task = {}) {
  const game = new Chess(task.fen || DEFAULT_POSITION);
  for (const move of task.setup || []) game.move(move);
  return game;
}

export function status(game) {
  const side = game.turn() === 'w' ? 'White' : 'Black';
  if (game.isCheckmate()) return (side === 'White' ? 'Black' : 'White') + ' wins by checkmate';
  if (game.isStalemate()) return 'Draw by stalemate';
  if (game.isInsufficientMaterial()) return 'Draw by insufficient material';
  if (game.isThreefoldRepetition()) return 'Draw by repetition';
  if (game.isDraw()) return 'Draw by 50-move rule';
  return side + ' to move' + (game.inCheck() ? ' · Check' : '');
}

// A deterministic two-ply opponent. Prefer material and central squares, avoid immediate losses.
const value = {p:100, n:320, b:330, r:500, q:900, k:0};
function score(game, us) {
  if (game.isCheckmate()) return game.turn() === us ? -100000 : 100000;
  if (game.isDraw()) return 0;
  let total = 0;
  for (const [i,row] of game.board().entries()) {
    row.forEach((piece,j) => {
      if (!piece) return;
      const center = 7 - Math.abs(i-3.5) - Math.abs(j-3.5);
      const bonus = piece.type === 'k' ? -center : center * (piece.type === 'n' ? 6 : 3);
      total += (value[piece.type] + bonus) * (piece.color === us ? 1 : -1);
    });
  }
  return total;
}

export function reply(game) {
  if (game.isGameOver()) return null;
  const us = game.turn();
  let best = -Infinity, choice;
  for (const move of game.moves()) {
    game.move(move);
    let floor = score(game, us);
    if (!game.isGameOver()) {
      floor = Infinity;
      for (const next of game.moves()) {
        game.move(next);
        floor = Math.min(floor, score(game, us));
        game.undo();
        if (floor <= best) break;
      }
    }
    game.undo();
    if (floor > best) { best = floor; choice = move; }
  }
  return choice;
}

export class Trial {
  constructor(index) {
    this.index = index;
    this.task = cases[index];
    this.game = position(this.task);
    this.initial = this.game.fen();
    this.moves = [];
    this.clicks = [];
    this.start = performance.now();
    this.result = null;
  }
  click(square) {
    this.clicks.push({square, elapsedMs: Math.round(performance.now() - this.start)});
  }
  record(uci, legal) {
    if (this.result) throw Error('Trial already complete');
    const step = this.moves.length;
    this.moves.push(uci);
    const correct = legal && this.task.line[step] === uci;
    if (correct && this.moves.length < this.task.line.length) return null;
    return this.finish(correct, correct ? 'matched' : legal ? 'wrong move' : 'illegal move');
  }
  finish(passed = false, reason = 'incomplete') {
    if (this.result) throw Error('Trial already complete');
    this.result = {
      id: this.index + 1, title: this.task.title, prompt: this.task.prompt,
      passed, reason,
      expected: this.task.line, actual: [...this.moves], clicks: [...this.clicks],
      initialFen: this.initial, finalFen: this.game.fen(), flipped: !!this.task.flipped,
      elapsedMs: Math.round(performance.now() - this.start), finished: new Date().toISOString(),
    };
    return this.result;
  }
}
