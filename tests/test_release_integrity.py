"""Exercise release selection and reject stale gateway members without touching user state."""
import hashlib
from pathlib import Path
import sys
from zipfile import ZipFile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import verify_release as release


def test_default_archive_includes_gateway_version():
    engine, gateway = release.versions()
    assert release.default_archive().name.endswith(f"-v{engine}-gateway-{gateway}.zip")


def test_archives_are_immutable_and_checked_beyond_engine(tmp_path):
    file = tmp_path / "desktop_hook.py"
    file.write_text("# reviewed")
    files = {"tools/desktop_gateway/desktop_hook.py": file}
    path = tmp_path / "test.zip"
    release.build(path, files)
    with pytest.raises(FileExistsError):
        release.build(path, files)
    release.verify(path, files)
    path.unlink()
    release.build(path, files)
    path.unlink()
    file.write_text("# replacement")
    with pytest.raises(FileExistsError, match="metadata"):
        release.build(path, files)
    assert not path.exists()
    file.write_text("# reviewed")
    release.build(path, files)
    file.write_text("# replacement")
    with pytest.raises(ValueError, match="Mismatch"):
        release.verify(path, files)
    with ZipFile(path, "a") as z:
        z.writestr("privacy-data-agent-local/.env", "synthetic")
    release.sidecars(path)[0].write_text(hashlib.sha256(path.read_bytes()).hexdigest() + "  test.zip")
    with pytest.raises(ValueError, match="Unexpected"):
        release.verify(path, files)
