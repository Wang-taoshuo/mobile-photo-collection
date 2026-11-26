import base64
import hashlib
import http.client
import json
import sqlite3
import struct
import tempfile
import threading
import unittest
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from server import make_server


def swatch(rgb):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0" + bytes(rgb))) + chunk(b"IEND", b""))


def photo(previous=0, item="circle", step="cream", rgb=(50, 100, 80)):
    return {"attempt": str(uuid.uuid4()), "item": item, "step": step, "previous": previous,
            "image": base64.b64encode(swatch(rgb)).decode()}


class StationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "test.sqlite"
        self.start()
        self.addCleanup(self.stop)
        self.a = self.session()
        self.b = self.session()

    def start(self):
        self.server = make_server(self.database, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, path, cookie="", body=None, headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            connection.request("GET" if body is None else "POST", "/api/" + path,
                               json.dumps(body) if body is not None else None,
                               {"Content-Type": "application/json", "Cookie": cookie, **(headers or {})})
            response = connection.getresponse()
            return response.status, json.loads(response.read()), response.getheader("Set-Cookie")
        finally:
            connection.close()

    def session(self):
        status, _, cookie = self.request("session", body={})
        self.assertEqual(status, 200)
        return cookie.split(";")[0]

    def claim(self, cookie, item="circle"):
        return self.request("claim", cookie, {"item": item})[0]

    def state(self, cookie):
        return self.request("state", cookie)[1]

    def test_exclusive_claim_and_handover(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(self.claim, [self.a, self.b]))
        self.assertEqual(sorted(codes), [200, 409])
        winner, other = (self.a, self.b) if codes[0] == 200 else (self.b, self.a)
        self.assertEqual(self.claim(winner, "square"), 409)
        self.assertEqual(self.request("return", other, {"item": "circle"})[0], 409)
        self.assertEqual(self.request("return", winner, {"item": "circle"})[0], 200)
        self.assertEqual(self.claim(other), 200)

    def test_replay_after_commit_even_after_handover(self):
        self.claim(self.a)
        packet = photo()
        _, first, _ = self.request("photo", self.a, packet)
        self.request("return", self.a, {"item": "circle"})
        self.claim(self.b)
        status, replay, _ = self.request("photo", self.a, packet)
        self.assertEqual((status, replay), (200, first))
        self.assertEqual((self.state(self.a)["done"], self.state(self.b)["done"]), (1, 0))
        self.assertEqual(self.request("photo", self.a, {**packet, "step": "slate"})[0], 409)

    def test_concurrent_retry_and_retake_preserve_bytes(self):
        self.claim(self.a)
        first, second = photo(), photo(previous=1, rgb=(115, 80, 60))
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: self.request("photo", self.a, first)[:2], range(2)))
        self.assertEqual(replies[0], replies[1])
        self.assertEqual(replies[0][0], 200)
        self.assertEqual(self.request("photo", self.a, second)[0], 200)
        self.assertEqual(self.request("photo", self.a, photo(previous=1))[0], 409)
        self.assertEqual(self.state(self.a)["done"], 1)
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute("SELECT version, image, digest FROM pictures ORDER BY version").fetchall()
        expected = [base64.b64decode(p["image"]) for p in (first, second)]
        self.assertEqual(rows, [(i, data, hashlib.sha256(data).hexdigest()) for i, data in enumerate(expected, 1)])

    def test_restart_preserves_pending_work_and_session(self):
        self.claim(self.a)
        self.request("photo", self.a, photo())
        saved = self.state(self.a)
        self.stop()
        self.start()
        self.assertEqual(self.state(self.a), saved)
        self.assertEqual(self.claim(self.b), 409)

    def test_owner_isolation_and_local_origin(self):
        self.claim(self.a)
        self.assertEqual(self.request("photo", self.b, photo())[0], 409)
        self.assertEqual(self.request("state")[0], 401)
        self.assertEqual(self.request("session", body={}, headers={"Origin": "https://example.invalid"})[0], 403)
        self.assertEqual(self.request("state", self.a, headers={"Host": "example.invalid"})[0], 403)
        self.assertNotEqual(self.state(self.a)["queue_owner"], self.state(self.b)["queue_owner"])
        self.assertEqual(self.request("photo", self.a, {**photo(), "image": "invalid"})[0], 400)


if __name__ == "__main__":
    unittest.main()
