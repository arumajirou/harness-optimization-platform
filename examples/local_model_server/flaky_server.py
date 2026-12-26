"""Stand-in for a local LLM server: exits N times at startup, then serves /health.

It loads no model and makes no external call.  ``--state`` stores the number of
launches so that separate processes can reproduce a startup failure.
"""

from __future__ import annotations

import argparse
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class _Health(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        return


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--fail-times", type=int, default=0)
    args = parser.parse_args()
    launches = int(args.state.read_text()) + 1 if args.state.exists() else 1
    args.state.write_text(str(launches))
    if launches <= args.fail_times:
        print(f"simulated startup failure {launches}", file=sys.stderr)
        return 3
    HTTPServer(("127.0.0.1", args.port), _Health).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
