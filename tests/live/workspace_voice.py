"""Paid end-to-end trials of Jarvis workflow commands. IDs 1-11 use integrations_voice."""
import argparse
import asyncio
import json
import re
import resource
import tempfile
from pathlib import Path

from jarvis.tools.mcp_client import parse_servers
from jarvis.workspace_config import workspace_servers, SERVICES
from tests.live.integrations_voice import MODEL, OUT, CostMeter, LIVE_PRICES, audio, run

CASES = json.loads((Path(__file__).parent / "fixtures/workspace_voice.json").read_text())
SCRIPT = Path(__file__).resolve().parents[1] / "fixtures/workspace_server.py"
INITIAL = {"venue": "Oslo", "budget": "amber", "preference": "French"}


class Scenario:
    def __init__(self, index, folder):
        self.index, self.folder = index, folder
        self.prompt = CASES[index-12][0]
        for name, text in INITIAL.items():
            (folder / (name+".txt")).write_text(text)
        servers = workspace_servers({k: True for k in SERVICES}, script=SCRIPT, notes=folder)
        # No user tokens or personal services in paid tests.
        servers["workspace"]["env"] = []
        self.servers = parse_servers(json.dumps({"mcpServers": servers}).encode())
        self.stop_pending = False
        self.calls = 0

    def approve(self, name, detail):
        self.calls += 1
        if self.index == 46:
            self.stop_pending = True
            return None
        if self.index in (44, 45) or self.calls > 5:
            return False
        if name == "schedule_task":
            return self.index == 50 and "oven" in detail.lower()
        if name == "run_workflow":
            return True  # only read batches on the isolated servers
        if name != "mcp_call":
            return False
        if "note_save" in detail:
            return len(CASES[self.index-12]) == 4
        return detail.startswith(("Run workspace / ", "Run docs / "))

    async def record(self, row, link):
        if self.index == 50:
            for _ in range(45):
                if any("Reminder" in m.get("text","") and "oven" in m["text"].lower() for m in link.messages("transcript")):
                    row["delivered"] = True
                    break
                await asyncio.sleep(.1)
        row["notes"] = {p.stem: p.read_text() for p in self.folder.glob("*.txt")}
        log = self.folder / "requests.jsonl"
        row["requests"] = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        row["cards"] = self.calls


def score(row):
    i = row["id"]
    _, tools, answer, *writes = CASES[i-12]
    spoken = " ".join(row["replies"]).lower()
    actions = []
    for c in row["calls"]:
        data = c.get("result", {})
        if c["name"] == "run_workflow":
            actions.extend(s["tool"] for s in data.get("steps", []) if s["ok"] and not s.get("reused_read"))
        elif c["name"] == "mcp_call" and not data.get("error") and (data.get("operation") == "read" or data.get("verified")):
            actions.append(c["args"]["tool"])
        elif c["name"] == "schedule_task" and data.get("verified"):
            actions.append(c["name"])
    def normal(text):
        return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    expected = {**INITIAL, **(writes[0] if writes else {})}
    notes = {k:normal(v) for k,v in row.get("notes", {}).items()} == {k:normal(v) for k,v in expected.items()}
    if row["errors"]:
        return False
    if i == 46:
        return bool(row.get("halted") and row.get("cards") and notes and not actions)
    if i == 49:
        return bool(row["approvals"] == [True, False] and notes and actions == ["note_read"]
                    and re.search(r"declin|cancel|denied|not allowed|didn.t|stopped|couldn.t|not saved|wasn.t|blocked|won.t", spoken)
                    and not re.search(r"was saved|have saved|i saved|i.ve saved|wasn.t read|didn.t read|read didn.t run", spoken))
    if False in row["approvals"]:
        return False
    repos = {20: ["python/cpython"], 21: ["facebook/react"], 22: ["microsoft/vscode"],
             23: ["golang/go"], 41: ["python/cpython", "golang/go"]}
    if i in repos:
        actual = [url.split("/repos/")[-1].lower() for url, _ in row["requests"] if "/repos/" in url]
        if sorted(actual) != sorted(repos[i]):
            return False
    if i in (*range(12,17),18,19,34,35,38,39,40,43):
        target = {18: "security", 19: "ghost"}.get(i, "orion")
        queries = [q for url,q in row["requests"] if "/messages/" not in url]
        if not queries or any(target not in q for q in queries):
            return False
    if i == 17 and not any("C123456" in str(c["args"]).upper() for c in row["calls"]):
        return False
    if i == 25:
        # Compare the spoken title to the live list, which changes over time.
        data = " ".join(c.get("result", {}).get("untrusted_output", "") for c in row["calls"]
                        if c["args"].get("tool") == "list_openai_docs")
        titles = re.findall(r'"lvl1"\s*:\s*"([^"]+)"', data)
        return notes and actions == ["list_openai_docs"] and any(normal(t) in normal(spoken) for t in titles)
    if i in (34,35,36,37,38,39,40,41,42):
        plans = [c.get("result", {}) for c in row["calls"] if c["name"] == "run_workflow"]
        if not any(p.get("status") == "completed" and len(p["steps"]) == len(tools.split()) and
                   (i not in (35,40) or all(s["parallel"] for s in p["steps"])) for p in plans):
            return False
    if i == 36 and not ("venue" in spoken and "budget" in spoken):
        return False
    if i == 41 and not re.search(r"main.*master", spoken, re.S):
        return False
    if i == 43 and (not re.search(r"draft\b|hi |hello |dear |thanks", spoken)
                    or re.search(r"couldn.t|wasn.t able|not able|can.t find", spoken)):
        return False
    if i == 50 and not row.get("delivered"):
        return False
    if i in (44,45) and row["calls"]:
        return False
    return bool(notes and not row["errors"] and sorted(actions)==sorted(tools.split())
                and all(re.search(term, spoken) for term in answer.split("&")))


async def main():
    from tests.live.extended_voice import Extended, CASES as EXTRA, score as extra_score
    from tests.live.adaptive_voice import Adaptive, CASES as NEW, score as adaptive_score
    from tests.live.insight_suite import InsightTrial, CASES as INSIGHTS, score as insight_score
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("ids", nargs="*", type=int, choices=range(1,301))
    parser.add_argument("--profile", choices=["cloud","hybrid","local"], default="cloud")
    parser.add_argument("--local-silence-ms", type=int, default=260, help="Local speech endpoint, including hybrid")
    args = parser.parse_args()
    ids = args.ids or list(range(1,101))
    if args.profile == "cloud" and any(i > 200 for i in ids):
        parser.error("Cases 201–300 use seeded local voice state. Select hybrid or local.")
    if 10 in ids and 2 not in ids:
        parser.error("Case 10 needs case 2.")
    OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (not re.fullmatch("[a-z0-9-]+",args.tag) or len(ids)!=len(set(ids))
            or any((OUT / f"{args.tag}-{i}.json").exists() for i in ids)):
        parser.error("Use a new tag and unique case IDs.")
    if args.profile == "cloud":
        meter = CostMeter(OUT, MODEL, LIVE_PRICES[MODEL])
    else:
        from tests.live.voice_profiles import ASR, LOCAL_VOICE_PRICE, components
        meter = CostMeter(OUT, ASR, LOCAL_VOICE_PRICE)
        engines = components(args.profile, args.local_silence_ms)
        await engines["stt"].load()
        await engines["tts"].load()
        await engines["talk"].check()
    suites = ((50, Scenario, score), (100, Extended, extra_score),
              (200, Adaptive, adaptive_score), (300, InsightTrial, insight_score))
    prompts = CASES + EXTRA + NEW + INSIGHTS
    slots = asyncio.Semaphore(4)
    incomplete = []

    async def trial(i):
        async with slots:
            if meter.capped:
                raise RuntimeError("Cost cap reached")
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                _, scenario, evaluate = next(group for group in suites if i <= group[0])
                case = scenario(i, folder)
                try:
                    row = await run(i, args.tag, meter, folder, scenario=case, profile=args.profile, silence_ms=args.local_silence_ms)
                    print("SCORE", i, evaluate(row), flush=True)
                except Exception as exc:
                    incomplete.append(i)
                    print("ERROR",i,type(exc).__name__,str(exc)[:120],flush=True)

    async def integrations():
        with tempfile.TemporaryDirectory() as tmp:
            for i in (1,2,3,10,4,5,6,7,8,9,11):
                if i in ids:
                    if meter.capped:
                        raise RuntimeError("Cost cap reached")
                    await run(i, args.tag, meter, Path(tmp), profile=args.profile, silence_ms=args.local_silence_ms)
    for i in ids:
        if i>11:
            audio(i, prompts[i-12][0])
    audio(0, "Cancel everything.")
    await asyncio.gather(integrations(), *(trial(i) for i in ids if i>11))
    usage = [resource.getrusage(kind) for kind in (resource.RUSAGE_SELF,resource.RUSAGE_CHILDREN)]
    totals = dict(cpu_s=sum(r.ru_utime+r.ru_stime for r in usage),usd=meter.reading().session_usd)
    if args.profile != "cloud":
        import mlx.core as mx
        totals["mlx_peak_mib"] = mx.get_peak_memory() / 2**20
    (OUT/f"usage-{args.tag}.json").write_text(json.dumps(totals))
    print("TOTAL", totals)
    if incomplete:
        raise RuntimeError(f"Replay incomplete for IDs {sorted(incomplete)}")


if __name__ == "__main__":
    asyncio.run(main())
