"""F-001、F-002: 画面の HTML（設計書「インターフェース仕様」）。DB と利用者から来る文字列は必ずエスケープする。"""
from html import escape

from src.db import Event

STYLE = """
body { font-family: system-ui, sans-serif; line-height: 1.7; color: #1f2933; background: #f5f7fa;
  max-width: 44rem; margin: 0 auto; padding: 1.5rem 1rem; }
h1 { font-size: 1.5rem; }
ul { list-style: none; padding: 0; }
.event { background: #fff; border: 1px solid #cbd2d9; border-radius: 8px; padding: 1rem; margin-bottom: 1rem; }
.event h2 { font-size: 1.15rem; margin: 0 0 .25rem; }
.event p { margin: 0; }
.remaining { font-size: 1.25rem; font-weight: bold; color: #0b6e4f; }
.remaining.full { color: #b42318; }
form { margin-top: .75rem; }
label { display: block; font-weight: bold; }
input, button { font: inherit; padding: .4rem .7rem; border-radius: 6px; border: 1px solid #7b8794; max-width: 100%; }
button { background: #0b5cad; border-color: #0b5cad; color: #fff; cursor: pointer; }
.event .hint { color: #52606d; font-size: .9rem; margin-bottom: .25rem; }
.message { overflow-wrap: anywhere; }
"""


def layout(title: str, body: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="ja">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{escape(title)}</title>\n<style>{STYLE}</style>\n</head>\n"
        f"<body>\n{body}\n</body>\n</html>\n"
    )


def remaining_label(event: Event) -> str:
    return f"残り{event.remaining}人" if event.remaining > 0 else "満席"


def booking_form(event: Event) -> str:
    return (
        f'<form method="post" action="/events/{event.id}/bookings">\n'
        f'<label for="name-{event.id}">名前</label>\n'
        f'<p class="hint" id="hint-{event.id}">見本用です。本名は入力しないでください</p>\n'
        f'<input id="name-{event.id}" name="name" type="text" autocomplete="off" aria-describedby="hint-{event.id}">\n'
        "<button>申し込む</button>\n"
        "</form>\n"
    )


def event_item(event: Event) -> str:
    css = "remaining" if event.remaining > 0 else "remaining full"
    form = booking_form(event) if event.remaining > 0 else ""
    return (
        f'<li class="event" data-event-id="{event.id}">\n'
        f"<h2>{escape(event.title)}</h2>\n"
        f'<p class="date">{escape(event.event_date)}</p>\n'
        f'<p class="capacity">定員{event.capacity}人</p>\n'
        f'<p class="{css}">{remaining_label(event)}</p>\n'
        f"{form}</li>"
    )


def event_list(events: list[Event]) -> str:
    items = "\n".join(event_item(event) for event in events)
    return layout("イベント予約（見本）", f"<h1>イベント予約（見本）</h1>\n<ul>\n{items}\n</ul>")


def message(title: str, text: str) -> str:
    return layout(
        title,
        f'<h1>{escape(title)}</h1>\n<p class="message">{escape(text)}</p>\n'
        '<p><a href="/">イベント一覧へ戻る</a></p>',
    )
