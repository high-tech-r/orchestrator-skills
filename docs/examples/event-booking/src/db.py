"""F-001: 見本データの初期化と、イベント一覧の読み込み（設計書「DB変更」「メインフロー」）。F-002 も接続とトランザクションを使う。"""
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass

BUSY_TIMEOUT_SECONDS = 5

SCHEMA = (
    """CREATE TABLE events (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL,
        event_date TEXT NOT NULL,
        capacity INTEGER NOT NULL CHECK (capacity > 0)
    )""",
    """CREATE TABLE bookings (
        id INTEGER PRIMARY KEY,
        event_id INTEGER NOT NULL REFERENCES events(id),
        name TEXT NOT NULL CHECK (length(name) > 0)
    )""",
)

# (id, イベント名, 開催日, 定員, 最初の申込数)
SAMPLE_EVENTS = (
    (1, "はじめての写真さんぽ", "2027年2月6日", 20, 5),
    (2, "手づくりパン教室", "2027年2月13日", 10, 7),
    (3, "星空かんさつ会", "2027年2月20日", 8, 8),
)


@dataclass(frozen=True)
class Event:
    id: int
    title: str
    event_date: str
    capacity: int
    booked: int

    @property
    def remaining(self) -> int:
        return self.capacity - self.booked


def connect(db_path: str) -> sqlite3.Connection:
    """トランザクションを自分で始める設定で接続する。"""
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def write_transaction(db_path: str) -> Iterator[sqlite3.Connection]:
    """書き込みの順番を取ってから処理し、COMMIT する。例外が出たら取り消して、そのまま外へ出す。"""
    with closing(connect(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def init_db(db_path: str) -> None:
    """空の DB に表を作り、見本データを入れる。失敗したら例外を出し、途中の状態は残さない。"""
    with write_transaction(db_path) as conn:
        for statement in SCHEMA:
            conn.execute(statement)
        for event_id, title, event_date, capacity, booked in SAMPLE_EVENTS:
            conn.execute(
                "INSERT INTO events (id, title, event_date, capacity) VALUES (?, ?, ?, ?)",
                (event_id, title, event_date, capacity),
            )
            conn.executemany(
                "INSERT INTO bookings (event_id, name) VALUES (?, ?)",
                [(event_id, f"見本{n}") for n in range(1, booked + 1)],
            )


def list_events(db_path: str) -> list[Event]:
    """全イベントと申込数を、1つの SELECT で読む。"""
    with closing(connect(db_path)) as conn:
        rows = conn.execute(
            """SELECT e.id, e.title, e.event_date, e.capacity, COUNT(b.id)
               FROM events e LEFT JOIN bookings b ON b.event_id = e.id
               GROUP BY e.id ORDER BY e.id"""
        ).fetchall()
    return [Event(*row) for row in rows]
