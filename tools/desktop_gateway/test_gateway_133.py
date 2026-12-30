"""Regression tests for gateway 1.3.3 using only synthetic data."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desktop_privacy as gateway
import safe_files as safe


def test_broker_version_and_selector_help():
    hello = gateway.rpc({'id': 1, 'method': 'initialize'})['result']
    assert hello['serverInfo']['version'] == gateway.GATEWAY_VERSION
    tools = gateway.rpc({'id': 2, 'method': 'tools/list'})['result']['tools']
    schema = next(t for t in tools if t['name'] == 'prepare_file')['inputSchema']
    help_text = schema['properties']['column_rules']['description']
    assert 'employee_id' in help_text and 'questionnaire_feedback' in help_text


def test_identity_diagnostics_have_bounded_coordinates_only(tmp_path, monkeypatch):
    source = tmp_path / 'unpublished.csv'
    source.write_text('项目,员工信息\n' + 'A,测试甲 测试乙 E001\n' * 102, encoding='utf-8')
    monkeypatch.setattr(safe, 'verify_engine', lambda: None)
    monkeypatch.setattr(safe, 'local_display_settings', lambda path: None)
    monkeypatch.setattr(safe.identity_store, 'identity_mapping_path', lambda: tmp_path / 'synthetic/store.json')
    call = gateway.call
    monkeypatch.setattr(gateway, 'call', lambda name, args: call(name, args, tmp_path / 'state'))
    reply = gateway.rpc({'id': 1, 'method': 'tools/call', 'params': {'name': 'prepare_file',
        'arguments': {'source_path': str(source), 'column_rules': {'identity': ['员工信息']}}}})['result']
    text = reply['content'][0]['text']
    assert reply['isError'] and 'COLUMN_IDENTITY_UNPARSEABLE' in text
    assert all(s not in text for s in ('测试甲', 'E001', '员工信息', str(tmp_path), source.name))
    assert json.loads(text.split('诊断：', 1)[1]) == {
        'unresolved_columns': ['B'], 'location_count': 102,
        'locations': [{'column': 'B', 'data_row': n} for n in range(1, 101)]}
    assert not list((tmp_path / 'state/workspace/prepared').glob('*.csv'))


@pytest.mark.parametrize('action,selector', [
    ('keep', {'header': '任意列'}), ('keep', {'letter': 'C'}), ('keep', {'index': 2}),
    ('mask', {'header': sorted(safe.FEEDBACK_HEADERS)[0]}),
    ('identity', {'header': sorted(safe.FEEDBACK_HEADERS)[0]}),
])
def test_feedback_cannot_expand_to_other_columns(action, selector):
    with pytest.raises(ValueError, match='INVALID_COLUMN_RULES'):
        safe.validate_column_rules({action: [dict(selector, sanitize='questionnaire_feedback')]})


def test_feedback_requires_explicit_selection():
    label = sorted(safe.FEEDBACK_HEADERS)[0]
    selection = safe.validate_column_rules({'keep': [{'header': label, 'sanitize': 'questionnaire_feedback'}]})
    assert len(selection['feedback_selectors']) == 1
    assert not safe.validate_column_rules({'keep': [label]})['feedback_selectors']
    with pytest.raises(ValueError, match='PREPARED_VALUE_INVALID'):
        safe.audit_prepared([['sample']], ['questionnaire_feedback'], safe.validate_policy({}))
