"""column_rules.identity item {"letter":"C","authority":"employee_id"}: the employee id decides identity.

Pins the behaviour of the installed implementation (written in another session, previously untested in-repo).
Synthetic data and a temp identity store only."""
import csv
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway
from privacy_data_agent import identity_store

TOKEN = re.compile(r'PDA_(?:REVIEW_)?[A-F0-9]{16}')
BY_ID = {'identity': [{'letter': 'B', 'authority': 'employee_id'}]}


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    store = tmp_path / 'identities' / 'mapping.local.json'
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: store)
    monkeypatch.setattr(safe, 'verify_engine', lambda: None)
    monkeypatch.setattr(safe, 'local_display_settings', lambda path: None)


def table(tmp_path, name, rows, rules=None):
    path = tmp_path / name
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        csv.writer(stream).writerows(rows)
    result = safe.prepare(path, tmp_path / 'state', {'salary': 'mask'}, column_rules=rules)
    return list(csv.reader(Path(result['prepared_files'][0]).open(encoding='utf-8-sig', newline=''))), result


def known_ids(tmp_path):
    rows, _ = table(tmp_path, 'a.csv', [['工号', '姓名'], ['1177', '张晨诚'], ['1178', '李测试']])
    return {'1177': rows[1][0], '1178': rows[2][0]}


def test_cell_becomes_the_same_id_token_used_by_a_separate_id_column(tmp_path):
    ids = known_ids(tmp_path)
    rows, _ = table(tmp_path, 'b.csv', [['项目', '负责人'], ['A', '张晨诚（1177）'], ['B', '李测试 1178']], BY_ID)
    assert rows[1][1] == ids['1177'] and rows[2][1] == ids['1178']
    assert '张晨诚' not in str(rows) and '1177' not in str(rows)


def test_a_mistyped_name_does_not_change_the_person(tmp_path):
    ids = known_ids(tmp_path)
    rows, _ = table(tmp_path, 'b.csv', [['项目', '负责人'], ['A', '张晨城（1177）']], BY_ID)   # typo in the name
    assert rows[1][1] == ids['1177']


def test_same_name_with_two_ids_is_never_guessed_for_a_name_only_cell(tmp_path):
    rows, result = table(tmp_path, 'b.csv', [['项目', '负责人'], ['A', '重名（2001）'], ['B', '重名（2002）'], ['C', '重名']], BY_ID)
    assert rows[1][1] != rows[2][1]
    assert 'PDA_REVIEW_' in rows[3][1] and result['review_count'] == 1      # flagged, not attributed to anyone


def test_name_only_uses_a_unique_id_from_this_file_or_history(tmp_path):
    ids = known_ids(tmp_path)
    rows, result = table(tmp_path, 'b.csv', [['项目', '负责人'], ['A', '张晨诚（1177）'], ['B', '张晨诚'], ['C', '李测试'], ['D', '陌生人']], BY_ID)
    assert rows[2][1] == ids['1177'] and rows[3][1] == ids['1178']       # this file / historical alias
    assert rows[4][1].startswith('PDA_REVIEW_') and result['review_count'] == 1


def test_unknown_person_is_review_not_matched_by_similar_name(tmp_path):
    known_ids(tmp_path)
    rows, result = table(tmp_path, 'b.csv', [['项目', '负责人'], ['A', '张晨成']], BY_ID)
    assert rows[1][1].startswith('PDA_REVIEW_') and result['review_count'] == 1


def test_several_people_in_one_cell_are_refused_not_flattened(tmp_path):
    known_ids(tmp_path)
    with pytest.raises(ValueError) as error:
        table(tmp_path, 'b.csv', [['项目', '负责人'], ['A', '张晨诚（1177）、李测试（1178）']], BY_ID)
    assert error.value.args[0] == 'COLUMN_IDENTITY_UNPARSEABLE'


@pytest.mark.parametrize('rules', [
    {'keep': [{'letter': 'B', 'authority': 'employee_id'}]},
    {'identity': [{'letter': 'B', 'authority': 'name'}]},
    {'identity': [{'letter': 'B', 'authority': 'employee_id', 'bogus': 1}]},
])
def test_authority_is_only_valid_on_identity_with_employee_id(tmp_path, rules):
    with pytest.raises(ValueError) as error:
        table(tmp_path, 'b.csv', [['项目', '负责人'], ['A', '张晨诚（1177）']], rules)
    assert error.value.args[0] == 'INVALID_COLUMN_RULES'


def test_gateway_round_trip_and_tampering(tmp_path):
    import json
    known_ids(tmp_path)
    state = tmp_path / 'gw'
    path = tmp_path / 'c.csv'
    path.write_text('项目,负责人\nA,张晨诚（1177）\n', encoding='utf-8')
    result = gateway.call('prepare_file', {'source_path': str(path), 'column_rules': BY_ID}, state)
    assert result['applied_column_rules']['identity'] == BY_ID['identity']
    artifact = result['artifact_ids'][0]
    assert gateway.call('read_prepared', {'artifact_id': artifact}, state)['status'] == 'sanitized'
    index = state / 'private/published.json'
    manifest = json.loads(index.read_text()); manifest[artifact].pop('column_rules'); index.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        gateway.call('read_prepared', {'artifact_id': artifact}, state)
