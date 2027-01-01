"""Tests must exercise this directory, never the installed gateway or an older engine."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent
OWN = ('pii_identifiers', 'excel_headers', 'document_gateway', 'safe_files', 'desktop_privacy')
sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def own_modules_only():
    # Some modules under test extend sys.path when loaded; undo that so a later reload cannot pick another copy.
    before = list(sys.path)
    yield
    sys.path[:] = before
    foreign = {name: module.__file__ for name in OWN if (module := sys.modules.get(name))
               and Path(module.__file__).resolve().parent != ROOT}
    assert not foreign, f'another gateway copy was loaded: {foreign}'


@pytest.fixture(autouse=True)
def no_real_windows(monkeypatch):
    """A test must never put a native dialog on the user's screen: cancel it and fail the test."""
    import subprocess
    real, opened = subprocess.run, []

    def run(command, *args, **kwargs):
        if isinstance(command, (list, tuple)) and command and str(command[0]).endswith('osascript'):
            opened.append(command[0])
            return subprocess.CompletedProcess(command, 1, '', '')
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, 'run', run)
    yield
    assert not opened, 'a test tried to open a real window; stub choose_header_locally in it'
