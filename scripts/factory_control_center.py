"""Local operator dashboard and module configuration planner. No execution API."""
from __future__ import annotations

import argparse
import base64
from collections import Counter
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import time

import factory_modules as modules

MAX_FILE = 2 * 1024 * 1024
MAX_SOURCES = 40
MAX_ROWS = 500
MAX_BODY = 16 * 1024
STATIC = Path(__file__).resolve().parents[1] / "web/factory"

KINDS = {
    "tasks": "開発タスク", "worker": "AIワーカー", "nightly": "夜間開発",
    "assets": "素材制作", "release": "アプリリリース", "deployment": "デプロイ",
    "infrastructure": "インフラ", "operations": "運用監視",
}
TASK = {"pending", "provisioning", "running", "blocked", "submitted", "accepted", "provision_failed"}
WORKER = TASK | {"finished", "interrupted", "recovery_required", "provider_busy", "not_started", "provider_held",
                 "review_limit", "subscription_auth_unconfirmed", "stopped", "launch_rejected",
                 "cli_failed", "turn_limit", "permission_denied", "provider_unavailable", "timed_out", "design_approval_required",
                 "log_limit", "checkpoint_or_result_rejected", "honesty_review_required", "honesty_check_unavailable",
                 "import_incomplete", "egress_changed"}
NIGHTLY = {"starting", "finished", "failed", "recovery_required"}
ASSET = {"requested", "awaiting_generation", "generating", "ingesting", "deferred", "review_pending", "approved", "rejected", "submitted"}
RELEASE = {"draft", "approved", "starting", "running", "cancel_requested", "start_uncertain",
           "build_finished", "build_failed", "test_verified", "production_approved", "store_submitted", "released", "withdrawn"}
DEPLOY = {"draft", "approved", "dispatching", "dispatch_uncertain", "running", "cancel_requested",
          "workflow_succeeded", "workflow_failed", "staging_verified", "production_approved", "production_verified", "withdrawn"}
INFRA = {"draft", "planning", "planned", "no_changes", "check_completed", "blocked", "approved",
         "applying", "applied_unverified", "verified", "recovery_required", "withdrawn"}
OPS = {"ok", "alert", "unknown"}


class ControlError(ValueError):
    pass


def safe_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", value):
        raise ControlError("Invalid identifier.")
    return value


def enum(value, allowed):
    return value if isinstance(value, str) and value in allowed else "unknown"


def private_json(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise ControlError("Use canonical absolute private paths.")
    parent = path.parent.stat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise ControlError("Source directory must be private.")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise ControlError("Source must be private regular file.")
        data = f.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise ControlError("Source too large.")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ControlError("Expected JSON object.")
    return value, int(info.st_mtime)


def config(value):
    if not isinstance(value, dict) or set(value) != {"schema", "sources"} or type(value["schema"]) is not int or value["schema"] != 1:
        raise ControlError("Invalid dashboard configuration.")
    src = value["sources"]
    if not isinstance(src, list) or len(src) > MAX_SOURCES:
        raise ControlError("Up to 40 explicitly configured sources.")
    names, paths = set(), set()
    for item in src:
        if not isinstance(item, dict) or set(item) != {"id", "kind", "file"} or item["kind"] not in KINDS:
            raise ControlError("Invalid source fields.")
        name = safe_id(item["id"])
        if name in names:
            raise ControlError("Duplicate source ID.")
        names.add(name)
        if not isinstance(item["file"], str):
            raise ControlError("Invalid source path.")
        path = Path(item["file"])
        expected = "report.json" if item["kind"] == "worker" else "state.json"
        if not path.is_absolute() or path.resolve() != path or path in paths:
            raise ControlError("Invalid or duplicate source path.")
        if item["kind"] == "nightly":
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", path.name):
                raise ControlError("Nightly source requires a dated JSON receipt.")
        elif path.name != expected:
            raise ControlError("Invalid source filename.")
        paths.add(path)
    return value


def rows_map(value):
    if not isinstance(value, dict) or len(value) > MAX_ROWS:
        raise ControlError("Invalid row map.")
    return value.items()


def row(id, status, detail="", approval=False):
    return {"id": safe_id(id), "status": status, "detail": detail, "approval": bool(approval)}


def project(kind, data, at):
    """Only fixed enums, bounded identifiers and numeric/boolean metadata cross the UI boundary."""
    rows = []
    if kind == "tasks":
        if data.get("version") != 1:
            raise ControlError("Unsupported task state.")
        tasks = data["manifest"]["tasks"]
        records = data["records"]
        if not isinstance(tasks, list) or not 1 <= len(tasks) <= 50 or not isinstance(records, dict):
            raise ControlError("Invalid task state.")
        ids = [safe_id(t["id"]) for t in tasks]
        if len(set(ids)) != len(ids) or set(ids) != set(records):
            raise ControlError("Task/record mismatch.")
        for task in tasks:
            id = task["id"]; r = records[id]
            status = enum(r["status"], TASK)
            tier = enum(task["tier"], {"S","A","B","C","D"})
            provider = enum(task["provider"], {"codex","claude","chatgpt","comfyui","tripo","other"})
            design = status == "pending" and tier == "S" and not r["design_approval"]
            rows.append(row(id, "design_approval_required" if design else status,
                            provider + " / Tier " + tier, design or status == "submitted"))
    elif kind == "worker":
        rows.append(row(data["run_id"], enum(data["status"], WORKER), "run receipt"))
        for id, status in rows_map(data["tasks"]):
            rows.append(row(id, enum(status, WORKER), "task receipt"))
    elif kind == "nightly":
        rows.append(row(data["night"], enum(data["status"], NIGHTLY), "night receipt"))
        tasks = data["tasks"]
        if not isinstance(tasks, list) or len(tasks) > 50:
            raise ControlError("Invalid nightly task list.")
        for t in tasks:
            rows.append(row(t["id"], enum(t["status"], TASK),
                            enum(t["provider"], {"claude","codex","chatgpt","comfyui","tripo","other"}), t["status"] == "submitted"))
    elif kind == "assets":
        if data["version"] != 1:
            raise ControlError("Unsupported asset state.")
        for id, rec in rows_map(data["records"]):
            status = enum(rec["status"], ASSET)
            unseen = rec.get("human_review_pending") is True
            rows.append(row(id, status, "asset / not seen by a person" if unseen else "asset", unseen or status == "review_pending"))
    elif kind == "release":
        if data["version"] != 1:
            raise ControlError("Unsupported release state.")
        for id, rec in rows_map(data["releases"]):
            status = enum(rec["state"], RELEASE)
            rows.append(row(id, status, enum(rec["plan"]["platform"], {"ios","android"}),
                            status in {"draft","build_finished","test_verified"}))
    elif kind in {"deployment", "infrastructure"}:
        if data["schema"] != 1:
            raise ControlError("Unsupported ledger.")
        status = enum(data["state"], DEPLOY if kind == "deployment" else INFRA)
        rows.append(row(data["plan"]["id"], status, "ledger",
                        status in {"draft","workflow_succeeded","staging_verified","planned","applied_unverified"}))
    elif kind == "operations":
        if data["schema"] != 1:
            raise ControlError("Unsupported ops state.")
        checks = data["config"]["checks"]
        records = data["checks"]
        if not isinstance(checks,list) or not 1 <= len(checks) <= 50 or not isinstance(records,dict):
            raise ControlError("Invalid operations state.")
        ids = [safe_id(c["id"]) for c in checks]
        if len(set(ids)) != len(ids) or set(ids) != set(records):
            raise ControlError("Operations check mismatch.")
        for c in checks:
            r = records[c["id"]]; observed = r["observed_at"]
            stale = type(observed) is not int or not 0 <= at-observed <= 900 or (
                c["source"] == "uptimerobot" and data["poll_status"] == "poll_interrupted")
            status = "unknown" if stale else enum(r["status"], OPS)
            active = r["active"] is not None
            rows.append(row(c["id"],status, "未確認・期限切れ" if stale else ("障害候補あり" if active else "監視観測"), active))
    else:
        raise ControlError("Unsupported source.")
    if len(rows) > MAX_ROWS + 1:
        raise ControlError("Too many rows.")
    return rows


def dashboard(settings, at=None):
    at = int(time.time()) if at is None else at
    sources = []
    for item in settings["sources"]:
        source = {"id":item["id"],"kind":item["kind"],"label":KINDS[item["kind"]],"status":"unavailable","updated_at":None,"rows":[]}
        try:
            data, mtime = private_json(item["file"])
            source.update(rows=project(item["kind"],data,at),updated_at=mtime,status="available")
        except (OSError,ValueError,KeyError,TypeError,RecursionError):
            pass  # Explicit unavailable status, never pretend success or echo source content/path.
        sources.append(source)
    # Only task-state rows count as development tasks; never count overlapping receipts twice.
    tasks = [r for s in sources if s["kind"] == "tasks" for r in s["rows"]]
    ops = [r for s in sources if s["kind"] == "operations" for r in s["rows"]]
    review = [r for s in sources if s["kind"] not in {"worker","nightly"} for r in s["rows"] if r["approval"]]
    return {"observed_at":at,"sources":sources,"summary":{
        "sources_available":sum(s["status"]=="available" for s in sources),
        "sources_configured":len(sources), "tasks":dict(Counter(r["status"] for r in tasks)),
        "approval_candidates":len(review), "operations":dict(Counter(r["status"] for r in ops))}}


def catalog():
    return {"modules": {k: {"phase":v["phase"],"requires":v["requires"],"requirements":v["requirements"],
                            "description":v["description"]} for k,v in modules.CATALOG.items()},
            "profiles": modules.PROFILES}


def plan(value):
    resolved = modules.resolve(value)
    return {"config":value,"enabled":resolved["enabled"],"added_dependencies":resolved["added_dependencies"],
            "file_count":len(resolved["files"]),"commands":sorted(resolved["commands"])}


class Handler(BaseHTTPRequestHandler):
    server_version = "FactoryControl"
    sys_version = ""

    def log_message(self,*args):
        pass  # No credentials, URLs or request bodies in access logs.

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def send(self,status,body=b"",content="application/json; charset=utf-8",extra=None):
        self.send_response(status)
        self.send_header("Content-Type",content)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        for k,v in (extra or {}).items(): self.send_header(k,v)
        self.end_headers()
        self.wfile.write(body)

    def js(self,status,payload):
        self.send(status,json.dumps(payload,ensure_ascii=False,separators=(",",":")).encode())

    def allowed(self, post=False):
        host = "127.0.0.1:"+str(self.server.server_port)
        if self.headers.get_all("Host") != [host] or self.headers.get("Sec-Fetch-Site") in {"cross-site","same-site"}:
            self.js(403,{"error":"local origin required"}); return False
        if post and self.headers.get_all("Origin") != ["http://"+host]:
            self.js(403,{"error":"local origin required"}); return False
        auth = self.headers.get_all("Authorization")
        if not auth or len(auth)!=1 or not hmac.compare_digest(auth[0].encode("utf-8"), self.server.authorization):
            self.send(401,b"Authentication required","text/plain; charset=utf-8",{"WWW-Authenticate":'Basic realm="Factory local", charset="UTF-8"'})
            return False
        return True

    def do_GET(self):
        if not self.allowed(): return
        static = {"/":("index.html","text/html; charset=utf-8"),"/app.js":("app.js","text/javascript; charset=utf-8"),"/style.css":("style.css","text/css; charset=utf-8")}
        if self.path in static:
            name,mime = static[self.path]
            self.send(200,(STATIC/name).read_bytes(),mime)
        elif self.path == "/api/dashboard":
            self.js(200,dashboard(self.server.settings))
        elif self.path == "/api/catalog":
            self.js(200,catalog())
        else:
            self.js(404,{"error":"not found"})

    def do_POST(self):
        if not self.allowed(post=True): return
        if self.path != "/api/plan":
            self.js(404,{"error":"not found"});return
        try:
            length = self.headers.get_all("Content-Length")
            if self.headers.get("Transfer-Encoding") or not length or len(length)!=1 or not re.fullmatch(r"[0-9]{1,6}",length[0]):
                raise ControlError("Invalid request length.")
            n=int(length[0])
            if not 1 <= n <= MAX_BODY or self.headers.get_content_type() != "application/json":
                raise ControlError("Invalid request body.")
            value=json.loads(self.rfile.read(n))
            self.js(200,plan(value))
        except (ValueError,TypeError,KeyError,modules.ModuleError,RecursionError):
            self.js(400,{"error":"構成が無効です。依存モジュールと選択を確認してください。"})


def server(settings, port=8765, password=None):
    settings = config(settings)
    password = password or secrets.token_urlsafe(32)
    http = HTTPServer(("127.0.0.1",port),Handler)
    http.settings = settings
    http.authorization = b"Basic "+base64.b64encode(("factory:"+password).encode())
    return http,password


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",type=Path,required=True)
    p.add_argument("--port",type=int,default=8765)
    a=p.parse_args(argv)
    try:
        if not 1024 <= a.port <= 65535:
            raise ControlError("Port outside bounds.")
        settings,_=private_json(a.config)
        http,password=server(settings,a.port)
        with http:
            print(f"Open http://127.0.0.1:{http.server_port}/\nUser: factory\nSession password: {password}\nCtrl-C to stop. Keep this terminal private.",flush=True)
            http.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (ControlError,OSError,ValueError,KeyError,TypeError):
        print("Control Center could not start; check private configuration/port.",file=sys.stderr)
        return 2
    return 0


if __name__=="__main__":
    sys.exit(main())
