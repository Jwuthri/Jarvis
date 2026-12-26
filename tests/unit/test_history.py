"""The local archive uses temporary state, simulated voice and pictures, never the user's chats."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from jarvis.history import ChatStore
from jarvis.live.base import Transcript
from jarvis.memory import MemoryStore
from jarvis.session import now_us
from tests.unit.test_session import until
from tests.unit.test_session_integration import LiveCase, READY, temporary_folder


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = ChatStore(self.root)

    def test_default_state_path_resolves_to_the_users_home_before_creating_files(self):
        with mock.patch.dict("os.environ", {"HOME": str(self.root)}):
            store = ChatStore(Path("~/.jarvis"))
            self.assertEqual(store.folder, self.root / ".jarvis" / "chats")
            store.query({"action": "list"})
            self.assertTrue((self.root / ".jarvis/chats/history.sqlite3").is_file())

    def test_saved_pictures_search_rename_and_delete_survive_restart(self):
        self.store.save("one", "1", "typed", " Describe   this ", False, "/9j/2Q==")
        self.store.save("one", "2", "model", "Zürich + 25%", False, None)
        self.store.save("two", "1", "typed", "Other chat", False, None)
        store = ChatStore(self.root)
        for word in ("ZÜRICH", "%", "describe"):
            items = store.query({"action": "list", "query": word})[0]["items"]
            self.assertEqual([item["title"] for item in items], ["Describe this"])
            self.assertEqual(items[0]["count"], 2)
            self.assertTrue(items[0]["pictures"])
        self.assertEqual(store.query({"action": "open", "chat": "one"})[0]["line"]["image"], "/9j/2Q==")
        store.query({"action": "rename", "chat": "one", "title": "My city"})
        store.save("one", "3", "typed", "Go on", False, None)
        self.assertEqual(store.query({"action": "list"})[0]["items"][0]["title"], "My city")
        store.query({"action": "delete", "chat": "one"})
        self.assertEqual(store.recent("one"), [])
        self.assertEqual(len(store.recent("two")), 1)
        self.assertEqual((store.folder.stat().st_mode & 0o777), 0o700)
        self.assertEqual(((store.folder / "history.sqlite3").stat().st_mode & 0o777), 0o600)

    def test_limits_and_interrupted_reply(self):
        with mock.patch("jarvis.history.MAX_LINES", 4), mock.patch("jarvis.history.MAX_IMAGES", 1):
            for i in range(6):
                self.store.save("one", str(i), "typed", str(i), False, "/9j/2Q==")
            self.store.save("one", "7", "model", "Long reply", False, None)
            self.store.save("one", "7", "model", "Long", True, None)
            self.store.save("one", "7", "model", "Long reply", False, None)
        rows = [r["line"] for r in self.store.query({"chat": "one", "action": "open"})[:-1]]
        self.assertEqual([r["text"] for r in rows], ["3", "4", "5", "Long"])
        self.assertEqual(sum("image" in r for r in rows), 1)
        self.assertTrue(rows[-1]["cut"])


class HistoryTests(LiveCase):
    async def test_open_and_continue_without_replaying_images_or_acting(self):
        store = ChatStore(temporary_folder(self))
        self.make_session(script=[READY], options={"history": store})
        link = await self.attach()
        self.assertTrue(link.messages("welcome")[0]["caps"]["history"])
        await self.text(link, {"type": "live.start", "chat": "a"})
        await link.wait_state("listening")
        await self.text(link, {"type": "text", "text": "What is this?", "image": "/9j/2Q=="})
        await until(lambda: ("What is this?", "user") in self.backend.texts)
        self.backend._emit(Transcript(role="model", text="A tree", final=True, recv_t_us=now_us()))
        await until(lambda: link.messages("transcript"))
        self.backend._emit(Transcript(role="user", text="partial", final=False, recv_t_us=now_us()))
        await self.text(link, {"type": "live.stop"})
        await self.text(link, {"type": "history.request", "request": "1", "action": "open", "chat": "a"})
        rows = link.messages("history.result")
        self.assertEqual([r["action"] for r in rows], ["line", "line", "open"])
        self.assertEqual(rows[0]["line"]["image"], "/9j/2Q==")
        self.assertEqual(rows[1]["line"]["text"], "A tree")
        await self.text(link, {"type": "live.start", "chat": "a"})
        await until(lambda: self.backend.texts)
        self.assertEqual(len(self.backend.texts), 1)
        text, kind = self.backend.texts[0]
        self.assertEqual(kind, "context")
        self.assertIn("A tree", text)
        self.assertNotIn("partial", text)
        self.assertEqual(self.backend.image_sizes, [])
        await self.text(link, {"type": "live.stop"})
        await self.text(link, {"type": "live.start", "chat": "b", "fresh": True})
        await until(lambda: self.backend.config is not None)
        self.assertEqual(self.backend.texts, [])

    async def test_temporary_prevents_archive_memory_and_summary(self):
        root = temporary_folder(self)
        store = ChatStore(root)
        memory = MemoryStore(root)
        memory.add("Old detail")
        summary = mock.AsyncMock()
        self.make_session(script=[READY], options={"history": store, "memory": memory, "summary_model": summary})
        link = await self.attach()
        await self.text(link, {"type": "live.start", "chat": "private", "temporary": True})
        await link.wait_state("listening")
        self.assertNotIn("Old detail", self.backend.config.instructions)
        self.assertNotIn("remember", [t["name"] for t in self.backend.config.tools])
        await self.text(link, {"type": "text", "text": "A temporary note"})
        await until(lambda: self.backend.texts)
        self.call("save", "remember", {"fact": "A temporary note"})
        await self.result("save")
        await self.text(link, {"type": "live.stop"})
        await self.session.close()
        self.assertFalse(store.folder.exists())
        self.assertEqual([f.text for f in memory.facts()], ["Old detail"])
        self.assertFalse(summary.mock_calls)

    async def test_storage_failure_is_reported_and_voice_continues(self):
        store = ChatStore(temporary_folder(self))
        store.folder.touch()
        self.make_session(script=[READY], options={"history": store})
        link = await self.attach()
        await self.text(link, {"type": "live.start", "chat": "a"})
        await link.wait_state("listening")
        self.assertEqual(link.errors(), ["history_failed"])
        await self.text(link, {"type": "history.request", "request": "a", "action": "list"})
        self.assertEqual(link.messages("history.result")[0]["action"], "error")
