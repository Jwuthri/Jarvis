"""Exercise the actual browser tool path against the bundled chess page, without a live model."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from jarvis.tools.browser import Browser, CHESS_URL, chess_route
from jarvis.tools.registry import ToolFailure


class ChessRouteTest(unittest.IsolatedAsyncioTestCase):
    async def test_no_local_network_or_file_access(self):
        for method, url in [('POST', CHESS_URL), ('GET', CHESS_URL + '?x'), ('GET', 'http://127.0.0.1:8791/v1/session'),
                            ('GET', CHESS_URL.replace('index.html', '../index.html')), ('GET', 'https://example.com')]:
            route = AsyncMock()
            route.request.method, route.request.url = method, url
            await chess_route(route)
            route.abort.assert_awaited_once()
            route.fulfill.assert_not_called()


@unittest.skipUnless(importlib.util.find_spec('playwright'), 'Install the browser extra')
class ChessBrowserTest(unittest.IsolatedAsyncioTestCase):
    async def test_evaluate_with_jarvis_browser_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            approve = AsyncMock(return_value=True)
            browser = Browser(approve, Path(folder), headless=True)
            self.addAsyncCleanup(browser.close)
            opened = await browser.run('browser_open', {'url': CHESS_URL})
            tab = {'tab': opened.result['tab']}

            async def click(label, action='browser_click'):
                snapshot = await browser.run('browser_snapshot', tab)
                matches = [e for e in snapshot.result['untrusted_elements'] if label in e['label']]
                self.assertEqual(len(matches), 1, label)
                return await browser.run(action, {**tab, 'element': matches[0]['element']})

            await click('e2 White pawn')
            await click('e4 empty')
            text = await browser.run('browser_extract', {**tab, 'selector': '#feedback'})
            self.assertIn('Passed', text.result['untrusted_text'])
            saved = await click('Export results', 'browser_download')
            export = json.loads(Path(saved.result['saved']).read_text())
            self.assertEqual(export['passed'], 1)
            self.assertEqual(export['attempts'][0]['actual'], ['e2e4'])
            self.assertEqual(approve.await_count, 4)

    async def test_full_suite_and_retry_in_chromium(self):
        with tempfile.TemporaryDirectory() as folder:
            browser = Browser(AsyncMock(return_value=True), Path(folder), headless=True)
            self.addAsyncCleanup(browser.close)
            opened = await browser.run('browser_open', {'url': CHESS_URL})
            page = browser.tabs[opened.result['tab']]

            def square(name):
                return page.locator(f'[data-square="{name}"]')

            lines = ['e2e4', 'g1f3', 'c7c5', 'e4d5', 'e1g1', 'e5d6', 'a7a8n', 'f2f3 e7e5 g2g4 d8h4']
            for index, line in enumerate(lines):
                if index:
                    await page.click('#advance')
                await page.click('#advance')
                for move in line.split():
                    await square(move[:2]).click()
                    await square(move[2:4]).click()
                    if len(move) == 5:
                        await page.get_by_label('Promote to knight').click()
                self.assertIn('Passed', await page.inner_text('#feedback'))
            await page.reload()
            await page.wait_for_selector('.case')
            self.assertEqual(await page.inner_text('#score'), '8 / 8 passed')
            await square('e2').click()
            await square('e5').click()
            self.assertIn('Failed', await page.inner_text('#feedback'))
            await page.click('#retry')
            await square('e2').drag_to(square('e4'))
            self.assertIn('Passed', await page.inner_text('#feedback'))
            async with page.expect_download() as event:
                await page.click('#export')
            download = await event.value
            report = json.loads((await download.path()).read_text())
            self.assertEqual(len(report['attempts']), 10)
            self.assertEqual(report['passed'], 8)

    async def test_chess_move_requires_approval_and_checks_real_position(self):
        with tempfile.TemporaryDirectory() as folder:
            approve = AsyncMock(return_value=True)
            browser = Browser(approve, Path(folder), headless=True)
            self.addAsyncCleanup(browser.close)
            await browser.run('browser_open', {'url': CHESS_URL})
            page = browser.tabs[1]
            state = (await browser.run('chess_move', {})).result
            self.assertEqual(state['turn'], 'w')
            self.assertIn('d4', state['legal'])
            # A later illegal move must not cause an earlier click.
            bad = await browser.run('chess_move', {'moves': 'd4 e4'})
            self.assertIn('error', bad.result)
            self.assertEqual(bad.phase, 'denied')
            self.assertEqual(await page.inner_text('#feedback'), '')
            approve.assert_awaited_once()
            approve.return_value = False
            with self.assertRaises(ToolFailure):
                await browser.run('chess_move', {'moves': 'd4'})
            self.assertEqual(await page.inner_text('#feedback'), '')
            approve.return_value = True
            # Legal but unexpected in this trial. The tool must not substitute the benchmark answer.
            moved = await browser.run('chess_move', {'moves': 'd2d4'})
            self.assertTrue(moved.result['verified'])
            self.assertIn('Failed', await page.inner_text('#feedback'))
            for index, moves in enumerate(['e2-e4','Nf3','c7 c5','exd5','O-O','e5xd6 e.p.','a8=knight','1. f3 e5 2. g4 Q#']):
                await page.locator('.case').nth(index).click()
                result = await browser.run('chess_move', {'moves': moves})
                self.assertTrue(result.result.get('verified'), result.result)
                self.assertIn('Passed', await page.inner_text('#feedback'))

            await page.locator('.case').last.click()
            bad = await browser.run('chess_move', {'moves': 'f3 e5 g4 Qg4#'})
            self.assertEqual(bad.result['matesAtStep'], ['Qh4#'])
            self.assertEqual(bad.result['played'], [])
            self.assertEqual(await page.inner_text('#feedback'), '')

            no_mate = await browser.run('chess_move', {'mate_with': 'rook'})
            self.assertEqual(no_mate.result['played'], [])
            result = await browser.run('chess_move', {'moves': 'f3 e5 g4', 'mate_with': 'queen'})
            self.assertEqual(result.result['played'], ['f3', 'e5', 'g4', 'Qh4#'])
            self.assertIn('Passed', await page.inner_text('#feedback'))

            # Never play on a different position after the user has approved the original one.
            await page.locator('.case').first.click()

            async def change_position(action, detail):
                await page.locator('.case').nth(3).click()
                return True

            browser.approve = change_position
            stale = await browser.run('chess_move', {'moves': 'd4'})
            self.assertFalse(stale.result['verified'])
            self.assertEqual(stale.result['played'], [])
            self.assertEqual(await page.inner_text('#feedback'), '')
