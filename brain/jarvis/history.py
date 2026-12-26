"""Private, local conversation archive. Only final chat messages and explicit picture previews go here.

The client chooses a random chat id. It is an SQL value, never a path. A chat survives provider,
process and socket changes; transport turn numbers do not. The index, text and pictures change in
the same transaction, including on delete. Calls run off the audio/event loop.
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator

from jarvis.lifecycle.turns import HeardTurn, REPLAY_TURNS

MAX_LINES = 300
MAX_IMAGES = 12
PAGE_SIZE = 50
STORAGE_ERRORS = (sqlite3.Error, OSError, UnicodeError)


class ChatStore:
    def __init__(self, state: Path) -> None:
        self.folder = state.expanduser() / "chats"

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.folder.is_symlink():
            raise OSError("Invalid chat folder")
        self.folder.chmod(0o700)
        file = self.folder / "history.sqlite3"
        if file.is_symlink():
            raise OSError("Invalid chat database")
        with closing(sqlite3.connect(file, timeout=2)) as db:
            file.chmod(0o600)
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            db.create_function("fold", 1, str.casefold)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS chats (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lines (
                    seq INTEGER PRIMARY KEY, chat TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    turn TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL,
                    cut INTEGER NOT NULL, image TEXT, UNIQUE(chat,turn)
                );
                CREATE INDEX IF NOT EXISTS by_chat ON lines(chat,seq);
            """)
            with db:
                yield db

    def save(self, chat: str, turn: str, role: str, text: str, cut: bool, image: str | None) -> None:
        if not text.strip() and not image and not cut:
            return
        now = time.time()
        title = " ".join(text.split())[:72] if role != "model" else ""
        with self._database() as db:
            db.execute("""INSERT INTO chats VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET
                title=CASE WHEN title='' THEN excluded.title ELSE title END, updated=excluded.updated""", (chat, title, now))
            db.execute("""INSERT INTO lines(chat,turn,role,text,cut,image) VALUES (?,?,?,?,?,?)
                ON CONFLICT(chat,turn) DO UPDATE SET text=excluded.text, cut=excluded.cut, image=excluded.image
                WHERE lines.cut=0""", (chat, turn, role, text, cut, image))
            db.execute("""DELETE FROM lines WHERE seq IN
                (SELECT seq FROM lines WHERE chat=? ORDER BY seq DESC LIMIT -1 OFFSET ?)""", (chat, MAX_LINES))
            if image:
                db.execute("""UPDATE lines SET image=NULL WHERE seq IN
                    (SELECT seq FROM lines WHERE chat=? AND image IS NOT NULL ORDER BY seq DESC LIMIT -1 OFFSET ?)""",
                           (chat, MAX_IMAGES))

    def recent(self, chat: str) -> list[HeardTurn]:
        """The same bounded, quoted text context as waking from standby. No automatic image uploads."""
        with self._database() as db:
            rows = db.execute("""SELECT role,text FROM lines WHERE chat=? AND text<>'' AND (role<>'model' OR image IS NULL)
                ORDER BY seq DESC LIMIT ?""", (chat, REPLAY_TURNS)).fetchall()
        return [HeardTurn("jarvis" if role == "model" else "user", text[:1000]) for role, text in reversed(rows)]

    def query(self, request: dict[str, Any]) -> list[dict[str, Any]]:
        action = request["action"]
        chat = request.get("chat", "")
        with self._database() as db:
            if action == "list":
                term = request.get("query", "").strip().casefold()
                rows = db.execute("""SELECT id,title,updated,(SELECT COUNT(*) FROM lines WHERE chat=id),
                    EXISTS(SELECT 1 FROM lines WHERE chat=id AND image IS NOT NULL) FROM chats
                    WHERE ?='' OR instr(fold(title),?) OR EXISTS(SELECT 1 FROM lines WHERE chat=id AND instr(fold(text),?))
                    ORDER BY updated DESC,id LIMIT ? OFFSET ?""", (term, term, term, PAGE_SIZE + 1, request.get("offset", 0))).fetchall()
                return [{"action": "list", "items": [
                    {"id": key, "title": title or "Untitled chat", "updated": at, "count": count, "pictures": bool(pics)}
                    for key, title, at, count, pics in rows[:PAGE_SIZE]
                ], "more": len(rows) > PAGE_SIZE}]
            if not chat or not db.execute("SELECT 1 FROM chats WHERE id=?", (chat,)).fetchone():
                return [{"action": "error", "error": "This conversation is no longer available."}]
            if action == "rename":
                title = " ".join(request.get("title", "").split())
                if not title:
                    return [{"action": "error", "error": "Enter a title for this conversation."}]
                db.execute("UPDATE chats SET title=? WHERE id=?", (title, chat))
            elif action == "delete":
                db.execute("DELETE FROM chats WHERE id=?", (chat,))
            elif action == "open":
                # Each picture gets its own bounded socket message.
                result = [{"action": "line", "chat": chat, "line": {
                    "id": str(seq), "role": role, "text": text, "cut": bool(cut), **({"image": image} if image else {})
                }} for seq, role, text, cut, image in db.execute(
                    "SELECT seq,role,text,cut,image FROM lines WHERE chat=? ORDER BY seq", (chat,))]
                return [*result, {"action": "open", "chat": chat}]
            return [{"action": action, "chat": chat}]
