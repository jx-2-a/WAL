"""Static workbench and same-origin gateway for a loopback WAL API."""

import argparse
import json
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
ASSETS = {
    "/index.html": "text/html",
    "/manifest.webmanifest": "application/manifest+json",
    "/app-icon-192.png": "image/png",
    "/app-icon-512.png": "image/png",
    "/xujian-reader.apk": "application/vnd.android.package-archive",
    "/workspace.css": "text/css",
    **{f"/{name}.js": "text/javascript" for name in (
        "install", "project-api", "workspace-list", "random-tool", "model-settings"
    )},
}


class FrontendHandler(BaseHTTPRequestHandler):
    timeout = 15

    def local_request(self):
        # Check Host and Origin before exposing the loopback API.
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        serve_origin = getattr(self.server, "serve_origin", None)
        if serve_origin and host == urlsplit(serve_origin).netloc:
            return (origin is None or origin == serve_origin) and (
                self.headers.get("Tailscale-User-Login") == self.server.serve_user
            )
        return host in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"} and (
            origin is None or origin == f"http://{host}"
        )

    def send_bytes(self, status, data, content_type):
        # Keep API results out of browser caches and prevent embedding.
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def reply(self, status, body):
        # Use the same JSON response format as the API.
        self.send_bytes(status, json.dumps(body, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def serve_asset(self, path):
        # Serve only the public workbench files.
        path = "/index.html" if path == "/" else path
        content_type = ASSETS.get(path)
        if content_type is None:
            return False
        if content_type.startswith("text/") or path.endswith(".webmanifest"):
            content_type += "; charset=utf-8"
        asset = ROOT / path[1:]
        if not asset.is_file():
            return False
        self.send_bytes(200, asset.read_bytes(), content_type)
        return True

    def do_GET(self):
        # Serve the workbench even if the remote API is temporarily offline.
        if not self.local_request():
            return self.reply(403, {"error": "Local workbench requests only."})
        if not self.serve_asset(self.path.split("?", 1)[0]):
            self.forward_api()

    def do_POST(self):
        # Forward writes only after validating the browser's origin.
        if not self.local_request():
            return self.reply(403, {"error": "Local workbench requests only."})
        self.forward_api()

    def forward_api(self):
        # Keep the existing session header and preserve whether Origin was supplied.
        path = self.path.split("?", 1)[0]
        if path != "/api/session" and not path.startswith("/api/v1/"):
            return self.reply(404, {"error": "Route not found."})
        port = self.server.api_port
        headers = {name: self.headers[name] for name in ("X-WAL-Session", "Content-Type") if name in self.headers}
        if "Origin" in self.headers:
            headers["Origin"] = f"http://127.0.0.1:{port}"
        body = None
        if self.command == "POST":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= 4_000_000 or "Transfer-Encoding" in self.headers:
                    raise ValueError
                body = self.rfile.read(length)
                if len(body) != length:
                    raise ValueError
            except (ValueError, OSError):
                return self.reply(400, {"error": "Invalid request body."})
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.connect()
            # Agent requests can run for multiple model calls.
            connection.sock.settimeout(None)
            connection.request(self.command, self.path, body, headers)
            response = connection.getresponse()
            data = response.read()
        except (OSError, HTTPException):
            return self.reply(502, {"error": "无法连接创作服务，请检查服务或 SSH 隧道。"})
        finally:
            connection.close()
        self.send_bytes(response.status, data, response.getheader("Content-Type", "application/json"))


def main():
    # Standalone frontend requires only the Python standard library.
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--api-port", type=int, required=True)
    parser.add_argument("--serve-origin", help="Exact HTTPS origin served by Tailscale")
    parser.add_argument("--serve-user", help="Allowed Tailscale user login")
    args = parser.parse_args()
    if not 1 <= args.api_port <= 65535 or args.api_port == args.port:
        parser.error("--api-port must be a valid port different from --port")
    if bool(args.serve_origin) != bool(args.serve_user) or (
        args.serve_origin and not args.serve_origin.startswith("https://")
    ):
        parser.error("Tailscale Serve needs an HTTPS origin and an allowed user")
    with ThreadingHTTPServer(("127.0.0.1", args.port), FrontendHandler) as server:
        server.api_port = args.api_port
        server.serve_origin = args.serve_origin
        server.serve_user = args.serve_user
        print(f"WAL frontend: http://127.0.0.1:{args.port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
