"""Check the data visible to browsers, independently of the CLI's own parser."""
import json
from html.parser import HTMLParser
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class BacklogPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_data = False
        self.payloads = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "backlog-data":
            self.in_data = True
            self.payloads.append("")

    def handle_data(self, data):
        if self.in_data:
            self.payloads[-1] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_data = False


class BacklogHtmlTest(unittest.TestCase):
    def test_init_exposes_one_data_script_outside_comments(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "backlog.py"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "backlog.html"
            subprocess.run(
                [sys.executable, str(script), "--file", str(path), "init", "--project", "予約"],
                check=True, capture_output=True, cwd=tmp,
            )
            page = BacklogPage()
            page.feed(path.read_text(encoding="utf-8"))
            page.close()
            self.assertEqual(len(page.payloads), 1)
            self.assertEqual(json.loads(page.payloads[0])["project"], "予約")
