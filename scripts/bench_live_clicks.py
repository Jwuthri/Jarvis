"""Compare checkouts with identical inputs. PYTHONPATH=brain:. .venv/bin/python scripts/bench_live_clicks.py

Only --capture reads the Mac display. --window and --buttons capture their own test windows. No network, real mouse events or retained captures.
"""
from __future__ import annotations

import argparse
import asyncio
import math
import statistics
import time
from dataclasses import replace

from jarvis.control.driver import Screenshot
from jarvis.control.elements import Element
from jarvis.control.geometry import SCREENSHOT_LONG_EDGE
from jarvis.control.live import LIVE_LIMITS
from jarvis.decide import LocalDecider
from jarvis.lifecycle.frames import RateGate
from tests.unit.test_live_control import LiveTestCase


def report(label: str, samples: list[float]) -> None:
    median = statistics.median(samples)
    p95 = sorted(samples)[math.ceil(0.95 * len(samples)) - 1]
    print(f"{label} n={len(samples)} mean={statistics.mean(samples):.1f} ms median={median:.1f} ms p95={p95:.1f} ms")


class Trial(LiveTestCase):
    """Same driver, approvals, job loop and fake model as the integration tests."""

    OPTIONS = {"route": "fast"}

    async def show(self, shot: Screenshot, label: str) -> bool:
        if self.fps:
            await asyncio.sleep(self.gate.wait_s(self.fps))
            self.gate.passed()
        return await super().show(shot, label)

    async def run_steps(self, rounds: int, fps: float, target_ms: float, heuristic: bool) -> None:
        self.fps, self.gate = fps, RateGate()
        await self.asyncSetUp()
        try:
            self.worker._limits = LIVE_LIMITS if fps else replace(LIVE_LIMITS, min_action_interval_s=0)
            if fps and hasattr(self.live, "_frame_delay"):
                self.live._frame_delay = lambda: self.gate.wait_s(fps)
            self.model._stream_s = 30.0
            self.elements.elements = [
                Element("AXButton", "Send later", 100, 100, 90, 30),
                Element("AXButton", "Send", 250, 100, 90, 30),
                Element("AXButton", "Save As", 400, 100, 90, 30),
                Element("AXButton", "Save", 550, 100, 90, 30),
                Element("AXButton", "Edit", 100, 300, 90, 30),
                Element("AXButton", "Edit", 1200, 300, 90, 30),
                Element("AXLink", "Help", 100, 500, 90, 30),
                Element("AXButton", "Help", 250, 500, 90, 30),
                Element("AXButton", "Edit", 1200, 800, 90, 30),
            ]
            cases = [("the Send button", 2), ("the Save button", 4), ("Send later", 1),
                     ("Save As", 3), ("the Help link", 7), ("the Help button", 8),
                     ("top right Edit button", 6), ("bottom right Edit button", 9),
                     ("leftmost Edit button", 5), ("Edit", 5)]
            if fps:
                cases = [("Save As", 3)]
            original = self.decider.decide
            local = LocalDecider()

            async def decide(questions, **kwargs):
                if (not heuristic and questions[0].name == "target") or (fps and questions[0].name == "risk"):
                    await asyncio.sleep(target_ms / 1000)
                if heuristic and questions[0].name == "target":
                    self.decider.asked.append(("target", kwargs["text"]))
                    return await local.decide(questions, **kwargs)
                return await original(questions, **kwargs)

            self.decider.decide = decide
            start = self.driver.shot
            samples, hits, misses = [], 0, 0
            posted = []

            def change() -> None:
                posted.append(time.perf_counter())
                self.driver.shot = Screenshot(start.data + str(len(posted)).encode(), start.size)

            self.driver.during_input = change
            for name, number in cases * rounds:
                goal = self.elements.elements[number - 1]
                # The timing control uses a correct tiebreaker. --heuristic has no access to the answer.
                if not heuristic:
                    self.decider.choice = f'#{number} {goal.short_role} "{goal.name}"'
                before = len(posted)
                t = time.perf_counter()
                result, _ = await self.live.act("click", {"target": name})
                samples.append(1000 * (time.perf_counter() - t))
                if len(posted) == before:
                    misses += 1
                else:
                    _, x, y, *_ = self.clicks()[-1]
                    hits += int(result["ok"] and goal.x <= x < goal.x + goal.w and goal.y <= y < goal.y + goal.h)
            report(f"tool call to result ({fps:g} fps, 0 = unlimited)", samples)
            print(f"hits={hits}/{len(samples)}, no click={misses}, wrong={len(samples)-hits-misses}, "
                  f"target calls={sum(q == 'target' for q, _ in self.decider.asked)}, frames sent at return={len(self.shown)}")
        finally:
            await self.asyncTearDown()
            self.doCleanups()


def capture(rounds: int) -> None:
    from jarvis.control.macos import MacScreen

    screen = MacScreen()
    times = []
    for _ in range(rounds + 1):
        t = time.perf_counter()
        shot = screen.screenshot(SCREENSHOT_LONG_EDGE)
        times.append((time.perf_counter() - t) * 1000)
    print(f"first capture {times[0]:.1f} ms, {shot.size}")
    report("display capture", times[1:])


def _buttons(ready) -> None:
    """An isolated, inert AppKit process with a changing label so the AX table must refresh."""
    import AppKit as appkit

    app = appkit.NSApplication.sharedApplication()
    app.setActivationPolicy_(appkit.NSApplicationActivationPolicyAccessory)
    window = appkit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        ((30, 40), (740, 400)), appkit.NSWindowStyleMaskTitled, appkit.NSBackingStoreBuffered, False,
    )
    window.setTitle_("Jarvis local control benchmark")
    for x, y, label in [(20, 320, "Save As"), (250, 320, "Save"), (470, 320, "Help"),
                        (20, 200, "Edit"), (470, 200, "Edit"), (470, 75, "Edit"), (20, 75, "Disabled")]:
        button = appkit.NSButton.alloc().initWithFrame_(((x, y), (150, 40)))
        button.setBezelStyle_(appkit.NSBezelStyleRounded)
        button.setTitle_(label)
        button.setEnabled_(label != "Disabled")
        window.contentView().addSubview_(button)
    clock = appkit.NSTextField.labelWithString_("0000000000")
    clock.setFrame_(((250, 75), (150, 40)))
    window.contentView().addSubview_(clock)
    appkit.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(
        0.05, True, lambda _: clock.setStringValue_(str(int(time.monotonic() * 100))),
    )
    window.makeKeyAndOrderFront_(None)
    window.display()
    ready.set()
    app.run()


async def bench_buttons(rounds: int) -> None:
    """Real window capture, Accessibility and offline decisions, with fake input only."""
    import multiprocessing

    from jarvis.control.elements import MacElements
    from jarvis.control.macos_background import MacFrontScreen

    class ReadOnlyElements(MacElements):
        def leave_jarvis(self) -> bool:
            return False  # never switch apps

    reader = MacFrontScreen()
    elements = ReadOnlyElements()
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    process = context.Process(target=_buttons, args=(ready,))
    trial = Trial()
    trial.fps = 0
    await trial.asyncSetUp()
    try:
        process.start()
        if not ready.wait(10):
            raise RuntimeError("Test window failed to open")
        pid = process.pid
        assert pid is not None
        buttons = elements.list(pid)
        if len(buttons) < 6:
            raise RuntimeError("Could not read test controls. Check Accessibility access.")
        trial.driver.front_pid = pid
        trial.driver.screenshot = lambda edge: reader.grab(None, pid=pid, long_edge=edge)
        trial.live._elements = elements
        trial.live._decider = LocalDecider()
        trial.model._stream_s = 30
        cases = [("the Save button", 345, 60), ("Save As", 95, 60),
                 ("the Help button", 545, 60), ("leftmost Edit button", 95, 180),
                 ("bottom right Edit button", 545, 305)]
        await trial.live.act("scroll", {"direction": "down"})  # warm-up
        samples, hits = [], 0
        for query, x, y in cases * rounds:
            before = len(trial.clicks())
            t = time.perf_counter()
            result, _ = await trial.live.act("click", {"target": query})
            samples.append(1000 * (time.perf_counter() - t))
            if len(trial.clicks()) > before:
                _, px, py, *_ = trial.clicks()[-1]
                frame = trial.live._frame
                # Compare the planned point to known AppKit layout, independently of matcher choices.
                dx, dy = px - frame.origin.x - x, py - frame.origin.y - frame.screen.height + 400 - y
                hits += int(result["ok"] and abs(dx) < 75 and abs(dy) < 20)
        report("AppKit tool call to result", samples)
        print(f"hits={hits}/{len(samples)}, no click={len(samples)-len(trial.clicks())}, "
              f"wrong={len(trial.clicks())-hits}, frames={len(trial.shown)}, "
              f"disabled listed={any(b.name == 'Disabled' for b in buttons)}")
    finally:
        await trial.asyncTearDown()
        trial.doCleanups()
        if process.pid is not None:
            process.terminate()
            process.join()


def capture_window(rounds: int) -> None:
    """Read a known test window, verify scaled target centres and nearby background in each JPEG."""
    import os

    import Quartz  # registers CGColor conversions for AppKit
    from AppKit import (NSApplication, NSBackingStoreBuffered, NSBitmapImageRep, NSColor,
                        NSView, NSWindow, NSWindowStyleMaskBorderless)
    from Foundation import NSDate, NSMakeRect, NSRunLoop

    from jarvis.control.elements import to_pixel
    from jarvis.control.geometry import Frame, Point, to_screen
    from jarvis.control.macos_background import MacFrontScreen

    NSApplication.sharedApplication()
    window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(20, 20, 900, 550), NSWindowStyleMaskBorderless, NSBackingStoreBuffered, False,
    )
    window.setReleasedWhenClosed_(False)
    window.setIgnoresMouseEvents_(True)
    window.setBackgroundColor_(NSColor.whiteColor())
    targets = [(24, 24), (870, 60), (450, 275), (75, 500), (876, 526)]
    for x, y in targets:
        square = NSView.alloc().initWithFrame_(NSMakeRect(x - 8, 550 - y - 8, 16, 16))
        square.setWantsLayer_(True)
        square.layer().setBackgroundColor_(NSColor.blackColor().CGColor())
        window.contentView().addSubview_(square)
    window.orderFrontRegardless()
    try:
        window.display()
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.2))
        reader = MacFrontScreen()
        times, hits = [], 0
        for _ in range(rounds + 1):
            t = time.perf_counter()
            shot = reader.grab(None, pid=os.getpid(), long_edge=SCREENSHOT_LONG_EDGE)
            times.append((time.perf_counter() - t) * 1000)
            assert shot.window and shot.window.window_id == window.windowNumber()
            origin = shot.window.origin
            frame = Frame(shot.size, shot.window.size, origin)
            bitmap = NSBitmapImageRep.imageRepWithData_(shot.data)
            for x, y in targets:
                target = Point(origin.x + x, origin.y + y)
                pixel = to_pixel(target, frame)
                assert pixel is not None
                dx = round(14 * shot.size.width / 900)
                dark = bitmap.colorAtX_y_(*pixel).brightnessComponent() < 0.2
                white = bitmap.colorAtX_y_(pixel[0] + dx, pixel[1]).brightnessComponent() > 0.8
                hits += int(dark and white and target.distance(to_screen(pixel, frame)) <= 1.5)
        total = (rounds + 1) * len(targets)
        print(f"first window capture {times[0]:.1f} ms, {shot.size}, target checks={hits}/{total}")
        report("window capture", times[1:])
        if hits != total:
            raise RuntimeError("Window alignment failed")
    finally:
        window.orderOut_(None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--capture", action="store_true")
    mode.add_argument("--buttons", action="store_true")
    mode.add_argument("--window", action="store_true")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--heuristic", action="store_true", help="use the real offline heuristic for target choices")
    parser.add_argument("--fps", type=float, default=0)
    parser.add_argument("--target-ms", type=float, default=150)
    args = parser.parse_args()
    if args.rounds <= 0 or args.fps < 0 or args.target_ms < 0:
        parser.error("rounds must be positive and delays and fps nonnegative")
    if args.buttons:
        asyncio.run(bench_buttons(args.rounds))
    elif args.window:
        capture_window(args.rounds)
    elif args.capture:
        capture(args.rounds)
    else:
        asyncio.run(Trial().run_steps(args.rounds, args.fps, args.target_ms, args.heuristic))
