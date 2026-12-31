"""Egress proxy tests with real loopback sockets; no Internet or Docker needed."""
from pathlib import Path
import socket
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import factory_egress_proxy as egress


class EgressTests(unittest.TestCase):
    def setUp(self):
        self.logs = []
        self.dialed = []
        self.upstream = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(self.upstream.close)

    def connect(self, host):
        self.dialed.append(host)
        return socket.create_connection(self.upstream.getsockname())

    def request(self, data, connect=None):
        proxy = egress.Proxy(["ok.example.com"], connect or self.connect, self.logs.append)
        client, server = socket.socketpair()
        client.settimeout(5)
        proxy.slots.acquire()
        thread = threading.Thread(target=proxy.worker, args=(server,), daemon=True)
        thread.start()
        self.addCleanup(client.close)
        client.sendall(data)
        return client, thread

    def status(self, data, connect=None):
        client, thread = self.request(data, connect)
        value = int(client.recv(1024).split()[1])
        thread.join(5)
        return value

    def test_approved_host_tunnels_both_ways_with_half_close(self):
        client, thread = self.request(b"CONNECT ok.example.com:443 HTTP/1.1\r\n\r\nearly")
        remote, _ = self.upstream.accept()
        self.addCleanup(remote.close)
        remote.settimeout(5)
        self.assertIn(b" 200 ", client.recv(1024))
        self.assertEqual(remote.recv(5), b"early")
        client.shutdown(socket.SHUT_WR)
        self.assertEqual(remote.recv(1), b"")
        remote.sendall(b"reply")
        remote.close()
        self.assertEqual(client.recv(5), b"reply")
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertLess(self.logs[0].pop("seconds"), 5)
        self.assertEqual(self.logs, [{"decision": "allow", "host": "ok.example.com", "port": 443}])

    def test_everything_else_refused_without_dialing(self):
        for line in (b"CONNECT evil.example.com:443", b"CONNECT ok.example.com:80", b"CONNECT ok.example.com.:443",
                     b"CONNECT x.ok.example.com:443", b"CONNECT ok.example.com.evil.com:443",
                     b"CONNECT 169.254.169.254:443", b"CONNECT [::1]:443", b"GET http://ok.example.com/",
                     b"CONNECT ok.example.com", b"nonsense"):
            with self.subTest(line=line):
                self.assertEqual(self.status(line + b" HTTP/1.1\r\n\r\n"), 403)
        self.assertEqual(self.status(b"CONNECT ok.example.com:443 HTTP/1.1\r\nX: " + b"a" * 9000), 403)
        self.assertEqual(self.dialed, [])
        self.assertTrue(all(r["decision"] == "deny" for r in self.logs))

    def test_non_public_resolution_refused(self):
        for ip in ("127.0.0.1", "10.0.0.1", "172.17.0.1", "169.254.169.254", "::1", "fd00::1"):
            with self.subTest(ip=ip), patch.object(egress.socket, "getaddrinfo", return_value=[
                    (None, None, None, "", ("8.8.8.8", 443)), (None, None, None, "", (ip, 443))]):
                with self.assertRaises(PermissionError):
                    egress.public_addresses("ok.example.com")
                self.assertEqual(self.status(b"CONNECT ok.example.com:443 HTTP/1.1\r\n\r\n", egress.dial), 403)

    def test_upstream_failure_is_not_success(self):
        def fail(host):
            raise ConnectionRefusedError
        self.assertEqual(self.status(b"CONNECT ok.example.com:443 HTTP/1.1\r\n\r\n", fail), 502)
        self.assertEqual(self.logs[0]["decision"], "error")

    def test_slow_header_releases_slot(self):
        with patch.object(egress, "SETUP_SECONDS", 0.3):
            client, thread = self.request(b"CONNECT ok.example.com:443")
            for _ in range(20):
                thread.join(0.05)
                if not thread.is_alive():
                    break
                try:
                    client.sendall(b"x")
                except OSError:
                    pass
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.dialed, [])
        self.assertEqual(self.logs[-1]["decision"], "error")

    def test_dial_has_total_deadline(self):
        with patch.object(egress, "public_addresses", return_value=["8.8.8.8", "8.8.4.4", "1.1.1.1"]), \
                patch.object(egress.time, "monotonic", side_effect=[0, 0, 27, 31]), \
                patch.object(egress.socket, "create_connection", side_effect=TimeoutError) as connect:
            with self.assertRaises(OSError):
                egress.dial("ok.example.com")
        self.assertEqual([c.kwargs["timeout"] for c in connect.call_args_list], [5, 3])

    def test_thread_failure_keeps_serving(self):
        class Stop(Exception):
            pass
        proxy = egress.Proxy(["ok.example.com"], self.connect, self.logs.append)
        pairs = [socket.socketpair() for _ in range(egress.MAX_CONNECTIONS + 5)]
        self.addCleanup(lambda: [s.close() for pair in pairs for s in pair])
        class Listener:
            queue = [(server, None) for _, server in pairs]
            def accept(self):
                if not self.queue:
                    raise Stop
                return self.queue.pop()
        with patch.object(egress.threading.Thread, "start", side_effect=RuntimeError), self.assertRaises(Stop):
            proxy.serve(Listener())
        self.assertEqual({r["reason"] for r in self.logs}, {"thread limit"})
        self.assertTrue(proxy.slots.acquire(blocking=False))

    def test_failures_record_stage_and_time(self):
        def lookup(host):
            raise egress.ResolveError("lookup failed: internal detail")
        def refused(host):
            raise ConnectionRefusedError("internal detail")
        def private(host):
            raise PermissionError("internal detail")
        for connect, status, reason in ((lookup, 502, "name lookup failed"), (refused, 502, "connection failed"),
                                        (private, 403, "non-public address")):
            with self.subTest(reason=reason):
                self.logs.clear()
                with patch.object(egress.time, "monotonic", side_effect=[0, 0, 10, 17.04]):
                    self.assertEqual(self.status(b"CONNECT ok.example.com:443 HTTP/1.1\r\n\r\n", connect), status)
                self.assertEqual((self.logs[0]["reason"], self.logs[0]["seconds"]), (reason, 7.0))
                self.assertNotIn("internal detail", str(self.logs))
        with patch.object(egress.socket, "getaddrinfo", side_effect=socket.gaierror(socket.EAI_AGAIN, "x")):
            with self.assertRaises(egress.ResolveError):
                egress.dial("ok.example.com")

    def test_headers_never_logged(self):
        self.status(b"CONNECT evil\x1b.com:443 HTTP/1.1\r\nProxy-Authorization: secret\r\n\r\n")
        self.assertNotIn("secret", str(self.logs))
        self.assertIsNone(self.logs[0]["host"])


if __name__ == "__main__":
    unittest.main()
