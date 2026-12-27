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
