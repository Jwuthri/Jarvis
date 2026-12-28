"""Verify full chess voice runs and write per-command measurements to stdout. No model calls."""
import argparse
import csv
import json
import re
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def positions():
    # Replay the expected lines separately from the running browser and its own scorecard.
    script = """
    import {cases,position} from './web/chess/game.js';
    console.log(JSON.stringify(cases.map(c => {
        const g = position(c), initial = g.fen();
        for (const m of c.line) g.move(m);
        return {...c, initial, end:g.fen()};
    })));
    """
    return json.loads(subprocess.check_output(['node', '--input-type=module', '-e', script], cwd=ROOT))


def measure(tag, index, task, recording):
    game = recording['result'] or {}
    calls = recording['calls']
    passed = (game.get('id') == index and game.get('actual') == task['line']
              and game.get('initialFen') == task['initial'] and game.get('finalFen') == task['end'])
    if passed != recording['passed']:
        raise ValueError(f'{tag} {index} has inconsistent scoring. Check the scenario version and recorded position.')
    return dict(
        build=tag, scenario=index, name=task['title'], passed=passed, expected=' '.join(task['line']),
        moves=' '.join(game.get('actual', [])), clicks=' '.join(c[0] for c in recording['clicks']),
        board_ms=recording.get('board_ms'), reply_ms=recording.get('reply_ms'),
        first_audio_ms=recording.get('first_audio_ms'), first_call_ms=calls[0]['at'] if calls else None,
        tool_calls=len(calls), tools=' '.join(c['name'] for c in calls),
        chess_requests=json.dumps([c['args'] for c in calls if c['name'] == 'chess_move'], separators=(',', ':')),
        errors=' | '.join(recording['errors'] + [c['error'] for c in calls if c.get('error')]),
        estimated_usd=recording['usd'], spoken=recording['spoken'], heard=recording.get('heard'),
        replies=' | '.join(recording['replies']), audio_sha256=recording['audio_sha256'],
        final_fen=game.get('finalFen'),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tags', nargs='+')
    parser.add_argument('--scenario', type=int, help='Only compare this scenario number')
    args = parser.parse_args()
    cases = positions()
    if args.scenario is not None and not 1 <= args.scenario <= len(cases):
        parser.error('Invalid scenario number')
    fingerprints, rows = {}, []
    for tag in args.tags:
        if not re.fullmatch('[a-z0-9-]+', tag):
            parser.error('Invalid run tag')
        batch = []
        for index, task in enumerate(cases, 1):
            if args.scenario is not None and args.scenario != index:
                continue
            recording = json.loads((ROOT / 'tests/live/results/chess' / f'{tag}-{index}.json').read_text())
            row = measure(tag, index, task, recording)
            if fingerprints.setdefault(index, row['audio_sha256']) != row['audio_sha256']:
                parser.error(f'Mismatched audio on scenario {index}')
            batch.append(row)
        print(tag, sum(r['passed'] for r in batch), 'passed of', len(batch),
              'estimated USD', round(sum(r['estimated_usd'] for r in batch), 4), file=sys.stderr)
        for metric in ('board_ms', 'reply_ms', 'first_audio_ms'):
            values = [r[metric] for r in batch if r[metric] is not None]
            if values:
                print(metric, 'median', statistics.median(values), 'n', len(values), file=sys.stderr)
        rows.extend(batch)
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)


if __name__ == '__main__':
    main()
