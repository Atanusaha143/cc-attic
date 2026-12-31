import os
from pathlib import Path

import pytest

from tests.fakehome import FakeHome, install_stub

_REAL_HOME = Path(os.path.expanduser("~"))


@pytest.fixture
def real_home() -> Path:
    return _REAL_HOME


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """No test may see the real home folder, the real `claude` or the user's git settings."""
    root = tmp_path / "home"
    root.mkdir()
    bin_dir = tmp_path / "bin"
    install_stub(bin_dir)
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    return root


@pytest.fixture
def home(isolated) -> FakeHome:
    return FakeHome(isolated)


@pytest.fixture
def full_home(isolated) -> FakeHome:
    return FakeHome(isolated).fill()
