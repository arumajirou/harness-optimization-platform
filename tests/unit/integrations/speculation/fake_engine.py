"""A stand-in for the engine: answers over real HTTP, records what it was asked."""

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

port, asked, options = int(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
if "--broken" in options:
    sys.exit(3)
MS_PER_TOKEN = 2.0 if "--fast" in options else 4.0


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.answer({"status": "ok", "loaded": True})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with asked.open("a") as log:
            log.write(json.dumps({"options": options, "body": body}) + "\n")
        text = body["messages"][-1]["content"]
        if "--failing" in options and "stock of record" in text:
            return self.answer({"error": "no"}, 500)
        key = re.search(r"stock of record (\S+)\?", text)
        found = re.search(rf"Record {key[1]}: stock (\d+)", text) if key else None
        reply = f"Answer: {found[1]}" if found else "SECRET REPLY"
        self.answer(
            {
                "choices": [{"message": {"content": reply}, "finish_reason": "stop"}],
                "usage": {"completion_tokens": 100, "completion_tokens_details": {"reasoning_tokens": 40}},
                "timings": {
                    "predicted_n": 100,
                    "predicted_ms": 100 * MS_PER_TOKEN,
                    "prompt_ms": 5,
                    "draft_n": 70,
                    "draft_n_accepted": 35,
                },
            }
        )


ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
