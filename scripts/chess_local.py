"""Serve only the chess lab on loopback, without starting a voice provider."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "web" / "chess"
FILES = {"/chess/" + name: name for name in (
    "index.html", "style.css", "rules.js", "game.js", "pieces.js", "app.js", "LICENSE.chess-js",
)}
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") not in ("127.0.0.1:8792", "localhost:8792"):
            return self.send_error(403)
        if self.path in ("/", "/chess", "/chess/"):
            self.send_response(302)
            self.send_header("Location", "/chess/index.html")
            self.end_headers()
            return
        name = FILES.get(self.path)
        if not name:
            return self.send_error(404)
        path = ROOT / name
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", TYPES.get(path.suffix, "text/plain") + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8792), Handler) as server:
        print("Jarvis Chess at http://127.0.0.1:8792/chess/index.html", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
