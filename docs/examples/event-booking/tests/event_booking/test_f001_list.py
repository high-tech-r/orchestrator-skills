"""F-001 のテスト（docs/test_spec/F-001.md）。"""
import sqlite3
import unittest

from src import db
from support import ServerTestCase, parse_events


class EventListTests(ServerTestCase):
    def remaining(self) -> list[str]:
        status, _, html = self.request("GET", "/")
        self.assertEqual(status, 200)
        return [event["remaining"] for event in parse_events(html)]

    def test_TC_F001_001_shows_exactly_three_sample_events(self):
        status, headers, html = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        self.assertEqual(parse_events(html), [
            {"id": "1", "title": "はじめての写真さんぽ", "date": "2027年2月6日", "capacity": "定員20人", "remaining": "残り15人"},
            {"id": "2", "title": "手づくりパン教室", "date": "2027年2月13日", "capacity": "定員10人", "remaining": "残り3人"},
            {"id": "3", "title": "星空かんさつ会", "date": "2027年2月20日", "capacity": "定員8人", "remaining": "満席"},
        ])

    def test_TC_F001_002_remaining_follows_bookings(self):
        self.add_booking(2)
        self.assertEqual(self.remaining(), ["残り15人", "残り2人", "満席"])

    def test_TC_F001_003_new_db_starts_with_samples(self):
        self.add_booking(1)
        self.assertEqual(self.booked(), [6, 7, 8])
        new_path = str(self.folder / "new.sqlite3")
        db.init_db(new_path)
        self.assertEqual(self.booked(new_path), [5, 7, 8])

    def test_TC_F001_004_common_headers(self):
        _, headers, _ = self.request("GET", "/")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(
            headers["Content-Security-Policy"],
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'",
        )

    def test_TC_F001_005_unknown_path_is_404(self):
        status, _, html = self.request("GET", "/unknown")
        self.assertEqual(status, 404)
        self.assertIn("ページが見つかりません", html)

    def test_TC_F001_006_one_left_then_full(self):
        self.add_booking(2)
        self.add_booking(2)
        self.assertEqual(self.remaining()[1], "残り1人")
        self.add_booking(2)
        self.assertEqual(self.remaining()[1], "満席")

    def test_TC_F001_007_overbooked_data_is_logged(self):
        self.add_booking(3)
        with self.assertLogs("event_booking", "ERROR") as logs:
            self.assertEqual(self.remaining()[2], "満席")
        self.assertIn("id=3", logs.output[0])

    def test_TC_F001_008_title_is_escaped(self):
        self.execute("UPDATE events SET title = '<script>alert(1)</script>' WHERE id = 1")
        _, _, html = self.request("GET", "/")
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)

    def test_TC_F001_009_read_failure_is_500(self):
        self.server.db_path = str(self.folder / "missing" / "booking.sqlite3")
        with self.assertLogs("event_booking", "ERROR"):
            status, _, html = self.request("GET", "/")
        self.assertEqual(status, 500)
        self.assertIn("一覧を表示できませんでした", html)
        self.assertEqual(parse_events(html), [])

    def test_TC_F001_010_init_failure_raises_and_keeps_data(self):
        self.add_booking(1)
        with self.assertRaises(sqlite3.OperationalError):
            db.init_db(self.db_path)
        self.assertEqual(self.booked(), [6, 7, 8])


if __name__ == "__main__":
    unittest.main()
