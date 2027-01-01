"""Synthetic-only table policy regressions. No real input or identity store."""
import csv
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

import safe_files as safe

sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture
def source(tmp_path, monkeypatch):
    class SyntheticStore:
        mapping = safe.MappingFile()
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def save(self, mapping):
            self.mapping = mapping

    monkeypatch.setattr(safe, 'UnifiedIdentityStore', SyntheticStore)
    monkeypatch.setattr(safe, 'verify_engine', lambda: None)
    monkeypatch.setattr(safe, 'local_display_settings', lambda path: None)
    path = tmp_path / 'synthetic.xlsx'
    book = Workbook()
    book.active.append(['姓名', '工号', '一级部门', '岗位名称', '工作职责', '优化原因',
                        '26年H1绩效', '入职时间', '司龄', '年龄', '月薪', '预测成本',
                        '交接人', '私人备注'])
    book.active.append(['赵合成', 'TEST001', '合成技术部', '后端工程师',
                        '维护查询服务，每周复核2次',
                        '赵合成负责的旧项目已结束，合成技术部无需维持独立岗位，交接给孙测试。电话13800138000',
                        'B+', '2023-02-01', '3.8年', 32, 12000, 64750, '孙测试', 'unapproved private text'])
    book.save(path)
    return path


def read_result(result):
    with open(result['prepared_files'][0], encoding='utf-8-sig') as stream:
        rows = list(csv.reader(stream))
    return rows[0], rows[1]


def test_default_still_hides_business_context(source, tmp_path):
    headers, row = read_result(safe.prepare(source, tmp_path / 'state', {'salary': 'mask'}))
    assert row[4] == safe.HIDDEN and row[5] == safe.HIDDEN
    assert '赵合成' not in ''.join(row) and '合成技术部' not in ''.join(row)


def test_explicit_context_retains_business_and_masks_identity_in_cells(source, tmp_path):
    policy = {'business_context': 'keep', 'salary': 'keep', 'salary_labels': 'keep'}
    result = safe.prepare(source, tmp_path / 'state', policy)
    headers, row = read_result(result)
    assert row[3:5] == ['后端工程师', '维护查询服务，每周复核2次']
    assert '旧项目已结束' in row[5] and '无需维持独立岗位' in row[5]
    assert not any(value in ''.join(row) for value in ('赵合成', '孙测试', '合成技术部', '13800138000', 'TEST001'))
    assert row[6:10] == ['B+', '2023-02-01', '3.8年', '32']
    assert row[10:12] == ['12000', '64750']
    assert row[13] == safe.HIDDEN
    safe.audit_prepared([row], [h.split('_', 2)[2] for h in headers], result['applied_policy'])


def test_context_cannot_be_read_without_matching_policy():
    with pytest.raises(ValueError, match='PREPARED_VALUE_INVALID'):
        safe.audit_prepared([['项目已结束']], ['business_context'], safe.validate_policy({}))


def test_context_audit_rejects_unmasked_contact():
    policy = safe.validate_policy({'business_context': 'keep'})
    with pytest.raises(ValueError):
        safe.audit_prepared([['电话13800138000']], ['business_context'], policy)


def test_local_profile_works_with_existing_tool_argument(source, tmp_path):
    rules = tmp_path / 'rules.json'
    rules.write_text(json.dumps({'table_profile': 'hr_business_context'}), encoding='utf-8')
    result = safe.prepare(source, tmp_path / 'state', {'salary': 'keep'}, document_rules_path=str(rules))
    headers, row = read_result(result)
    assert result['applied_policy']['business_context'] == 'keep'
    assert row[4] == '维护查询服务，每周复核2次'


def test_invalid_profile_cannot_turn_on_passthrough(source, tmp_path):
    rules = tmp_path / 'rules.json'
    rules.write_text(json.dumps({'table_profile': 'all_raw'}), encoding='utf-8')
    with pytest.raises(ValueError, match='INVALID_DOCUMENT_RULES'):
        safe.prepare(source, tmp_path / 'state', document_rules_path=str(rules))


def test_old_publication_policy_remains_readable():
    digest, policy = safe.publication_record({'sha256': 'a' * 64, 'policy': {'salary': 'keep'}, 'columns': []})
    assert digest == 'a' * 64 and policy.get('business_context', 'mask') == 'mask'


def test_broker_roundtrip_preserves_labels_and_checks_digest(source, tmp_path):
    import desktop_privacy as broker
    state = tmp_path / 'state'
    prepared = broker.call('prepare_file', {'source_path': str(source), 'policy': {'business_context': 'keep', 'salary': 'keep'}}, state)
    artifact = prepared['artifact_ids'][0]
    result = broker.call('read_prepared', {'artifact_id': artifact}, state)
    assert result['columns'][5]['label'] == '优化原因'
    assert result['rows'][0][4] == '维护查询服务，每周复核2次'
    published = state / 'workspace' / 'prepared' / artifact
    published.write_text(published.read_text() + 'tampered', encoding='utf-8')
    with pytest.raises(ValueError, match='ARTIFACT_CHANGED'):
        broker.call('read_prepared', {'artifact_id': artifact}, state)


def test_mcp_schema_exposes_explicit_business_context_policy():
    import desktop_privacy as broker
    fields = broker.TOOLS[0]['inputSchema']['properties']['policy']['properties']
    assert fields['business_context']['enum'] == ['mask', 'keep']


def test_salary_keep_alone_does_not_authorize_business_text(source, tmp_path):
    _, row = read_result(safe.prepare(source, tmp_path / 'state', {'salary': 'keep'}))
    assert row[4] == safe.HIDDEN and row[5] == safe.HIDDEN


def test_context_labels_cannot_publish_arbitrary_headers():
    policy = safe.validate_policy({'business_context': 'keep'})
    with pytest.raises(ValueError, match='INVALID_HEADERS'):
        safe.audit_columns([{'field': 'field_1_business_context', 'kind': 'business_context',
                             'label': '赵合成的原始材料'}], ['field_1_business_context'], policy)


def test_context_does_not_implicitly_keep_salary(source, tmp_path):
    _, row = read_result(safe.prepare(source, tmp_path / 'state',
                                      {'business_context': 'keep', 'salary': 'mask'}))
    assert row[10] != '12000' and row[11] != '64750'


def test_context_rechecks_identity_after_overlapping_replacements():
    from privacy_data_agent.anonymizer import AnonymizerState
    from privacy_data_agent.models import EntityType
    text = '万俟明华强负责旧项目，SMB 苏州 1 组每周复核2次'
    state = AnonymizerState()
    state.token_for(EntityType.DEPARTMENT, 'SMB 苏州 1 组')
    prepared = safe.prepare_business_context(text, state, False, {'SMB 苏州 1 组'})
    assert '万俟明' not in prepared and '华强' not in prepared
    assert 'SMB 苏州 1 组' not in prepared
    assert '每周复核2次' in prepared
    safe.audit_business_context(prepared, False)
