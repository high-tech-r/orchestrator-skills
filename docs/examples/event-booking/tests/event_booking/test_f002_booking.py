"""F-002 のテスト（docs/test_spec/F-002.md）。"""
import re
import socket
import sqlite3
import threading
import unittest
from collections import Counter
from contextlib import closing
from unittest import mock
from urllib.parse import urlencode

from src import db
from support import ServerTestCase, parse_events

FORM = re.compile(r'<form method="post" action="([^"]+)">(.*?)</form>', re.DOTALL)
SAMPLES = [5, 7, 8]


class FailingCommit(sqlite3.Connection):
    """COMMIT だけが失敗する接続。"""

    def execute(self, sql, *args):
        if sql == "COMMIT":
            raise sqlite3.OperationalError("disk I/O error")
        return super().execute(sql, *args)


class BookingTests(ServerTestCase):
    def post(self, event_id: int, body: str, headers: dict[str, str] | None = None):
        """(ステータス, 本文) を返す。"""
        headers = {"Content-Type": "application/x-www-form-urlencoded"} | (headers or {})
        status, _, html = self.request("POST", f"/events/{event_id}/bookings", body.encode(), headers)
        return status, html

    def book(self, event_id: int, name: str):
        return self.post(event_id, urlencode({"name": name}))

    def last_booking(self) -> tuple[int, str]:
        with closing(db.connect(self.db_path)) as conn:
            return conn.execute("SELECT event_id, name FROM bookings ORDER BY id DESC LIMIT 1").fetchone()

    def assert_rejected(self, result: tuple[int, str], status: int, reason: str) -> None:
        self.assertEqual(result[0], status)
        self.assertIn(reason, result[1])
        self.assertNotIn("受け付けました", result[1])
        self.assertEqual(self.booked(), SAMPLES)

    def test_TC_F002_001_booking_is_saved_and_shown(self):
        status, html = self.book(2, "見本さくら")
        self.assertEqual(status, 201)
        self.assertIn("<h1>申し込みを受け付けました</h1>", html)
        self.assertIn("「手づくりパン教室」に「見本さくら」で申し込みました。", html)
        self.assertEqual(self.last_booking(), (2, "見本さくら"))
        self.assertEqual(self.booked(), [5, 8, 8])
        _, _, page = self.request("GET", "/")
        self.assertEqual([e["remaining"] for e in parse_events(page)], ["残り15人", "残り2人", "満席"])

    def test_TC_F002_002_forms_only_for_open_events(self):
        _, _, html = self.request("GET", "/")
        forms = FORM.findall(html)
        self.assertEqual([action for action, _ in forms], ["/events/1/bookings", "/events/2/bookings"])
        self.assertEqual(html.count("<form"), 2)
        for _, body in forms:
            self.assertEqual(re.findall(r'<(?:input|select|textarea)\b[^>]*\bname="([^"]+)"', body), ["name"])
            self.assertEqual(len(re.findall(r"<(?:input|select|textarea)\b", body)), 1)
            self.assertIn("見本用です。本名は入力しないでください", body)

    def test_TC_F002_003_same_name_counts_twice(self):
        self.assertEqual(self.book(1, "見本")[0], 201)
        self.assertEqual(self.book(1, "見本")[0], 201)
        self.assertEqual(self.booked(), [7, 7, 8])

    def test_TC_F002_004_outer_spaces_are_removed(self):
        self.assertEqual(self.book(1, "\u3000見本\u3000たろう ")[0], 201)
        self.assertEqual(self.last_booking(), (1, "見本\u3000たろう"))

    def test_TC_F002_005_full_event_is_rejected(self):
        self.assert_rejected(self.book(3, "見本"), 409, "満席")

    def test_TC_F002_006_empty_name(self):
        self.assert_rejected(self.book(1, ""), 400, "名前を入力してください")

    def test_TC_F002_007_blank_name(self):
        self.assert_rejected(self.book(1, " \u3000 "), 400, "名前を入力してください")

    def test_TC_F002_008_missing_name(self):
        self.assert_rejected(self.post(1, "other=1"), 400, "名前を入力してください")

    def test_TC_F002_009_control_character(self):
        self.assert_rejected(self.book(1, "見\x00本"), 400, "使えない文字")

    def test_TC_F002_010_unknown_event(self):
        self.assert_rejected(self.book(99, "見本"), 404, "ページが見つかりません")

    def test_TC_F002_011_invalid_utf8(self):
        self.assert_rejected(self.post(1, "name=%FF"), 400, "読み取れませんでした")

    def test_TC_F002_012_truncated_body(self):
        with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=10) as sock:
            sock.sendall(b"POST /events/1/bookings HTTP/1.1\r\nHost: x\r\nContent-Length: 30\r\n\r\nname=sample")
            sock.shutdown(socket.SHUT_WR)
            response = b"".join(iter(lambda: sock.recv(4096), b"")).decode()
        self.assert_rejected((int(response.split()[1]), response), 400, "読み取れませんでした")

    def test_TC_F002_013_invalid_content_length(self):
        self.assert_rejected(self.post(1, "", {"Content-Length": "abc"}), 400, "読み取れませんでした")

    def test_TC_F002_014_post_to_other_path(self):
        status, _, html = self.request("POST", "/", b"name=x")
        self.assert_rejected((status, html), 404, "ページが見つかりません")

    def test_TC_F002_015_fifty_characters(self):
        name = "あ" * 49 + "😀"
        self.assertEqual(self.book(1, name)[0], 201)
        self.assertEqual(self.last_booking(), (1, name))

    def test_TC_F002_016_fifty_one_characters(self):
        self.assert_rejected(self.book(1, "あ" * 51), 400, "50文字以内")

    def test_TC_F002_017_last_seat(self):
        self.assertEqual([self.book(2, "見本")[0] for _ in range(4)], [201, 201, 201, 409])
        self.assertEqual(self.booked(), [5, 10, 8])
        _, _, html = self.request("GET", "/")
        self.assertEqual(parse_events(html)[1]["remaining"], "満席")
        self.assertEqual([action for action, _ in FORM.findall(html)], ["/events/1/bookings"])

    def test_TC_F002_018_body_too_large(self):
        self.assert_rejected(self.post(1, "name=" + "a" * (16_385 - 5)), 413, "大きすぎます")

    def test_TC_F002_019_html_is_escaped(self):
        name = "<script>alert(1)</script>"
        status, html = self.book(1, name)
        self.assertEqual(status, 201)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertEqual(self.last_booking(), (1, name))

    def test_TC_F002_020_sql_fragment_is_plain_text(self):
        name = "x'); --"
        self.assertEqual(self.book(1, name)[0], 201)
        self.assertEqual(self.last_booking(), (1, name))
        self.assertEqual(self.booked(), [6, 7, 8])

    def test_TC_F002_021_twenty_at_once_never_exceed_capacity(self):
        barrier = threading.Barrier(20)
        statuses: list[int] = []

        def send(number: int) -> None:
            barrier.wait()
            statuses.append(self.book(2, f"同時{number}")[0])

        threads = [threading.Thread(target=send, args=(n,)) for n in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(Counter(statuses), {201: 3, 409: 17})
        self.assertEqual(self.booked(), [5, 10, 8])

    def test_TC_F002_022_locked_database(self):
        with closing(db.connect(self.db_path)) as other:
            other.execute("BEGIN IMMEDIATE")
            with mock.patch.object(db, "BUSY_TIMEOUT_SECONDS", 0.1), self.assertLogs("event_booking", "ERROR"):
                result = self.book(1, "見本")
            other.execute("ROLLBACK")
        self.assert_rejected(result, 500, "申し込みを保存できませんでした")

    def test_TC_F002_023_commit_failure(self):
        def connect(path: str) -> sqlite3.Connection:
            return sqlite3.connect(path, isolation_level=None, factory=FailingCommit)

        with mock.patch.object(db, "connect", connect), self.assertLogs("event_booking", "ERROR"):
            result = self.book(1, "見本")
        self.assert_rejected(result, 500, "申し込みを保存できませんでした")


if __name__ == "__main__":
    unittest.main()
