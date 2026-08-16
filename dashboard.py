"""Read-only results viewer.

Renders whatever an agent run wrote to RESULTS_DIR. Has no write endpoints
and makes no outbound network calls — it only ever reads the local
(read-only mounted) results volume. Authentication/authorization is expected
to be handled in front of this (e.g. Cloudflare Access); this app trusts
whatever reaches it.
"""

import html
import http.server
import json
import os
import socketserver

RESULTS_DIR = os.environ.get("RESULTS_DIR", "/data")
LISTEN_HOST = os.environ.get("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8080"))
TITLE = os.environ.get("DASHBOARD_TITLE", "AI Harness Results")

PAGE_STYLE = """
body { font-family: -apple-system, sans-serif; max-width: 860px; margin: 2rem auto; padding: 0 1rem; color: #1a1a1a; }
h1 { font-size: 1.4rem; }
.meta { color: #666; font-size: 0.9rem; margin-bottom: 1rem; }
.error { color: #b00020; font-weight: bold; }
pre.summary { white-space: pre-wrap; background: #f6f6f6; padding: 1rem; border-radius: 6px; }
ul.runs { list-style: none; padding: 0; }
ul.runs li { padding: 0.25rem 0; }
a { color: #0060df; }
"""


def list_runs():
    runs_dir = os.path.join(RESULTS_DIR, "runs")
    if not os.path.isdir(runs_dir):
        return []
    return sorted(f for f in os.listdir(runs_dir) if f.endswith(".json"))


def load_json(path):
    with open(path) as f:
        return json.load(f)


def render_run(result):
    esc = html.escape
    error_html = f'<p class="error">Error: {esc(result["error"])}</p>' if result.get("error") else ""
    summary = result.get("summary_markdown") or "(no summary produced)"
    return f"""
    <p class="meta">
      generated {esc(result.get('generated_at', '?'))} &middot;
      model {esc(result.get('model', '?'))} &middot;
      {esc(str(result.get('turns_used', '?')))} turn(s) &middot;
      {esc(str(result.get('duration_seconds', '?')))}s
    </p>
    {error_html}
    <pre class="summary">{esc(summary)}</pre>
    """


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_html(self, status, body):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            self._send_html(200, "ok")
            return

        if self.path == "/" or self.path == "/latest":
            latest_path = os.path.join(RESULTS_DIR, "latest.json")
            if not os.path.exists(latest_path):
                self._send_html(200, f"<html><body><h1>{html.escape(TITLE)}</h1><p>No runs yet.</p></body></html>")
                return
            result = load_json(latest_path)
            runs = list_runs()
            history = "".join(
                f'<li><a href="/runs/{html.escape(r)}">{html.escape(r)}</a></li>' for r in reversed(runs)
            )
            self._send_html(
                200,
                f"""<html><head><title>{html.escape(TITLE)}</title><style>{PAGE_STYLE}</style></head>
                <body>
                <h1>{html.escape(TITLE)}</h1>
                {render_run(result)}
                <h2>History</h2>
                <ul class="runs">{history}</ul>
                </body></html>""",
            )
            return

        if self.path.startswith("/runs/"):
            fname = os.path.basename(self.path[len("/runs/") :])
            run_path = os.path.join(RESULTS_DIR, "runs", fname)
            if not fname.endswith(".json") or not os.path.isfile(run_path):
                self._send_html(404, "not found")
                return
            result = load_json(run_path)
            self._send_html(
                200,
                f"""<html><head><title>{html.escape(fname)} - {html.escape(TITLE)}</title><style>{PAGE_STYLE}</style></head>
                <body>
                <p><a href="/">&larr; back</a></p>
                <h1>{html.escape(fname)}</h1>
                {render_run(result)}
                </body></html>""",
            )
            return

        self._send_html(404, "not found")


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    print(f"dashboard: listening on {LISTEN_HOST}:{LISTEN_PORT}")
    server.serve_forever()
