"""Allowlisting HTTPS CONNECT proxy. Runs inside its own container; stdlib only.

Tunnels opaque TLS to exact approved hosts on port 443. It never decrypts
traffic, so it limits destinations, not what is sent to an approved destination.
Logs only host names and decisions, never request headers or payload.
"""
import argparse
import ipaddress
import json
import re
import select
import signal
import socket
import sys
import threading
import time

HOST = re.compile(r"(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
MAX_HEADER = 8192
MAX_CONNECTIONS = 64
IDLE_SECONDS = 900
IO_SECONDS = 60
SETUP_SECONDS = 30
# Clients give up after about 15 seconds; try the next address well before that.
ADDRESS_SECONDS = 5


def valid_host(value):
    """Exact DNS name only: no wildcard, IP literal, port or trailing dot."""
    return (isinstance(value, str) and bool(HOST.fullmatch(value))
            and not value.rsplit(".", 1)[-1].isdigit())


class ResolveError(OSError):
    """Name lookup failed, as opposed to a failed connection."""


def public_addresses(host):
    """Resolve here and refuse names pointing to host, LAN or metadata services."""
    found = []
    try:
        items = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ResolveError("lookup failed") from exc
    for item in items:
        address = item[4][0]
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast:
            raise PermissionError("non-public address")
        if address not in found:
            found.append(address)
    return found


def dial(host):
    error = OSError("no address")
    deadline = time.monotonic() + SETUP_SECONDS
    for address in public_addresses(host):  # bounded by the resolver's own timeout
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            return socket.create_connection((address, 443), timeout=min(ADDRESS_SECONDS, remaining))
        except OSError as exc:
            error = exc
    raise error


def parse(head):
    """Return (host, port) of a CONNECT request, or None if it is anything else."""
    try:
        method, target, version = head.split(b"\r\n", 1)[0].decode("ascii").split(" ")
        host, port = target.rsplit(":", 1)
    except (UnicodeError, ValueError):
        return None
    if method != "CONNECT" or version not in ("HTTP/1.0", "HTTP/1.1") or not re.fullmatch(r"[0-9]{1,5}", port):
        return None
    return host.lower(), int(port)


def relay(a, b):
    peers = {a: b, b: a}
    reading = [a, b]
    while reading:
        ready, _, _ = select.select(reading, [], [], IDLE_SECONDS)
        if not ready:
            return
        for source in ready:
            data = source.recv(65536)
            if data:
                peers[source].sendall(data)
            else:
                reading.remove(source)
                peers[source].shutdown(socket.SHUT_WR)


class Proxy:
    def __init__(self, allowed, connect=dial, log=None):
        self.allowed = frozenset(allowed)
        if not self.allowed or not all(valid_host(h) for h in self.allowed):
            raise ValueError("Exact approved host names required.")
        self.connect = connect
        self.log = log or (lambda record: print(json.dumps(record), flush=True))
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def refuse(self, client, status, reason, host=None, port=None, started=None):
        # Client-controlled names are logged only when well formed.
        record = {"decision": "deny" if status == 403 else "error", "reason": reason,
                  "host": host if host and valid_host(host) else None, "port": port}
        if started is not None:
            record["seconds"] = round(time.monotonic() - started, 1)
        self.log(record)
        client.sendall(f"HTTP/1.1 {status} Refused\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())

    def handle(self, client):
        with client:
            head = b""
            deadline = time.monotonic() + SETUP_SECONDS
            while b"\r\n\r\n" not in head:
                # Total limit: a slow sender must not hold a connection slot.
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("header deadline")
                client.settimeout(remaining)
                chunk = client.recv(4096)
                if not chunk:
                    return
                head += chunk
                if len(head) > MAX_HEADER:
                    return self.refuse(client, 403, "header too large")
            client.settimeout(IO_SECONDS)
            head, rest = head.split(b"\r\n\r\n", 1)
            target = parse(head)
            if target is None:
                return self.refuse(client, 403, "not a CONNECT request")
            host, port = target
            if port != 443 or host not in self.allowed:
                return self.refuse(client, 403, "destination not approved", host, port)
            started = time.monotonic()
            try:
                upstream = self.connect(host)
            except PermissionError:
                return self.refuse(client, 403, "non-public address", host, port, started)
            except ResolveError:
                return self.refuse(client, 502, "name lookup failed", host, port, started)
            except OSError:
                return self.refuse(client, 502, "connection failed", host, port, started)
            with upstream:
                upstream.settimeout(IO_SECONDS)
                self.log({"decision": "allow", "host": host, "port": port,
                          "seconds": round(time.monotonic() - started, 1)})
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if rest:
                    upstream.sendall(rest)
                relay(client, upstream)

    def worker(self, client):
        try:
            self.handle(client)
        except OSError as exc:
            self.log({"decision": "error", "reason": "connection " + type(exc).__name__})
        finally:
            self.slots.release()

    def serve(self, listener):
        while True:
            client, _ = listener.accept()
            if not self.slots.acquire(blocking=False):
                self.log({"decision": "error", "reason": "connection limit"})
                client.close()
                continue
            try:
                threading.Thread(target=self.worker, args=(client,), daemon=True).start()
            except RuntimeError:
                self.slots.release()
                client.close()
                self.log({"decision": "error", "reason": "thread limit"})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--listen", required=True, help="Alias existing only on the internal network.")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--allow", action="append", required=True)
    args = p.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    # Bind to the internal side only, so the outbound network cannot use the proxy.
    addresses = {i[4][0] for i in socket.getaddrinfo(args.listen, args.port, socket.AF_INET, socket.SOCK_STREAM)}
    if len(addresses) != 1:
        raise SystemExit("Expected exactly one internal listen address.")
    proxy = Proxy(args.allow)
    with socket.create_server((addresses.pop(), args.port)) as listener:
        proxy.log({"decision": "listening", "allowed": sorted(proxy.allowed)})
        proxy.serve(listener)


if __name__ == "__main__":
    main()
