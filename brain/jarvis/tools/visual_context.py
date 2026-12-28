"""Window-scoped on-device OCR and semantic search for explicitly paired apps."""
import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import Any

from jarvis.control.driver import WindowArea
from jarvis.control.native_capture import OffscreenWindow, WindowFilter, capture
from jarvis.tools.registry import ToolFailure
from jarvis.worker.redact import redact


def marked(lines: list[str], project: str) -> str:
    """Only matching, complete lines. Never concatenate unmarked neighbouring content."""
    pattern = re.compile(rf"^{re.escape(project)}\s*[:|–—-]\s*(.+)$", re.I)
    result = []
    for line in lines:
        match = pattern.fullmatch(line.strip())
        if match and len(line) <= 220 and line.isprintable() and redact(line) == line:
            result.append(match[1])
    return " ".join(result[:3])


def recognize(jpeg: bytes) -> list[str]:
    import objc
    from Foundation import NSBundle, NSData

    NSBundle.bundleWithPath_("/System/Library/Frameworks/Vision.framework").load()
    request = objc.lookUpClass("VNRecognizeTextRequest").alloc().init()
    request.setRecognitionLanguages_(["en-US"])
    request.setUsesLanguageCorrection_(False)
    data = NSData.dataWithBytes_length_(jpeg, len(jpeg))
    handler = objc.lookUpClass("VNImageRequestHandler").alloc().initWithData_options_(data, {})
    if not handler.performRequests_error_([request], objc.NULL):
        raise ToolFailure("On-device text recognition failed.")
    return [str(candidate.string()) for item in request.results() for candidate in item.topCandidates_(1)
            if candidate.confidence() >= .5]


def matching_window(windows, bounds, title: str, names: dict[int, str], pinned: int | None):
    """Reconcile logical AX geometry and animated window-server geometry within one PID."""
    if not bounds:
        return None
    aligned = [w for w in windows if (w.origin, w.size) == bounds]
    if len(aligned) == 1:
        match = aligned[0]
    else:
        # Browsers sometimes add a profile or application suffix to the AX title.
        def same_label(label):
            return label and (label == title or any(title.startswith(label + sep)
                                                   for sep in (" - ", " – ", " — ")))
        matches = [w for w in windows if same_label(names.get(w.window_id))]
        if len(matches) != 1:
            return None
        match = matches[0]
    if pinned is not None and pinned != match.window_id:
        raise ToolFailure("The approved window was replaced.")
    return WindowArea(match.window_id, *bounds)


class WindowUnavailable(ToolFailure):
    """No onscreen surface for the current project window."""


@dataclass
class WindowReader:
    """Bound to a single window. A different tab title, lock or replacement invalidates the pair."""
    target: Any
    project: str
    number: int | None = None
    filters: WindowFilter = field(default_factory=WindowFilter)
    long_edge: int = 1280
    digest: bytes = b""
    text: str = ""
    title: str | None = None

    def _area(self, attempts: int = 5):
        import Quartz
        from jarvis.control.macos_background import Accessibility, WindowList
        from jarvis.tools.ambient import check_target

        check_target(self.target)
        if not Quartz.CGPreflightScreenCaptureAccess():
            raise ToolFailure("Screen Recording access is required for a visual watch.")
        ax = Accessibility()
        with ax._owned(ax.application(self.target.pid)) as app, ax._value(app, "AXMainWindow") as w:
            title = ax.text_attribute(w, "AXTitle") if w and ax.pid(w) == self.target.pid else None
            if not title or not re.search(rf"(?<!\w){re.escape(self.project)}(?!\w)", title, re.I):
                raise ToolFailure("Both main window titles must contain the project name.")
            if self.title is not None and self.title != title:
                raise ToolFailure("The approved window title changed.")
            self.title = title
            bounds = ax.main_window_bounds(app)
        windows = [i.area for i in WindowList().windows() if i.pid == self.target.pid
                   and i.layer == 0 and i.alpha > 0]
        match = matching_window(windows, bounds, title, {}, self.number)
        if not match and windows:
            names = {}
            for candidate in windows:
                info = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow,
                                                         candidate.window_id)
                if info and info[0].get(Quartz.kCGWindowOwnerPID) == self.target.pid:
                    names[candidate.window_id] = info[0].get(Quartz.kCGWindowName, "")
            match = matching_window(windows, bounds, title, names, self.number)
        if match:
            return match
        if attempts > 1:
            time.sleep(.08)
            return self._area(attempts - 1)
        if not windows:
            raise WindowUnavailable("The approved window is off screen.")
        raise ToolFailure("Cannot verify the approved window.")

    def read(self) -> str:
        import objc
        with objc.autorelease_pool():
            area = self._area()
            self.number = area.window_id
            self.filters.bind(area)
            try:
                jpeg, _ = capture(area.window_id, self.long_edge, 88, filters=self.filters)
            except (TimeoutError, OffscreenWindow, RuntimeError):
                # A Space transition can invalidate the cached ScreenCaptureKit filter.
                # Retry once with a fresh filter only after revalidating the original ID.
                if self._area() != area:
                    raise ToolFailure("Window changed while waiting for capture.") from None
                self.filters.bind(None)
                self.filters.bind(area)
                jpeg, _ = capture(area.window_id, self.long_edge, 88, filters=self.filters, timeout=1.5)
            if self._area() != area:
                raise ToolFailure("The approved window moved during capture.")
            digest = hashlib.sha256(jpeg).digest()
            if self.digest != digest:
                self.text = marked(recognize(jpeg), self.project)
                self.digest = digest
            return self.text


def nearest(rows: list[dict], query: str, limit: int = 24) -> list[dict]:
    """Rank recent scoped memories locally. If embeddings aren't installed use lexical candidates."""
    import objc
    from Foundation import NSBundle

    with objc.autorelease_pool():
        NSBundle.bundleWithPath_("/System/Library/Frameworks/NaturalLanguage.framework").load()
        embedding = objc.lookUpClass("NLEmbedding").sentenceEmbeddingForLanguage_("en")
        terms = set(query.casefold().split())

        def distance(row):
            text = row.get("update") or f"{row['activity']} {row['state']}"
            if embedding:
                return embedding.distanceBetweenString_andString_distanceType_(query, text, 0)
            return -len(terms.intersection(text.casefold().split()))

        return sorted(reversed(rows), key=distance)[:limit]


def event_text(row: dict) -> str:
    return row.get("update") or f"{row['activity']} {row['state']}"


class SemanticIndex:
    """Session-only cache. No raw observations or embeddings in the cache keys."""
    def __init__(self):
        self.vectors: dict[bytes, list[float]] = {}

    async def rank(self, rows: list[dict], query: str) -> list[dict]:
        from openai import AsyncOpenAI

        texts = [event_text(r) for r in rows]
        keys = [hashlib.sha256(text.encode()).digest() for text in texts]
        missing = {k: t for k, t in zip(keys, texts) if k not in self.vectors}
        async with AsyncOpenAI(timeout=4, max_retries=0) as client:
            response = await client.embeddings.create(model="text-embedding-3-small", dimensions=512,
                                                      input=[query, *missing.values()])
        needle, *vectors = (item.embedding for item in response.data)
        if len(self.vectors) + len(missing) > 500:
            self.vectors = {k: self.vectors[k] for k in keys if k in self.vectors}
        self.vectors.update(zip(missing, vectors, strict=True))

        def similarity(i):
            return sum(x*y for x, y in zip(needle, self.vectors[keys[i]], strict=True))

        order = sorted(reversed(range(len(rows))), key=similarity, reverse=True)
        return [rows[i] for i in order[:6]]
