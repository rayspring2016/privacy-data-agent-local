import pytest
from pathlib import Path
import subprocess
import sys
import privacy_data_agent

from privacy_data_agent import identity_store
from privacy_data_agent.identity_store import UnifiedIdentityStore
from privacy_data_agent.models import EntityType, MappingEntry, MappingFile


def entry(original="张三", token="PDA_1111111111111111", kind=EntityType.EMPLOYEE):
    return MappingEntry(entity_type=kind, original=original, token=token)


def test_persists_across_sessions_and_appends_entities(tmp_path, monkeypatch):
    path = tmp_path / "private/mapping.local.json"
    monkeypatch.setattr(identity_store, "identity_mapping_path", lambda: path)
    first = MappingFile(entries=[entry()])
    with UnifiedIdentityStore() as store:
        assert store.mapping.entries == []
        store.save(first)
    with UnifiedIdentityStore() as store:
        assert store.mapping == first
        store.save(MappingFile(entries=[entry("李四", "PDA_2222222222222222")]))
    with UnifiedIdentityStore() as store:
        assert [e.original for e in store.mapping.entries] == ["张三", "李四"]
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.with_suffix(".lock").exists()


def test_conflicting_old_mapping_is_rejected_without_changing_store(tmp_path, monkeypatch):
    path = tmp_path / "mapping.local.json"
    monkeypatch.setattr(identity_store, "identity_mapping_path", lambda: path)
    with UnifiedIdentityStore() as store:
        store.save(MappingFile(entries=[entry()]))
    original = path.read_bytes()
    with pytest.raises(ValueError, match="冲突"):
        with UnifiedIdentityStore(MappingFile(entries=[entry(token="PDA_9999999999999999")])):
            pass
    assert path.read_bytes() == original
    assert path.with_suffix(".lock").exists()


def test_different_entities_cannot_share_one_token(tmp_path, monkeypatch):
    path = tmp_path / "mapping.local.json"
    monkeypatch.setattr(identity_store, "identity_mapping_path", lambda: path)
    with pytest.raises(ValueError, match="冲突"):
        with UnifiedIdentityStore(MappingFile(entries=[entry(), entry("李四")])):
            pass
    assert not path.exists()


def test_same_text_in_different_entity_types_is_kept_separate(tmp_path, monkeypatch):
    path = tmp_path / "mapping.local.json"
    monkeypatch.setattr(identity_store, "identity_mapping_path", lambda: path)
    mapping = MappingFile(entries=[entry("销售部"), entry("销售部", "PDA_2222222222222222", EntityType.DEPARTMENT)])
    with UnifiedIdentityStore(mapping) as store:
        store.save(store.mapping)
    with UnifiedIdentityStore() as store:
        assert len(store.mapping.entries) == 2


def test_corrupt_store_is_not_silently_reset(tmp_path, monkeypatch):
    path = tmp_path / "mapping.local.json"
    path.write_text("private invalid content", encoding="utf-8")
    monkeypatch.setattr(identity_store, "identity_mapping_path", lambda: path)
    with pytest.raises(ValueError, match="无法读取") as exc:
        with UnifiedIdentityStore():
            pass
    assert "private invalid content" not in str(exc.value)
    assert path.read_text() == "private invalid content"
    assert path.with_suffix(".lock").exists()


def test_waiting_contender_succeeds_after_release_and_times_out_otherwise(tmp_path, monkeypatch):
    import threading
    import time
    path = tmp_path / "mapping.local.json"
    monkeypatch.setattr(identity_store, "identity_mapping_path", lambda: path)
    monkeypatch.setattr(UnifiedIdentityStore, "LOCK_WAIT_SECONDS", 3.0)
    holder = UnifiedIdentityStore().__enter__()
    threading.Timer(0.3, lambda: holder.__exit__(None, None, None)).start()
    started = time.monotonic()
    with UnifiedIdentityStore():
        assert 0.2 < time.monotonic() - started < 2.5
    monkeypatch.setattr(UnifiedIdentityStore, "LOCK_WAIT_SECONDS", 0.3)
    with UnifiedIdentityStore():
        started = time.monotonic()
        with pytest.raises(ValueError, match="正在使用"):
            with UnifiedIdentityStore():
                pass
        assert time.monotonic() - started >= 0.25


def test_concurrent_sessions_are_rejected_and_lock_is_released(tmp_path, monkeypatch):
    path = tmp_path / "mapping.local.json"
    monkeypatch.setattr(identity_store, "identity_mapping_path", lambda: path)
    monkeypatch.setattr(UnifiedIdentityStore, "LOCK_WAIT_SECONDS", 0)
    with UnifiedIdentityStore():
        with pytest.raises(ValueError, match="正在使用"):
            with UnifiedIdentityStore():
                pass
    with UnifiedIdentityStore():
        pass


def test_save_failure_preserves_previous_file(tmp_path, monkeypatch):
    path = tmp_path / "mapping.local.json"
    monkeypatch.setattr(identity_store, "identity_mapping_path", lambda: path)
    with UnifiedIdentityStore() as store:
        store.save(MappingFile(entries=[entry()]))
    original = path.read_bytes()

    def fail_replace(*args):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(identity_store.os, "replace", fail_replace)
    with pytest.raises(OSError):
        with UnifiedIdentityStore() as store:
            store.save(MappingFile(entries=[entry("李四", "PDA_2222222222222222")]))
    assert path.read_bytes() == original
    assert sorted(p.name for p in tmp_path.iterdir()) == ["mapping.local.json", "mapping.local.lock"]


def test_abandoned_empty_lock_does_not_block_new_session(tmp_path, monkeypatch):
    path = tmp_path / 'mapping.local.json'
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: path)
    path.with_suffix('.lock').touch()
    with UnifiedIdentityStore() as store:
        assert not store.mapping.entries


def test_process_death_releases_lock_without_rebuilding_mapping(tmp_path, monkeypatch):
    path = tmp_path / 'mapping.local.json'
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: path)
    with UnifiedIdentityStore() as store:
        store.save(MappingFile(entries=[entry()]))
    before = path.read_bytes()
    code = '''import importlib.util, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
spec = importlib.util.spec_from_file_location('crash_store', sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
m.identity_mapping_path = lambda: Path(sys.argv[2])
with m.UnifiedIdentityStore(): os._exit(17)
'''
    result = subprocess.run([sys.executable, '-I', '-c', code, identity_store.__file__, str(path),
        str(Path(privacy_data_agent.__file__).parents[1])], capture_output=True)
    assert result.returncode == 17
    with UnifiedIdentityStore() as store:
        assert store.mapping.entries == [entry()]
    assert path.read_bytes() == before


def test_losing_contender_does_not_remove_active_lock(tmp_path, monkeypatch):
    path = tmp_path / 'mapping.local.json'
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: path)
    monkeypatch.setattr(UnifiedIdentityStore, 'LOCK_WAIT_SECONDS', 0)
    with UnifiedIdentityStore():
        inode = path.with_suffix('.lock').stat().st_ino
        for _ in range(2):
            with pytest.raises(ValueError, match='正在使用'):
                with UnifiedIdentityStore(): pass
            assert path.with_suffix('.lock').stat().st_ino == inode
