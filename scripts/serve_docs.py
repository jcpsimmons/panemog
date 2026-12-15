#!/usr/bin/env python3
"""Preview site/ locally with Vercel's cleanUrls (/docs/next -> next.html).

    python3 scripts/serve_docs.py [port]   # default 8799
"""

from __future__ import annotations

import functools
import http.server
import sys
from pathlib import Path

SITE = Path(__file__).resolve().parents[1] / "site"


class Handler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path: str) -> str:
        fs = Path(super().translate_path(path))
        if not fs.exists() and fs.with_suffix(".html").is_file():
            return str(fs.with_suffix(".html"))
        return str(fs)

    def log_message(self, *args: object) -> None:
        pass


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8799
    handler = functools.partial(Handler, directory=str(SITE))
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as srv:
        print(f"http://127.0.0.1:{port}/docs/")
        srv.serve_forever()


if __name__ == "__main__":
    main()
