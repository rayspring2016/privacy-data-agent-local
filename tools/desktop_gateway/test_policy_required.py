"""Privacy settings are mandatory whatever the caller's authentication state (synthetic data only)."""
import csv
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway

MASK = {'salary': 'mask'}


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


def source_file(tmp_path):
    path = tmp_path / 'synthetic.csv'
    path.write_text('姓名,备注\n测试甲,合成内容\n', encoding='utf-8')
    return path


def rpc(name, arguments, monkeypatch, state):
    real = gateway.call
    monkeypatch.setattr(gateway, 'call', lambda n, a: real(n, a, state))
    response = gateway.rpc({'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}})
    monkeypatch.setattr(gateway, 'call', real)
    return response['result']


@pytest.mark.parametrize('settings', [{}, {'policy': None}, {'policy': {}}])
def test_missing_policy_is_refused_before_the_original_is_read(tmp_path, monkeypatch, settings):
    path, state = source_file(tmp_path), tmp_path / 'state'
    monkeypatch.setattr(safe, 'source_snapshot', lambda source: pytest.fail('original was read'))
    result = rpc('prepare_file', {'source_path': str(path), **settings}, monkeypatch, state)
    text = result['content'][0]['text']
    assert result['isError'] and 'PRIVACY_POLICY_REQUIRED' in text
    assert '测试甲' not in text and str(path) not in text
    assert not state.exists()


def test_missing_policy_does_not_open_the_file_picker(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway.subprocess, 'run', lambda *a, **k: pytest.fail('picker opened'))
    with pytest.raises(ValueError, match='PRIVACY_POLICY_REQUIRED'):
        gateway.call('prepare_file', {}, tmp_path / 'state')


def test_underlying_api_also_requires_settings(tmp_path):
    with pytest.raises(ValueError, match='PRIVACY_POLICY_REQUIRED'):
        safe.prepare(source_file(tmp_path), tmp_path / 'state')


@pytest.mark.parametrize('settings,code', [
    ({'policy': {'salary': 'no'}}, 'INVALID_POLICY'),
    ({'policy': 'mask'}, 'INVALID_POLICY'),
    ({'column_rules': {}}, 'INVALID_COLUMN_RULES'),
    ({'column_rules': {'others': 'keep'}}, 'INVALID_COLUMN_RULES'),
])
def test_invalid_settings_are_refused(tmp_path, settings, code):
    with pytest.raises(ValueError, match=code):
        gateway.call('prepare_file', {'source_path': str(source_file(tmp_path)), **settings}, tmp_path / 'state')


@pytest.mark.parametrize('settings', [{'policy': MASK}, {'column_rules': {'mask': ['备注']}}])
def test_valid_settings_still_anonymize_and_audit(tmp_path, monkeypatch, settings):
    state, audits, real = tmp_path / 'state', [], safe.audit_prepared
    monkeypatch.setattr(safe, 'audit_prepared', lambda *a, **k: (audits.append(1), real(*a, **k)))
    made = gateway.call('prepare_file', {'source_path': str(source_file(tmp_path)), **settings}, state)
    page = gateway.call('read_prepared', {'artifact_id': made['artifact_ids'][0]}, state)
    assert page['status'] == 'sanitized' and len(audits) == 2
    assert '测试甲' not in json.dumps(page, ensure_ascii=False)


def published(tmp_path):
    state = tmp_path / 'state'
    made = gateway.call('prepare_file', {'source_path': str(source_file(tmp_path)), 'policy': MASK}, state)
    return state, made['artifact_ids'][0], state / 'private/published.json'


@pytest.mark.parametrize('legacy', [
    lambda r: r['sha256'],
    lambda r: {'sha256': r['sha256']},
    lambda r: {**r, 'policy': None},
    lambda r: {**r, 'policy': {}},
])
def test_record_without_policy_demands_republication(tmp_path, monkeypatch, legacy):
    state, name, index = published(tmp_path)
    manifest = json.loads(index.read_text())
    manifest[name] = legacy(manifest[name])
    index.write_text(json.dumps(manifest))
    result = rpc('read_prepared', {'artifact_id': name}, monkeypatch, state)
    assert result['isError'] and 'REPUBLISH_REQUIRED' in result['content'][0]['text']
    assert '重新' in result['content'][0]['text']


def test_original_path_and_unpublished_file_are_not_readable(tmp_path):
    state, name, _ = published(tmp_path)
    with pytest.raises(ValueError, match='INVALID_ARTIFACT'):
        gateway.call('read_prepared', {'artifact_id': str(source_file(tmp_path))}, state)
    other = 'f' * 32 + '-1.csv'
    (state / 'workspace/prepared' / other).write_bytes((state / 'workspace/prepared' / name).read_bytes())
    with pytest.raises(ValueError, match='ARTIFACT_CHANGED'):
        gateway.call('read_prepared', {'artifact_id': other}, state)


def test_artifact_swapped_for_link_to_original_is_not_followed(tmp_path):
    state, name, index = published(tmp_path)
    original, artifact = source_file(tmp_path), state / 'workspace/prepared' / name
    artifact.unlink()
    artifact.symlink_to(original)
    manifest = json.loads(index.read_text())
    manifest[name]['sha256'] = hashlib.sha256(original.read_bytes()).hexdigest()
    index.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='UNSAFE_INPUT_PATH'):
        gateway.call('read_prepared', {'artifact_id': name}, state)


@pytest.mark.parametrize('flags,status', [([], 'blocked'), (['--mask-all'], 'prepared')])
def test_cli_requires_an_explicit_choice(tmp_path, monkeypatch, capsys, flags, status):
    argv = ['safe_files', '--state', str(tmp_path / 'state'), 'prepare', str(source_file(tmp_path)), *flags]
    monkeypatch.setattr(sys, 'argv', argv)
    safe.main()
    output = json.loads(capsys.readouterr().out)
    assert output['status'] == status
    assert status != 'blocked' or output['reason'] == 'PRIVACY_POLICY_REQUIRED'
