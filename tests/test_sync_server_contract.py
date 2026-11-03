"""客户端自动同步与真实服务端的进程内契约测试。"""
import contextlib
import os
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from _paths import server_dir

SERVER_DIR = server_dir()
if not SERVER_DIR:
    raise unittest.SkipTest("未找到服务端仓库；设置 CLIPSYNC_SERVER_DIR 可运行契约测试")
sys.path.insert(0, SERVER_DIR)

from fastapi.testclient import TestClient
from clipsync.api import App
from clipsync.config import Config
from clipsync.db import init_db
from clipsync_core import framing
from clipsync_core.client import ClipSyncClient


class RecordingSession:
    def __init__(self, client):
        self.client = client
        self.requests = []

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        return self.client.request(method, url, **kwargs)


class SyncServerContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="clipsync-contract-")
        self.addCleanup(self.tmp.cleanup)
        cfg = Config({"data_dir": self.tmp.name, "server_secret": "test-secret",
                      "kdf_min_iterations": 100000,
                      "rate_limit": {"register_per_minute": 100, "upload_per_minute": 100}})
        cfg._derive_paths()
        init_db(cfg["db_path"])
        self.cfg = cfg
        self.http = TestClient(App(cfg).app, base_url="https://testserver")
        self.addCleanup(self.http.close)
        self.session = RecordingSession(self.http)
        self.a = self.make_client("device-a")
        self.b = self.make_client("device-b")
        self.other = self.make_client("device-c")
        self.a.register("contract-user", "test-password", iterations=100000)
        self.b.login("contract-user", "test-password")
        self.other.register("other-user", "test-password", iterations=100000)

    def make_client(self, device):
        client = ClipSyncClient("https://testserver", device_id=device, device_name=device)
        client.session.close()
        client.session = self.session
        return client

    def test_sync_filters_orders_and_decrypts(self):
        old = self.a.upload(framing.KIND_TEXT, b"legacy", item_id="legacy-item")
        remote = self.b.upload(framing.KIND_TEXT, "远端内容".encode(),
                               mime="text/plain", item_id="remote-item")
        own = self.a.upload(framing.KIND_TEXT, b"own", item_id="own-item")
        other = self.other.upload(framing.KIND_TEXT, b"other", item_id="other-item")
        with contextlib.closing(sqlite3.connect(self.cfg["db_path"])) as conn:
            base = int(time.time()) - 20
            for index, item in enumerate((old, remote, own, other)):
                conn.execute("UPDATE items SET created_at=? WHERE id=?", (base + index, item.id))
            conn.execute("UPDATE items SET source_device_id=NULL, source_client=NULL WHERE id=?", (old.id,))
            conn.commit()

        self.session.requests.clear()
        items = self.a.list_items_for_sync(limit=20)
        self.assertEqual(len(self.session.requests), 1)
        method, url, kwargs = self.session.requests[0]
        self.assertEqual((method, url), ("GET", "https://testserver/api/v1/items/for-sync"))
        self.assertEqual(kwargs["params"], {"limit": 20})
        self.assertEqual(kwargs["headers"]["X-CS-Device-Id"], "device-a")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + self.a.state.token)
        self.assertEqual([item.id for item in items], [remote.id, old.id])
        self.assertEqual([item.id for item in self.a.list_items_for_sync(limit=1)], [remote.id])
        payload = self.a.download(items[0].id)
        self.assertEqual(payload.kind, framing.KIND_TEXT)
        self.assertEqual(payload.mime, "text/plain")
        self.assertEqual(payload.body, "远端内容".encode())
        self.assertEqual(self.a.download(items[1].id).body, b"legacy")
        self.assertEqual([item.id for item in self.b.list_items_for_sync()], [own.id, old.id])
        self.assertEqual(self.other.list_items_for_sync(), [])


if __name__ == "__main__":
    unittest.main()
