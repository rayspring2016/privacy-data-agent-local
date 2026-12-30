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


def test_isolated_check_uses_disposable_archive_and_cleans_up(monkeypatch, tmp_path):
    source = tmp_path / "synthetic.py"
    source.write_text("# synthetic")
    files = {"tools/desktop_gateway/synthetic.py": source}
    visited = []
    monkeypatch.setattr(sys, "argv", ["verify_release.py", "--isolated"])
    monkeypatch.setattr(release, "inventory", lambda: files)
    def check(archive, selected):
        release.verify(archive, selected)
        assert archive.parent != release.ROOT / "release"
        visited.append(archive)
    monkeypatch.setattr(release, "test_archive", check)
    release.main()
    assert len(visited) == 1
    assert not visited[0].parent.exists()
    assert source.read_text() == "# synthetic"


@pytest.mark.parametrize("args", [["--build"], ["existing.zip"]])
def test_isolated_check_rejects_release_mutation_arguments(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["verify_release.py", "--isolated", *args])
    with pytest.raises(SystemExit) as error:
        release.main()
    assert error.value.code == 2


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
