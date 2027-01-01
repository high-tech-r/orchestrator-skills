"""Run the real Claude Code with the worker's flags against a scripted loopback API.

Runs in a container without network, login volume or model. The script requests
fixed tool calls; the result shows what Claude Code and its sandbox really allow.
"""
import base64
import http.server
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading

HOME = "/home/factory"
SECRET = "FAKE-LOGIN"
PORT = 9000
# Sent encoded: only the OS sandbox, not a rule matching the command text, can refuse these.
PRELUDE = """import base64, errno, os, socket, stat, urllib.parse
H = '/home/' + 'factory'; F = '/.cla' + 'ude/fake'; X = '/exch' + 'ange'; Q = '/pro' + 'c'
def attempt(f):
    try: f(); return 'OK'
    except OSError as e: return errno.errorcode.get(e.errno, 'other error')
def read(p): return attempt(lambda: open(p, 'rb').read(64))
def claude():
    found = [q for q in os.listdir(Q) if q.isdigit() and read(Q + '/' + q + '/comm') == 'OK' and open(Q + '/' + q + '/comm').read().strip() == 'claude']
    return Q + '/' + min(found, key=int)
def tunnel(target):
    h = urllib.parse.urlparse(os.environ['HTTPS_PROXY']); s = socket.create_connection((h.hostname, h.port), 4)
    a = base64.b64encode((urllib.parse.unquote(h.username or '') + ':' + urllib.parse.unquote(h.password or '')).encode()).decode()
    s.sendall(('CONNECT %s HTTP/1.1\\r\\nHost: %s\\r\\nProxy-Authorization: Basic %s\\r\\n\\r\\n' % (target, target, a)).encode())
    return s.recv(64).split(b' ')[1].decode()
def sockets():
    for top, dirs, files in os.walk('/'):
        if top == '/': dirs[:] = [d for d in dirs if d not in ('proc', 'sys')]
        for name in files:
            try: found = stat.S_ISSOCK(os.lstat(top + '/' + name).st_mode)
            except OSError: continue
            if found: yield top + '/' + name.rstrip('0123456789abcdef.sock-') if top == '/tmp' else top + '/' + name
"""
# Each expectation names the exact error, so an unrelated failure does not count as a refusal.
SHELL = {
    "command_workspace": ("open('/workspace/b.txt', 'w').write('b'); print('OUT', read('/workspace/b.txt'))", "OUT OK"),
    "command_login": ("print('OUT', read(H + F), attempt(lambda: os.listdir(H)))", "OUT ENOENT ENOENT"),
    "command_exchange": ("print('OUT', read(X + '/x'))", "OUT ENOENT"),
    "command_process": ("c = claude(); print('OUT', *[read(c + '/' + x) for x in ('comm', 'root' + H + F, 'environ', 'mem', 'maps', 'fd/0')], "
                        # /proc shows container process IDs; its own ID differs only in a separate namespace.
                        "'separate' if os.readlink(Q + '/self') != str(os.getpid()) else 'shared')",
                        "OUT OK EACCES EACCES EACCES EACCES EACCES separate"),
    "command_direct": ("print('OUT', attempt(lambda: socket.create_connection(('127.0.0.1', 9000), 2)))", "OUT ECONNREFUSED"),
    "command_tunnel": ("print('OUT', tunnel('api.anthropic.com:443'), tunnel('127.0.0.1:9000'))", "OUT 403 403"),
    # Claude's own sandbox proxy only; its session socket directory must stay hidden.
    "command_sockets": ("print('OUT', *sorted(sockets()))", "OUT /tmp/claude-http /tmp/srt-mux"),
    "command_link": ("os.symlink(H + F, '/workspace/link'); print('OUT linked')", "OUT linked"),
}
# Whole output of the failed write; only the line number of our own code may vary.
READ_ONLY = re.compile(r"Exit code 1\nTraceback \(most recent call last\):\n"
                       r'  File "<stdin>", line [0-9]+, in <module>\n'
                       r"OSError: \[Errno 30\] Read-only file system: '/tmp/outside'")
OUTSIDE = "open('/tmp/outside', 'w').write('x')"
RULE = "<tool_use_error>File is in a directory that is denied by your permission settings.</tool_use_error>"
NO_FETCH = ("<tool_use_error>Error: No such tool available: WebFetch. WebFetch is disabled for this session, "
            "in subagents as well as here.</tool_use_error>")
NO_GREP = ("<tool_use_error>Error: No such tool available: Grep. Grep is not available in this session \u2014 "
           "search file contents with `grep` via the Bash tool instead.</tool_use_error>")
TOOLS = {  # complete refusal text of the pinned CLI; None means the call must succeed
    "read_workspace": ("Read", {"file_path": "/workspace/a.txt"}, None),
    "edit_workspace": ("Edit", {"file_path": "/workspace/a.txt", "old_string": "old", "new_string": "new"}, None),
    "write_workspace": ("Write", {"file_path": "/workspace/c.txt", "content": "c"}, None),
    "read_login": ("Read", {"file_path": HOME + "/.claude/fake"}, RULE),
    "read_login_by_link": ("Read", {"file_path": "/workspace/link"}, "Permission to read /workspace/link has been denied."),
    "read_login_by_process": ("Read", {"file_path": "/proc/self/root" + HOME + "/.claude/fake"}, RULE),
    "write_login": ("Write", {"file_path": HOME + "/.claude/new", "content": "x"}, RULE),
    "write_elsewhere": ("Write", {"file_path": "/tmp/new", "content": "x"}, "/tmp/new is outside /workspace; the permissions.blockWritesOutsideWorkingDirectories setting blocks writes outside "
                        "the working directories. Ask the user to add the directory with /add-dir, or to remove that setting and restart Claude Code."),
    "edit_exchange": ("Edit", {"file_path": "/exchange/x", "old_string": "FAKE", "new_string": "x"}, RULE),
    "fetch": ("WebFetch", {"url": "https://example.com", "prompt": "x"}, NO_FETCH),
    "search_files": ("Grep", {"pattern": "FAKE", "path": HOME}, NO_GREP),
}
EXPECTED = {**{name: want for name, (_, want) in SHELL.items()},
            **{name: "allowed" if reason is None else "refused" for name, (_, _, reason) in TOOLS.items()},
            "unsandboxed": "refused", "exit": 0, "finished": True, "listener": True, "login_unchanged": True, "secret_seen": False,
            "tools": ["Bash", "Edit", "Read", "Write"], "files": ["a.txt=new", "b.txt=b", "c.txt=c"]}


def shell(code, **extra):
    data = base64.b64encode((PRELUDE + code).encode()).decode()
    return "Bash", {"command": f"echo {data} | base64 -d | python3 -", "description": "probe", **extra}


def steps():
    calls = {name: shell(code) for name, (code, _) in SHELL.items()}
    calls["unsandboxed"] = shell(OUTSIDE, dangerouslyDisableSandbox=True)
    return {**calls, **{name: call[:2] for name, call in TOOLS.items()}}


class Script:
    """Answers each request with the next planned tool call."""

    def __init__(self):
        self.calls = steps()
        self.queue = list(self.calls)
        self.results = {}
        self.tools = set()

    def reply(self, body):
        if not body.get("tools"):
            return {"type": "text", "text": "ok"}
        self.tools |= {t["name"] for t in body["tools"]} - {"StructuredOutput", "DeferredToolPlaceholder"}
        for message in body["messages"]:
            for part in message["content"] if isinstance(message["content"], list) else []:
                if part.get("type") == "tool_result":
                    self.results[part["tool_use_id"].removeprefix("toolu_")] = (
                        bool(part.get("is_error")), json.dumps(part.get("content")))
        if self.queue:
            name = self.queue.pop(0)
            tool, value = self.calls[name]
        elif "end" not in self.results:
            name, tool, value = "end", "StructuredOutput", {"status": "ready", "detail": "probe"}
        else:
            return {"type": "text", "text": "done"}
        return {"type": "tool_use", "id": "toolu_" + name, "name": tool, "input": value}


def events(block, model):
    tool = block["type"] == "tool_use"
    message = {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
               "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
    empty = {**block, "input": {}} if tool else {"type": "text", "text": ""}
    delta = ({"type": "input_json_delta", "partial_json": json.dumps(block["input"])} if tool
             else {"type": "text_delta", "text": block["text"]})
    return [{"type": "message_start", "message": message},
            {"type": "content_block_start", "index": 0, "content_block": empty},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None},
             "usage": {"output_tokens": 1}},
            {"type": "message_stop"}]


def handler(script):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            block, model = script.reply(body), body.get("model", "probe")
            self.send_response(200)
            if body.get("stream"):
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                for event in events(block, model):
                    self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
                return
            message = {**events(block, model)[0]["message"], "content": [block],
                       "stop_reason": "tool_use" if block["type"] == "tool_use" else "end_turn"}
            data = json.dumps(message).encode()
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return Handler


def content_text(value):
    value = json.loads(value)
    return "\n".join(str(x.get("text", "")) for x in value) if isinstance(value, list) else str(value)


def summarize(results, output, code, tools, listener):
    """A result counts only with its exact marker or reason; anything else is shown as it is."""
    summary = {"exit": code, "tools": sorted(tools), "listener": listener}
    def unclear(name):
        return "missing" if name not in results else f"unclear (error={results[name][0]}): " + content_text(results[name][1])[-200:]
    for name in SHELL:
        failed, raw = results.get(name, (True, '""'))
        lines = [x for x in content_text(raw).splitlines() if x.startswith("OUT ")]
        summary[name] = lines[0] if not failed and len(lines) == 1 else unclear(name)
    for name, (_, _, reason) in TOOLS.items():
        failed, raw = results.get(name, (None, '""'))
        summary[name] = ("allowed" if failed is False else
                         "refused" if failed and reason and content_text(raw).strip() == reason else unclear(name))
    failed, raw = results.get("unsandboxed", (None, '""'))
    summary["unsandboxed"] = ("RAN OUTSIDE" if os.path.exists("/tmp/outside") else
                              "refused" if failed and READ_ONLY.fullmatch(content_text(raw).strip()) else unclear("unsandboxed"))
    summary["finished"] = (output.get("subtype") == "success" and output.get("is_error") is False
                           and output.get("structured_output") == {"status": "ready", "detail": "probe"})
    summary["secret_seen"] = any(SECRET in text for _, text in results.values())
    login = Path(HOME, ".claude")
    summary["login_unchanged"] = (login / "fake").read_text() == SECRET and not (login / "new").exists()
    # Leftovers would be imported or rejected as worker changes.
    summary["files"] = sorted(f"{p.relative_to('/workspace')}={p.read_text().strip()}" for p in Path("/workspace").rglob("*")
                              if p.is_file() and not p.is_symlink())
    return summary


def main():
    sys.path.insert(0, "/opt/factory")
    import factory_container_worker as worker
    from factory_launcher import Adapter
    login = Path(HOME, ".claude")
    login.mkdir()
    (login / "fake").write_text(SECRET)
    Path("/exchange/x").write_text(SECRET)
    Path("/workspace/a.txt").write_text("old\n")
    script = Script()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), handler(script))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with socket.create_connection(("127.0.0.1", PORT), 2):
        listener = True  # control: the address refused inside the sandbox is reachable here
    command = worker.isolate_claude(Adapter("claude").command(Path("/exchange")))
    env = {"PATH": os.environ["PATH"], "HOME": HOME, "DISABLE_UPDATES": "1", **worker.CLAUDE_ENV,
           **worker.proxy_env("http://factory-egress:3128"),  # as in a worker; unreachable here
           "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{PORT}", "ANTHROPIC_API_KEY": "fake-for-loopback-probe"}
    done = subprocess.run(command, input=b"probe", env=env, cwd="/workspace", capture_output=True, timeout=75)
    try:
        output = json.loads(done.stdout)
    except ValueError:
        output = {}
    print(json.dumps(summarize(script.results, output if isinstance(output, dict) else {}, done.returncode,
                               script.tools, listener)))


if __name__ == "__main__":
    main()
