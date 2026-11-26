"""A loopback-only, dependency-free photo collection demo."""

import argparse
import base64
import binascii
import hashlib
import json
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID


ROOT = Path(__file__).resolve().parent
ITEMS = {"circle": "圓形色卡", "square": "方形色卡"}
STEPS = {"cream": "米色底紙", "slate": "灰色底紙"}
STATIC = {
    "/": ("index.html", "text/html"),
    "/app.mjs": ("app.mjs", "text/javascript"),
    "/outbox.mjs": ("outbox.mjs", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
MAX_REQUEST = 1_500_000


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS people (
                id INTEGER PRIMARY KEY, token TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS custody (
                item TEXT PRIMARY KEY, owner INTEGER NOT NULL UNIQUE REFERENCES people(id)
            );
            CREATE TABLE IF NOT EXISTS pictures (
                owner INTEGER NOT NULL REFERENCES people(id),
                attempt TEXT NOT NULL, item TEXT NOT NULL, step TEXT NOT NULL,
                version INTEGER NOT NULL, received TEXT NOT NULL,
                digest TEXT NOT NULL, image BLOB NOT NULL,
                PRIMARY KEY(owner, attempt), UNIQUE(owner, item, step, version)
            );
        """)


@contextmanager
def transaction(path, *, write=False):
    with closing(sqlite3.connect(path, timeout=8)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db


def history(db, owner):
    return [dict(row) for row in db.execute(
        "SELECT item, step, version, digest, received FROM pictures "
        "WHERE owner=? ORDER BY rowid DESC", (owner,)
    )]


def state(db, owner):
    rows = history(db, owner)
    token = db.execute("SELECT token FROM people WHERE id=?", (owner,)).fetchone()[0]
    done = {(r["item"], r["step"]) for r in rows}
    holders = dict(db.execute("SELECT item, owner FROM custody"))
    items = [
        {"id": key, "name": name, "mine": holders.get(key) == owner,
         "busy": key in holders, "done": sum((key, step) in done for step in STEPS)}
        for key, name in ITEMS.items()
    ]
    return {"owner": owner, "queue_owner": hashlib.sha256(token.encode()).hexdigest(),
            "items": items, "steps": STEPS, "versions": rows,
            "done": len(done), "total": len(ITEMS) * len(STEPS)}


def submit(db, owner, body):
    item, step = body.get("item"), body.get("step")
    attempt, previous = body.get("attempt"), body.get("previous")
    try:
        if not isinstance(attempt, str) or str(UUID(attempt)) != attempt:
            raise ValueError()
        if type(previous) is not int or previous < 0 or item not in ITEMS or step not in STEPS:
            raise ValueError()
        image = base64.b64decode(body["image"], validate=True)
        if not image.startswith(b"\x89PNG\r\n\x1a\n") or not image.endswith(b"IEND\xaeB\x60\x82"):
            raise ValueError()
    except (KeyError, ValueError, TypeError, binascii.Error):
        raise Problem(400, "無法辨識影像或任務。") from None
    digest = hashlib.sha256(image).hexdigest()
    prior = db.execute("SELECT * FROM pictures WHERE owner=? AND attempt=?", (owner, attempt)).fetchone()
    if prior:
        if (prior["item"], prior["step"], prior["version"], prior["digest"]) != (item, step, previous + 1, digest):
            raise Problem(409, "同一次傳送的內容不一致。")
        return {"attempt": attempt, "version": prior["version"], "digest": digest}
    if not db.execute("SELECT 1 FROM custody WHERE owner=? AND item=?", (owner, item)).fetchone():
        raise Problem(409, "請先領取這張色卡。")
    current = db.execute("SELECT COALESCE(MAX(version), 0) FROM pictures WHERE owner=? "
                         "AND item=? AND step=?", (owner, item, step)).fetchone()[0]
    if current != previous:
        raise Problem(409, "收件版本已變更，請先核對收件紀錄。")
    received = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.execute("INSERT INTO pictures VALUES(?,?,?,?,?,?,?,?)",
               (owner, attempt, item, step, current + 1, received, digest, image))
    return {"attempt": attempt, "version": current + 1, "digest": digest}


class Handler(BaseHTTPRequestHandler):
    server_version = "PhotoDemo"

    def reply(self, status, payload, kind="application/json", cookie=None):
        if kind == "application/json":
            payload = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind + ("; charset=utf-8" if kind != "image/png" else ""))
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
        if cookie:
            self.send_header("Set-Cookie", f"photo_demo={cookie}; HttpOnly; SameSite=Strict; Path=/; Max-Age=604800")
        self.end_headers()
        self.wfile.write(payload)

    def handle_request(self, post):
        port = self.server.server_address[1]
        host = self.headers.get("Host", "")
        if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            raise Problem(403, "此示範僅開放本機。")
        origin = self.headers.get("Origin")
        if post and origin is not None and origin != "http://" + host:
            raise Problem(403, "來源不符。")
        path = urlsplit(self.path).path
        if not post and path in STATIC:
            file, kind = STATIC[path]
            return self.reply(200, (ROOT / "web" / file).read_bytes(), kind)
        if (post and path not in {"/api/session", "/api/claim", "/api/return", "/api/photo"}
                or not post and path != "/api/state"):
            raise Problem(404, "找不到頁面。")
        body = {}
        if post:
            if self.headers.get_content_type() != "application/json":
                raise Problem(415, "請使用 JSON。")
            try:
                size = int(self.headers.get("Content-Length", "-1"))
                if not 0 < size <= MAX_REQUEST:
                    raise Problem(413, "傳送資料大小不符。")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError()
            except (ValueError, UnicodeError):
                raise Problem(400, "資料格式有誤。") from None

        jar = SimpleCookie()
        jar.load(self.headers.get("Cookie", ""))
        token = jar["photo_demo"].value if "photo_demo" in jar else ""
        new_cookie = None
        with transaction(self.server.database, write=post) as db:
            person = db.execute("SELECT id FROM people WHERE token=?", (token,)).fetchone()
            if person:
                owner = person["id"]
            elif path == "/api/session":
                new_cookie = secrets.token_urlsafe(32)
                owner = db.execute("INSERT INTO people(token) VALUES(?)", (new_cookie,)).lastrowid
            else:
                raise Problem(401, "請重新開啟示範。")
            if path == "/api/photo":
                result = submit(db, owner, body)
            else:
                if path in {"/api/claim", "/api/return"}:
                    item = body.get("item")
                    if not isinstance(item, str) or item not in ITEMS:
                        raise Problem(400, "色卡不存在。")
                    held = db.execute("SELECT owner FROM custody WHERE item=?", (item,)).fetchone()
                    if path == "/api/claim" and not (held and held["owner"] == owner):
                        if held or db.execute("SELECT 1 FROM custody WHERE owner=?", (owner,)).fetchone():
                            raise Problem(409, "色卡已被領取，請先更新使用情形。")
                        db.execute("INSERT INTO custody VALUES(?,?)", (item, owner))
                    if path == "/api/return":
                        if not held or held["owner"] != owner:
                            raise Problem(409, "這張色卡目前不在你手上。")
                        db.execute("DELETE FROM custody WHERE item=? AND owner=?", (item, owner))
                result = state(db, owner)
        # An ACK is only sent after the transaction above has committed.
        self.reply(200, result, cookie=new_cookie)

    def dispatch(self, post=False):
        try:
            self.handle_request(post)
        except Problem as exc:
            self.reply(exc.status, {"error": str(exc)})
        except sqlite3.OperationalError:
            self.reply(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "收件暫時無法完成，請重試。"})

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch(post=True)


def make_server(database, port):
    database = Path(database)
    initialize(database)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.database = database
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8040)
    parser.add_argument("--database", type=Path, default=ROOT / ".demo-data" / "collection.sqlite3")
    args = parser.parse_args()
    with make_server(args.database, args.port) as httpd:
        print(f"Open http://127.0.0.1:{httpd.server_address[1]}  (Ctrl+C to stop)", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
