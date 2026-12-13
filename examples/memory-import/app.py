"""Synthetic batch importer; it does not use real photos or customer data."""

import hashlib
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

RECEIPT = Path("/state/import.json")
EXPECTED = {"batches": 5, "bytes": 640 * 1024 * 1024}
BASE = "http://127.0.0.1:8080"


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, payload):
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        if self.path == "/ready":
            self.reply(200, {"ready": True})
        elif self.path == "/receipt" and RECEIPT.is_file():
            self.reply(200, json.loads(RECEIPT.read_text(encoding="utf-8")))
        else:
            self.reply(404, {"error": "Not found."})

    def do_POST(self):
        if self.path != "/import":
            self.reply(404, {"error": "Not found."})
            return
        # Keep every chunk resident until the receipt is committed.
        chunks = [bytes([i + 1]) * (128 * 1024 * 1024) for i in range(EXPECTED["batches"])]
        digest = hashlib.sha256()
        for chunk in chunks:
            digest.update(chunk)
        receipt = {**EXPECTED, "sha256": digest.hexdigest()}
        pending = RECEIPT.with_suffix(".tmp")
        pending.write_text(json.dumps(receipt), encoding="utf-8")
        pending.replace(RECEIPT)
        self.reply(200, receipt)


def fetch(path, method="GET"):
    with urlopen(Request(BASE + path, method=method), timeout=20) as response:
        return json.load(response)


def main(mode: str) -> int:
    if mode == "serve":
        with HTTPServer(("127.0.0.1", 8080), Handler) as server:
            server.serve_forever()
    if mode == "ready":
        return int(fetch("/ready") != {"ready": True})
    if mode in ("import", "verify"):
        result = fetch("/import", "POST") if mode == "import" else fetch("/receipt")
        # Hash of five ordered 128 MiB batches, computed independently in the fixture test.
        return int(result != {
            **EXPECTED,
            "sha256": "3c9692a738fd5ac0f8420dbd7fd314a12eda10b4410c4a7ab40e0f9c61c22bb7",
        })
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
