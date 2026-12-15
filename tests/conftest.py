import os
import sys
from pathlib import Path

import pytest

# Always test this checkout, never an editable install of another worktree.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


# Read-only checks of a locally installed model; they skip when it is absent.
_REAL_HOME_TESTS = frozenset({"test_sota_tracker_self_test_when_installed"})


@pytest.fixture(autouse=True)
def _isolate_home(request, tmp_path_factory, monkeypatch):
    """Keep every test out of the real home folder.

    Without this, tests that fake an empty pane list prune live pane state in
    ~/.cache/panemog (breaking /fork in a running session), and installer tests
    rewrite ~/.claude settings. Some tests clear os.environ, so the env vars alone
    are not enough: Path.home() and expanduser are pinned too. Tests that patch
    these themselves still win.
    """
    if request.node.name in _REAL_HOME_TESTS:
        yield
        return
    home = tmp_path_factory.mktemp("home")
    real_expanduser = os.path.expanduser

    # A test that sets HOME itself is honored; only a cleared environment would
    # fall back to the real account's home, so that case is pinned here.
    def expanduser(path):
        if "HOME" not in os.environ:
            s = os.fspath(path)
            if isinstance(s, str) and (s == "~" or s.startswith("~/")):
                return str(home) + s[1:]
        return real_expanduser(path)

    def fake_home(cls):
        return Path(os.environ["HOME"]) if "HOME" in os.environ else home

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PANEMOG_STATE_DIR", str(home / ".cache" / "panemog"))
    monkeypatch.setattr(Path, "home", classmethod(fake_home))
    monkeypatch.setattr(os.path, "expanduser", expanduser)
    yield
