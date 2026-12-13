"""A synthetic HTTP app that persists a bounded import through Redis."""

import hashlib
import socket
from http.server import BaseHTTPRequestHandler, HTTPServer


EXPECTED_DIGEST = b"3e5340292aca61cf2f425c47fb14388286ddab2cf32f0ed1731398a4e7183109"


def redis(*args: bytes):
    request = b"*" + str(len(args)).encode() + b"\r\n"
    for arg in args:
        request += b"$" + str(len(arg)).encode() + b"\r\n" + arg + b"\r\n"
    with socket.create_connection(("data", 6379), timeout=3) as conn:
        conn.sendall(request)
        with conn.makefile("rb") as stream:
            status = stream.readline()
            if status.startswith(b"+"):
                return status[1:].strip()
            if status.startswith(b"$"):
                size = int(status[1:])
                return stream.read(size) if size >= 0 else None
            raise ValueError("Redis command did not return the expected reply.")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            if self.path == "/ready" and redis(b"PING") == b"PONG":
                self.send_response(204)
                self.end_headers()
            elif self.path == "/receipt":
                receipt = redis(b"GET", b"fixture:receipt")
                digest = redis(b"GET", b"fixture:digest")
                if receipt == b"imported-3-batches" and digest == EXPECTED_DIGEST:
                    self.send_response(204)
                    self.end_headers()
                else:
                    self.send_error(404)
            else:
                self.send_error(404)
        except (OSError, ValueError):
            self.send_error(503)

    def do_POST(self):
        if self.path != "/import":
            self.send_error(404)
            return
        # A bounded synthetic workload, allocated in the app, not the probe.
        buffers = [bytes([n + 1]) * (100 * 1024 * 1024) for n in range(3)]
        checksum = hashlib.sha256()
        for block in buffers:
            checksum.update(block)
        try:
            encoded = checksum.hexdigest().encode("ascii")
            if (redis(b"SET", b"fixture:digest", encoded) != b"OK"
                    or redis(b"SET", b"fixture:receipt", b"imported-3-batches") != b"OK"
                    or redis(b"SAVE") != b"OK"):
                raise ValueError("Cannot persist the fixture receipt.")
        except (OSError, ValueError):
            self.send_error(503)
            return
        self.send_response(204)
        self.end_headers()


if __name__ == "__main__":
    with HTTPServer(("0.0.0.0", 8080), Handler) as server:
        server.serve_forever()
