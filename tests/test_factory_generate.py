"""Automatic generation with fake generators and a local fake server; no real generation or outside network."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import stat
import struct
import sys
import threading
import unittest
from unittest.mock import patch
import urllib.parse
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import factory_assets as assets
import factory_generate as gen
import factory_scheduler as scheduler
import factory_worktree as wt
import image_asset_check as png
import model_asset_check as model
import test_factory_scheduler as fixtures

THREAD = "01a2d364-6ab5-7e22-a464-5e3994265470"


def picture(width=4, height=4, alpha=128):
    return gen.encode(width, height, 4, [bytearray((200, 100, 50, alpha) * width) for _ in range(height)])


def sound():
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setnchannels(2), f.setsampwidth(2), f.setframerate(48000)
        f.writeframes(struct.pack("<hh", 1000, -1000) * 24000)
    return out.getvalue()


def glb(triangles=2, **changes):
    binary = b"\0" * 64
    doc = {"asset": {"version": "2.0"}, "buffers": [{"byteLength": 64}], "bufferViews": [{"buffer": 0, "byteLength": 64}],
           "accessors": [{"count": triangles * 3, "min": [0, 0, 0], "max": [1, 2, 3]}],
           "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
           "images": [{"bufferView": 0, "mimeType": "image/png"}], "textures": [{"source": 0}], "materials": [{}], **changes}
    text = json.dumps(doc).encode()
    text += b" " * (-len(text) % 4)
    body = struct.pack("<I4s", len(text), b"JSON") + text + struct.pack("<I4s", 64, b"BIN\0") + binary
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


IMAGE = {"kind": "image", "target": "art/a.png", "spec": {"width": 2, "height": 2, "alpha": "required"}}
SOUND = {"kind": "bgm", "target": "art/a.wav", "spec": {"seconds_min": 0.1, "seconds_max": 1, "channels": 2, "sample_rate": 48000,
                                                        "min_rms_dbfs": -60, "max_peak_dbfs": -1}}
MODEL = {"kind": "model", "target": "art/a.glb", "spec": {"max_triangles": 100, "max_bytes": 10000, "textures": "required"}}


class Base(unittest.TestCase):
    setUp = fixtures.FactoryTests.setUp
    git = fixtures.FactoryTests.git
    task = fixtures.FactoryTests.task
    initialize = fixtures.FactoryTests.initialize
    report = fixtures.FactoryTests.report

    def prepare(self, kind, automation, review="before_merge", references=(), credits=None):
        provider = assets.PROVIDER[automation["generator"]] if automation else "other"
        task = self.task("F-001", ("art",), provider=provider)
        task["kind"] = "asset"
        self.initialize(task)
        item = {"id": "A-001", "feature": "F-001", "prompt": "Original symbol", "rights_notes": "Original",
                "references": list(references), **kind}
        if automation:
            item["automation"] = {**automation, "review": review}
        manifest = {"assets": [item]}
        if credits is not None:
            manifest["paid_credits"] = credits
        assets.init(self.root, manifest)

    def pinned(self, name, text, mode=0o600):
        path = self.home / name
        path.write_text(text)
        path.chmod(mode)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def record(self):
        with assets.locked(self.root) as (_, data):
            return json.loads(json.dumps(data["records"]["A-001"]))


class CodexTests(Base):
    def fake(self, files=1, events=(), code=0, login=b"Logged in using ChatGPT"):
        self.calls = []
        home = self.home / "codex"

        def run(args, cwd, env, timeout, data=None, keep=4096):
            self.calls.append((args, env, data))
            if "login" in args:
                return 0, login, b""
            for n in range(files):
                folder = home / "generated_images" / THREAD
                folder.mkdir(parents=True, exist_ok=True)
                (folder / f"exec-{len(self.calls)}-{n}.png").write_bytes(picture())
            lines = [{"type": "thread.started", "thread_id": THREAD}, *events]
            return code, b"\n".join(json.dumps(e).encode() for e in lines), b""
        for p in (patch.object(gen.agent_bridge, "run_process", run), patch.object(gen.shutil, "which", lambda *a, **k: "/bin/codex"),
                  patch.dict(os.environ, {"CODEX_HOME": str(home), "OPENAI_API_KEY": "must-not-pass"})):
            p.start()
            self.addCleanup(p.stop)

    def test_image_reaches_the_work_branch_without_a_person(self):
        self.prepare(IMAGE, {"generator": "codex"})
        self.fake()
        result = assets.auto(self.root, "F-001")
        self.assertEqual((result["status"], result["human_review_pending"]), ("submitted", ["A-001"]))
        row = self.report()["F-001"]
        saved = Path(row["worktree"]) / "art/a.png"
        self.assertEqual(png.check(saved, width=2, height=2, alpha="required")["status"], "checked")
        self.assertIn("not yet seen by a person", self.git(Path(row["worktree"]), "log", "-1", "--format=%s"))
        self.assertEqual(self.git(self.repo, "rev-parse", "main"), self.base)  # never merges
        record = self.record()
        self.assertEqual(record["attempts"][0]["source"], "factory_generated")
        self.assertTrue(record["attempts"][0]["original_sha256"])
        args, env, _ = self.calls[1]
        self.assertIn("read-only", args)
        self.assertNotIn("OPENAI_API_KEY", env)

    def test_late_review_and_repeated_auto(self):
        self.prepare(IMAGE, {"generator": "codex"})
        self.fake()
        with patch.object(assets, "publish", side_effect=wt.FactoryError("Pending review limit reached.")):
            with self.assertRaises(wt.FactoryError):
                assets.auto(self.root, "F-001")
        digest = self.record()["approved_sha256"]
        self.assertEqual(assets.review(self.root, "A-001", digest, "Ugly", False)["status"], "rejected")
        for path in (self.home / "codex/generated_images" / THREAD).iterdir():
            path.unlink()
        # killed after the scheduler recorded the submission, before the asset store did
        with patch.object(assets, "finish", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            assets.auto(self.root, "F-001")
        self.assertEqual(self.record()["status"], "approved")
        first = assets.auto(self.root, "F-001")
        self.assertEqual((first["status"], assets.auto(self.root, "F-001")), ("submitted", first))
        digest = self.record()["approved_sha256"]
        with self.assertRaisesRegex(wt.FactoryError, "do not accept"):
            assets.review(self.root, "A-001", digest, "Ugly", False)
        assets.review(self.root, "A-001", digest, "Looked at it", True)
        self.assertFalse(assets.report(self.root)["assets"][0]["human_review_pending"])
        with self.assertRaises(wt.FactoryError):
            assets.review(self.root, "A-001", digest, "Again", True)

    def test_review_before_publish_waits_for_a_person(self):
        self.prepare(IMAGE, {"generator": "codex"}, review="before_publish")
        self.fake()
        self.assertEqual(assets.auto(self.root, "F-001")["waiting"][0]["waiting_for"], "the operator's review")
        digest = self.record()["attempts"][0]["sha256"]
        assets.review(self.root, "A-001", digest, "Looked at it", True)
        self.assertEqual(assets.auto(self.root, "F-001")["human_review_pending"], [])

    def test_no_image_or_login_is_not_success(self):
        self.prepare(IMAGE, {"generator": "codex"})
        self.fake(files=0)
        result = assets.auto(self.root, "F-001")
        self.assertEqual(result["status"], "waiting")
        self.assertIn("found 0", result["waiting"][0]["reason"])
        self.fake(login=b"Logged in using an API key")
        self.assertIn("login", assets.generate(self.root, "A-001")["reason"])
        self.assertEqual(len(self.calls), 1)

    def test_wrong_shape_is_retried_then_stops(self):
        self.prepare({**IMAGE, "spec": {"width": 2, "height": 4, "alpha": "required"}}, {"generator": "codex"})
        self.fake()
        with patch.object(gen, "codex", wraps=gen.codex):
            first = assets.generate(self.root, "A-001")
        self.assertEqual(first["check"]["failures"], ["dimensions_mismatch"])
        # later calls of the fake add a second picture to the same session, which is refused
        self.assertEqual(assets.auto(self.root, "F-001")["status"], "waiting")
        assets.generate(self.root, "A-001")
        with self.assertRaisesRegex(wt.FactoryError, "limit"):
            assets.generate(self.root, "A-001")

    def link(self, tool="sound.generate_audio", uri="sediment://1", url="https://x.oaiusercontent.com/f"):
        return {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": "codex_apps", "tool": tool, "result": {
            "content": [{"type": "resource_link", "uri": uri, "mimeType": "audio/wav", "_meta": {"openai/downloadUrl": url}}]}}}

    def test_sound_comes_from_the_tool_result(self):
        self.prepare(SOUND, {"generator": "codex"})
        self.fake(files=0, events=[self.link(), self.link("sound.get_audio_result")])
        with patch.object(gen, "call", lambda url, sink=None, **_: sink.write(sound())):
            self.assertEqual(assets.auto(self.root, "F-001")["status"], "submitted")

    def test_sound_from_elsewhere_is_refused(self):
        self.prepare(SOUND, {"generator": "codex"})
        for events in ([], [self.link(), self.link(uri="sediment://2")], [self.link(tool="other.tool")],
                       [self.link(url="https://oaiusercontent.com.example/f")]):
            self.fake(files=0, events=events)
            with self.assertRaises(wt.FactoryError):
                gen.codex({**SOUND, "prompt": "x"}, [], self.home, lambda **_: None)


class CommandTests(Base):
    def program(self, body):
        return {"generator": "command", "program": self.pinned("make.py", "#!/usr/bin/env python3\nimport json,os,sys\n" + body, 0o700),
                "env": ["SAMPLE_KEY"], "seconds": 20, "max_starts": 2}

    def test_any_tool_can_be_connected(self):
        (self.home / "model").write_bytes(glb())
        self.prepare(MODEL, self.program(
            "r=json.load(open(sys.argv[1]))\nassert r['kind']=='model' and os.environ['SAMPLE_KEY']=='k' and 'HIDDEN' not in os.environ\n"
            f"open(sys.argv[2],'wb').write(open({str(self.home / 'model')!r},'rb').read())\n"))
        self.assertIn("SAMPLE_KEY", assets.generate(self.root, "A-001")["reason"])
        with patch.dict(os.environ, {"SAMPLE_KEY": "k", "HIDDEN": "x"}):
            self.assertEqual(assets.auto(self.root, "F-001")["status"], "submitted")

    def test_success_without_a_file_and_changed_program(self):
        plan = self.program("pass\n")
        self.prepare(MODEL, plan)
        with patch.dict(os.environ, {"SAMPLE_KEY": "k"}):
            self.assertIn("without a file", assets.generate(self.root, "A-001")["reason"])
            self.assertIn("without a file", assets.generate(self.root, "A-001")["reason"])
            with self.assertRaisesRegex(wt.FactoryError, "limit"):
                assets.generate(self.root, "A-001")

    @staticmethod
    def killed(item, references, folder, note):
        note(launched=True)
        raise KeyboardInterrupt

    def test_setup_mistakes_use_up_no_attempt(self):
        plan = self.program("pass\n")
        self.prepare(MODEL, plan)
        for _ in range(4):  # the key is missing
            self.assertIn("SAMPLE_KEY", assets.generate(self.root, "A-001")["reason"])
        Path(plan["program"]["path"]).write_text("changed")
        with patch.dict(os.environ, {"SAMPLE_KEY": "k"}):
            self.assertIn("changed", assets.generate(self.root, "A-001")["reason"])
        self.assertEqual(self.record().get("starts", 0), 0)

    def test_own_file_is_a_way_out_after_the_last_attempt(self):
        self.prepare(MODEL, self.program("sys.exit(3)\n"))
        with patch.dict(os.environ, {"SAMPLE_KEY": "k"}):
            for _ in range(2):
                assets.generate(self.root, "A-001")
            self.assertIn("no attempts", assets.auto(self.root, "F-001")["waiting"][0]["waiting_for"])
        path = self.home / "made.glb"
        path.write_bytes(glb())
        made = assets.ingest(self.root, "A-001", path, "operator_supplied", "Made in Blender", False)
        assets.review(self.root, "A-001", made["sha256"], "Looked at it", True)
        self.assertEqual(assets.auto(self.root, "F-001")["human_review_pending"], [])

    def test_interrupted_program_is_not_repeated(self):
        self.prepare(MODEL, self.program("pass\n"))
        with patch.dict(gen.GENERATORS, command=self.killed):
            with self.assertRaises(KeyboardInterrupt):
                assets.generate(self.root, "A-001")
        with self.assertRaisesRegex(wt.FactoryError, "interrupted"):
            assets.generate(self.root, "A-001")
        self.assertEqual(assets.abandon(self.root, "A-001", "checked")["status"], "abandoned")

    def test_files_from_other_tools(self):
        self.prepare(MODEL, None)
        path = self.home / "made.glb"
        path.write_bytes(glb())
        self.assertEqual(assets.auto(self.root, "F-001")["status"], "waiting")
        with self.assertRaises(wt.FactoryError):
            assets.ingest(self.root, "A-001", path, "chatgpt_web", "x", True)
        made = assets.ingest(self.root, "A-001", path, "operator_supplied", "Made in Blender", False)
        self.assertEqual(made["status"], "review_pending")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, value, code=200):
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append((self.path, body, self.headers.get("Authorization")))
        self.reply(self.server.routes["POST " + self.path])

    def do_GET(self):
        self.server.seen.append((self.path, b"", self.headers.get("Authorization")))
        value = self.server.routes["GET " + urllib.parse.urlsplit(self.path).path]
        self.reply(value.pop(0) if isinstance(value, list) else value)


class ServerTests(Base):
    def serve(self, routes):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.routes, server.seen = routes, []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for p in (patch.object(gen, "POLL_SECONDS", 0.01),):
            p.start()
            self.addCleanup(p.stop)
        self.server = server
        return f"http://127.0.0.1:{server.server_port}"

    def comfy(self, kind, output, data):
        url = self.serve({"GET /queue": {}, "POST /prompt": {"prompt_id": "job-1"}, "GET /view": data,
                          "GET /history/job-1": [{}, {"job-1": {"status": {"status_str": "success", "completed": True},
                                                                "outputs": {"9": output}}}]})
        flow = self.pinned("flow.json", json.dumps({"6": {"class_type": "T", "inputs": {"text": ""}},
                           "3": {"class_type": "K", "inputs": {"seed": 0}}, "9": {"class_type": "S", "inputs": {}}}))
        self.prepare(kind, {"generator": "comfyui", "url": url, "workflow": flow, "prompt_node": ["6", "text"],
                            "seed_node": ["3", "seed"], "output_node": "9"})

    def test_comfyui_model_and_image(self):
        self.comfy(MODEL, {"3d": [{"filename": "m.glb", "subfolder": "3d", "type": "output"}]}, glb())
        self.assertEqual(assets.auto(self.root, "F-001")["status"], "submitted")
        graph = json.loads(self.server.seen[1][1])["prompt"]
        self.assertEqual(graph["6"]["inputs"]["text"], "Original symbol")
        self.assertIn("subfolder=3d", self.server.seen[-1][0])

    def test_comfyui_without_output_is_not_success(self):
        self.comfy(IMAGE, {"images": []}, picture())
        self.assertIn("found 0", assets.generate(self.root, "A-001")["reason"])

    def test_comfyui_only_on_this_computer(self):
        for url in ("http://example.com:8188", "https://127.0.0.1:8188", "http://127.0.0.1", "http://a@127.0.0.1:8188", None,
                    "http://127.0.0.1:8188/x"):
            with self.subTest(url=url), self.assertRaises(wt.FactoryError):
                gen.loopback(url)

    def tripo(self, task, credits=100, per=60, references=()):
        url = self.serve({"POST /generation/text-to-model": {"code": 0, "data": {"task_id": "t1"}},
                          "POST /generation/image-to-model": {"code": 0, "data": {"task_id": "t1"}},
                          "POST /files": {"code": 0, "data": {"file_token": "f1"}},
                          "GET /tasks/t1": [{"code": 0, "data": d} for d in task], "GET /m.glb": glb()})
        self.prepare(MODEL, {"generator": "tripo", "model": "v3.1", "max_credits": per}, credits=credits, references=references)
        for p in (patch.object(gen, "TRIPO_URL", url), patch.dict(os.environ, {"TRIPO_API_KEY": "secret-key-1"}),
                  patch.object(gen, "trusted", lambda *_: None)):
            p.start()
            self.addCleanup(p.stop)
        return url

    def test_tripo_success_records_credits_and_hides_the_key(self):
        self.tripo([])
        done = {"status": "success", "credits_consumed": 40, "output": {"model_url": gen.TRIPO_URL + "/m.glb"}}
        self.server.routes["GET /tasks/t1"] = [{"code": 0, "data": {"status": "running"}}, {"code": 0, "data": done}]
        self.assertEqual(assets.auto(self.root, "F-001")["status"], "submitted")
        self.assertEqual(assets.report(self.root)["paid_credits"], {"approved": 100, "committed": 40, "assumed": 0})
        self.assertIsNone(self.server.seen[-1][2])  # the download does not carry the key
        self.assertNotIn("secret-key-1", (self.root / "assets/state.json").read_text())

    def test_tripo_from_an_approved_picture(self):
        path = self.home / "ref.png"
        path.write_bytes(picture())
        self.tripo([{"status": "failed"}], references=[{"path": str(path), "sha256": hashlib.sha256(picture()).hexdigest()}])
        assets.generate(self.root, "A-001")
        self.assertIn(picture(), self.server.seen[0][1])
        self.assertEqual(json.loads(self.server.seen[1][1])["input"], "f1")

    def test_tripo_failure_releases_credits_and_total_is_enforced(self):
        self.tripo([{"status": "failed"}, {"status": "success", "output": {}}])
        self.assertIn("could not", assets.generate(self.root, "A-001")["reason"])
        self.assertEqual(assets.report(self.root)["paid_credits"]["committed"], 0)
        with assets.locked(self.root) as (folder, data):  # an earlier model already used 50 of the 100
            data["records"]["A-001"]["paid"].append({"task_id": "t0", "done": True, "credits": 50, "max": 60})
            assets.save(folder, data)
        seen = len(self.server.seen)
        with self.assertRaisesRegex(wt.FactoryError, "credit total"):
            assets.generate(self.root, "A-001")
        self.assertEqual(len(self.server.seen), seen)

    def test_tripo_waits_for_the_same_task_instead_of_paying_twice(self):
        self.tripo([{"status": "running"}] * 50)
        with patch.object(gen, "TRIPO_SECONDS", -1):
            self.assertIn("not finished", assets.generate(self.root, "A-001")["reason"])
        done = {"status": "success", "credits_consumed": 40, "output": {"model_url": gen.TRIPO_URL + "/m.glb"}}
        self.server.routes["GET /tasks/t1"] = {"code": 0, "data": done}
        self.assertEqual(assets.auto(self.root, "F-001")["status"], "submitted")
        self.assertEqual(sum(p.startswith("/generation") for p, _, _ in self.server.seen), 1)

    def purchases(self):
        return sum(p.startswith("/generation") for p, _, _ in self.server.seen)

    def finished(self):
        self.tripo([])
        done = {"status": "success", "credits_consumed": 40, "output": {"model_url": gen.TRIPO_URL + "/m.glb"}}
        self.server.routes["GET /tasks/t1"] = {"code": 0, "data": done}

    def test_no_error_after_payment_buys_again(self):
        self.finished()
        def broken(error):
            return patch.object(gen, "download", side_effect=error)
        for error in (OSError(28, "disk full"), UnicodeEncodeError("ascii", "x", 0, 1, "x"), wt.FactoryError("x")):
            with broken(error):
                self.assertEqual(assets.generate(self.root, "A-001")["status"], "deferred")
        with patch.dict(os.environ, {"TRIPO_API_KEY": ""}):
            self.assertIn("TRIPO_API_KEY", assets.generate(self.root, "A-001")["reason"])
        with patch.object(assets, "hash_copy", side_effect=OSError(28, "disk full")):
            self.assertEqual(assets.auto(self.root, "F-001")["status"], "waiting")
        self.assertEqual(assets.auto(self.root, "F-001")["status"], "submitted")
        self.assertEqual((self.purchases(), self.record()["starts"]), (1, 1))

    def test_killed_while_storing_fetches_the_same_model(self):
        self.finished()
        with patch.object(assets, "mechanical", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            assets.generate(self.root, "A-001")
        self.assertEqual(self.record()["status"], "ingesting")
        # a folder that was made but never recorded must not block the asset either
        self.assertEqual(assets.auto(self.root, "F-001")["status"], "submitted")
        self.assertEqual(self.purchases(), 1)
        self.assertEqual(len(list((self.root / "assets/candidates/A-001").glob("*.unrecorded-*"))), 1)

    def test_clear_refusal_costs_nothing(self):
        self.finished()
        self.server.routes["POST /generation/text-to-model"] = {"code": 2010, "message": "no credit"}
        self.assertIn("refused", assets.generate(self.root, "A-001")["reason"])
        self.assertEqual(assets.report(self.root)["paid_credits"]["committed"], 0)
        self.server.routes["POST /generation/text-to-model"] = {"code": 0, "data": {"task_id": "t1"}}
        self.assertEqual(assets.auto(self.root, "F-001")["status"], "submitted")

    def test_abandon_can_record_that_nothing_was_charged(self):
        self.tripo([])
        self.server.routes["POST /generation/text-to-model"] = {"code": 0, "data": {}}
        assets.generate(self.root, "A-001")
        assets.abandon(self.root, "A-001", "The dashboard shows no task", not_charged=True)
        self.assertEqual(assets.report(self.root)["paid_credits"]["committed"], 0)

    def test_tripo_unclear_request_stops_until_the_operator_looks(self):
        self.tripo([])
        self.server.routes["POST /generation/text-to-model"] = {"code": 0, "data": {}}
        self.assertEqual(assets.generate(self.root, "A-001")["status"], "deferred")
        with self.assertRaisesRegex(wt.FactoryError, "dashboard"):
            assets.generate(self.root, "A-001")
        assets.abandon(self.root, "A-001", "No task in the dashboard")
        self.assertEqual(assets.report(self.root)["paid_credits"]["committed"], 60)  # unknown counts in full

    def test_missing_key_requests_nothing(self):
        self.tripo([])
        with patch.dict(os.environ, {"TRIPO_API_KEY": ""}):
            self.assertIn("TRIPO_API_KEY", assets.generate(self.root, "A-001")["reason"])
        self.assertEqual((self.server.seen, self.record().get("paid", [])), ([], []))

    def test_download_addresses(self):
        gen.trusted("https://cdn.tripo3d.ai/a.glb", gen.TRIPO_HOSTS)
        for url in ("http://cdn.tripo3d.ai/a", "https://tripo3d.ai.example.com/a", "https://eviltripo3d.ai/a", "file:///etc/passwd", None, "https://[x"):
            with self.subTest(url=url), self.assertRaises(gen.GenerateError):
                gen.trusted(url, gen.TRIPO_HOSTS)


class ManifestTests(Base):
    def test_unapproved_combinations_are_refused(self):
        task = self.task("F-001", ("art",), provider="chatgpt")
        task["kind"] = "asset"
        self.initialize(task)
        ok = {"generator": "codex", "review": "before_merge"}
        item = {"id": "A-001", "feature": "F-001", "prompt": "x", "rights_notes": "x", "references": []}
        with scheduler.locked(self.root) as state:
            assets.validate_manifest({"assets": [{**item, **IMAGE, "automation": ok}]}, state)
            for kind, auto, extra in ((MODEL, ok, {}), (IMAGE, {**ok, "generator": "tripo"}, {}), (IMAGE, {"generator": "codex"}, {}),
                                      (IMAGE, {**ok, "review": "never"}, {}), (IMAGE, {**ok, "generator": ["codex"]}, {}),
                                      (IMAGE, ok, {"paid_credits": 10}), (MODEL, None, {}), (IMAGE, None, {"other": 1})):
                with self.subTest(auto=auto, extra=extra), self.assertRaises(wt.FactoryError):
                    one = {**item, **kind, **({"automation": auto} if auto else {})}
                    assets.validate_manifest({"assets": [one], **extra}, state)


class FileTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)

    def check(self, data, **spec):
        path = self.home / "m.glb"
        path.write_bytes(data)
        return model.check(path, **{"max_triangles": 10, "max_bytes": 10000, "textures": "required", **spec})

    def test_glb(self):
        good = self.check(glb())
        self.assertEqual((good["status"], good["metrics"]["triangles"]), ("checked", 2))
        self.assertIn("too_many_triangles", self.check(glb(20))["failures"])
        self.assertIn("textures_missing", self.check(glb(images=[]))["failures"])
        self.assertIn("no_triangles", self.check(glb(meshes=[]))["failures"])
        self.assertIn("file_too_large", self.check(glb(), max_bytes=10)["failures"])
        for bad in (b"", glb()[:-4], glb() + b"\0\0\0\0", glb(buffers=[{"byteLength": 64, "uri": "http://x"}]),
                    glb(images=[{"uri": "../x.png"}]), glb(bufferViews=[{"buffer": 0, "byteLength": 65}]),
                    glb(accessors=[{"count": 3}]), glb(accessors=[])):
            with self.assertRaises(ValueError):
                self.check(bad)

    def test_shrink_keeps_color_and_transparency(self):
        source, target = self.home / "s.png", self.home / "t.png"
        # left half opaque red, right half invisible green: the green must not bleed in
        row = bytearray((255, 0, 0, 255) * 2 + (0, 255, 0, 0) * 2)
        source.write_bytes(gen.encode(4, 4, 4, [row] * 4))
        self.assertTrue(gen.shrink(source, target, 1, 1))
        self.assertEqual(bytes(gen.decode(target.read_bytes())[3][0]), bytes((255, 0, 0, 128)))
        self.assertFalse(gen.shrink(source, target, 2, 1))
        self.assertFalse(gen.shrink(source, target, 8, 8))


if __name__ == "__main__":
    unittest.main()
