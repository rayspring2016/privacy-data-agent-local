"""Error codes must name the failing stage without leaking paths, text or mappings (synthetic only)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway


class Store:
    mapping = safe.MappingFile()
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def save(self, mapping): pass


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(safe, 'UnifiedIdentityStore', Store)
    monkeypatch.setattr(safe, 'verify_engine', lambda: None)
    monkeypatch.setattr(safe, 'local_display_settings', lambda path: None)


def code_of(tmp_path, path):
    with pytest.raises(Exception) as error:
        gateway.call('prepare_file', {'source_path': str(path), 'policy': {'salary': 'mask'}}, tmp_path / 'state')
    return gateway.error_code(error.value, 'prepare_file')


def test_empty_csv(tmp_path):
    p = tmp_path / 'e.csv'; p.write_text('')
    assert code_of(tmp_path, p) == 'INPUT_EMPTY'


def test_corrupt_xlsx(tmp_path):
    p = tmp_path / 'c.xlsx'; p.write_bytes(b'not a zip')
    assert code_of(tmp_path, p) == 'INPUT_PARSE_FAILED'


def test_ragged_csv(tmp_path):
    p = tmp_path / 'r.csv'; p.write_text('a,b\n1,2,3,4\n"x\n')
    assert code_of(tmp_path, p) in {'INPUT_PARSE_FAILED', 'LOCAL_PRIVACY_CHECK_FAILED'} and code_of(tmp_path, p) != 'LOCAL_PRIVACY_CHECK_FAILED'


def test_unreadable_file_permission_code(tmp_path):
    p = tmp_path / 'p.csv'; p.write_text('a\n1\n'); p.chmod(0)
    try:
        assert code_of(tmp_path, p) == 'INPUT_PATH_PERMISSION_DENIED'
    finally:
        p.chmod(0o600)


def test_gb18030_gets_friendly_code(tmp_path):
    p = tmp_path / 'g.csv'; p.write_bytes('姓名\n测试甲\n'.encode('gb18030'))
    assert code_of(tmp_path, p) == 'INPUT_ENCODING_UNSUPPORTED'


def test_corrupt_manifest_is_not_encoding_error(tmp_path):
    state = tmp_path / 'state'
    p = tmp_path / 'ok.csv'; p.write_text('项目\nA\n', encoding='utf-8')
    result = gateway.call('prepare_file', {'source_path': str(p), 'policy': {'salary': 'mask'}}, state)
    (state / 'private/published.json').write_text('{broken')
    with pytest.raises(Exception) as error:
        gateway.call('read_prepared', {'artifact_id': result['artifact_ids'][0]}, state)
    assert gateway.error_code(error.value, 'read_prepared') == 'ARTIFACT_UNREADABLE'


def test_corrupt_artifact_bytes_not_labelled_encoding(tmp_path):
    state = tmp_path / 'state'
    p = tmp_path / 'ok.csv'; p.write_text('项目\nA\n', encoding='utf-8')
    result = gateway.call('prepare_file', {'source_path': str(p), 'policy': {'salary': 'mask'}}, state)
    name = result['artifact_ids'][0]
    (state / 'workspace/prepared' / name).write_bytes(b'\xff\xfe\x00bad')
    manifest = json.loads((state / 'private/published.json').read_text())
    import hashlib
    manifest[name]['sha256'] = hashlib.sha256(b'\xff\xfe\x00bad').hexdigest()
    (state / 'private/published.json').write_text(json.dumps(manifest))
    with pytest.raises(Exception) as error:
        gateway.call('read_prepared', {'artifact_id': name}, state)
    assert gateway.error_code(error.value, 'read_prepared') == 'ARTIFACT_UNREADABLE'


def test_message_names_stage_and_leaks_nothing():
    reply = gateway.rpc({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                         'params': {'name': 'prepare_file', 'arguments': {'source_path': '/nonexistent/测试甲.csv'}}})
    text = reply['result']['content'][0]['text']
    assert reply['result']['isError'] and '测试甲' not in text and '/nonexistent' not in text
    assert '阶段' in text
