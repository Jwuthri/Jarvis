"""Learn labelled form operations in one opted-in Jarvis browser page."""
import asyncio
import json
import re
import secrets
import time
from urllib.parse import urlsplit

from jarvis.tools.automation import action, integer, string
from jarvis.tools.registry import ToolFailure, ToolOutcome
from jarvis.worker.redact import redact

# No input values, key events, raw coordinates, page contents or cross-frame capture.
RECORD = """key => {
  const steps = [];
  const record = event => {
    const e = event.target;
    if (!event.isTrusted || !(e instanceof HTMLInputElement || e instanceof HTMLTextAreaElement)) return;
    const label = (e.getAttribute('aria-label') || e.labels?.[0]?.innerText || '').trim();
    if (!label || label.length > 100 || /password|passcode|secret|token|card number|security code|one.time/i.test(label)) return;
    const checkbox = e.type === 'checkbox';
    if (!checkbox && !['text','textarea'].includes(e.type)) return;
    if (steps.length > 8) return;
    const last = steps.at(-1);
    if (!checkbox && last?.field === label) return;
    steps.push(checkbox ? {checkbox:label,state:e.checked?'on':'off'} : {field:label});
  };
  const stop = () => {
    document.removeEventListener('input', record, true);
    clearTimeout(timer);
    delete window[key];
    return steps;
  };
  const timer = setTimeout(stop, 300000);
  window[key] = stop;
  document.addEventListener('input', record, true);
}"""


def validate(plan):
    if not isinstance(plan, list) or not 1 <= len(plan) <= 8:
        raise ToolFailure("Demonstrate one to eight labelled fields or checkboxes.")
    for row in plan:
        if not isinstance(row, dict) or not (set(row) == {"field"} or
                (set(row) == {"checkbox","state"} and row["state"] in ("on","off"))):
            raise ToolFailure("Unsupported demonstration step.")
        label = row.get("field", row.get("checkbox"))
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 100 or not label.isprintable() or redact(label) != label:
            raise ToolFailure("Unsafe or ambiguous label.")


class Demonstrations:
    def __init__(self, browser, store, approve, ready):
        self.browser, self.store, self.approve, self.ready = browser, store, approve, ready
        self.recording = None

    def tools(self):
        return [action(self.run, "teach_workflow", "Record up to eight labelled text fields and checkbox changes "
                       "in one Jarvis tab. start with name and tab, then finish after demonstration. "
                       "Replay by name and tab. values is JSON mapping exact text field labels to new values.",
                       {"operation": {**string(10), "enum":["start","finish","discard","list","show","replay","delete"]},
                        "name":string(60), "tab":integer(1,1000000), "values":string(2500)}, "operation")]

    async def stop(self):
        record, self.recording = self.recording, None
        if record:
            _, page, _, key, _ = record
            try:
                async with asyncio.timeout(2):
                    return await page.evaluate("key => window[key]?.()", key)
            except Exception:
                return None

    async def run(self, name, args):
        op = args["operation"]
        key = args.get("name","").strip().casefold()
        saved = self.store.data["workflows"]
        page = self.browser.tabs.get(args.get("tab"))
        if op == "list":
            return ToolOutcome({"workflows":list(saved), "recording":self.recording[0] if self.recording else None},
                               "Listed demonstrations")
        if op == "discard":
            await self.stop()
            return ToolOutcome({"discarded":True}, "Recording discarded")
        if op == "finish":
            if not self.recording:
                raise ToolFailure("No active demonstration.")
            key, page, url, _, since = self.recording
            plan = await self.stop()
            if page.url != url or time.monotonic()-since > 300:
                raise ToolFailure("Recording expired or the page changed.")
            validate(plan)
            detail = json.dumps({"name":key,"url":url,"steps":plan}, ensure_ascii=False)
            if not await self.approve(name, "Save these form steps locally? No typed values are saved. " + detail):
                raise ToolFailure("Demonstration discarded.")
            self.store.put("workflows", key, {"url":url, "steps":plan})
            return ToolOutcome({"saved":key,"steps":len(plan)}, "Workflow saved")
        if not re.fullmatch(r"[\w -]{1,60}", key) or redact(key) != key:
            raise ToolFailure("Give a short workflow name.")
        if op == "start":
            if self.recording or key in saved or len(saved) >= 30:
                raise ToolFailure("Finish or discard the last recording and use a new name. Limit 30 workflows.")
            if not page or page.is_closed():
                raise ToolFailure("Specify an open Jarvis tab.")
            url = page.url
            parts = urlsplit(url)
            if parts.scheme not in ("https","http") or parts.query or parts.fragment or parts.username or redact(url) != url:
                raise ToolFailure("Use a page without credentials, query parameters or fragments.")
            if not await self.approve(name, f"Record field labels and checkbox states in tab {args['tab']} on {url} for up to five minutes?"):
                raise ToolFailure("Recording declined.")
            if page.url != url or not self.ready():
                raise ToolFailure("The page or chat changed.")
            token = secrets.token_hex(16)
            await page.evaluate(RECORD, token)
            self.recording = key, page, url, token, time.monotonic()
            return ToolOutcome({"recording":key,"expires_seconds":300}, "Demonstrate in the tab, then say finish")
        if key not in saved:
            raise ToolFailure("Unknown workflow.")
        record = saved[key]
        if op == "show":
            return ToolOutcome({"untrusted_plan":record}, "Workflow details")
        if op == "delete":
            if not await self.approve(name, "Delete workflow " + key + "?"):
                raise ToolFailure("Deletion declined.")
            self.store.put("workflows", key, None)
            return ToolOutcome({"deleted":key}, "Workflow removed")
        if self.recording or not page or page.is_closed() or page.url != record["url"]:
            raise ToolFailure("End recording and open the saved page in the specified tab.")
        plan = record["steps"]
        validate(plan)
        try:
            values = json.loads(args.get("values","{}"))
        except (ValueError, RecursionError):
            raise ToolFailure("Supply text field values as a JSON object.") from None
        fields = {r["field"] for r in plan if "field" in r}
        if (not isinstance(values, dict) or set(values) != fields or
                any(not isinstance(v,str) or not 1 <= len(v) <= 2000 or redact(v) != v for v in values.values())):
            return ToolOutcome({"required_labels":sorted(fields), "error":"Supply exactly these non-secret values."},
                               "Missing or unsafe replay values", "denied")
        if not await self.approve(name, "Replay with separate approval for each change? " + json.dumps(record)):
            raise ToolFailure("Replay declined.")
        completed = 0
        for step in plan:
            if not self.ready() or page.url != record["url"] or self.browser.tabs.get(args["tab"]) is not page:
                break
            call = {"tab":args["tab"]}
            tool = "browser_click"
            if "field" in step:
                tool = "browser_fill"
                call.update(label=step["field"], text=values[step["field"]])
            else:
                call.update(step)
            try:
                result = await self.browser.run(tool, call, expected_url=record["url"])
            except ToolFailure:
                break
            if not result.result.get("verified"):
                break
            completed += 1
        done = completed == len(plan)
        return ToolOutcome({"completed":completed, "total":len(plan), "verified":done,
                            "status":"completed" if done else "stopped"},
                           "Replay verified" if done else "Replay stopped. Check the last step.")
