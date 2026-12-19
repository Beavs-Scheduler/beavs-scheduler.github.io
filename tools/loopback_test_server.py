#!/usr/bin/env python3
"""Loopback test server for the Beavs Scheduler course autocomplete feature.

Serves the working tree's index.html on 127.0.0.1 and injects a small fetch
shim so the page can query the live OSU Schedule of Classes API from a
loopback origin. The local proxy exists only because the production CORS
workers allow the published GitHub Pages origin, not http://127.0.0.1.

Usage:
    python3 tools/loopback_test_server.py [--port 8123]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OSU_API_PREFIX = "https://classes.oregonstate.edu/api/"
DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:145.0) Gecko/20100101 Firefox/145.0"
)


def git_label() -> str:
    try:
        branch = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--abbrev-ref", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        commit = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return f"{branch} @ {commit}"
    except Exception:
        return "working tree"


def build_injection(label: str) -> str:
    safe_label = "".join(ch for ch in label if ch.isalnum() or ch in " @._-")
    return f"""<!-- loopback test harness (injected, not part of index.html) -->
<div id="loopback-test-badge" style="position:fixed;left:10px;bottom:10px;z-index:99999;background:#171512;color:#fff;font:600 11px/1.4 system-ui,sans-serif;padding:5px 9px;border-radius:999px;opacity:.78;pointer-events:none;">LOOPBACK TEST · {safe_label} · live OSU API via local proxy</div>
<script>
(function () {{
  const OSU_API_PREFIX = {json.dumps(OSU_API_PREFIX)};
  const PROXY_PREFIXES = [
    "https://osu-proxy.fatlock17122007.workers.dev/?url=",
    "https://osu-proxy.phatloc17122007.workers.dev/?url=",
  ];
  const realFetch = window.fetch.bind(window);
  function unwrapOsuUrl(rawUrl) {{
    if (rawUrl.startsWith(OSU_API_PREFIX)) return rawUrl;
    for (const prefix of PROXY_PREFIXES) {{
      if (rawUrl.startsWith(prefix)) {{
        try {{
          const decoded = decodeURIComponent(rawUrl.slice(prefix.length));
          if (decoded.startsWith(OSU_API_PREFIX)) return decoded;
        }} catch (_) {{}}
      }}
    }}
    return null;
  }}
  window.fetch = function (input, init) {{
    const rawUrl = typeof input === "string" ? input : (input && input.url) || String(input);
    const osuUrl = unwrapOsuUrl(rawUrl);
    if (osuUrl) {{
      const localUrl = "/__osu_proxy?url=" + encodeURIComponent(osuUrl);
      return realFetch(localUrl, init);
    }}
    return realFetch(input, init);
  }};
}})();
</script>
"""


class LoopbackHandler(SimpleHTTPRequestHandler):
    root = ROOT

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(self.root), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _serve_index(self):
        html = (self.root / "index.html").read_text(encoding="utf-8")
        injection = build_injection(git_label())
        if "</body>" in html:
            html = html.replace("</body>", injection + "\n</body>", 1)
        else:
            html += injection
        raw = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/", "/index.html"):
            self._serve_index()
            return
        super().do_GET()

    def _proxy_osu_api(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length) if length > 0 else b""
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        target = (query.get("url") or [""])[0]
        parsed = urllib.parse.urlsplit(target)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "classes.oregonstate.edu"
            or not parsed.path.startswith("/api/")
        ):
            self._send_json(400, {"error": "Only https://classes.oregonstate.edu/api/ is proxied."})
            return

        headers = {
            "Content-Type": self.headers.get("Content-Type", "application/json"),
            "Accept": "application/json",
            "User-Agent": self.headers.get("User-Agent") or DEFAULT_UA,
        }
        upstream_req = urllib.request.Request(target, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(upstream_req, timeout=25) as resp:
                payload = resp.read()
                content_type = resp.headers.get("Content-Type", "application/json; charset=utf-8")
                self.send_response(resp.status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
        except urllib.error.HTTPError as err:
            payload = err.read()
            self.send_response(err.code)
            self.send_header("Content-Type", err.headers.get("Content-Type", "text/plain; charset=utf-8"))
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except Exception as err:
            self._send_json(502, {"error": f"Upstream OSU API request failed: {err}"})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/__osu_proxy":
            try:
                self._proxy_osu_api()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self.send_error(404, "Not found")

    def _send_json(self, status, obj):
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *args):
        if "favicon" in (args[0] if args else ""):
            return
        super().log_message(fmt, *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8123, help="Loopback port (default: 8123)")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), LoopbackHandler)
    print(f"Loopback test page ({git_label()}): http://127.0.0.1:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
