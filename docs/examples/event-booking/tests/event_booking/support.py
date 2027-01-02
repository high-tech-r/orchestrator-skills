"""テスト共通: 一時 DB で本物のサーバーを起動し、画面の項目を読み取る。"""
import http.client
import re
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path

from src import db
from src.server import BookingServer

ITEM = re.compile(r'<li class="event" data-event-id="(\d+)">(.*?)</li>', re.DOTALL)
FIELD = re.compile(r'<h2>(.*?)</h2>|<p class="(date|capacity|remaining)(?: full)?">(.*?)</p>')


def parse_events(html: str) -> list[dict[str, str]]:
    """各項目の全フィールドを取り出す。"""
    events = []
    for event_id, body in ITEM.findall(html):
        fields = {"id": event_id}
        for title, css, value in FIELD.findall(body):
            fields[css or "title"] = value or title
        events.append(fields)
    return events


class ServerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.db_path = str(self.folder / "test.sqlite3")
        db.init_db(self.db_path)
        self.server = BookingServer(("127.0.0.1", 0), self.db_path)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None):
        """(ステータス, ヘッダー, 本文) を返す。"""
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)) as conn:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.headers, response.read().decode("utf-8")

    def execute(self, sql: str, params: tuple = ()) -> None:
        with closing(db.connect(self.db_path)) as conn:
            conn.execute(sql, params)

    def booked(self, db_path: str | None = None) -> list[int]:
        with closing(db.connect(db_path or self.db_path)) as conn:
            rows = conn.execute("SELECT COUNT(*) FROM bookings GROUP BY event_id ORDER BY event_id").fetchall()
        return [count for (count,) in rows]

    def add_booking(self, event_id: int) -> None:
        self.execute("INSERT INTO bookings (event_id, name) VALUES (?, '追加')", (event_id,))
