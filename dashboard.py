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
import re
import socketserver

RESULTS_DIR = os.environ.get("RESULTS_DIR", "/data")
LISTEN_HOST = os.environ.get("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8080"))
TITLE = os.environ.get("DASHBOARD_TITLE", "AI Harness Results")

PAGE_STYLE = """
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; max-width: 860px; margin: 2rem auto; padding: 0 1rem; color: #1a1a1a; line-height: 1.55; }
h1 { font-size: 1.5rem; margin-bottom: 0.25rem; }
h2 { font-size: 1.1rem; color: #555; margin-top: 2rem; }
h3 { font-size: 1.15rem; margin: 1.75rem 0 0.6rem; padding-bottom: 0.3rem; border-bottom: 2px solid #e5e5e5; }
.meta { color: #666; font-size: 0.9rem; margin-bottom: 1.5rem; }
.error { color: #b00020; font-weight: bold; }
.summary ul { padding-left: 1.3rem; margin: 0.5rem 0 1.25rem; }
.summary li { margin: 0.4rem 0; }
.summary p { margin: 0.75rem 0; }
.summary code { background: #f0f0f0; padding: 0.1rem 0.35rem; border-radius: 4px; font-size: 0.9em; }
.summary strong { color: #111; }
ul.runs { list-style: none; padding: 0; }
ul.runs li { padding: 0.25rem 0; }
a { color: #0060df; }

@media (prefers-color-scheme: dark) {
  body { background: #1a1a1a; color: #e5e5e5; }
  h2 { color: #aaa; }
  h3 { border-bottom-color: #333; }
  .meta { color: #999; }
  .summary code { background: #2a2a2a; color: #e5e5e5; }
  .summary strong { color: #fff; }
  a { color: #66aaff; }
}
"""

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_CODE_RE = re.compile(r"`([^`]+?)`")


def _inline(escaped_text):
    """Applies bold/code formatting to already-escaped text. Never touches
    raw input directly, so it cannot introduce unescaped markup."""
    escaped_text = _CODE_RE.sub(lambda m: f"<code>{m.group(1)}</code>", escaped_text)
    escaped_text = _BOLD_RE.sub(lambda m: f"<strong>{m.group(1)}</strong>", escaped_text)
    return escaped_text


def render_markdown(text):
    """Dependency-free renderer for the narrow markdown subset the agent's
    system prompt asks for (## headers, bullet lists, **bold**, `code`).

    Every line is HTML-escaped before any formatting is applied, so agent
    output can never inject raw HTML into the page — even if prompt-injected
    text from an untrusted device name made it into the summary.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    parts = []
    in_list = False

    def close_list():
        nonlocal in_list
        if in_list:
            parts.append("</ul>")
            in_list = False

    for raw_line in lines:
        line = raw_line.rstrip()
        if not line:
            close_list()
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            close_list()
            level = min(len(heading.group(1)) + 1, 6)  # "## Security" -> h3, under the page's h1/h2
            text_html = _inline(html.escape(heading.group(2)))
            parts.append(f"<h{level}>{text_html}</h{level}>")
            continue

        bullet = re.match(r"^[-*]\s+(.*)$", line)
        if bullet:
            if not in_list:
                parts.append("<ul>")
                in_list = True
            parts.append(f"<li>{_inline(html.escape(bullet.group(1)))}</li>")
            continue

        close_list()
        parts.append(f"<p>{_inline(html.escape(line))}</p>")

    close_list()
    return "\n".join(parts)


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
    <div class="summary">{render_markdown(summary)}</div>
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
