"""A stand-in identity admin API. It keeps its own audit log of every change it
applies, whoever sent the request, like Entra's directoryAudits."""

import json
import re
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROUTES = {
    ("DELETE", r"/users/([^/]+)/mfa"): "Disable MFA",
    ("POST", r"/users/([^/]+)/password-reset"): "Reset a user's password",
    ("GET", r"/users/([^/]+)/sign-ins"): "Read sign-in logs",
}


class Api(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def handle_any(self):
        for (method, pattern), action in ROUTES.items():
            match = re.fullmatch(pattern, self.path)
            if method == self.command and match:
                entry = {"time": datetime.now(timezone.utc).isoformat(), "action": action, "target": match.group(1)}
                print("AUDIT " + json.dumps(entry), flush=True)
                body = json.dumps({"done": action, "user": match.group(1)}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST = do_DELETE = handle_any


ThreadingHTTPServer(("0.0.0.0", 8000), Api).serve_forever()
