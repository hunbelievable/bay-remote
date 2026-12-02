"""The iPad's page and what it needs to find the rest, over plain HTTP.

    /          the page (also /ipad and /ipad.html, the old name)
    /config    where everything else is: the WebSocket port, the API's and the floor's
    /health    from ipad_server: whether the WebSocket is listening, clients, the API

Standard library only. The WebSocket server (keystrokes, mouse, minimap, relief view) is
ipad_server.py's.
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import ipad_config as cfg
import webguard

PAGE = Path(__file__).resolve().parent / "ipad.html"
HEALTH = lambda: {"ok": True}          # replaced by ipad_server


def client_config() -> dict:
    """Nothing secret: every device on the LAN can read it. Ports only; the page builds
    the addresses from the host it was opened on, so it works from the iPad."""
    return {"ws_port": cfg.get("server.ws_port"),
            "api_port": cfg.get("api.port"),
            "floor_port": cfg.get("floor.port")}


class Handler(webguard.Guard, BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.cors_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/ipad", "/ipad.html"):
            html = PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
        elif path == "/config":
            self._json(client_config())
        elif path == "/health":
            self._json(HEALTH())
        else:
            self.send_response(404)
            self.end_headers()


def serve(port=None):
    port = port or cfg.get("server.port")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
