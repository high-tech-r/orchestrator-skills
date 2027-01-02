"""F-001、F-002: HTTP サーバーと起動処理（設計書「メインフロー」「エラーフロー」）。このPCの中だけで使う。"""
import logging
import re
import sqlite3
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from src import bookings, db, pages

DB_PATH = "/data/booking.sqlite3"
PORT = 8000
MAX_BODY_BYTES = 16_384
MAX_DISCARD_BYTES = 65_536
BOOKING_PATH = re.compile(r"/events/([0-9]{1,9})/bookings")

logger = logging.getLogger("event_booking")


class BadRequest(Exception):
    """本文を読み取れない。"""


class BodyTooLarge(Exception):
    """本文が上限を超えている。"""


class BookingServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128  # 同時に届いた接続を取りこぼさない

    def __init__(self, address: tuple[str, int], db_path: str) -> None:
        self.db_path = db_path
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server: BookingServer
    timeout = 10  # 途中で止まった接続を待ち続けない

    def do_GET(self) -> None:
        if urlsplit(self.path).path != "/":
            self.respond_not_found()
            return
        try:
            events = db.list_events(self.server.db_path)
        except sqlite3.Error:
            logger.exception("イベント一覧の読み込みに失敗")
            self.respond(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                pages.message("エラー", "一覧を表示できませんでした。時間をおいて開き直してください。"),
            )
            return
        for event in events:
            if event.remaining < 0:
                logger.error("定員を超えた申し込み: id=%d 定員=%d 申込数=%d", event.id, event.capacity, event.booked)
        self.respond(HTTPStatus.OK, pages.event_list(events))

    def do_POST(self) -> None:
        match = BOOKING_PATH.fullmatch(urlsplit(self.path).path)
        if match is None:
            self.respond_not_found()
            return
        try:
            name = bookings.clean_name(self.read_name())
            title = bookings.create_booking(self.server.db_path, int(match[1]), name)
        except BadRequest:
            self.respond_rejected(HTTPStatus.BAD_REQUEST, "送信内容を読み取れませんでした。")
        except BodyTooLarge:
            self.respond_rejected(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "送信内容が大きすぎます。")
        except bookings.InvalidName as error:
            self.respond_rejected(HTTPStatus.BAD_REQUEST, str(error))
        except bookings.EventNotFound:
            self.respond_not_found()
        except bookings.EventFull:
            self.respond_rejected(HTTPStatus.CONFLICT, "満席のため、申し込めませんでした。")
        except sqlite3.Error:
            logger.exception("申し込みの保存に失敗")
            self.respond_rejected(HTTPStatus.INTERNAL_SERVER_ERROR, "申し込みを保存できませんでした。")
        else:
            self.respond(
                HTTPStatus.CREATED,
                pages.message("申し込みを受け付けました", f"「{title}」に「{name}」で申し込みました。"),
            )

    def read_name(self) -> str:
        """本文から name を取り出す。なければ空文字を返す。"""
        length_header = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,18}", length_header):
            raise BadRequest
        length = int(length_header)
        if length > MAX_BODY_BYTES:
            self.rfile.read(min(length, MAX_DISCARD_BYTES))  # 読まずに閉じると、断る理由が相手に届かないことがある
            raise BodyTooLarge
        body = self.rfile.read(length)
        if len(body) != length:
            raise BadRequest
        try:
            fields = parse_qs(body.decode("utf-8"), keep_blank_values=True, errors="strict")
        except ValueError as error:
            raise BadRequest from error
        return fields.get("name", [""])[0]

    def respond_rejected(self, status: HTTPStatus, reason: str) -> None:
        self.respond(status, pages.message("申し込めませんでした", reason))

    def respond_not_found(self) -> None:
        self.respond(HTTPStatus.NOT_FOUND, pages.message("エラー", "ページが見つかりません。"))

    def respond(self, status: HTTPStatus, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'",
        )
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    db.init_db(DB_PATH)
    with BookingServer(("0.0.0.0", PORT), DB_PATH) as server:
        logger.info("起動しました（コンテナ内のポート %d）", PORT)
        server.serve_forever()


if __name__ == "__main__":
    main()
