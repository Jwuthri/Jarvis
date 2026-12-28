import test from 'node:test';
import assert from 'node:assert/strict';
import {cases, position, reply, status, Trial} from '../chess/game.js';

test('every evaluation line is legal and reaches its intended board state', () => {
  const expected = ['e4','Nf3','c5','exd5','O-O','exd6','a8=N','Qh4#'];
  cases.forEach((task, index) => {
    const trial = new Trial(index);
    let move;
    for (const [i,uci] of task.line.entries()) {
      move = trial.game.move(uci);
      const result = trial.record(move.lan, true);
      if (i < task.line.length - 1) assert.equal(result, null);
    }
    assert.equal(move.san, expected[index]);
    assert.ok(trial.result.passed);
    assert.equal(trial.result.finalFen,trial.game.fen());
    assert.notEqual(trial.result.initialFen,trial.result.finalFen);
    if (index === 7) assert.equal(status(trial.game),'Black wins by checkmate');
    if (index === 5) assert.equal(trial.game.get('d5'),undefined);
    if (index === 4) assert.equal(trial.game.get('f1').type,'r');
  });
});

test('a wrong, illegal or missing move counts as failure and cannot be overwritten', () => {
  const wrong = new Trial(0);
  assert.equal(wrong.record(wrong.game.move('e3').lan,true).reason,'wrong move');
  assert.throws(()=>wrong.record('e2e4',true));
  const illegal = new Trial(0);
  assert.equal(illegal.record('e2e5',false).passed,false);
  assert.equal(illegal.result.initialFen,illegal.result.finalFen);
  assert.equal(new Trial(0).finish().passed,false);
});

test('computer chooses legal moves without modifying the caller’s board or history', () => {
  const game = position({setup:['e4']});
  const fen = game.fen();
  const move = reply(game);
  assert.ok(game.moves().includes(move));
  assert.equal(game.fen(),fen);
  assert.deepEqual(game.history(),['e4']);
  const mate = position({setup:['f3','e5','g4']});
  assert.equal(reply(mate),'Qh4#');
  mate.move('Qh4#');
  assert.equal(reply(mate),null);
});
