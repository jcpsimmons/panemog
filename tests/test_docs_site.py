"""The docs site must match the code: run scripts/build_docs.py --check under pytest.

Fails when a public `mog` command has no docs page, a page is stale relative to
docs/pages or the argparse tree.
Fix with: python3 scripts/build_docs.py
"""

import contextlib
import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_docs  # noqa: E402


class DocsSiteTests(unittest.TestCase):
    def test_docs_in_sync_with_code(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = build_docs.main(["--check"])
        self.assertEqual(rc, 0, err.getvalue())

    def test_every_public_command_documented(self) -> None:
        parser = build_docs._parser()
        cmds = build_docs.cli_commands(parser)
        owned = set()
        for path in build_docs.PAGES.glob("*.md"):
            meta, _ = build_docs.parse_page(path)
            owned.update(meta.get("commands", "").split())
        missing = sorted(set(build_docs.public_commands(cmds)) - owned)
        self.assertEqual(missing, [], f"undocumented commands: {missing}")


if __name__ == "__main__":
    unittest.main()
