"""Stand-in for Infisical used only by prod-smoke.sh: Universal Auth login and raw secret
reads, served from /stub/secrets.json (random values the smoke run generates). Never used
outside that test."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

with open("/stub/secrets.json", encoding="utf-8") as fh:
    DATA = json.load(fh)
CLIENT_SECRET = DATA.pop("__client_secret__")
TOKEN = "smoke-access-token"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        # Paths name secrets, never values; keep a trace for debugging.
        print("stub:", self.command, urlparse(self.path).path, flush=True)

    def _send(self, code: int, body: dict[str, object]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path != "/api/v1/auth/universal-auth/login" or body.get("clientSecret") != CLIENT_SECRET:
            return self._send(401, {"message": "unauthorized"})
        self._send(200, {"accessToken": TOKEN, "expiresIn": 600})

    def do_GET(self) -> None:
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._send(401, {"message": "unauthorized"})
        path = urlparse(self.path).path
        prefix = "/api/v3/secrets/raw/"
        name = unquote(path[len(prefix):]) if path.startswith(prefix) else ""
        if name not in DATA:
            return self._send(404, {"message": "not found"})
        self._send(200, {"secret": {"secretKey": name, "secretValue": DATA[name]}})


ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()  # noqa: S104 (test network)
