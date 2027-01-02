"""F-002: 名前の検査と、定員を守る申し込みの保存（設計書「メインフロー」4〜5）。"""
import unicodedata

from src import db

NAME_MAX_LENGTH = 50


class InvalidName(Exception):
    """名前が使えない。メッセージは利用者に見せる理由。"""


class EventNotFound(Exception):
    """指定されたイベントがない。"""


class EventFull(Exception):
    """満席で申し込めない。"""


def clean_name(raw: str) -> str:
    """前後の空白を除いた名前を返す。使えない名前なら InvalidName を出す。"""
    name = raw.strip()
    if not name:
        raise InvalidName("名前を入力してください。")
    if len(name) > NAME_MAX_LENGTH:
        raise InvalidName(f"名前は{NAME_MAX_LENGTH}文字以内で入力してください。")
    if any(unicodedata.category(char) == "Cc" for char in name):
        raise InvalidName("名前に使えない文字が含まれています。")
    return name


def create_booking(db_path: str, event_id: int, name: str) -> str:
    """申し込みを1件保存し、イベント名を返す。空きの確認と保存を同じトランザクションで行う。"""
    with db.write_transaction(db_path) as conn:
        row = conn.execute(
            """SELECT title, capacity, (SELECT COUNT(*) FROM bookings WHERE event_id = events.id)
               FROM events WHERE id = ?""",
            (event_id,),
        ).fetchone()
        if row is None:
            raise EventNotFound
        title, capacity, booked = row
        if booked >= capacity:
            raise EventFull
        conn.execute("INSERT INTO bookings (event_id, name) VALUES (?, ?)", (event_id, name))
    return title
