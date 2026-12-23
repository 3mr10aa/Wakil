#!/usr/bin/env python3
"""ستَب لـllama-server: نفس العقد اللي بنعتمد عليه (health + مفتاح + chat)."""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def main() -> int:
    argv = sys.argv[1:]
    port = int(argv[argv.index("--port") + 1])
    key = argv[argv.index("--api-key") + 1]

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _auth(self) -> bool:
            return self.headers.get("Authorization") == f"Bearer {key}"

        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
            else:
                self.send_response(404); self.end_headers()

        def do_POST(self):
            if not self._auth():
                self.send_response(401); self.end_headers()
                self.wfile.write(b'{"error":"bad key"}')
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            tools = body.get("tools") or []
            if tools:
                msg = {"role": "assistant", "content": "",
                       "tool_calls": [{"id": "call_0", "type": "function",
                                       "function": {"name": "web_search",
                                                    "arguments": {"q": "x"}}}]}
            else:
                msg = {"role": "assistant", "content": "أهلاً من المحرك"}
            payload = {"choices": [{"message": msg}],
                       "usage": {"total_tokens": 12}}
            data = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
