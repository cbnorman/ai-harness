"""Generic allowlisting reverse proxy.

Holds no domain knowledge of any particular upstream (Anthropic, UniFi, or
otherwise) — upstreams, their credentials, and which method/path prefixes are
proxyable are all declared in a mounted UPSTREAMS_FILE. This process is the
only thing in the deployment that ever sees the real API keys; callers reach
it over the network (a separate pod/Service) and get only what the allowlist
permits.
"""

import http.server
import json
import os
import socketserver
import sys

import httpx
import yaml

UPSTREAMS_FILE = os.environ.get("UPSTREAMS_FILE", "/config/upstreams.yaml")
LISTEN_HOST = os.environ.get("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8765"))
MAX_RESPONSE_BYTES = int(os.environ.get("MAX_RESPONSE_BYTES", str(5 * 1024 * 1024)))
HTTP_TIMEOUT = float(os.environ.get("PROXY_HTTP_TIMEOUT", "60"))


def load_upstreams():
    with open(UPSTREAMS_FILE) as f:
        raw = yaml.safe_load(f)

    upstreams = {}
    for name, cfg in raw["upstreams"].items():
        with open(cfg["secret_file"]) as sf:
            secret_value = sf.read().strip()
        upstreams[name] = {
            "base_url": cfg["base_url"].rstrip("/"),
            "auth_header": cfg["auth_header"],
            "secret_value": secret_value,
            "extra_headers": cfg.get("extra_headers", {}),
            "tls_verify": cfg.get("tls_verify", True),
            "allow": [
                (rule["method"].upper(), rule["path_prefix"]) for rule in cfg.get("allow", [])
            ],
        }
    return upstreams


UPSTREAMS = load_upstreams()
print(f"secrets-proxy: loaded {len(UPSTREAMS)} upstream(s): {', '.join(UPSTREAMS)}")


def is_allowed(upstream, method, path):
    for allowed_method, prefix in upstream["allow"]:
        if method == allowed_method and path.startswith(prefix):
            return True
    return False


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Default logging is fine (method/path/status only) — never log headers/bodies.
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send_json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _proxy(self, method):
        if self.path == "/healthz":
            self._send_json(200, {"ok": True})
            return

        parts = self.path.lstrip("/").split("/", 1)
        upstream_name = parts[0]
        rest = "/" + parts[1] if len(parts) > 1 else "/"

        upstream = UPSTREAMS.get(upstream_name)
        if upstream is None:
            self._send_json(404, {"error": f"unknown upstream: {upstream_name}"})
            return

        if not is_allowed(upstream, method, rest):
            self._send_json(403, {"error": "method/path not allowlisted for this upstream"})
            return

        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else None

        headers = dict(upstream["extra_headers"])
        headers[upstream["auth_header"]] = upstream["secret_value"]
        if body:
            headers.setdefault("Content-Type", self.headers.get("Content-Type", "application/json"))

        try:
            resp = httpx.request(
                method,
                upstream["base_url"] + rest,
                content=body,
                headers=headers,
                timeout=HTTP_TIMEOUT,
                verify=upstream["tls_verify"],
            )
        except httpx.HTTPError as exc:
            self._send_json(502, {"error": f"upstream request failed: {exc.__class__.__name__}"})
            return

        content = resp.content[:MAX_RESPONSE_BYTES]
        self.send_response(resp.status_code)
        self.send_header("Content-Type", resp.headers.get("Content-Type", "application/octet-stream"))
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self._proxy("GET")

    def do_POST(self):
        self._proxy("POST")

    def do_PUT(self):
        self._proxy("PUT")

    def do_DELETE(self):
        self._proxy("DELETE")


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    print(f"secrets-proxy: listening on {LISTEN_HOST}:{LISTEN_PORT}")
    server.serve_forever()
