"""Paid Mac benchmark. Three independent session runs per case against the same two visible fixtures."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import tempfile

from jarvis.decide import Guarded, make_decider
from jarvis.tools.missions import WRITER
from tests.live.everyday import pages
from tests.live.missions import CASES, trial


def cases():
    result = []
    for group, file in enumerate((CASES, CASES.with_name("missions_holdout.json"), CASES.with_name("missions_new.json"), CASES.with_name("missions_complex.json"))):
        rows = json.loads(file.read_text())
        for index, case in enumerate(rows):
            result.append((len(result)+1, group, index >= len(rows)//2, case))
    return result


def report_for(output):
    roles = json.loads((Path.home()/".jarvis/settings.json").read_text())["values"]["roles"]
    assert roles["voice"]["provider"] == roles["decision"]["provider"] == "openai"
    spec = "openai:" + roles["decision"]["model"]
    inputs = cases()
    digest = hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
    report = json.loads(output.read_text()) if output.exists() else dict(
        voice=roles["voice"]["model"], decision=spec, writer=WRITER, inputs=digest, rows=[])
    assert report["inputs"] == digest and report["decision"] == spec and report["voice"] == roles["voice"]["model"]
    done = {(r["case"], r["run"]) for r in report["rows"]}
    return roles, spec, report, done


async def run_case(folder, output, targets, entry):
    roles, spec, report, done = report_for(output)
    i, group, native, case = entry
    apps = app_pair(native)

    async def repeat(n):
        if (i, n) in done:
            return
        await asyncio.sleep(.18*(n-1))
        model = make_decider(spec)
        assert isinstance(model, Guarded)
        row = dict(case=i, run=n, apps=apps, new=group == 3, strict=False, passed=False)
        try:
            await trial(folder / f"{i}-{n}", apps, targets, case, row, roles["voice"], model)
        except Exception as exc:
            row["error"] = type(exc).__name__
        report["rows"].append(row)
        temp = output.with_suffix(".tmp")
        temp.write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")
        temp.replace(output)
        print(i, n, row["strict"], row.get("done_ms"), row.get("error",""), flush=True)

    await asyncio.gather(*(repeat(n) for n in (1, 2, 3)))


def app_pair(native):
    return ("TextEdit" if native else "Safari", "Google Chrome")


async def present(targets, token):
    """Before starting the timer, ensure both temporary fixtures are on screen."""
    import Quartz
    from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication
    from jarvis.control.macos_background import Accessibility
    from jarvis.tools.ambient import check_target

    ax = Accessibility()
    stable = 0
    for attempt in range(450):
        visible = set()
        info = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, 0)
        for target in targets:
            check_target(target)
            with ax._owned(ax.application(target.pid)) as app, ax._value(app, "AXMainWindow") as window:
                if not window or token not in (ax.text_attribute(window, "AXTitle") or ""):
                    continue
            if any(w["kCGWindowOwnerPID"] == target.pid and token in w.get("kCGWindowName", "") for w in info):
                visible.add(target.pid)
            elif attempt == 0:
                running = NSRunningApplication.runningApplicationWithProcessIdentifier_(target.pid)
                if running and running.bundleIdentifier() == target.bundle:
                    running.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        stable = stable + 1 if len(visible) == 2 else 0
        if stable >= 4:
            return
        await asyncio.sleep(.2)
    raise RuntimeError("Both test fixtures must be visible before a trial")


async def main(args):
    inputs = cases()
    output = args.output
    _, _, _, done = report_for(output)
    with tempfile.TemporaryDirectory() as state:
        folder = Path(state)
        for native in (False, True):
            apps = app_pair(native)
            batch = [c for c in inputs if c[2] == native and any((c[0], n) not in done for n in (1, 2, 3))]
            if not batch:
                continue
            async with pages(folder, apps) as (show, targets):
                for entry in batch:
                    i, _, _, case = entry
                    show(0, case[1])
                    show(1, case[2])
                    await asyncio.sleep(.65)
                    if args.present:
                        await present(targets, show.token)
                    await run_case(folder, output, targets, entry)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--present", action="store_true", help="Bring offscreen benchmark windows forward before timing")
    asyncio.run(main(parser.parse_args()))
