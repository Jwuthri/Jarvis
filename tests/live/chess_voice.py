"""Paid live Jarvis chess trials. PYTHONPATH=brain:. .venv/bin/python -m tests.live.chess_voice before"""
import argparse
import asyncio
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

from jarvis.config import voice_instructions
from jarvis.lifecycle.cost import CostMeter, LIVE_PRICES
from jarvis.live.base import AudioOut, Error, Idle, ResponseDone, ToolCall, Transcript
from jarvis.live.openai_realtime import OpenAIRealtimeBackend
from jarvis.session import Session
from jarvis.tools.browser import CHESS_URL
from jarvis.wire import Kind, encode_frame
from tests.live.audio import read_pcm, chunks, silence
from tests.unit.test_session import HELLO, MemoryLink

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'tests/live/results/chess'
MODEL = 'gpt-realtime-2.1-mini'
clock = time.monotonic


def fixture(index, prompt):
    spoken = 'In the open Jarvis Chess tab, ' + prompt
    spoken = re.sub(r'\b([a-h])([1-8])\b', lambda m: m[1].upper()+' '+m[2], spoken)
    name = hashlib.sha256(spoken.encode()).hexdigest()[:10]
    path = OUT / f'{index}-{name}.wav'
    if not path.exists():
        subprocess.run(['say', '-v', 'Samantha', '-o', str(path), '--file-format=WAVE', '--data-format=LEI16@24000', spoken], check=True)
    pcm, rate = read_pcm(path)
    assert rate == 24000
    return pcm, spoken


async def run(index, task, meter, tag):
    row = dict(id=index, model=MODEL, calls=[], replies=[], clicks=[], errors=[])
    origin = None
    link = MemoryLink()
    last_idle = None
    calls = {}
    start_cost = meter.reading().session_usd

    def ms():
        return round((clock()-origin)*1000) if origin else None

    async def send(**data):
        await session.handle_text(link, json.dumps(data))

    class Measured(OpenAIRealtimeBackend):
        async def events(self):
            nonlocal last_idle
            async for event in super().events():
                if isinstance(event, ToolCall):
                    last_idle = None
                    calls[event.call_id] = dict(name=event.name, args=event.args, at=ms())
                    row['calls'].append(calls[event.call_id])
                if isinstance(event, Error):
                    row['errors'].append(event.code)
                    print('Provider:', event.code, event.message[:220], flush=True)
                if isinstance(event, Transcript) and event.final:
                    if event.role == 'user':
                        row['heard'] = event.text
                    else:
                        row['replies'].append(event.text)
                if isinstance(event, AudioOut):
                    row.setdefault('first_audio_ms', ms())
                if isinstance(event, ResponseDone):
                    row['reply_ms'] = ms()
                    asyncio.get_running_loop().call_soon(
                        lambda e=event: asyncio.create_task(send(type='playback', response=e.response, state='done',
                                                                 played_ms=round(e.total_samples/24), underruns=0)))
                if isinstance(event, Idle) and all('end' in c for c in row['calls']):
                    last_idle = clock()
                yield event

        async def send_tool_result(self, call_id, name, result, scheduling):
            nonlocal last_idle
            last_idle = None
            entry = calls.get(call_id)
            if entry is not None:
                entry.update(end=ms(), error=result.get('error') or result.get('reason'))
                if name == 'chess_move':
                    entry['played'] = result.get('played')
            return await super().send_tool_result(call_id, name, result, scheduling)

    session = Session(backend_factory=Measured, provider='openai', model=MODEL, voice='marin', language='en-US',
                      instructions=voice_instructions(look_closely=False, sees_screen=False), vision=None,
                      browser_downloads=OUT, meter=meter)
    browser = session._browser
    browser.headless = True
    # Simulate instant consent only for board actions in this disposable test window.
    async def approve(action, detail):
        if action == 'chess_move':
            return detail.startswith('Play in Jarvis Chess tab 1: ')
        if action != 'browser_click' or not detail.startswith(f'browser_click in tab 1 on {CHESS_URL} — BUTTON '):
            return False
        return bool(re.search(r'BUTTON (?:submit|button) (?:[a-h][1-8] (?:White|Black|empty)|Promote to )', detail))

    def observe(square):
        row['clicks'].append([square, ms()])

    def finish():
        row.setdefault('board_ms', ms())

    try:
        async def setup_only(action, detail):
            return action == 'browser_open' and detail.endswith(CHESS_URL)

        browser.approve = setup_only
        await browser.run('browser_open', {'url': CHESS_URL})
        browser.approve = approve
        page = browser.tabs[1]
        await page.locator('.case').nth(index-1).click()
        assert task['prompt'] in await page.inner_text('#instruction')
        await page.expose_function('squareObserved', observe)
        await page.expose_function('boardFinished', finish)
        await page.evaluate("""() => {
            document.addEventListener('click', e => {
                const b = e.target.closest('button');
                if (b) window.squareObserved(b.dataset.square || b.ariaLabel || b.innerText);
            },true);
            new MutationObserver(() => {
                if (/Passed|Failed/.test(document.querySelector('#feedback').textContent)) window.boardFinished();
            }).observe(document.querySelector('#feedback'),{childList:true});
        }""")
        pcm, row['spoken'] = fixture(index, task['prompt'])
        row['audio_sha256'] = hashlib.sha256(pcm).hexdigest()
        await session.attach(link, HELLO)
        await send(type='live.start')
        await link.wait_state('listening', timeout=20)
        print(tag,index,'connected',flush=True)
        seq = 0

        async def mic(data):
            nonlocal seq
            t = clock()
            for i, chunk in enumerate(chunks(data, 24000, 20)):
                await asyncio.sleep(max(0, t+i*.02-clock()))
                await session.handle_binary(link,encode_frame(Kind.MIC,chunk,seq=seq,t_us=seq*20000))
                seq += 1

        marker = OUT / f'{tag}-{index}.submitted'
        marker.touch(exist_ok=False)
        await mic(silence(24000,200)+pcm)
        origin = clock()
        await mic(silence(24000,1500))
        while ms() < 42000:
            if (last_idle and last_idle > origin and clock()-last_idle > .6 and not session._tools.busy
                    and row.get('reply_ms', -1) > max([c.get('end') or 0 for c in row['calls']], default=0)):
                break
            if link.errors() or meter.capped:
                break
            await asyncio.sleep(.04)
        else:
            row['errors'].append('timeout')
        row['errors'].extend(link.errors())
        row['feedback'] = await page.inner_text('#feedback')
        row['result'] = await page.evaluate("JSON.parse(localStorage.getItem('jarvis-chess-v1')||'[]').at(-1) || null")
        row['passed'] = bool(row['result'] and row['result']['id']==index and row['result']['passed']
                             and row['result']['actual']==task['line'])
        if not row['passed']:
            row.pop('board_ms',None)
    finally:
        await session.close()
    row['usd'] = round(meter.reading().session_usd - start_cost, 6)
    (OUT / f'{tag}-{index}.json').write_text(json.dumps(row,indent=2))
    print(tag,index,row['passed'],row.get('board_ms'),row.get('reply_ms'),row.get('heard'),row['replies'],
          row['clicks'],[c['name'] for c in row['calls']],row['errors'],row['usd'],flush=True)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('tag')
    parser.add_argument('ids',nargs='*',type=int)
    args = parser.parse_args()
    assert re.fullmatch(r'[a-z0-9-]+',args.tag)
    OUT.mkdir(exist_ok=True,parents=True)
    tasks = json.loads(subprocess.check_output(['node','--input-type=module','-e',
        "import {cases} from './web/chess/game.js';console.log(JSON.stringify(cases))"],cwd=ROOT))
    meter = CostMeter(OUT,MODEL,LIVE_PRICES[MODEL])
    for index in args.ids or range(1,9):
        if meter.capped:
            raise RuntimeError('Cost cap reached')
        await run(index,tasks[index-1],meter,args.tag)


if __name__ == '__main__':
    asyncio.run(main())
