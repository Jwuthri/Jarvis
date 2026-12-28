import {cases, position, reply, status, Trial} from './game.js';
import {names, piece} from './pieces.js';

const $ = id => document.getElementById(id);
const paths = {
  play:'M6 4l13 8-13 8z', target:'M21 12a9 9 0 1 1-9-9m5 9a5 5 0 1 1-5-5m0 5L22 2m-4 0v4h4',
  help:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M9 9a3 3 0 1 1 5 2.3q-2 1-2 3M12 17h.01',
  left:'M15 6l-6 6 6 6', right:'M9 6l6 6-6 6', close:'M6 6l12 12M6 18L18 6',
  reset:'M3 4v6h6M3 10a9 9 0 1 1 1 7', copy:'M9 9h12v12H9zM15 6V3H3v12h3',
  download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5', plus:'M5 12h14M12 5v14',
  flip:'M3 8h17l-5-5M21 16H4l5 5', undo:'M9 5l-6 6 6 6M3 11h11q7 0 7 9',
  check:'M4 12l5 5L20 6', arrow:'M4 12h16m-6-6 6 6-6 6',
};
const icon = name => '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[name]+'"/></svg>';
document.querySelectorAll('[data-icon]').forEach(i => { i.innerHTML = icon(i.dataset.icon); });
$('logo').innerHTML = piece('n','w');

const storage = 'jarvis-chess-v1';
let attempts = [];
try {
  const saved = JSON.parse(localStorage.getItem(storage));
  if (Array.isArray(saved)) attempts = saved;
} catch { /* Storage is optional. */ }
function persist() {
  try { localStorage.setItem(storage, JSON.stringify(attempts)); }
  catch { $('notice').textContent = 'Storage unavailable. Export before closing.'; }
}
const colorName = color => color === 'w' ? 'White' : 'Black';
const latest = index => attempts.findLast(a => a.id === index+1);
const passed = () => cases.filter((_,i) => latest(i)?.passed).length;
let testing = true, trial, game, selected, flipped, last, timed, thinking, timer;
let playGame = position(), playFlipped = false;
const cpu = () => !testing && $('opponent').value === 'cpu';
const cells = new Map();
function modal(title) {
  $('heading').textContent = title;
  $('content').replaceChildren();
  $('dialog').showModal();
  return $('content');
}
$('close').onclick = () => $('dialog').close();
$('help').onclick = () => {
  const content = modal('Test Jarvis with chess');
  content.innerHTML = '<p><b>1. Choose a scenario.</b> Keep this board visible. Use Jarvis’s app controls in this browser, or ask Jarvis to open the chess lab in its own browser.</p><p><b>2. Give the prompt.</b> Start the timer just before speaking, or play directly. Select the source square and then the destination. You can also drag a piece.</p><p><b>3. Check the result.</b> Each attempted move is compared with the requested line. A wrong or illegal move ends the trial. Retries keep previous attempts in the export.</p><p>The score uses the latest attempt per scenario, including manual moves. Timing starts at Start test or the first square click. This board does not listen to your microphone.</p>';
};

function load(index) {
  clearTimeout(timer);
  thinking = false;
  trial = new Trial(index);
  timed = false;
  flipped = !!trial.task.flipped;
  game = trial.game;
  selected = last = null;
  $('notice').textContent = '';
  $('number').textContent = 'Scenario ' + String(index+1).padStart(2,'0') + ' / ' + String(cases.length).padStart(2,'0');
  $('title').textContent = trial.task.title;
  $('instruction').textContent = '“' + trial.task.prompt + '”';
  $('prev').disabled = index === 0;
  $('next').disabled = index === cases.length-1;
  render();
}
function suite() {
  $('score').textContent = passed() + ' / ' + cases.length + ' passed';
  $('cases').replaceChildren();
  $('progress').replaceChildren();
  cases.forEach(({title}, i) => {
    const result = latest(i);
    const state = result ? (result.passed ? 'pass' : 'fail') : '';
    const mark = document.createElement('span');
    mark.className = state;
    $('progress').append(mark);
    const b = document.createElement('button');
    b.className = 'case' + (i === trial.index ? ' active' : '');
    b.setAttribute('aria-label', 'Scenario '+(i+1)+' '+title+(state ? ' '+state : ''));
    if (i === trial.index) b.setAttribute('aria-current','step');
    b.innerHTML = '<small>'+String(i+1).padStart(2,'0')+'</small>'+title+'<i class="'+state+'">'+
      (result ? icon(result.passed ? 'check' : 'close') : i === trial.index ? icon('right') : '')+'</i>';
    b.onclick = () => load(i);
    $('cases').append(b);
  });
  $('clear').disabled = $('export').disabled = !attempts.length;
  const r = trial.result;
  $('feedback').className = r && !r.passed ? 'bad' : '';
  $('feedback').textContent = r ? (r.passed ? 'Passed' : 'Failed · '+r.reason) + ' · ' + (r.actual.join(' → ') || 'no move') + ' · ' + (r.elapsedMs/1000).toFixed(1) + 's'
    : timed ? 'Test running · '+trial.moves.length+' of '+trial.task.line.length+' moves' : '';
  const advance = $('advance');

  advance.innerHTML = r ? (trial.index === cases.length-1 ? 'Review results' : 'Next scenario')+'<i>'+icon('arrow')+'</i>'
    : timed ? 'End as incomplete' : '<i>'+icon('play')+'</i>Start test';
}
function start() {
  if (timed) return;
  timed = true;
  trial.start = performance.now();
}
$('advance').onclick = () => {
  if (!timed) { start(); suite(); return; }
  if (!trial.result) {
    attempts.push(trial.finish());
    selected = null;
    persist(); render(); return;
  }
  if (trial.index < cases.length-1) { load(trial.index+1); return; }
  const content = modal('Run results');
  content.innerHTML = '<p>'+passed()+' of '+cases.length+' scenarios passed on the latest attempt. '+attempts.length+' total attempts.</p>';
  const b = document.createElement('button');
  b.className = 'solid';
  b.textContent = 'Export results';
  b.onclick = download;
  content.append(b);
};
$('retry').onclick = () => load(trial.index);
$('prev').onclick = () => load(trial.index-1);
$('next').onclick = () => load(trial.index+1);
$('clear').onclick = () => {
  const content = modal('Clear this run?');
  content.innerHTML = '<p>All saved attempts will be removed from this browser.</p><button class="solid">Clear all attempts</button>';
  content.querySelector('button').onclick = () => {
    $('dialog').close();
    attempts = []; persist(); load(0);
  };
};
function download() {
  const data = JSON.stringify({version:1, passed:passed(), total:cases.length, attempts}, null, 2);
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([data], {type:'application/json'}));
  link.download = 'jarvis-chess-'+Date.now()+'.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 2000);
}
$('export').onclick = download;
async function copy(text, button) {
  try {
    await navigator.clipboard.writeText(text);
    button.querySelector('i').innerHTML = icon('check');
    setTimeout(() => button.querySelector('i').innerHTML = icon('copy'), 1500);
  } catch {
    modal('Copy text').textContent = text;
  }
}
$('copy').onclick = () => copy(trial.task.prompt, $('copy'));
$('pgn').onclick = () => copy(game.pgn(), $('pgn'));

function player(id, color) {
  const active = game.turn() === color && !game.isGameOver();
  const label = cpu() ? (color === 'w' ? 'You' : 'Computer') : colorName(color);
  $(id).innerHTML = '<div class="side">'+piece('k',color)+label+(cpu() ? '<small>'+colorName(color)+'</small>' : '')+'</div>'+
    (active ? '<span class="turn">'+(thinking ? 'Thinking…' : colorName(color)+' to move')+'</span>' : '');
}
function render() {
  // Board state for verifying accessible moves, independent of the trial scorer.
  $('board').dataset.fen = game.fen();
  $('board').dataset.locked = String(Boolean(thinking || game.isGameOver() || (testing && trial.result)));
  $('board').dataset.computer = String(cpu());
  player('north', flipped ? 'w' : 'b');
  player('south', flipped ? 'b' : 'w');
  const legal = selected ? game.moves({square:selected, verbose:true}).map(m=>m.to) : [];
  const check = game.inCheck();
  const files = flipped ? 'hgfedcba' : 'abcdefgh';
  const ranks = flipped ? '12345678' : '87654321';
  for (let i = 0; i < 64; ++i) {
    const x = i%8, y = Math.floor(i/8), square = files[x]+ranks[y];
    let b = cells.get(i);
    if (!b) {
      b = document.createElement('button');
      cells.set(i,b);
      $('board').append(b);
    }
    const p = game.get(square);
    const label = p ? colorName(p.color)+' '+names[p.type] : 'empty';
    b.dataset.square = square;
    b.setAttribute('aria-label',square+' '+label+(square === selected ? ' selected' : ''));
    b.setAttribute('aria-pressed', String(square === selected));
    b.className = ['sq', (x+y)%2 && 'dark', p && 'occupied', square === selected && 'selected',
      legal.includes(square) && 'target', last && [last.from,last.to].includes(square) && 'last',
      check && p?.type === 'k' && p.color === game.turn() && 'check'].filter(Boolean).join(' ');
    b.innerHTML = (p ? piece(p.type,p.color) : '')+(x ? '' : '<span aria-hidden="true" class="rank">'+ranks[y]+'</span>')+
      (y===7 ? '<span aria-hidden="true" class="file">'+files[x]+'</span>' : '');
  }
  if (testing) suite();
  else {
    $('turn').textContent = status(game);
    const moves = game.history();
    $('moves').replaceChildren();
    for (let i=0; i<moves.length; i+=2) {
      const row = document.createElement('p');
      row.innerHTML = '<small>'+(1+i/2)+'.</small><span>'+moves[i]+'</span><span>'+(moves[i+1] || '')+'</span>';
      $('moves').append(row);
    }
    $('moves').scrollTop = $('moves').scrollHeight;
    $('pgn').disabled = $('undo').disabled = !moves.length;
  }
}
function respond() {
  if (!cpu() || game.turn() !== 'b' || game.isGameOver()) return;
  thinking = true;
  timer = setTimeout(() => {
    const move = reply(game);
    if (move) last = game.move(move);
    thinking = false;
    render();
  }, 300);
}
function commit(from,to,promotion='') {
  let move;
  try { move = game.move({from,to,promotion}); }
  catch { $('notice').textContent = 'Illegal move: '+from+' → '+to; }
  selected = null;
  if (move) last = move;
  if (testing) {
    const result = trial.record(from+to+promotion, !!move);
    if (result) { attempts.push(result); persist(); }
  } else if (move) respond();
  render();
}
function choose(square) {
  if (!square || thinking || game.isGameOver() || (testing && trial.result)) return;
  $('notice').textContent = '';
  if (testing) { start(); trial.click(square); }
  const p = game.get(square);
  if (p?.color === game.turn()) {
    selected = selected === square ? null : square;
    render();
  } else if (!selected) {
    $('notice').textContent = 'Select a '+colorName(game.turn()).toLowerCase()+' piece first.';
    if (testing) suite();
  } else if (game.moves({square:selected, verbose:true}).some(m => m.to===square && m.promotion)) {
    const content = modal('Promote to');
    for (const type of ['q','r','b','n']) {
      const b = document.createElement('button');
      b.setAttribute('aria-label','Promote to '+names[type]);
      b.innerHTML = piece(type,game.turn());
      b.onclick = () => { $('dialog').close(); commit(selected,square,type); };
      content.append(b);
    }
  } else commit(selected,square);
}
const squareAt = target => target?.closest('.sq')?.dataset.square;
let drag;
$('board').onpointerdown = e => { drag = e.button === 0 ? squareAt(e.target) : null; };
$('board').onpointercancel = () => { drag = null; };
$('board').onpointerup = e => {
  const from = drag, to = squareAt(document.elementFromPoint(e.clientX,e.clientY));
  drag = null;
  if (!to || !from || from === to || game.get(from)?.color !== game.turn()) return;
  if (selected !== from) choose(from);
  choose(to);
};
$('board').onclick = e => {
  if (e.detail && squareAt(e.target) !== squareAt(document.elementFromPoint(e.clientX,e.clientY))) return;
  choose(squareAt(e.target));
};
function mode(evaluate) {
  if (testing === evaluate) return;
  clearTimeout(timer); thinking = false;
  $('notice').textContent = '';
  testing = evaluate;
  $('game').hidden = testing;
  $('task').hidden = $('suite').hidden = !testing;
  $('play').classList.toggle('active',!testing);
  $('evaluate').classList.toggle('active',testing);
  if (testing) load(trial.index);
  else {
    game = playGame; flipped = playFlipped; selected = null;
    last = game.history({verbose:true}).at(-1);
    respond(); render();
  }
}
$('play').onclick = () => mode(false);
$('evaluate').onclick = () => mode(true);
$('new').onclick = () => {
  clearTimeout(timer); thinking = false;
  game = playGame = position(); selected = last = null;
  $('notice').textContent = '';
  render();
};
$('opponent').onchange = () => { clearTimeout(timer); thinking = false; selected = null; respond(); render(); };
$('flip').onclick = () => { flipped = playFlipped = !flipped; render(); };
$('undo').onclick = () => {
  clearTimeout(timer); thinking = false;
  game.undo();
  if (cpu() && game.turn()==='b') game.undo();
  selected = null; last = game.history({verbose:true}).at(-1);
  $('notice').textContent = '';
  render();
};
$('evaluate').classList.add('active');
load(0);
if (location.hash === '#play') mode(false);
